#!/usr/bin/env python3
"""Memory/disk watch for a Mac dev machine (run it from a LaunchAgent, StartInterval 900 to 3600).

Each run:
1. Samples every process's memory footprint (top's MEM, which includes compressed pages; ps RSS
   does not, so a leaker that has been compressed looks small there), swap, memory-pressure free %
   and disk free % (a trend only: cleanup-hung-processes.sh owns low-disk alerts), and appends the
   sample to samples.jsonl (kept 7 days).
2. Restarts any of your own launchd services (label prefixes in RESOURCE_WATCH_RESTART_PREFIXES,
   comma-separated; unset means none) whose process tree is over RESTART_CEILING_MB.
   `launchctl kickstart -k` is the service's own restart path: reversible, no state lost beyond the
   process. Motivating incident: a local MCP server grew to ~6 GB in 12 days and exhausted swap.
3. Under memory pressure, notifies with the top consumers (the Colima/Docker VM included). It
   reports; it never kills or stops anything else. Every alert (from any step, the test guard
   included, and escalations or thread alerts sent by their own commands) also goes to
   RESOURCE_WATCH_GUARDIAN_CMD when set (run with bash, report on stdin; e.g.
   `t3 thread send <thread> -`, so an agent acts on it), at most once per 30 min per subject. Pings
   are spooled as files and sent by this memory watch at the end of its run, so a slow guardian never
   delays a test-guard stop, and a failed send is retried next run.
3b. Reports sandboxd over SANDBOXD_CEILING_MB. It grows when a privacy (TCC) prompt sits unanswered:
   sandboxd waits on tccd for the answer, so every file open it gates queues behind the prompt.
   Motivating incident: 2027-01-01, a headless Chromium on an external volume prompted at 23:57
   while nobody was at the screen; sandboxd reached 2.5 GB and its 64-thread limit, and apps whose
   files live on that volume hung until a reboot. An app hung that way cannot take the guardian
   ping, so the banner is the fallback.
3a. Sums each agent session's process tree (a `claude` process whose environment names its thread in
   T3CODE_THREAD_ID, plus everything it started: shells, tsc, test runners, MCP servers). A thread
   at or over RESOURCE_WATCH_THREAD_CEILING_MB (default 4096) is reported, at most once an hour per
   thread, to RESOURCE_WATCH_THREAD_ALERT_CMD (run with bash, report on stdin, thread id in
   $RESOURCE_WATCH_THREAD_ID; e.g. a webhook that wakes whoever manages the agents), else to a
   notification. It reports; it never stops the session.
4. Records every action in events.jsonl. When one event key recurs ESCALATE_AFTER times within
   7 days, the cleanup is treating a symptom: it reports the key with its evidence, once per key per
   7 days, so someone fixes the root cause. The report goes to RESOURCE_WATCH_ESCALATE_CMD (run with
   bash, report on stdin, key in $RESOURCE_WATCH_KEY; e.g. a script that files an issue), else to a
   notification and recurring.log in the log dir.

5. With --test-guard (its own LaunchAgent, StartInterval 60) it does only this: sums the memory of each
   test run (a node/npm/npx/pnpm/yarn/bun process whose entry point is vitest or jest, plus every
   process under it: its workers, whatever their title) and, when all test runs together are over
   RESOURCE_WATCH_TEST_BUDGET_MB (default 12288), stops the biggest runs (SIGTERM, then SIGKILL after
   5 s, each signal only to the same process it measured) until the rest fit, then notifies and
   drops a test-guard event in test-guard-events/, which the next main run merges into events.jsonl
   (so repeats escalate through step 4; the guard never waits on the main run's lock). A test run is always safe to re-run, and it
   is what fills memory in minutes, faster than a 15-minute sample can report. Motivating incident:
   2026-12-31, one vitest run's 11 workers (cores - 1) at ~3.8 GB each took swap to 24.5 GB and the
   machine hit a watchdog panic.

A run holds a lock on the log dir and touches the lock file, so a second run started while one is
going skips (exit 0), or exits 1 when the holder has run for over 3 hours (wedged).
Env: RESOURCE_WATCH_DRY_RUN=1 prints actions without taking them and writes nothing to disk;
RESOURCE_WATCH_DIR sets the log dir (default ~/Library/Logs/resource-watch).
Exit 0 ok (including a skip); 1 an action, notification or report failed, the machine could not be
sampled, a setting is invalid, or the lock holder looks wedged.
"""

from __future__ import annotations

import ctypes
import fcntl
import json
import math
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

LOG_DIR = Path(os.environ.get("RESOURCE_WATCH_DIR") or str(Path.home() / "Library/Logs/resource-watch"))
SAMPLES = LOG_DIR / "samples.jsonl"
EVENTS = LOG_DIR / "events.jsonl"
RESTART_PREFIXES = tuple(p.strip() for p in os.environ.get("RESOURCE_WATCH_RESTART_PREFIXES", "").split(",")
                         if p.strip())
CEILING_RAW = os.environ.get("RESOURCE_WATCH_RESTART_CEILING_MB", "2048")
_c = CEILING_RAW.strip()
# isdecimal on ASCII only: "²".isdigit() is True but int() rejects it; 0 would restart every service
RESTART_CEILING_MB = int(_c) if _c.isascii() and _c.isdecimal() and int(_c) > 0 else None  # None: exit 1
SWAP_PRESSURE_PCT = 80
FREE_PRESSURE_PCT = 20
ESCALATE_AFTER = 3
WINDOW_S = 7 * 86400
ESCALATE_CMD = os.environ.get("RESOURCE_WATCH_ESCALATE_CMD", "")
THREAD_CEILING_RAW = os.environ.get("RESOURCE_WATCH_THREAD_CEILING_MB", "4096")
_t = THREAD_CEILING_RAW.strip()
THREAD_CEILING_MB = int(_t) if _t.isascii() and _t.isdecimal() and int(_t) > 0 else None  # None: exit 1
THREAD_ALERT_CMD = os.environ.get("RESOURCE_WATCH_THREAD_ALERT_CMD", "")
THREAD_REALERT_S = 3600
GUARDIAN_CMD = os.environ.get("RESOURCE_WATCH_GUARDIAN_CMD", "")
GUARDIAN_SPOOL_NAME = "guardian-spool"
GUARDIAN_MAX_AGE_S = 86400  # a ping the guardian could not take for a day is stale; the banner already showed
GUARDIAN_REPING_S = 1800  # a standing problem pings the guardian at most every 30 min per key (what it is about)
GUARDIAN_FLUSH_BUDGET_S = 120  # 15-min run; leaves its tick intact even with 60 s sends
SANDBOXD_CEILING_MB = 150  # sandboxd's own jetsam limit; it idles near 3 MB
THREAD_ENV = re.compile(r"(?:^|\s)T3CODE_THREAD_ID=(\S+)")
RECURRING_MAX_BYTES = 1048576  # recurring.log rotates to a single recurring.log.1 past this
WEDGED_S = 3 * 3600  # three hourly runs
DRY_RUN = os.environ.get("RESOURCE_WATCH_DRY_RUN") == "1"
TEST_BUDGET_RAW = os.environ.get("RESOURCE_WATCH_TEST_BUDGET_MB", "12288")
_b = TEST_BUDGET_RAW.strip()
TEST_BUDGET_MB = int(_b) if _b.isascii() and _b.isdecimal() and int(_b) > 0 else None  # None: exit 1
TEST_LAUNCHERS = {"node", "bun"}
# node options before the entry script: those taking the next argument as their value, and those taking
# none. Any other bare option means the next argument's role is unknown, so the process is not a run: an
# unlisted option can only make a run go unseen, never make a non-test process look like one.
NODE_VALUE_FLAGS = {"-r", "--require", "--import", "--loader", "--experimental-loader", "-C", "--conditions",
                    "--env-file", "--title", "--input-type", "--inspect-port", "--redirect-warnings"}
NODE_BARE_FLAGS = {"--inspect", "--inspect-brk", "--inspect-wait", "--expose-gc", "--no-warnings",
                   "--no-deprecation", "--trace-warnings", "--trace-deprecation", "--trace-uncaught",
                   "--enable-source-maps", "--experimental-vm-modules", "--preserve-symlinks",
                   "--experimental-strip-types", "--no-experimental-strip-types", "--frozen-intrinsics"}
NODE_EQ_FLAGS = {"--max-old-space-size", "--max-semi-space-size", "--stack-size", "--unhandled-rejections",
                 "--heapsnapshot-near-heap-limit"}  # only ever written --name=value
NODE_EVAL_FLAG = re.compile(r"-[a-zA-Z]*[ep][a-zA-Z]*|--(?:eval|print)(?:=.*)?|-", re.S)
# the entry script is vitest's or jest's own, from node_modules, absolute or relative
# shortcut: vitest and jest only (what has filled this machine); `bun test`, playwright and mocha are not
# covered, add them here when one does
# the runners' own entry files only, not any script that happens to sit in their package folders
TEST_ENTRY = re.compile(r"(?:^|/)node_modules/(?:\.bin/(?:vitest|jest)|vitest/vitest\.mjs|jest/bin/jest\.js"
                        r"|jest-cli/bin/jest\.js)$")
VITEST_TITLE = re.compile(r"node \(vitest(?: \d+)?\)")  # vitest 3 retitles its CLI and each worker
KERN_PROCARGS2 = 49  # macOS sysctl: argc, the exec path NUL-padded to 8 bytes, then each argument
C_LOCALE = {**os.environ, "LC_ALL": "C"}  # lstart is five words only in the C locale
TERM_GRACE_S = 5
PENDING_DIR_NAME = "test-guard-events"


# ---------- parsers (pure; covered by tests/test_resource_watch.py) ----------

def mem_to_mb(text: str) -> float:
    """top MEM column: '8213M', '959K', '1.2G', '2053M+', '0B' -> MB."""
    m = re.match(r"^([\d.]+)([BKMG])", text.strip())
    if not m:
        raise ValueError(f"unparsable top MEM value: {text!r}")
    n, unit = float(m.group(1)), m.group(2)
    return {"B": n / 1048576, "K": n / 1024, "M": n, "G": n * 1024}[unit]


def parse_top(text: str) -> Dict[int, Tuple[float, str]]:
    """`top -l 1 -o mem -stats pid,mem,command` (every process) -> {pid: (mb, command)}."""
    out: Dict[int, Tuple[float, str]] = {}
    rows = text.splitlines()
    try:
        start = next(i for i, r in enumerate(rows) if re.match(r"^PID\s+MEM\s+COMMAND", r)) + 1
    except StopIteration:
        raise ValueError("top output has no 'PID MEM COMMAND' header")
    for row in rows[start:]:
        parts = row.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit():
            out[int(parts[0])] = (mem_to_mb(parts[1]), parts[2].strip())
    return out


def parse_launchctl(text: str) -> Dict[int, str]:
    """`launchctl list` -> {pid: label} for loaded jobs that have a running pid."""
    out = {}
    for row in text.splitlines()[1:]:
        parts = row.split("\t")
        if len(parts) == 3 and parts[0].isdigit():
            out[int(parts[0])] = parts[2]
    return out


def parse_ps(text: str) -> Tuple[Dict[int, int], Dict[int, str]]:
    """`ps -axo pid=,ppid=,comm=` -> ({pid: ppid}, {pid: executable name}).

    top truncates COMMAND to 16 chars ('Google Chrome He'); comm is the full executable path."""
    ppids: Dict[int, int] = {}
    names: Dict[int, str] = {}
    for row in text.splitlines():
        parts = row.split(None, 2)
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            ppids[int(parts[0])] = int(parts[1])
            if len(parts) == 3:
                names[int(parts[0])] = parts[2].strip().rsplit("/", 1)[-1]
    return ppids, names


def owner_of(pid: int, ppids: Dict[int, int], labels: Dict[int, str]) -> Optional[int]:
    """The nearest ancestor of pid (pid itself included) that has a label, or None."""
    cur, seen = pid, set()
    while cur and cur not in labels and cur not in seen and cur != 1:
        seen.add(cur)
        cur = ppids.get(cur, 0)
    return cur if cur in labels else None


def label_footprints(top: Dict[int, Tuple[float, str]], ppids: Dict[int, int],
                     labels: Dict[int, str]) -> Dict[str, float]:
    """Sum each launchd job's footprint over its whole process tree (e.g. a job that runs npm -> node)."""
    out: Dict[str, float] = {}
    for pid, (mb, _cmd) in top.items():
        owner = owner_of(pid, ppids, labels)
        if owner is not None:
            out[labels[owner]] = out.get(labels[owner], 0.0) + mb
    return out


def label_top(top: Dict[int, Tuple[float, str]], ppids: Dict[int, int], labels: Dict[int, str],
              names: Dict[int, str], n: int = 3) -> Dict[str, str]:
    """The n biggest processes counted toward each label, for the alert ('tsc 1.7G, node 0.5G')."""
    rows: Dict[str, List[Tuple[float, str]]] = {}
    for pid, (mb, cmd) in top.items():
        owner = owner_of(pid, ppids, labels)
        if owner is not None:
            rows.setdefault(labels[owner], []).append((mb, names.get(pid, cmd)))
    return {k: ", ".join(f"{name} {mb / 1024:.1f}G" for mb, name in sorted(v, reverse=True)[:n])
            for k, v in rows.items()}


def parse_session_threads(text: str) -> Dict[int, str]:
    """`ps -Eww -o pid=,command= -p <claude pids>` -> {pid: T3 thread id} for sessions that name one.

    -E appends the environment to the command line; only the T3CODE_THREAD_ID name is read."""
    out: Dict[int, str] = {}
    for row in text.splitlines():
        parts = row.split(None, 1)
        # the environment follows argv, so the last match is the real variable, not prompt text
        found = THREAD_ENV.findall(parts[1]) if len(parts) == 2 and parts[0].isdigit() else []
        if found:
            out[int(parts[0])] = found[-1]
    return out


def restart_eligible(label: str, prefixes: Tuple[str, ...]) -> bool:
    """Prefix match on whole label segments: 'com.example' matches com.example.x, never com.exampleevil."""
    return any(label == p.rstrip(".") or label.startswith(p if p.endswith(".") else p + ".") for p in prefixes)


def parse_swap(text: str) -> Tuple[float, float]:
    """`sysctl vm.swapusage` -> (used_mb, total_mb)."""
    total = re.search(r"total = ([\d.]+)M", text)
    used = re.search(r"used = ([\d.]+)M", text)
    if not (total and used):
        raise ValueError(f"unparsable vm.swapusage: {text!r}")
    return float(used.group(1)), float(total.group(1))


def parse_free_pct(text: str) -> int:
    """`memory_pressure` last line 'System-wide memory free percentage: 58%' -> 58."""
    m = re.search(r"free percentage:\s*(\d+)%", text)
    if not m:
        raise ValueError("memory_pressure output has no free percentage")
    return int(m.group(1))


def due_escalations(events: List[dict], now: float) -> List[Tuple[str, int]]:
    """Keys that recurred ESCALATE_AFTER+ times in the window and were not escalated in it."""
    recent = [e for e in events if now - e["ts"] <= WINDOW_S]
    escalated = {e["key"][len("escalated:"):] for e in recent if e["key"].startswith("escalated:")}
    counts: Dict[str, int] = {}
    for e in recent:  # thread alerts already went to whoever manages that thread; no second report
        if not e["key"].startswith(("escalated:", "thread:")):
            counts[e["key"]] = counts.get(e["key"], 0) + 1
    return sorted((k, n) for k, n in counts.items() if n >= ESCALATE_AFTER and k not in escalated)


def parse_ps_args(text: str) -> Dict[int, Tuple[int, str, str]]:
    """`ps -axo pid=,ppid=,lstart=,args=` -> {pid: (ppid, start time, args)}.

    lstart is always five words ('Thu Jan  1 04:35:00 2027'); with the pid it names one process, so a
    pid the kernel has reused since is told apart from the process that was measured."""
    out: Dict[int, Tuple[int, str, str]] = {}
    for row in text.splitlines():
        parts = row.split(None, 7)
        if len(parts) >= 7 and parts[0].isdigit() and parts[1].isdigit():
            out[int(parts[0])] = (int(parts[1]), " ".join(parts[2:7]), parts[7].strip() if len(parts) == 8 else "")
    return out


def proc_argv(pid: int) -> Optional[List[str]]:
    """pid's real argument list, or None when it cannot be read (gone, or another user's).

    ps joins the arguments with spaces, which loses where one ends and the next begins: a path with a
    space or a ' - ' in it, or an argument that merely names a runner, reads like something else."""
    if sys.platform.startswith("linux"):
        try:
            return [a.decode(errors="replace") for a in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[:-1]]
        except OSError:
            return None
    libc = ctypes.CDLL(None, use_errno=True)
    mib = (ctypes.c_int * 3)(1, KERN_PROCARGS2, pid)  # CTL_KERN
    size = ctypes.c_size_t(0)
    if libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0:
        return None
    buf = ctypes.create_string_buffer(size.value)
    if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0 or size.value < 4:
        return None
    raw = buf.raw[:size.value]
    argc = int.from_bytes(raw[:4], sys.byteorder)
    path_len = raw.find(b"\0", 4) - 4
    if path_len < 0:
        return None
    # argv starts at the exact padded offset, so an empty argv[0] is kept, not skipped as padding
    args = raw[4 + (path_len + 1 + 7) // 8 * 8:].split(b"\0")
    return [a.decode(errors="replace") for a in args[:argc]] if len(args) > argc else None


def is_test_runner(argv: List[str]) -> bool:
    """node or bun whose entry script is vitest's or jest's own from node_modules. A script that only
    passes one along (a server given --runner .../jest.js), inline or stdin code, and a shell's command
    line are not."""
    if not argv or os.path.basename(argv[0]) not in TEST_LAUNCHERS:
        return False
    i = 1
    while i < len(argv):
        w = argv[i]
        if w == "--":
            return i + 1 < len(argv) and bool(TEST_ENTRY.search(os.path.normpath(argv[i + 1])))
        if not w.startswith("-"):
            return bool(TEST_ENTRY.search(os.path.normpath(w)))  # normpath: node_modules/jest/../../x.js is x.js
        name = w.split("=", 1)[0]
        if NODE_EVAL_FLAG.fullmatch(w) or not (w in NODE_VALUE_FLAGS or w in NODE_BARE_FLAGS or "=" in w and (
                name in NODE_VALUE_FLAGS or name in NODE_BARE_FLAGS or name in NODE_EQ_FLAGS)):
            return False
        i += 2 if w in NODE_VALUE_FLAGS else 1
    return False


def is_test_root(pid: int, args: str) -> bool:
    """A process vitest 3 retitled ('node (vitest)', 'node (vitest 1)'), or a runner by its real argv.
    A worker groups under its runner; one orphaned by a stopped runner is a run of its own, so it cannot
    outlive the sweep."""
    if "vitest" not in args and "jest" not in args:  # skip reading argv for the other few hundred processes
        return False
    argv = proc_argv(pid)
    if not argv:
        return False
    # a real retitle overwrites the whole argv area: the title, then empty strings (not node '(vitest)')
    if VITEST_TITLE.fullmatch(argv[0]) and not any(argv[1:]):
        return True
    return is_test_runner(argv)


def test_runs(top: Dict[int, Tuple[float, str]],
              procs: Dict[int, Tuple[int, str, str]]) -> List[Tuple[int, float, Dict[int, str]]]:
    """Group processes into test runs -> [(root pid, footprint MB, {pid: start time})], biggest first.

    A run is its topmost runner (e.g. `npx vitest` over `node vitest`) plus every process under it, so
    workers, shells and child tools count and are stopped together. A process top did not list (born
    since) counts 0 MB until the next run."""
    roots = {pid for pid, (_, _, args) in procs.items() if is_test_root(pid, args)}
    runs: Dict[int, Dict[int, str]] = {}
    for pid in procs:
        top_root, cur, seen = None, pid, set()
        while cur in procs and cur not in seen and cur > 1:
            seen.add(cur)
            if cur in roots:
                top_root = cur
            cur = procs[cur][0]
        if top_root is not None:
            runs.setdefault(top_root, {})[pid] = procs[pid][1]
    out = [(root, sum(top.get(p, (0.0, ""))[0] for p in members), members) for root, members in runs.items()]
    return sorted(out, key=lambda r: (-r[1], r[0]))


# ---------- side effects ----------

def run(cmd: List[str], timeout: int = 60, stdin: Optional[str] = None, env: Optional[dict] = None) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=True,
                          input=stdin, env=env).stdout


def why(e: Exception) -> str:
    """Why a command failed: its name (never its argv, which may carry a token), exit status, stderr tail."""
    cmd = getattr(e, "cmd", None)
    if cmd:
        name = os.path.basename(cmd[0] if isinstance(cmd, (list, tuple)) else str(cmd).split()[0])
        what = (f"{name} timed out after {e.timeout}s" if isinstance(e, subprocess.TimeoutExpired)
                else f"{name} exited {getattr(e, 'returncode', '?')}")
    else:
        what = str(e)
    err = getattr(e, "stderr", None) or ""
    if isinstance(err, bytes):  # TimeoutExpired carries bytes even with text=True
        err = err.decode(errors="replace")
    err = err.strip()
    return f"{what}: {err[-300:]}" if err else what


def is_num(v) -> bool:
    """A finite number; bool is not one here even though Python says it is."""
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:  # an int too big for a float (JSON allows any number of digits)
        return False


CLOCK_SKEW_S = 300


def is_ts(v) -> bool:
    """A time not in the future (beyond clock skew): a future row would count as recent for years.

    That also keeps it well inside what time.gmtime() can format."""
    return is_num(v) and 0 <= v <= time.time() + CLOCK_SKEW_S


EVENT_SHAPE: Dict[str, Callable[[object], bool]] = {"ts": is_ts, "key": lambda v: isinstance(v, str)}
PING_SHAPE: Dict[str, Callable[[object], bool]] = {"ts": is_ts, "title": lambda v: isinstance(v, str)}
SPOOL_SHAPE: Dict[str, Callable[[object], bool]] = {"ts": is_ts, **{k: (lambda v: isinstance(v, str)) for k in ("key", "title", "msg")}}
SAMPLE_SHAPE: Dict[str, Callable[[object], bool]] = {
    "ts": is_ts,
    "labels": lambda v: isinstance(v, dict) and all(isinstance(k, str) and is_num(n) and n >= 0
                                                    for k, n in v.items()),
    "swap_used_mb": lambda v: is_num(v) and v >= 0, "swap_total_mb": lambda v: is_num(v) and v >= 0,
    "mem_free_pct": lambda v: is_num(v) and 0 <= v <= 100, "disk_free_pct": lambda v: is_num(v) and 0 <= v <= 100,
}


def has_shape(row, shape: Dict[str, Callable[[object], bool]]) -> bool:
    """Every field present and passing its check, so the rules and evidence() can trust the row."""
    return isinstance(row, dict) and all(check(row.get(k)) for k, check in shape.items())


def read_jsonl(path: Path, shape: Dict[str, Callable[[object], bool]]) -> List[dict]:
    """Rows of the given shape; anything else is logged, skipped, and dropped on the next write."""
    if not path.exists():
        return []
    out = []
    # undecodable bytes become U+FFFD instead of aborting the run; such a line then fails the checks below
    for line in path.read_text(errors="replace").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            print(f"skipping corrupt line in {path}: {line[:80]!r}", file=sys.stderr)
            continue
        if has_shape(row, shape):
            out.append(row)
        else:
            print(f"skipping malformed row in {path}: {line[:80]!r}", file=sys.stderr)
    return out


def write_jsonl(path: Path, rows: List[dict]) -> None:
    """Write beside the file, then rename over it, so a kill mid-write never loses the log.

    A kill before the rename leaves <name>.tmp beside an intact log; the next run's write
    overwrites and renames it, so nothing needs cleaning up. The run lock in main() keeps two
    runs from sharing the .tmp."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("".join(json.dumps(r) + "\n" for r in rows))
    os.replace(tmp, path)


# Text goes in as argv, never spliced into the script, so no quoting or non-ASCII text can break it.
NOTIFY_SCRIPT = ["-e", "on run argv", "-e", "display notification (item 1 of argv) with title (item 2 of argv)",
                 "-e", "end run", "--"]  # `--`: a message starting with "-" is not an osascript flag


def notify(title: str, msg: str, key: str = "", report: str = "") -> bool:
    """A banner now, plus a guardian ping spooled for the main run to send (key: what the ping is about,
    default the title; report: the full text for the guardian, default msg).
    -> False when the banner failed or the ping could not be spooled."""
    print(f"NOTIFY {title}: {msg}")
    if DRY_RUN:
        return True
    spooled = queue_guardian(key or title, title, f"{msg}\n{report}" if report else msg)
    return banner(title, msg) and spooled


def banner(title: str, msg: str) -> bool:
    try:
        run(["osascript", *NOTIFY_SCRIPT, msg, title], 15)
        return True
    except (subprocess.SubprocessError, OSError) as e:
        print(f"notification failed: {why(e)}", file=sys.stderr)
        return False


def queue_guardian(key: str, title: str, msg: str) -> bool:
    """Spool one guardian ping as its own file; flush_guardian() in the main run sends it. On disk, so a failed
    send is retried next run, and the test guard never waits on the guardian or the main run's lock."""
    if not GUARDIAN_CMD or DRY_RUN:
        return True
    return drop_file(GUARDIAN_SPOOL_NAME, {"ts": time.time(), "key": key, "title": title, "msg": msg})


def flush_guardian() -> bool:
    """Send spooled pings to RESOURCE_WATCH_GUARDIAN_CMD (run with bash, report on stdin), whoever acts on this
    machine's alerts (e.g. `t3 thread send <thread> -`), at most once per GUARDIAN_REPING_S per key. Only the
    main run calls this, under its lock, so the ledger has one writer. A ping leaves the spool when it is
    sent or already covered; a failed send stays and is retried next run, up to GUARDIAN_MAX_AGE_S.
    -> False when a send failed or could not be recorded."""
    if DRY_RUN or not GUARDIAN_CMD:  # the spool waits for a real run with a command; nothing is marked sent
        return True
    files = sorted((LOG_DIR / GUARDIAN_SPOOL_NAME).glob("*.json"))
    if not files:
        return True
    deadline = time.monotonic() + GUARDIAN_FLUSH_BUDGET_S
    path, ok = LOG_DIR / "guardian-pings.jsonl", True
    try:
        sent = read_jsonl(path, PING_SHAPE)
    except OSError as e:  # send anyway (a duplicate beats a lost alert); the ledger write below fails too
        print(f"guardian: cannot read {path}: {why(e)}", file=sys.stderr)
        sent, ok = [], False
    for f in files:
        if time.monotonic() > deadline:  # the rest wait for the next run, so the memory watch keeps its tick
            print(f"guardian: {GUARDIAN_FLUSH_BUDGET_S} s send budget used; the rest wait for the next run", file=sys.stderr)
            return False
        try:
            row = json.loads(f.read_text(errors="replace"))
        except OSError as e:  # may be transient: keep it for the next run
            print(f"guardian: cannot read spooled ping {f}, retrying next run: {why(e)}", file=sys.stderr)
            ok = False
            continue
        except json.JSONDecodeError:
            row = None
        if not has_shape(row, SPOOL_SHAPE):
            print(f"guardian: dropping malformed spooled ping {f}", file=sys.stderr)
            f.unlink(missing_ok=True)
            ok = False
            continue
        key = row["key"]
        if time.time() - row["ts"] > GUARDIAN_MAX_AGE_S:
            print(f"guardian: giving up on '{key}', undelivered for {GUARDIAN_MAX_AGE_S // 3600} h", file=sys.stderr)
            f.unlink(missing_ok=True)
            continue
        sent = [r for r in sent if time.time() - r["ts"] < GUARDIAN_REPING_S]
        if any(r["title"] == key for r in sent):
            print(f"guardian already pinged about '{key}' within {GUARDIAN_REPING_S // 60} min")
            f.unlink(missing_ok=True)
            continue
        body = (f"MACHINE ALERT from resource-watch on {os.uname().nodename}: {row['title']}: {row['msg']}\n"
                f"Find and fix the root cause, then add the protection that stops it recurring. Logs: {LOG_DIR}\n")
        left = int(deadline - time.monotonic())
        if left < 1:
            print("guardian: send budget used; the rest wait for the next run", file=sys.stderr)
            return False
        try:
            run(["/bin/bash", "-c", GUARDIAN_CMD], min(60, left), stdin=body)
        except (subprocess.SubprocessError, OSError) as e:
            print(f"guardian command failed for '{key}'; it and the rest retry next run: {why(e)}", file=sys.stderr)
            try:  # to the back of the queue (the name orders it; its ts still ages it out)
                f.rename(f.with_name(f"{time.time_ns()}-{os.getpid()}.json"))
            except OSError as e2:
                print(f"guardian: cannot requeue {f}: {why(e2)}", file=sys.stderr)
            return False
        sent.append({"ts": time.time(), "title": key})  # stamped after delivery, so the window starts then
        f.unlink(missing_ok=True)
        try:
            write_jsonl(path, sent)
        except OSError as e:  # sent, so the run still fails loudly; the next run may ping again
            print(f"guardian ping for '{key}' sent but not recorded in {path}: {why(e)}", file=sys.stderr)
            ok = False
    return ok


def act(desc: str, cmd: List[str]) -> bool:
    print(("DRY-RUN would: " if DRY_RUN else "ACTION: ") + desc)
    if DRY_RUN:
        return True
    try:
        run(cmd, 120)
        return True
    except (subprocess.SubprocessError, OSError) as e:
        print(f"ACTION FAILED: {desc}: {why(e)}", file=sys.stderr)
        return False


def evidence(key: str, events: List[dict], samples: List[dict]) -> str:
    hits = [e for e in events if e["key"] == key]
    lines = [f"- {time.strftime('%m-%d %H:%MZ', time.gmtime(e['ts']))} {e.get('detail', '')}" for e in hits[-6:]]
    if key.startswith("restart:"):
        label = key.split(":", 1)[1]
        peak = max((s["labels"].get(label, 0) for s in samples), default=0)
        lines.append(f"- peak footprint in 7d of samples: {peak:.0f} MB")
    if key == "pressure" and samples:
        last = samples[-1]
        lines.append(f"- latest: swap {last['swap_used_mb']:.0f}/{last['swap_total_mb']:.0f} MB, "
                     f"mem free {last['mem_free_pct']}%, disk free {last['disk_free_pct']}%")
    return "\n".join(lines)


BETTER = {
    "restart": "the service leaks memory and the watcher keeps restarting it; find the leak or pin a fixed "
               "version, or give the job a launchd memory limit, so restarts stop being the fix",
    "pressure": "memory keeps running out; cut what runs by default (idle Supabase stacks, Colima VM size, "
                "parallel sessions) instead of relying on cleanup",
    "sandboxd": "something keeps raising privacy prompts nobody answers; find it (`log show --predicate "
                "'process == \"tccd\"'`: an AUTHREQ_CTX with no AUTHREQ_RESULT) and move its binary off the "
                "external volume, so it stops prompting",
}


REPORT_HEADER = re.compile(r"^== .* key=(\S+) ts=(\d+)$", re.M)


def reported_recently(key: str, now: float) -> bool:
    """recurring.log (or its .1) already holds a report for key from the last 7 days."""
    for path in (LOG_DIR / "recurring.log.1", LOG_DIR / "recurring.log"):
        if path.exists() and any(k == key and now - int(ts) <= WINDOW_S
                                 for k, ts in REPORT_HEADER.findall(path.read_text(errors="replace"))):
            return True
    return False


def escalate(key: str, count: int, events: List[dict], samples: List[dict]) -> Tuple[bool, bool]:
    """-> (recorded, ok). Recorded means the report reached its destination, so the key is marked
    escalated and not reported again for 7 days; ok False fails the run."""
    kind = key.split(":", 1)[0]
    body = (f"BETTER PRACTICE: '{key}' recurred {count}x in 7 days on {os.uname().nodename} "
            f"(resource-watch). {BETTER.get(kind, 'recurring cleanup means a root cause is unfixed')}.\n\n"
            f"Evidence:\n{evidence(key, events, samples)}\n")
    print(("DRY-RUN would escalate:\n" if DRY_RUN else "Escalating:\n") + body)
    if DRY_RUN:
        return True, True
    # recurring.log is the durable sent record on both paths, so a crash that loses the escalated:
    # marker in events.jsonl does not report again
    if reported_recently(key, time.time()):
        print(f"{key} already reported within 7 days (recurring.log); recording it without reporting again")
        return True, True
    log = LOG_DIR / "recurring.log"

    def record(text: str) -> None:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        if log.exists() and log.stat().st_size > RECURRING_MAX_BYTES:
            os.replace(log, log.with_name("recurring.log.1"))
        with log.open("a") as f:
            f.write(f"== {time.strftime('%F %T')} key={key} ts={int(time.time())}\n{text}\n")

    if not ESCALATE_CMD:
        try:
            record(body)
        except OSError as e:
            print(f"could not write the report for {key} to {log}: {why(e)}", file=sys.stderr)
            notify("resource-watch", f"'{key}' recurred {count}x in 7d; could not write {log}", key=f"recurring:{key}",
                   report=body)
            return False, False
        # the report is in the log, so it is recorded even if the banner pointing at it fails
        return True, notify("resource-watch", f"'{key}' recurred {count}x in 7d; see {log}", key=f"recurring:{key}",
                            report=body)
    try:
        run(["/bin/bash", "-c", ESCALATE_CMD], 120, stdin=body, env={**os.environ, "RESOURCE_WATCH_KEY": key})
    except (subprocess.SubprocessError, OSError) as e:
        print(f"escalation command failed for {key}: {why(e)}", file=sys.stderr)
        notify("resource-watch", f"'{key}' recurred {count}x in 7d; escalation failed, see {LOG_DIR}",
               key=f"recurring:{key}", report=body)
        return False, False
    # spooled before recording, so a failed log append still reaches the guardian
    ok = queue_guardian(f"recurring:{key}", "resource-watch", body)
    # at-least-once: recorded only after the command succeeds, so a crash in between can send it
    # twice; a duplicate report beats a lost one
    try:
        record("sent to RESOURCE_WATCH_ESCALATE_CMD\n" + body)
    except OSError as e:  # sent, so still recorded (the escalated: marker stops a resend); the run fails
        print(f"{key} was sent but could not be written to {log}: {why(e)}", file=sys.stderr)
        return True, False
    return True, ok


def thread_alert(thread_id: str, mb: float, biggest: str) -> Tuple[bool, bool]:
    """Report one thread over the ceiling. -> (delivered: the report reached its destination, so the
    cooldown starts; ok: nothing failed, including spooling the guardian ping)."""
    body = (f"MEMORY ALERT work:thread-memory | thread={thread_id} | host={os.uname().nodename} | "
            f"{mb / 1024:.1f} GiB across the session's process tree (ceiling {THREAD_CEILING_MB} MB) | "
            f"biggest: {biggest or 'n/a'} | from=resource-watch. Ask the thread's project manager to have it "
            f"stop or serialize the heavy work (parallel typechecks, test runners, servers); it was not stopped.\n")
    print(("DRY-RUN would alert:\n" if DRY_RUN else "Thread alert:\n") + body)
    if DRY_RUN:
        return True, True
    if not THREAD_ALERT_CMD:
        # a shown banner is delivered even if the spool fails, so the hourly cooldown starts either way
        msg = f"{thread_id} uses {mb / 1024:.1f} GiB; biggest: {biggest}"
        print(f"NOTIFY Agent thread memory: {msg}")
        spooled = queue_guardian(f"thread:{thread_id}", "Agent thread memory", f"{msg}\n{body}")
        shown = banner("Agent thread memory", msg)
        return shown, shown and spooled
    try:
        run(["/bin/bash", "-c", THREAD_ALERT_CMD], 60, stdin=body,
            env={**os.environ, "RESOURCE_WATCH_THREAD_ID": thread_id})
        # delivered even if the spool fails: recording it keeps the primary from resending every tick
        return True, queue_guardian(f"thread:{thread_id}", "Agent thread memory", body)
    except (subprocess.SubprocessError, OSError) as e:
        print(f"thread alert command failed for {thread_id}: {why(e)}", file=sys.stderr)
        notify("Agent thread memory", f"{thread_id} uses {mb / 1024:.1f} GiB; alert command failed",
               key=f"thread:{thread_id}", report=body)
        return False, False


def main() -> int:
    if RESTART_CEILING_MB is None:
        print(f"resource-watch: RESOURCE_WATCH_RESTART_CEILING_MB must be a whole number of MB above 0, got {CEILING_RAW!r}",
              file=sys.stderr)
        return 1
    if THREAD_CEILING_MB is None:
        print("resource-watch: RESOURCE_WATCH_THREAD_CEILING_MB must be a whole number of MB above 0, "
              f"got {THREAD_CEILING_RAW!r}", file=sys.stderr)
        return 1
    if DRY_RUN:
        return run_once()
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = LOG_DIR / ".lock"
    with lock_path.open("a") as lock:  # "a": a skipper must not truncate the holder's start time
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            # skippers only read the holder's start time (the lock file's mtime), so they cannot race
            # each other; a stale mtime is checked again after a second, in case the holder has just
            # taken the lock and not touched it yet
            # shortcut: anything that touches .lock (or dates it ahead) hides a wedged holder; upgrade to a
            # holder heartbeat if wedges are ever seen in practice
            age = time.time() - lock_path.stat().st_mtime
            if age > WEDGED_S:
                time.sleep(1)
                age = time.time() - lock_path.stat().st_mtime
            if age > WEDGED_S:
                print(f"resource-watch: the run holding the lock started {age / 3600:.1f}h ago and looks wedged",
                      file=sys.stderr)
                return 1
            print("resource-watch: another run holds the lock; skipping this one")
            return 0
        os.utime(lock_path)  # the start time a skipper reads
        rc = 1
        try:
            rc = run_once()
        finally:  # every run drains the spool, also one that failed (no sample, disk full): after the logs,
            flushed = flush_guardian()  # so a slow guardian delays nothing; the guard only spools
        return rc if flushed else 1


def run_once() -> int:
    now = time.time()
    ok = True
    print(f"== {time.strftime('%F %T')} resource-watch{' (dry run)' if DRY_RUN else ''}")

    try:
        top = parse_top(run(["top", "-l", "1", "-o", "mem", "-stats", "pid,mem,command"]))
        labels = parse_launchctl(run(["launchctl", "list"]))
        ppids, names = parse_ps(run(["ps", "-axo", "pid=,ppid=,comm="]))
        swap_used, swap_total = parse_swap(run(["sysctl", "vm.swapusage"]))
        free_pct = parse_free_pct(run(["memory_pressure"]))
        df = run(["df", "-Pk", str(Path.home())]).splitlines()[1].split()
        disk_used, disk_avail = int(df[2]), int(df[3])
    except (subprocess.SubprocessError, OSError, ValueError, IndexError) as e:
        print(f"resource-watch: cannot sample the machine, nothing done: {why(e)}", file=sys.stderr)
        return 1
    if disk_used + disk_avail <= 0:
        print(f"resource-watch: df reported no blocks for {Path.home()}; cannot sample disk", file=sys.stderr)
        return 1
    disk_free_pct = int(disk_avail * 100 / (disk_used + disk_avail))
    by_label = label_footprints(top, ppids, labels)  # over every process; only the display is capped

    sample = {"ts": now, "swap_used_mb": swap_used, "swap_total_mb": swap_total, "mem_free_pct": free_pct,
              "disk_free_pct": disk_free_pct, "labels": {k: round(v) for k, v in by_label.items()},
              "top": [[names.get(pid, cmd), round(mb)]
                      for pid, (mb, cmd) in sorted(top.items(), key=lambda x: -x[1][0])[:10]]}
    print(f"swap {swap_used:.0f}/{swap_total:.0f} MB · mem free {free_pct}% · disk free {disk_free_pct}%")
    print("top: " + ", ".join(f"{c} {m}MB" for c, m in sample["top"][:6]))

    # This run's events stay in memory and are written at the end, so a dry run evaluates exactly
    # what a real run would (stored history plus this run) without touching disk.
    new_events: List[dict] = []

    def event(key: str, detail: str) -> None:
        new_events.append({"ts": now, "key": key, "detail": detail})

    # 2. our own launchd services over the ceiling
    uid = os.getuid()
    for label, mb in sorted(by_label.items()):
        if restart_eligible(label, RESTART_PREFIXES) and mb >= RESTART_CEILING_MB:
            if act(f"restart {label} ({mb:.0f} MB >= {RESTART_CEILING_MB} MB)",
                   ["launchctl", "kickstart", "-k", f"gui/{uid}/{label}"]):
                event(f"restart:{label}", f"{mb:.0f} MB")
            else:  # same key: a restart that keeps being needed escalates whether or not kickstart works
                event(f"restart:{label}", f"{mb:.0f} MB, kickstart failed")
                ok = False

    # 3. memory pressure: report, never kill
    swap_pct = swap_used * 100 / swap_total if swap_total else 0
    if swap_pct >= SWAP_PRESSURE_PCT or free_pct < FREE_PRESSURE_PCT:
        event("pressure", f"swap {swap_pct:.0f}%, free {free_pct}%")
        tops = ", ".join(f"{c} {m / 1024:.1f}G" for c, m in sample["top"][:4])
        ok &= notify("Memory pressure", f"swap {swap_pct:.0f}%, free {free_pct}%. Biggest: {tops}")

    # 3b. sandboxd stuck behind an unanswered privacy prompt: report, nothing to kill without root
    sandboxd_mb = max((mb for pid, (mb, cmd) in top.items()
                       if os.path.basename(names.get(pid, cmd)) == "sandboxd"), default=0)
    if sandboxd_mb >= SANDBOXD_CEILING_MB:
        event("sandboxd", f"{sandboxd_mb:.0f} MB")
        ok &= notify("macOS permission stall",
                     f"sandboxd at {sandboxd_mb:.0f} MB (idles near 3 MB): a privacy prompt is probably waiting "
                     "unanswered, and every file open it gates (external volumes) hangs until someone answers it. "
                     "Check the screen for a permission dialog.")

    history = [e for e in read_jsonl(EVENTS, EVENT_SHAPE) if now - e.get("ts", 0) <= WINDOW_S]
    # the test guard's events; a crash between writing events.jsonl and unlinking one leaves a copy already merged
    pending = read_pending_events()
    for _, row in pending:
        if now - row["ts"] <= WINDOW_S and row not in history:
            history.append(row)

    # 3a. agent threads over the ceiling: report to whoever manages them, never stop the session
    sessions = [pid for pid, name in names.items() if name == "claude"]
    if sessions:
        try:
            threads = parse_session_threads(run(["ps", "-Eww", "-o", "pid=,command=", "-p",
                                                 ",".join(map(str, sessions))]))
        except (subprocess.SubprocessError, OSError, ValueError) as e:  # ValueError: undecodable bytes
            print(f"resource-watch: cannot read agent session threads: {why(e)}", file=sys.stderr)
            threads, ok = {}, False
        alerted = {e["key"] for e in history if e["key"].startswith("thread:") and now - e["ts"] < THREAD_REALERT_S}
        thread_labels = {pid: f"thread:{tid}" for pid, tid in threads.items()}
        by_thread = label_footprints(top, ppids, thread_labels)
        biggest = label_top(top, ppids, thread_labels, names)
        for key, mb in sorted(by_thread.items()):
            if mb < THREAD_CEILING_MB or key in alerted:
                continue
            tid = key.split(":", 1)[1]
            delivered, alert_ok = thread_alert(tid, mb, biggest[key])
            if delivered:
                event(key, f"{mb:.0f} MB")
            ok &= alert_ok

    # 4. recurrence -> route the root cause to its owner
    samples = [r for r in read_jsonl(SAMPLES, SAMPLE_SHAPE) if now - r.get("ts", 0) <= WINDOW_S] + [sample]
    events = history + new_events
    for key, count in due_escalations(events, now):
        recorded, delivered = escalate(key, count, events, samples)
        if recorded:
            event(f"escalated:{key}", f"{count}x in 7d")
        ok &= delivered

    if not DRY_RUN:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        # events first: a crash between the two writes drops one trend sample rather than this run's events
        write_jsonl(EVENTS, history + new_events)
        write_jsonl(SAMPLES, samples)
        for path, _ in pending:
            path.unlink(missing_ok=True)  # merged above; a vanished file was merged by an earlier run
    return 0 if ok else 1


def parse_live_starts(text: str) -> Dict[int, str]:
    """`ps -axo pid=,stat=,lstart=` -> {pid: start time}, zombies left out: a stopped worker its parent has
    not reaped yet holds no memory and cannot be signalled further."""
    out: Dict[int, str] = {}
    for row in text.splitlines():
        parts = row.split()
        if len(parts) == 7 and parts[0].isdigit() and not parts[1].startswith("Z"):
            out[int(parts[0])] = " ".join(parts[2:7])
    return out


def start_times() -> Dict[int, str]:
    """{pid: start time} for every live process now."""
    return parse_live_starts(run(["ps", "-axo", "pid=,stat=,lstart="], env=C_LOCALE))


def start_time(pid: int) -> Optional[str]:
    """pid's start time now, or None when it is gone (ps -p exits 1 for a missing pid)."""
    try:
        return parse_live_starts(run(["ps", "-o", "pid=,stat=,lstart=", "-p", str(pid)], env=C_LOCALE)).get(pid)
    except subprocess.CalledProcessError:
        return None


def stop_pids(members: Dict[int, str]) -> bool:
    """SIGTERM each process, SIGKILL what is left after TERM_GRACE_S, and check they are gone.

    members is {pid: start time}; a pid whose start time no longer matches was reused by another
    process and is never signalled. True once every measured process is gone."""
    ok = True

    def same(now: Dict[int, str]) -> List[int]:
        return [pid for pid, start in members.items() if now.get(pid) == start]

    def signal_all(pids: List[int], sig: int) -> None:
        nonlocal ok
        for pid in pids:
            # re-checked per pid: an earlier signal can free a pid that a batch check passed.
            # shortcut: a gap of one ps call remains, since macOS has no pidfd; a launcher that owns
            # its test run and signals its own children would close it.
            if start_time(pid) != members[pid]:
                continue
            try:
                os.kill(pid, sig)
            except ProcessLookupError:  # exited since the check: nothing to stop
                continue
            except PermissionError as e:  # keep going: the other processes still need stopping
                print(f"test-guard: cannot signal pid {pid}: {e}", file=sys.stderr)
                ok = False

    try:
        signal_all(same(start_times()), signal.SIGTERM)
        deadline = time.time() + TERM_GRACE_S
        live = same(start_times())
        while live and time.time() < deadline:
            time.sleep(0.5)
            live = same(start_times())
        signal_all(live, signal.SIGKILL)
        time.sleep(0.5)
        left = same(start_times())
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        print(f"test-guard: cannot list processes while stopping: {why(e)}", file=sys.stderr)
        return False
    if left:
        print(f"test-guard: still running after SIGKILL: {left}", file=sys.stderr)
    return ok and not left


def run_cwd(pid: int) -> str:
    try:
        out = run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"], 10)
        return next((r[1:] for r in out.splitlines() if r.startswith("n")), "cwd unknown")
    except (subprocess.SubprocessError, OSError) as e:
        return f"cwd unknown ({why(e)})"


def drop_file(dir_name: str, row: dict) -> bool:
    """Write one row as its own file in LOG_DIR/dir_name, for the main run to pick up.

    No lock: the main run can hold its lock for minutes, and the guard must never wait on it."""
    pending = LOG_DIR / dir_name
    try:
        pending.mkdir(parents=True, exist_ok=True)
        path = pending / f"{time.time_ns()}-{os.getpid()}.json"
        tmp = path.with_suffix(".tmp")  # the main run reads only *.json, so it never sees half a file
        # the id keeps two same-second stops of equal size apart when the main run de-duplicates
        tmp.write_text(json.dumps({**row, "id": path.stem}))
        os.replace(tmp, path)
        return True
    except OSError as e:
        print(f"cannot record {row} in {pending}: {e}", file=sys.stderr)
        return False


def drop_event(row: dict) -> bool:
    return drop_file(PENDING_DIR_NAME, row)


def read_pending_events() -> List[Tuple[Path, dict]]:
    """The guard's dropped events; a bad file is logged and left for someone to look at."""
    out = []
    for path in sorted((LOG_DIR / PENDING_DIR_NAME).glob("*.json")):
        try:
            row = json.loads(path.read_text(errors="replace"))
        except (OSError, json.JSONDecodeError) as e:
            print(f"skipping unreadable test-guard event {path}: {e}", file=sys.stderr)
            continue
        if has_shape(row, EVENT_SHAPE):
            out.append((path, row))
        else:
            print(f"skipping malformed test-guard event {path}", file=sys.stderr)
    return out


def test_guard() -> int:
    if TEST_BUDGET_MB is None:
        print(f"test-guard: RESOURCE_WATCH_TEST_BUDGET_MB must be a whole number of MB above 0, got {TEST_BUDGET_RAW!r}",
              file=sys.stderr)
        return 1
    ps = ["ps", "-axo", "pid=,ppid=,lstart=,args="]
    try:
        if not test_runs({}, parse_ps_args(run(ps, env=C_LOCALE))):
            return 0  # the common case: no top call, so a 60 s interval costs next to nothing
        top = parse_top(run(["top", "-l", "1", "-o", "mem", "-stats", "pid,mem,command"]))
        procs = parse_ps_args(run(ps, env=C_LOCALE))  # after top: the tree is at least as new as the measurement
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        print(f"test-guard: cannot sample the machine, nothing done: {why(e)}", file=sys.stderr)
        return 1
    runs = test_runs(top, procs)
    total = sum(mb for _, mb, _ in runs)
    if total <= TEST_BUDGET_MB:
        return 0
    ok, remaining, now = True, total, time.time()
    print(f"== {time.strftime('%F %T')} test-guard{' (dry run)' if DRY_RUN else ''}: "
          f"{len(runs)} test runs use {total:.0f} MB, budget {TEST_BUDGET_MB} MB")
    if not GUARDIAN_CMD and not DRY_RUN:  # its own LaunchAgent: the memory watch's setting does not reach it
        print("test-guard: RESOURCE_WATCH_GUARDIAN_CMD is not set for the test guard, so these stops reach "
              "only the banner and events.jsonl; set it in this LaunchAgent too", file=sys.stderr)
    for root, mb, members in runs:
        if remaining <= TEST_BUDGET_MB:
            break
        where = run_cwd(root)
        desc = f"stop test run {root} ({len(members)} processes, {mb:.0f} MB) in {where}"
        print(("DRY-RUN would: " if DRY_RUN else "ACTION: ") + desc)
        if DRY_RUN:
            remaining -= mb
            continue
        stopped = stop_pids(members)
        if stopped:
            remaining -= mb  # a run that would not stop still holds its memory: the next biggest goes too
        ok &= stopped
        ok &= drop_event({"ts": now, "key": "test-guard",
                          "detail": f"{mb:.0f} MB in {where}" + ("" if stopped else ", stop failed")})
        ok &= notify("Test run stopped" if stopped else "Test run would not stop",
                     f"{mb / 1024:.1f} GiB test run in {where}: all test runs were over {TEST_BUDGET_MB / 1024:.0f} GiB")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(test_guard() if sys.argv[1:] == ["--test-guard"] else main())
