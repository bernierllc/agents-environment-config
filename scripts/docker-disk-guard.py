#!/usr/bin/env python3
"""Keep a local Docker VM (Colima, Docker Desktop) from filling its disk silently.

Each run removes dangling images and build cache older than DOCKER_PRUNE_MIN_AGE_HOURS (default
24). Containers stopped at least that long are only reported until DOCKER_GUARD_REMOVE_CONTAINERS=1,
because removing one makes a reversible stop permanent. Volumes are never touched unless named in
DOCKER_GUARD_VOLUME_ALLOWLIST (comma or space separated) or DOCKER_GUARD_VOLUME_ALLOWLIST_FILE
(one per line, # comments), and even then an unused one is only reported until
DOCKER_GUARD_DELETE_VOLUMES=1. With both set, one run can remove a container and then delete the
allowlisted volume it held. DOCKER_GUARD_DRY_RUN=1 removes nothing at all.

On Colima it then reads free space inside the VM and complains when it is under
DOCKER_MIN_FREE_GB (default 10). Other runtimes skip that check.

Exit codes: 0 fine, or the runtime is confirmed stopped; 1 a step or setting failed, or the
runtime's state is unknown or broken; 2 DOCKER_GUARD_DRY_RUN has an unrecognised value; 3 the VM is low
on disk.
"""

import calendar
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Optional, Set


def say(msg: str, err: bool = False) -> None:
    print(f"docker-disk-guard: {msg}", file=sys.stderr if err else sys.stdout, flush=True)


NOT_RUNNING = re.compile(r"Cannot connect to the Docker daemon|failed to connect to the docker API")
GONE_OR_RESTARTED = re.compile(r"No such (container|object)|is running|running container|already in progress",
                               re.IGNORECASE)


def run(cmd: List[str], env: Optional[dict] = None, timeout: int = 60) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=True, env=env).stdout


def why(e: Exception) -> str:
    err = getattr(e, "stderr", None)
    if isinstance(e, subprocess.TimeoutExpired):
        return f"timed out after {e.timeout}s"
    return (err or "").strip()[-300:] or str(e)


def number(name: str, default: int) -> float:
    value = float(os.environ.get(name) or default)
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be a number >= 0")
    return value


def allowlist() -> Set[str]:
    """Exact volume names the user allows to be deleted; no patterns."""
    names = set(re.split(r"[,\s]+", os.environ.get("DOCKER_GUARD_VOLUME_ALLOWLIST", "")))
    path = os.environ.get("DOCKER_GUARD_VOLUME_ALLOWLIST_FILE")
    if path:
        names.update(line.split("#")[0].strip() for line in Path(path).read_text().splitlines())
    return names - {""}


def gone_or_restarted(e: Exception) -> bool:
    return bool(GONE_OR_RESTARTED.search(getattr(e, "stderr", None) or ""))


def stopped_before(env: dict, cutoff: float) -> List[str]:
    """Ids of containers that stopped before `cutoff`. Docker's own `until` filter goes by
    creation time, which would remove an old container stopped a minute ago."""
    old = []
    for cid in run(["docker", "ps", "-aq", "--no-trunc", "-f", "status=exited", "-f", "status=dead"], env).split():
        try:  # one at a time: a container that vanished must not fail the others
            finished = run(["docker", "inspect", "--format", "{{.State.FinishedAt}}", cid], env).strip()
        except subprocess.CalledProcessError as e:
            if gone_or_restarted(e):
                continue
            raise
        stamp = calendar.timegm(time.strptime(finished[:19], "%Y-%m-%dT%H:%M:%S"))  # daemon reports UTC
        if not finished.startswith("0001-") and stamp <= cutoff:
            old.append(cid)
    return old


def prune(env: dict, hours: float, names: Set[str], dry: bool) -> bool:
    ok = True
    remove = os.environ.get("DOCKER_GUARD_REMOVE_CONTAINERS") == "1"
    delete = os.environ.get("DOCKER_GUARD_DELETE_VOLUMES") == "1"

    def step(cmd: List[str]) -> None:
        nonlocal ok
        if dry:
            say(f"would run: {' '.join(cmd)}")
            return
        try:
            lines = run(cmd, env, 300).strip().splitlines()
            say(f"ran {' '.join(cmd)}: {lines[-1] if lines else 'done'}")
        except (subprocess.SubprocessError, OSError) as e:
            if cmd[1] == "rm" and isinstance(e, subprocess.CalledProcessError) and gone_or_restarted(e):
                say(f"kept {cmd[-1]}: it restarted or is already gone")
                return
            say(f"FAILED {' '.join(cmd)}: {why(e)}", err=True)
            ok = False

    try:
        old = stopped_before(env, time.time() - hours * 3600)
        for cid in old:
            if remove:
                step(["docker", "rm", cid])  # no -f (a restarted one survives), no -v (volumes stay)
            else:
                say(f"would remove stopped container {cid}  [set DOCKER_GUARD_REMOVE_CONTAINERS=1]")
        until = f"until={math.ceil(hours)}h"  # round up: never prune younger than asked
        step(["docker", "image", "prune", "-f", "--filter", until])  # no -a: dangling only
        step(["docker", "builder", "prune", "-f", "--filter", until])
        if names:
            unused = set(run(["docker", "volume", "ls", "-q", "-f", "dangling=true"], env).split())
            if dry and remove:  # volumes that become unused once the containers above are gone
                for name in names - unused:
                    users = run(["docker", "ps", "-aq", "--no-trunc", "-f", f"volume={name}"], env).split()
                    if users and set(users) <= set(old):
                        unused.add(name)
            for name in sorted(names & unused):
                if delete:
                    step(["docker", "volume", "rm", name])
                else:
                    say(f"would delete unused volume {name}  [set DOCKER_GUARD_DELETE_VOLUMES=1]")
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        say(f"FAILED to read Docker's state: {why(e)}", err=True)
        ok = False
    return ok


def colima_profile(endpoint: str) -> Optional[str]:
    sock = Path(os.path.realpath(endpoint[len("unix://"):]))  # /var/run/docker.sock may link to Colima
    if not any(part in (".colima", "colima") for part in sock.parts):
        return None
    return "default" if sock.parent.name in (".colima", "colima") else sock.parent.name


def free_gb(profile: str) -> float:
    out = run(["colima", "ssh", "-p", profile, "--", "df", "-Pk", "/var/lib/docker"], timeout=60)
    return int(out.strip().splitlines()[-1].split()[3]) / 1024 / 1024


def colima_stopped(profile: str) -> bool:
    """True only when Colima itself says so; a hang or any other error is not "stopped"."""
    try:
        run(["colima", "status", "-p", profile], timeout=30)
    except subprocess.CalledProcessError as e:
        return "is not running" in (e.stderr or "")
    except (subprocess.SubprocessError, OSError):
        pass
    return False


def main() -> int:
    try:
        hours = number("DOCKER_PRUNE_MIN_AGE_HOURS", 24)
        min_free = number("DOCKER_MIN_FREE_GB", 10)
        names = allowlist()
    except (ValueError, OSError) as e:
        say(f"bad setting, nothing removed: {e}", err=True)
        return 1
    preview = os.environ.get("DOCKER_GUARD_DRY_RUN", "")
    if preview and preview.lower() not in ("1", "true", "yes"):
        say(f"DOCKER_GUARD_DRY_RUN={preview!r} is not 1, true or yes; nothing removed. Unset it to run for real.",
            err=True)
        return 2
    if not shutil.which("docker"):
        say("docker is not on PATH, nothing checked", err=True)
        return 1
    endpoint = os.environ.get("DOCKER_HOST", "")
    if not endpoint or os.environ.get("DOCKER_CONTEXT"):
        try:
            endpoint = run(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
                           timeout=15).strip()
        except (subprocess.SubprocessError, OSError) as e:
            say(f"cannot resolve the Docker endpoint: {why(e)}", err=True)
            return 1
    if not endpoint.startswith("unix://"):
        say("the Docker CLI points at a non-local endpoint; leaving it alone")
        return 0
    env = {**os.environ, "DOCKER_HOST": endpoint}  # every later docker call hits this socket
    env.pop("DOCKER_CONTEXT", None)

    profile = colima_profile(endpoint)
    ok = True
    down = ""
    try:  # `version` fails when the daemon is unreachable; some `info` versions exit 0
        run(["docker", "version", "--format", "{{.Server.Version}}"], env, 30)
    except (subprocess.SubprocessError, OSError) as e:
        down = why(e)
    if not down:
        ok = prune(env, hours, names, bool(preview))
    else:
        # A refused Colima socket also means "VM up, daemon dead", so only Colima can say it is stopped.
        stopped = colima_stopped(profile) if profile else bool(NOT_RUNNING.search(down))
        if stopped:
            say("Docker is stopped, nothing to do")
            return 0
        say(f"Docker is not answering and is not confirmed stopped, nothing pruned: {down}", err=True)
        ok = False

    # Checked even when Docker is down: a full disk is one reason the daemon stops answering.
    if profile is None:
        say("free-space check skipped: only Colima's VM disk can be read")
        return 0 if ok else 1
    try:
        free = free_gb(profile)
    except (subprocess.SubprocessError, OSError, ValueError, IndexError) as e:
        say(f"cannot read free space in the Colima VM (profile {profile}): {why(e)}", err=True)
        return 1
    if free < min_free:
        say(f"LOW DISK: {free:.1f} GiB free in the Colima VM, profile {profile} (threshold {min_free:g}). "
            "Free space or grow the disk: docs/users/raycast.md, 'Growing the Colima disk'.", err=True)
        return 3
    say(f"{free:.1f} GiB free in the Colima VM")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
