#!/usr/bin/env python3
"""Stop local Docker containers nobody has used for a while (run it every 10 minutes from launchd or cron).

"Used" means some TCP connection to one of the container's published host ports is ESTABLISHED
when the script samples (`lsof`): a dev server's DB pool, a test run, Studio in a browser, a client
on the LAN. CPU and network counters are no signal here, because a Supabase stack's services poll
each other all day.

The idle test is sample-based: a group's clock resets at each run that sees a connection, so use
that starts and ends entirely between two runs is never seen. Run it often (every 10 minutes);
dev servers and test runs hold connections open, so a 10-minute sample catches real sessions.

Containers are judged and stopped as groups:
- a Supabase CLI stack (label com.supabase.cli.project) -> `supabase stop --project-id <id>`,
  which keeps the data volumes, so `supabase start` brings it back;
- a Compose project (label com.docker.compose.project) -> `docker compose -p <project> stop`
  (Compose finds the containers by label, so no compose file or project dir is needed);
- any other container -> `docker stop <name>`.

A group is stopped once no sample has seen a connection for STOP_IDLE_HOURS (default 2, at least 1),
measured across runs in a small state file keyed by the group, its container ids and their start
times (StartedAt), so a project recreated or restarted under the same name starts a fresh clock.
Right before each stop the group is inspected and its connections sampled again; a group restarted
or in use by then is kept. A run holds a lock beside the state file; a run that finds it held does
nothing and exits 0. Never touched: groups with no published TCP ports (no
signal), with a published UDP port (lsof cannot show UDP use), with an --rm container (stopping
deletes it), Compose or plain containers that mount an anonymous volume (a docker prune of stopped
containers would take the volume's data with it), and anything when the Docker CLI points at a
non-local endpoint (unix socket only, pinned for every call).

It only reports what it would stop unless STOP_IDLE_CONTAINERS=1. Env: STOP_IDLE_HOURS,
STOP_IDLE_STATE (state file, default ~/.local/state/aec/stop-idle-containers.json).
Exit 0 ok (including Docker not running and lock contention); 1 STOP_IDLE_HOURS is invalid, a stop or a
pre-stop re-check failed (other groups may already have been stopped in that run), or Docker's endpoint, container
list, connections or state file could not be read (then nothing is stopped); 130 interrupted, with
the clocks updated so far saved.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

ENABLED = os.environ.get("STOP_IDLE_CONTAINERS") == "1"
STATE = Path(os.environ.get("STOP_IDLE_STATE",
                            str(Path.home() / ".local/state/aec/stop-idle-containers.json")))
ANON_VOLUME = re.compile(r"[0-9a-f]{64}")
NOT_RUNNING = re.compile(r"Cannot connect to the Docker daemon|failed to connect to the docker API")


# ---------- pure (covered by tests/test_stop_idle_containers.py) ----------

def parse_hours(raw: str) -> float:
    hours = float(raw)  # ValueError on junk
    if not math.isfinite(hours) or hours < 1:
        raise ValueError(f"STOP_IDLE_HOURS must be a number >= 1, got {raw!r}")
    return hours


def active_ports(lsof_text: str) -> Set[int]:
    """`lsof -nP -iTCP -sTCP:ESTABLISHED` -> every port on either end of an established connection.

    Any client address counts (loopback, LAN, IPv4-mapped IPv6). Ports of unrelated connections
    end up in the set too; that can only keep a container running, never stop one.
    """
    out = set()
    for m in re.finditer(r":(\d+)->\S*:(\d+) \(ESTABLISHED\)", lsof_text):
        out.update((int(m.group(1)), int(m.group(2))))
    return out


def group_containers(inspect: list) -> Dict[str, dict]:
    """`docker inspect <running ids>` -> {group key: {kind, target, names, ports, udp, auto_remove, anon,
    state_key}}. state_key is the group key plus a hash of its container ids and their StartedAt.

    Raises ValueError when the JSON does not have docker inspect's shape.
    """
    if not isinstance(inspect, list) or not all(isinstance(c, dict) and isinstance(c.get("Name"), str)
                                                and isinstance(c.get("Id"), str) for c in inspect):
        raise ValueError("docker inspect did not return a list of containers")
    groups: Dict[str, dict] = {}
    for c in inspect:
        labels = (c.get("Config") or {}).get("Labels") or {}
        name = c["Name"].lstrip("/")
        if labels.get("com.supabase.cli.project"):
            kind, target = "supabase", labels["com.supabase.cli.project"]
        elif labels.get("com.docker.compose.project"):
            kind, target = "compose", labels["com.docker.compose.project"]
        else:
            kind, target = "container", name
        g = groups.setdefault(f"{kind}:{target}", {"kind": kind, "target": target, "names": [], "ids": [],
                                                   "ports": set(), "udp": False, "auto_remove": False,
                                                   "anon": False})
        g["names"].append(name)
        g["ids"].append(c["Id"] + "@" + str((c.get("State") or {}).get("StartedAt", "")))
        g["auto_remove"] |= bool((c.get("HostConfig") or {}).get("AutoRemove"))
        g["anon"] |= any(m.get("Type") == "volume" and bool(ANON_VOLUME.fullmatch(str(m.get("Name", ""))))
                         for m in c.get("Mounts") or [])
        for spec, bindings in ((c.get("NetworkSettings") or {}).get("Ports") or {}).items():
            published = [b for b in bindings or [] if str(b.get("HostPort", "")).isdigit()]
            if spec.endswith("/udp") and published:
                g["udp"] = True
            elif spec.endswith("/tcp"):
                g["ports"].update(int(b["HostPort"]) for b in published)
    for key, g in groups.items():
        g["state_key"] = f"{key}#{hashlib.sha256(' '.join(sorted(g['ids'])).encode()).hexdigest()[:12]}"
    return groups


def load_state(text: str) -> Tuple[Dict[str, float], List[str]]:
    """State file -> ({state key: last time seen in use}, notes about entries dropped)."""
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:
        return {}, ["corrupt state file, starting over"]
    if not isinstance(raw, dict):
        return {}, ["state file is not an object, starting over"]
    state, notes = {}, []
    for k, v in raw.items():
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
            state[k] = float(v)
        else:
            notes.append(f"dropping bad state entry {k!r}: {v!r}")  # the group's clock restarts now
    return state, notes


def decide(groups: Dict[str, dict], active: Set[int], state: Dict[str, float], now: float,
           idle_s: float) -> Tuple[List[str], Dict[str, float], List[str]]:
    """-> (group keys to stop, new state {state key: last time in use}, skip notes).

    A group not in the state (new, or recreated with new container ids) starts its clock now."""
    stop, notes, new_state = [], [], {}
    for key, g in sorted(groups.items()):
        if g["auto_remove"]:
            notes.append(f"skip {key}: has an --rm container (stopping would delete it)")
            continue
        if g["udp"]:
            notes.append(f"skip {key}: publishes a UDP port, whose use this check cannot see")
            continue
        if g["anon"] and g["kind"] != "supabase":
            notes.append(f"skip {key}: mounts an anonymous volume (a prune of stopped containers would lose it)")
            continue
        if not g["ports"]:
            notes.append(f"skip {key}: no published TCP ports, so no way to tell it is idle")
            continue
        last = now if g["ports"] & active else state.get(g["state_key"], now)
        new_state[g["state_key"]] = last
        if now - last >= idle_s:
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


def read_lsof() -> str:
    """Established TCP connections; raises RuntimeError when lsof gave no usable answer."""
    try:
        return run(["lsof", "-nP", "-iTCP", "-sTCP:ESTABLISHED"], timeout=60)
    except subprocess.CalledProcessError as e:
        # lsof exits 1 both when some descriptors are unreadable (output still valid) and when it
        # failed outright; only output that is there can tell the two apart
        if (e.stdout or "").strip():
            return e.stdout
        if e.returncode == 1 and not (e.stderr or "").strip():
            return ""  # lsof exits 1 silently when there are no established connections at all
        raise RuntimeError(f"lsof returned nothing: {why(e)}") from e
    except (subprocess.SubprocessError, OSError) as e:
        raise RuntimeError(f"lsof failed: {why(e)}") from e


def inspect_groups(ids: List[str], env: dict) -> Dict[str, dict]:
    return group_containers(json.loads(run(["docker", "inspect", *ids], env, 60))) if ids else {}


def main() -> int:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(STATE.with_name(STATE.name + ".lock"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a") as lock:  # released on close, even on a crash
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:  # a long stop can outlast the schedule interval; that run finishes the job
            print("stop-idle-containers: another run holds the lock, so this one did nothing")
            return 0
        return run_once()


def run_once() -> int:
    now = time.time()
    try:
        idle_s = parse_hours(os.environ.get("STOP_IDLE_HOURS", "2")) * 3600
    except ValueError as e:
        print(f"stop-idle-containers: {e}", file=sys.stderr)
        return 1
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
    if not os.path.exists(endpoint[len("unix://"):]):
        print("stop-idle-containers: Docker not running (no socket), nothing to do")
        return 0
    try:
        ids = run(["docker", "ps", "-q", "--no-trunc"], env, 30).split()
    except subprocess.CalledProcessError as e:
        if NOT_RUNNING.search(e.stderr or ""):  # a stale socket left by a stopped VM
            print("stop-idle-containers: Docker not running, nothing to do")
            return 0
        print(f"stop-idle-containers: docker ps failed, stopping nothing: {why(e)}", file=sys.stderr)
        return 1
    except (subprocess.SubprocessError, OSError) as e:  # a timeout means Docker is up but not answering
        print(f"stop-idle-containers: docker ps failed, stopping nothing: {why(e)}", file=sys.stderr)
        return 1
    try:
        groups = inspect_groups(ids, env)
        active = read_lsof()
    except (subprocess.SubprocessError, OSError, ValueError, RuntimeError) as e:
        # json.JSONDecodeError is a ValueError
        print(f"stop-idle-containers: cannot read containers or connections, stopping nothing: {why(e)}",
              file=sys.stderr)
        return 1
    try:
        state, notes = load_state(STATE.read_text(errors="replace")) if STATE.exists() else ({}, [])
    except OSError as e:
        print(f"stop-idle-containers: cannot read state file {STATE}, stopping nothing: {e}", file=sys.stderr)
        return 1
    stop, new_state, skips = decide(groups, active_ports(active), state, now, idle_s)
    for n in notes + skips:
        print(n)

    ok = True
    interrupted = False
    try:
        ok = stop_groups(stop, groups, new_state, now, env)
    except KeyboardInterrupt:  # keep the clocks of what was already handled
        interrupted = True


    tmp = STATE.with_name(STATE.name + ".tmp")
    tmp.write_text(json.dumps(new_state, indent=1, sort_keys=True))
    os.replace(tmp, STATE)
    print(f"stop-idle-containers: {len(groups)} groups, {len(stop)} idle {idle_s / 3600:g}h+, "
          f"{'stopping enabled' if ENABLED else 'report only'}")
    return 130 if interrupted else 0 if ok else 1


def stop_groups(stop: List[str], groups: Dict[str, dict], new_state: dict, now: float, env: dict) -> bool:
    ok = True
    for key in stop:
        g = groups[key]
        idle_h = (now - new_state[g["state_key"]]) / 3600
        cmd = stop_command(g)
        if cmd is None:
            print(f"skip {key}: idle {idle_h:.1f}h but the supabase CLI is not on PATH")
            continue
        if not ENABLED:
            print(f"would stop {key} (idle {idle_h:.1f}h): {' '.join(cmd)}  [set STOP_IDLE_CONTAINERS=1]")
            continue
        try:  # the group may have been restarted since the first sample, or during an earlier stop
            current = inspect_groups(run(["docker", "ps", "-q", "--no-trunc"], env, 30).split(), env).get(key)
        except (subprocess.SubprocessError, OSError, ValueError) as e:
            print(f"FAILED to re-inspect {key} before stopping, kept it: {why(e)}", file=sys.stderr)
            ok = False
            continue
        if current is None:
            print(f"skip {key}: no longer running")
            del new_state[g["state_key"]]
            continue
        if current["state_key"] != g["state_key"]:
            print(f"skip {key}: restarted or recreated during this run, clock reset")
            del new_state[g["state_key"]]
            new_state[current["state_key"]] = time.time()
            continue
        try:  # a client may have connected since the first sample, or during an earlier stop
            in_use = g["ports"] & active_ports(read_lsof())
        except RuntimeError as e:
            print(f"FAILED to re-check {key} before stopping, kept it: {e}", file=sys.stderr)
            ok = False
            continue
        if in_use:
            print(f"skip {key}: in use again (ports {sorted(in_use)}), clock reset")
            new_state[g["state_key"]] = time.time()
            continue
        try:
            run(cmd, env, 300)
            print(f"stopped {key} (idle {idle_h:.1f}h; {len(g['names'])} containers)")
            del new_state[g["state_key"]]
        except (subprocess.SubprocessError, OSError) as e:
            print(f"FAILED to stop {key}: {why(e)}", file=sys.stderr)
            ok = False
    return ok


if __name__ == "__main__":
    sys.exit(main())
