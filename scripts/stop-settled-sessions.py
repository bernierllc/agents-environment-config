#!/usr/bin/env python3
"""Stop T3 Code agent sessions that are still running an hour after their thread was settled.

Why: T3 Code stops a top-level thread's agent process within seconds of the thread settling, but a
delegate-task thread keeps its process (claude plus its MCP servers, 50 to 300 MB) running for hours
after it settles. Measured on 2027-01-01: 12 settled delegates idle 20 to 74 minutes, still running.

Stopping the process loses nothing: the thread, its history and its worktree stay, and the next
message to the thread starts a new session that resumes with its context. T3 keeps showing the
stopped session as "ready" until then.

A thread is picked when all of these hold, read from T3's state database (read-only):
- it has been settled for at least STOP_SETTLED_HOURS (default 1, at least 0.25);
- it is not archived or deleted (T3 already stops those);
- none of its runs is queued or running.
The thread id is read from the process environment only, never from its arguments: `ps -E` appends
the environment after the command, so the plain command line is read too and cut off first.
Each process carrying T3CODE_THREAD_ID=<that thread> whose parent does not carry the same id is a
session root. Right before signalling a thread, the database and the process list are read again:
a thread that was unsettled, re-settled, archived or given a run since is left alone, and so is a
pid whose start time changed (the system reused it). The roots and every descendant carrying the
same id then get SIGTERM together, and all of them are checked TERM_GRACE_S later.
Left: a run queued in the milliseconds between that last read and the signal loses its session;
T3 sees an exited process and the next message starts a new one with the thread's context.

STOP_SETTLED_DRY_RUN=1 prints what it would stop. T3_STATE_DB overrides the database path.
macOS only (reads other processes' environment with `ps -E`); elsewhere it exits 0.
Exit 0 ok (also: no database, not macOS); 1 invalid STOP_SETTLED_HOURS, the database or process
list could not be read, or a process was still running (or could not be checked) TERM_GRACE_S
after SIGTERM.
"""

from __future__ import annotations

import json
import math
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

DB = Path(os.environ.get("T3_STATE_DB") or str(Path.home() / ".t3/userdata/statev2.sqlite"))
DRY_RUN = os.environ.get("STOP_SETTLED_DRY_RUN") == "1"
TERM_GRACE_S = 10
THREAD_ENV = re.compile(r"(?:^|\s)T3CODE_THREAD_ID=(\S+)")
C_LOCALE = {**os.environ, "LC_ALL": "C"}  # lstart is five words only in the C locale

Proc = Tuple[int, str, Optional[str]]  # (ppid, start time, thread id)


# ---------- pure (covered by tests/test_stop_settled_sessions.py) ----------

def parse_hours(raw: str) -> float:
    hours = float(raw)  # ValueError on junk
    if not math.isfinite(hours) or hours < 0.25:
        raise ValueError(f"STOP_SETTLED_HOURS must be a number >= 0.25, got {raw!r}")
    return hours


def iso_ts(value: object) -> Optional[float]:
    if not isinstance(value, str) or not value:
        return None
    try:  # python 3.9's fromisoformat does not take a trailing Z
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    # T3 writes UTC; a value without an offset is UTC too, never the host's local time
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def _ps_rows(text: str) -> Dict[int, Tuple[int, str, str]]:
    rows = {}
    for line in text.splitlines():
        f = line.split(None, 7)
        if len(f) >= 7 and f[0].isdigit() and f[1].isdigit():
            rows[int(f[0])] = (int(f[1]), " ".join(f[2:7]), f[7] if len(f) > 7 else "")
    return rows


def parse_ps(plain: str, with_env: str) -> Dict[int, Proc]:
    """`ps -ww -axo pid=,ppid=,lstart=,command=` and the same with -E, in the C locale
    -> {pid: (ppid, lstart, thread id)}. The thread id comes from the text -E adds after the command,
    so an argument that merely names a thread id never tags a process."""
    cmds = _ps_rows(plain)
    procs = {}
    for pid, (ppid, start, full) in _ps_rows(with_env).items():
        cmd = cmds.get(pid)
        tid = None
        if cmd and cmd[:2] == (ppid, start) and full.startswith(cmd[2]):
            m = THREAD_ENV.search(full[len(cmd[2]):])
            tid = m.group(1) if m else None
        procs[pid] = (ppid, start, tid)
    return procs


def session_roots(procs: Dict[int, Proc]) -> Dict[str, List[int]]:
    """{thread id: pids carrying it whose parent does not carry the same id}."""
    roots: Dict[str, List[int]] = {}
    for pid, (ppid, _start, tid) in sorted(procs.items()):
        if tid and procs.get(ppid, (0, "", None))[2] != tid:
            roots.setdefault(tid, []).append(pid)
    return roots


def descendants(procs: Dict[int, Proc], roots: List[int], tid: str) -> List[int]:
    """Processes below roots that carry the same thread id (claude's MCP servers and tools)."""
    found, todo = [], list(roots)
    while todo:
        parent = todo.pop()
        kids = [pid for pid, (ppid, _s, t) in procs.items() if ppid == parent and t == tid and pid not in found]
        found += kids
        todo += kids
    return sorted(found)


def pick(settled: Dict[str, float], busy: Set[str], roots: Dict[str, List[int]], now: float,
         hold_s: float) -> Dict[str, List[int]]:
    """-> {thread id: root pids to stop} for threads settled >= hold_s ago with no active run."""
    return {tid: pids for tid, pids in roots.items()
            if tid in settled and tid not in busy and now - settled[tid] >= hold_s}


# ---------- side effects ----------

def read_threads() -> Tuple[Dict[str, float], Set[str]]:
    """-> ({thread id: settledAt} for settled, live threads; thread ids with a queued or running run)."""
    # as_uri percent-encodes # and ?, which would otherwise cut the path or drop mode=ro
    db = sqlite3.connect(f"{DB.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
    try:
        settled = {}
        for tid, payload in db.execute("select thread_id, payload_json from orchestration_v2_projection_threads"
                                       " where archived_at is null and deleted_at is null"):
            try:
                p = json.loads(payload or "{}")
            except ValueError:
                continue  # unreadable row: never a reason to stop anything
            ts = iso_ts(p.get("settledAt")) if isinstance(p, dict) else None
            if ts is not None and not p.get("archivedAt") and not p.get("deletedAt"):
                settled[tid] = ts
        busy = {r[0] for r in db.execute("select distinct thread_id from orchestration_v2_projection_runs"
                                         " where status in ('queued', 'running')")}
    finally:
        db.close()
    return settled, busy


def read_procs() -> Dict[int, Proc]:
    def ps(flags: str) -> str:
        return subprocess.run(["ps", flags, "-axo", "pid=,ppid=,lstart=,command="], capture_output=True,
                              text=True, timeout=60, check=True, env=C_LOCALE).stdout
    plain = ps("-ww")
    return parse_ps(plain, ps("-Eww"))


def alive(pid: int, start: str) -> bool:
    """False once pid has exited (or been reused); raises if ps itself fails, so a failed check is never a stop."""
    r = subprocess.run(["ps", "-o", "stat=,lstart=", "-p", str(pid)], capture_output=True, text=True,
                       timeout=10, env=C_LOCALE)
    f = r.stdout.split()
    if r.returncode == 1 and not f:
        return False  # ps -p exits 1 with no rows when the pid does not exist
    if r.returncode != 0:
        raise subprocess.SubprocessError(f"ps -p {pid} exited {r.returncode}: {r.stderr.strip()}")
    # a zombie has exited and only waits for its parent to collect it
    return len(f) > 1 and not f[0].startswith("Z") and " ".join(f[1:]) == start


def main() -> int:
    if sys.platform != "darwin":
        print("stop-settled-sessions: macOS only, nothing to do")
        return 0
    try:
        hold_s = parse_hours(os.environ.get("STOP_SETTLED_HOURS", "1")) * 3600
    except ValueError as e:
        print(f"stop-settled-sessions: {e}", file=sys.stderr)
        return 1
    if not DB.exists():
        print(f"stop-settled-sessions: no T3 state database at {DB}, nothing to do")
        return 0
    try:
        settled, busy = read_threads()
        procs = read_procs()
    except (sqlite3.Error, subprocess.SubprocessError, OSError) as e:
        print(f"stop-settled-sessions: cannot read T3 state or processes, stopping nothing: {e}", file=sys.stderr)
        return 1
    stop = pick(settled, busy, session_roots(procs), time.time(), hold_s)
    if DRY_RUN or not stop:
        for tid, pids in sorted(stop.items()):
            print(f"would stop {tid} (settled {(time.time() - settled[tid]) / 3600:.1f}h): pids {pids}")
        print(f"stop-settled-sessions: {len(stop)} settled {hold_s / 3600:g}h+ with live sessions"
              f"{', dry run' if DRY_RUN else ''}")
        return 0

    signalled: List[Tuple[str, int, str]] = []
    for tid, pids in sorted(stop.items()):
        try:  # read again right before signalling: the thread may have been messaged, archived or given a run
            settled_now, busy_now = read_threads()
            procs_now = read_procs()
        except (sqlite3.Error, subprocess.SubprocessError, OSError) as e:
            print(f"stop-settled-sessions: cannot re-check {tid}, stopping nothing more: {e}", file=sys.stderr)
            return 1
        if settled_now.get(tid) != settled[tid] or tid in busy_now:
            print(f"skip {tid}: unsettled, re-settled, archived or running again")
            continue
        roots = [pid for pid in pids if procs_now.get(pid) == procs[pid]]
        for pid in sorted(set(pids) - set(roots)):
            print(f"skip pid {pid} of {tid}: exited or reused since the first read")
        for pid in roots + descendants(procs_now, roots, tid):
            try:
                os.kill(pid, signal.SIGTERM)
                signalled.append((tid, pid, procs_now[pid][1]))
            except ProcessLookupError:
                pass  # exited on its own in between: the goal is met
    time.sleep(TERM_GRACE_S if signalled else 0)
    ok = True
    for tid, pid, start in signalled:
        try:
            running = alive(pid, start)
        except (subprocess.SubprocessError, OSError) as e:
            print(f"FAILED: cannot check pid {pid} of {tid} after SIGTERM: {e}", file=sys.stderr)
            ok = False
            continue
        if running:
            print(f"FAILED: pid {pid} of {tid} still running {TERM_GRACE_S}s after SIGTERM", file=sys.stderr)
            ok = False
        else:
            print(f"stopped pid {pid} of {tid} (settled {(time.time() - settled[tid]) / 3600:.1f}h)")
    print(f"stop-settled-sessions: {len(stop)} threads settled {hold_s / 3600:g}h+, {len(signalled)} processes signalled")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
