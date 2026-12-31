#!/usr/bin/env python3
"""Hourly memory/disk watch for a Mac dev machine (run it from a LaunchAgent with StartInterval 3600).

Each run:
1. Samples per-process memory footprint (top's MEM, which includes compressed pages; ps RSS
   does not, so a leaker that has been compressed looks small there), swap, memory-pressure free %
   and disk free %, and appends the sample to samples.jsonl (kept 7 days).
2. Restarts any of your own launchd services (label prefixes in RESOURCE_WATCH_RESTART_PREFIXES,
   comma-separated; unset means none) whose process tree is over RESTART_CEILING_MB.
   `launchctl kickstart -k` is the service's own restart path: reversible, no state lost beyond the
   process. Motivating incident: a local MCP server grew to ~6 GB in 12 days and exhausted swap.
3. Under memory pressure, notifies with the top consumers. With RESOURCE_WATCH_STOP_TEST_CONTAINERS=1
   it also stops (never removes) Docker containers named like test databases that have been up 24h+
   (`docker start <name>` brings one back). Other processes are reported, never killed.
4. Records every action in events.jsonl. When one event key recurs ESCALATE_AFTER times within
   7 days, the cleanup is treating a symptom: it reports the key with its evidence, once per key per
   7 days, so someone fixes the root cause. The report goes to RESOURCE_WATCH_ESCALATE_CMD (run with
   bash, report on stdin, key in $RESOURCE_WATCH_KEY; e.g. a script that files an issue), else to a
   notification and recurring.log in the log dir.

Env: RESOURCE_WATCH_DRY_RUN=1 prints actions without taking them and writes no logs.
Exit 0 ok, 1 an action failed.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

LOG_DIR = Path(os.environ.get("RESOURCE_WATCH_DIR", str(Path.home() / "Library/Logs/resource-watch")))
SAMPLES = LOG_DIR / "samples.jsonl"
EVENTS = LOG_DIR / "events.jsonl"
RESTART_PREFIXES = tuple(p.strip() for p in os.environ.get("RESOURCE_WATCH_RESTART_PREFIXES", "").split(",")
                         if p.strip())
RESTART_CEILING_MB = int(os.environ.get("RESOURCE_WATCH_RESTART_CEILING_MB", "2048"))
SWAP_PRESSURE_PCT = 80
FREE_PRESSURE_PCT = 20
DISK_LOW_PCT = int(os.environ.get("CLEANUP_MIN_FREE_PERCENT", "15"))
# "test"/"vitest" as a whole name segment (my-api-test-db, setup-postgres-test-1), never a substring:
# payments-latest and contest-api are not test containers. Override with RESOURCE_WATCH_TEST_CONTAINER_RE.
TEST_CONTAINER = re.compile(
    os.environ.get("RESOURCE_WATCH_TEST_CONTAINER_RE", r"(^|[-_.])(test|vitest)([-_.0-9]|$)"), re.I)
STOP_TEST_CONTAINERS = os.environ.get("RESOURCE_WATCH_STOP_TEST_CONTAINERS") == "1"
# shortcut: only the top 200 processes by footprint are sampled; a leak smaller than the 200th process is
# not counted, which is fine for a watch that acts at RESTART_CEILING_MB.
TOP_N = 200
ESCALATE_AFTER = 3
WINDOW_S = 7 * 86400
ESCALATE_CMD = os.environ.get("RESOURCE_WATCH_ESCALATE_CMD", "")
DRY_RUN = os.environ.get("RESOURCE_WATCH_DRY_RUN") == "1"


# ---------- parsers (pure; covered by tests/test_resource_watch.py) ----------

def mem_to_mb(text: str) -> float:
    """top MEM column: '8213M', '959K', '1.2G', '2053M+', '0B' -> MB."""
    m = re.match(r"^([\d.]+)([BKMG])", text.strip())
    if not m:
        raise ValueError(f"unparsable top MEM value: {text!r}")
    n, unit = float(m.group(1)), m.group(2)
    return {"B": n / 1048576, "K": n / 1024, "M": n, "G": n * 1024}[unit]


def parse_top(text: str) -> Dict[int, Tuple[float, str]]:
    """`top -l 1 -o mem -n N -stats pid,mem,command` -> {pid: (mb, command)}."""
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


def parse_ppids(text: str) -> Dict[int, int]:
    """`ps -axo pid=,ppid=` -> {pid: ppid}."""
    out = {}
    for row in text.splitlines():
        parts = row.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            out[int(parts[0])] = int(parts[1])
    return out


def label_footprints(top: Dict[int, Tuple[float, str]], ppids: Dict[int, int],
                     labels: Dict[int, str]) -> Dict[str, float]:
    """Sum each launchd job's footprint over its whole process tree (e.g. a job that runs npm -> node)."""
    out: Dict[str, float] = {}
    for pid, (mb, _cmd) in top.items():
        cur, seen = pid, set()
        while cur and cur not in labels and cur not in seen and cur != 1:
            seen.add(cur)
            cur = ppids.get(cur, 0)
        if cur in labels:
            out[labels[cur]] = out.get(labels[cur], 0.0) + mb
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


def parse_up_hours(status: str) -> float:
    """docker ps Status 'Up 2 days (healthy)' / 'Up 7 hours' / 'Up About an hour' -> hours."""
    m = re.match(r"Up (\d+|About an?) (second|minute|hour|day|week|month)", status)
    if not m:
        return 0.0
    n = 1.0 if m.group(1).startswith("About") else float(m.group(1))
    per = {"second": 1 / 3600, "minute": 1 / 60, "hour": 1, "day": 24, "week": 168, "month": 720}
    return n * per[m.group(2)]


def stale_test_containers(ps_text: str, min_hours: float = 24) -> List[str]:
    """`docker ps --format '{{.Names}}\\t{{.Status}}'` -> names of test DB containers up >= min_hours."""
    names = []
    for row in ps_text.splitlines():
        name, _, status = row.partition("\t")
        if TEST_CONTAINER.search(name) and parse_up_hours(status) >= min_hours:
            names.append(name)
    return names


def due_escalations(events: List[dict], now: float) -> List[Tuple[str, int]]:
    """Keys that recurred ESCALATE_AFTER+ times in the window and were not escalated in it."""
    recent = [e for e in events if now - e["ts"] <= WINDOW_S]
    escalated = {e["key"][len("escalated:"):] for e in recent if e["key"].startswith("escalated:")}
    counts: Dict[str, int] = {}
    for e in recent:
        if not e["key"].startswith("escalated:"):
            counts[e["key"]] = counts.get(e["key"], 0) + 1
    return sorted((k, n) for k, n in counts.items() if n >= ESCALATE_AFTER and k not in escalated)


# ---------- side effects ----------

def run(cmd: List[str], timeout: int = 60, stdin: Optional[str] = None, env: Optional[dict] = None) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=True,
                          input=stdin, env=env).stdout


def read_jsonl(path: Path) -> List[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            print(f"skipping corrupt line in {path}: {line[:80]!r}", file=sys.stderr)
    return out


def append_jsonl(path: Path, row: dict) -> None:
    with path.open("a") as f:
        f.write(json.dumps(row) + "\n")


def trim_jsonl(path: Path, now: float) -> None:
    rows = [r for r in read_jsonl(path) if now - r.get("ts", 0) <= WINDOW_S]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def notify(title: str, msg: str) -> None:
    print(f"NOTIFY {title}: {msg}")
    if DRY_RUN:
        return
    try:
        run(["osascript", "-e", f"display notification {json.dumps(msg)} with title {json.dumps(title)}"], 15)
    except (subprocess.SubprocessError, OSError) as e:
        print(f"notification failed: {e}", file=sys.stderr)


def act(desc: str, cmd: List[str]) -> bool:
    print(("DRY-RUN would: " if DRY_RUN else "ACTION: ") + desc)
    if DRY_RUN:
        return True
    try:
        run(cmd, 120)
        return True
    except (subprocess.SubprocessError, OSError) as e:
        print(f"ACTION FAILED: {desc}: {e}", file=sys.stderr)
        return False


def evidence(key: str, events: List[dict], samples: List[dict]) -> str:
    hits = [e for e in events if e["key"] == key]
    lines = [f"- {time.strftime('%m-%d %H:%MZ', time.gmtime(e['ts']))} {e.get('detail', '')}" for e in hits[-6:]]
    if key.startswith("restart:"):
        label = key.split(":", 1)[1]
        peak = max((s["labels"].get(label, 0) for s in samples), default=0)
        lines.append(f"- peak footprint in 7d of samples: {peak:.0f} MB")
    if key in ("pressure", "disk-low") and samples:
        last = samples[-1]
        lines.append(f"- latest: swap {last['swap_used_mb']:.0f}/{last['swap_total_mb']:.0f} MB, "
                     f"mem free {last['mem_free_pct']}%, disk free {last['disk_free_pct']}%")
    return "\n".join(lines)


BETTER = {
    "restart": "the service leaks memory and the watcher keeps restarting it; find the leak or pin a fixed "
               "version, or give the job a launchd memory limit, so restarts stop being the fix",
    "pressure": "memory keeps running out; cut what runs by default (idle Supabase stacks, Colima VM size, "
                "parallel sessions) instead of relying on cleanup",
    "stop-test-containers": "test DB containers are left running for days; the test harness that starts "
                            "them should stop them (or use --rm / a per-run teardown)",
    "disk-low": "disk stays under the floor after nightly cleanup; add the missing reclaim step or move "
                "the growing data off the internal disk",
}


def escalate(key: str, count: int, events: List[dict], samples: List[dict]) -> bool:
    kind = key.split(":", 1)[0]
    body = (f"BETTER PRACTICE: '{key}' recurred {count}x in 7 days on {os.uname().nodename} "
            f"(resource-watch). {BETTER.get(kind, 'recurring cleanup means a root cause is unfixed')}.\n\n"
            f"Evidence:\n{evidence(key, events, samples)}\n")
    print(("DRY-RUN would escalate:\n" if DRY_RUN else "Escalating:\n") + body)
    if DRY_RUN:
        return True
    if not ESCALATE_CMD:
        with (LOG_DIR / "recurring.log").open("a") as f:
            f.write(f"== {time.strftime('%F %T')}\n{body}\n")
        notify("resource-watch", f"'{key}' recurred {count}x in 7d; see {LOG_DIR}/recurring.log")
        return True
    try:
        run(["/bin/bash", "-c", ESCALATE_CMD], 120, stdin=body, env={**os.environ, "RESOURCE_WATCH_KEY": key})
        return True
    except (subprocess.SubprocessError, OSError) as e:
        print(f"escalation command failed for {key}: {e}", file=sys.stderr)
        notify("resource-watch", f"'{key}' recurred {count}x in 7d; escalation failed, see {LOG_DIR}")
        return False


def main() -> int:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    now = time.time()
    ok = True
    print(f"== {time.strftime('%F %T')} resource-watch{' (dry run)' if DRY_RUN else ''}")

    top = parse_top(run(["top", "-l", "1", "-o", "mem", "-n", str(TOP_N), "-stats", "pid,mem,command"]))
    labels = parse_launchctl(run(["launchctl", "list"]))
    ppids = parse_ppids(run(["ps", "-axo", "pid=,ppid="]))
    swap_used, swap_total = parse_swap(run(["sysctl", "vm.swapusage"]))
    free_pct = parse_free_pct(run(["memory_pressure"]))
    df = run(["df", "-Pk", str(Path.home())]).splitlines()[1].split()
    disk_free_pct = int(int(df[3]) * 100 / (int(df[2]) + int(df[3])))
    by_label = label_footprints(top, ppids, labels)

    sample = {"ts": now, "swap_used_mb": swap_used, "swap_total_mb": swap_total, "mem_free_pct": free_pct,
              "disk_free_pct": disk_free_pct, "labels": {k: round(v) for k, v in by_label.items()},
              "top": [[cmd, round(mb)] for _pid, (mb, cmd) in sorted(top.items(), key=lambda x: -x[1][0])[:10]]}
    if not DRY_RUN:
        append_jsonl(SAMPLES, sample)
    print(f"swap {swap_used:.0f}/{swap_total:.0f} MB · mem free {free_pct}% · disk free {disk_free_pct}%")
    print("top: " + ", ".join(f"{c} {m}MB" for c, m in sample["top"][:6]))

    def event(key: str, detail: str) -> None:
        if DRY_RUN:  # a dry run must not count toward recurrence or mark keys escalated
            return
        append_jsonl(EVENTS, {"ts": now, "key": key, "detail": detail})

    # 2. our own launchd services over the ceiling
    uid = os.getuid()
    for label, mb in sorted(by_label.items()):
        if restart_eligible(label, RESTART_PREFIXES) and mb >= RESTART_CEILING_MB:
            if act(f"restart {label} ({mb:.0f} MB >= {RESTART_CEILING_MB} MB)",
                   ["launchctl", "kickstart", "-k", f"gui/{uid}/{label}"]):
                event(f"restart:{label}", f"{mb:.0f} MB")
            else:
                ok = False

    # 3. memory pressure
    swap_pct = swap_used * 100 / swap_total if swap_total else 0
    if swap_pct >= SWAP_PRESSURE_PCT or free_pct < FREE_PRESSURE_PCT:
        event("pressure", f"swap {swap_pct:.0f}%, free {free_pct}%")
        if STOP_TEST_CONTAINERS:  # opt-in: stopping someone's containers is never a default
            try:
                stale = stale_test_containers(run(["docker", "ps", "--format", "{{.Names}}\t{{.Status}}"], 30))
            except (subprocess.SubprocessError, OSError) as e:
                stale = []
                ok = False
                print(f"docker ps failed, test containers not checked: {e}", file=sys.stderr)
            if stale:
                if act(f"stop test containers up 24h+: {' '.join(stale)}", ["docker", "stop", *stale]):
                    event("stop-test-containers", " ".join(stale))
                else:
                    ok = False
        tops = ", ".join(f"{c} {m / 1024:.1f}G" for c, m in sample["top"][:4])
        notify("Memory pressure", f"swap {swap_pct:.0f}%, free {free_pct}%. Biggest: {tops}")

    if disk_free_pct < DISK_LOW_PCT and not any(
            e["key"] == "disk-low" and now - e["ts"] < 86400 for e in read_jsonl(EVENTS)):
        event("disk-low", f"{disk_free_pct}% free")  # once a day: a trend signal, not an alert

    # 4. recurrence -> route the root cause to its owner
    if not DRY_RUN:
        trim_jsonl(SAMPLES, now)
        trim_jsonl(EVENTS, now)
    events, samples = read_jsonl(EVENTS), read_jsonl(SAMPLES)
    for key, count in due_escalations(events, now):
        if escalate(key, count, events, samples):
            event(f"escalated:{key}", f"{count}x in 7d")
        else:
            ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
