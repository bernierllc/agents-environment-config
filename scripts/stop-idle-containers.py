#!/usr/bin/env python3
"""Stop local Docker containers nobody has used for a while (run it hourly from launchd or cron).

"Used" means a process on this machine holds an ESTABLISHED TCP connection to one of the
container's published host ports: a dev server's DB pool, a test run, Studio in a browser.
CPU and network counters are no signal here, because a Supabase stack's services poll each
other all day.

Containers are judged and stopped as groups:
- a Supabase CLI stack (label com.supabase.cli.project) -> `supabase stop --project-id <id>`,
  which keeps the data volumes, so `supabase start` brings it back;
- a Compose project (label com.docker.compose.project) -> `docker compose -p <project> stop`;
- any other container -> `docker stop <name>` (`docker start <name>` brings it back).

A group is stopped once none of its published ports has had a connection for STOP_IDLE_HOURS
(default 2), measured across runs in a small state file. Never touched: groups with no published
ports (no signal), groups with an --rm container (stopping deletes it), and anything when the
Docker CLI points at a non-local endpoint (unix socket only, pinned for every call).

It only reports what it would stop unless STOP_IDLE_CONTAINERS=1. Env: STOP_IDLE_HOURS,
STOP_IDLE_STATE (state file, default ~/.local/state/aec/stop-idle-containers.json).
Exit 0 ok (including Docker not running), 1 a stop or a required command failed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

ENABLED = os.environ.get("STOP_IDLE_CONTAINERS") == "1"
IDLE_S = float(os.environ.get("STOP_IDLE_HOURS", "2")) * 3600
STATE = Path(os.environ.get("STOP_IDLE_STATE",
                            str(Path.home() / ".local/state/aec/stop-idle-containers.json")))
LOOPBACK = {"127.0.0.1", "localhost", "::1", "[::1]"}


# ---------- pure (covered by tests/test_stop_idle_containers.py) ----------

def active_ports(lsof_text: str) -> Set[int]:
    """`lsof -nP -iTCP -sTCP:ESTABLISHED` -> loopback ports some local process is connected to."""
    out = set()
    for m in re.finditer(r"->(\[[^\]]+\]|[^:\s]+):(\d+) \(ESTABLISHED\)", lsof_text):
        if m.group(1) in LOOPBACK:
            out.add(int(m.group(2)))
    return out


def group_containers(inspect: List[dict]) -> Dict[str, dict]:
    """`docker inspect <running ids>` -> {group key: {kind, target, names, ports, auto_remove}}."""
    groups: Dict[str, dict] = {}
    for c in inspect:
        labels = c.get("Config", {}).get("Labels") or {}
        name = c["Name"].lstrip("/")
        if labels.get("com.supabase.cli.project"):
            kind, target = "supabase", labels["com.supabase.cli.project"]
        elif labels.get("com.docker.compose.project"):
            kind, target = "compose", labels["com.docker.compose.project"]
        else:
            kind, target = "container", name
        g = groups.setdefault(f"{kind}:{target}", {"kind": kind, "target": target, "names": [],
                                                   "ports": set(), "auto_remove": False})
        g["names"].append(name)
        g["auto_remove"] |= bool(c.get("HostConfig", {}).get("AutoRemove"))
        for bindings in (c.get("NetworkSettings", {}).get("Ports") or {}).values():
            for b in bindings or []:
                if b.get("HostPort", "").isdigit():
                    g["ports"].add(int(b["HostPort"]))
    return groups


def decide(groups: Dict[str, dict], active: Set[int], state: Dict[str, float],
           now: float) -> Tuple[List[str], Dict[str, float], List[str]]:
    """-> (keys to stop, new state {key: last time in use}, skip notes). Unknown groups start now."""
    stop, notes, new_state = [], [], {}
    for key, g in sorted(groups.items()):
        if g["auto_remove"]:
            notes.append(f"skip {key}: has an --rm container (stopping would delete it)")
            continue
        if not g["ports"]:
            notes.append(f"skip {key}: no published ports, so no way to tell it is idle")
            continue
        last = now if g["ports"] & active else state.get(key, now)
        new_state[key] = last
        if now - last >= IDLE_S:
            stop.append(key)
    return stop, new_state, notes


def stop_command(g: dict) -> Optional[List[str]]:
    if g["kind"] == "supabase":
        # supabase stop keeps volumes and leaves the stack the way `supabase start` expects it
        return ["supabase", "stop", "--project-id", g["target"]] if shutil.which("supabase") else None
    if g["kind"] == "compose":
        return ["docker", "compose", "-p", g["target"], "stop"]
    return ["docker", "stop", g["target"]]


# ---------- side effects ----------

def run(cmd: List[str], env: Optional[dict] = None, timeout: int = 120) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=True, env=env).stdout


def why(e: Exception) -> str:
    """Why a command failed: its name (never its argv), exit status or timeout, and stderr tail."""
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


def local_endpoint() -> Optional[str]:
    """The endpoint the Docker CLI would use, if it is a local unix socket."""
    if os.environ.get("DOCKER_HOST") and not os.environ.get("DOCKER_CONTEXT"):
        host = os.environ["DOCKER_HOST"]
    else:
        host = run(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], timeout=15).strip()
    return host if host.startswith("unix://") else None


def main() -> int:
    now = time.time()
    if not shutil.which("docker"):
        print("stop-idle-containers: docker not installed, nothing to do")
        return 0
    try:
        endpoint = local_endpoint()
    except (subprocess.SubprocessError, OSError) as e:
        print(f"stop-idle-containers: cannot resolve the Docker endpoint: {why(e)}", file=sys.stderr)
        return 1
    if not endpoint:
        print("stop-idle-containers: the Docker CLI points at a non-local endpoint; leaving it alone")
        return 0
    env = {**os.environ, "DOCKER_HOST": endpoint}  # every later call, supabase included, hits this socket
    env.pop("DOCKER_CONTEXT", None)
    try:
        ids = run(["docker", "ps", "-q", "--no-trunc"], env, 30).split()
    except (subprocess.SubprocessError, OSError) as e:
        print(f"stop-idle-containers: Docker not running ({why(e)}), nothing to do")
        return 0
    groups = group_containers(json.loads(run(["docker", "inspect", *ids], env, 60))) if ids else {}
    try:
        lsof = run(["lsof", "-nP", "-iTCP", "-sTCP:ESTABLISHED"], timeout=60)
    except subprocess.CalledProcessError as e:
        lsof = e.stdout or ""  # lsof exits 1 when some descriptors are unreadable; its output is still valid
    try:
        state = json.loads(STATE.read_text()) if STATE.exists() else {}
    except json.JSONDecodeError:
        print(f"stop-idle-containers: corrupt state file {STATE}, starting over", file=sys.stderr)
        state = {}
    stop, new_state, notes = decide(groups, active_ports(lsof), state, now)
    for n in notes:
        print(n)

    ok = True
    for key in stop:
        g = groups[key]
        idle_h = (now - new_state[key]) / 3600
        cmd = stop_command(g)
        if cmd is None:
            print(f"skip {key}: idle {idle_h:.1f}h but the supabase CLI is not on PATH")
            continue
        if not ENABLED:
            print(f"would stop {key} (idle {idle_h:.1f}h): {' '.join(cmd)}  [set STOP_IDLE_CONTAINERS=1]")
            continue
        try:
            run(cmd, env, 300)
            print(f"stopped {key} (idle {idle_h:.1f}h; {len(g['names'])} containers)")
            del new_state[key]
        except (subprocess.SubprocessError, OSError) as e:
            print(f"FAILED to stop {key}: {why(e)}", file=sys.stderr)
            ok = False

    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(new_state, indent=1, sort_keys=True))
    print(f"stop-idle-containers: {len(groups)} groups, {len(stop)} idle {IDLE_S / 3600:g}h+, "
          f"{'stopping enabled' if ENABLED else 'report only'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
