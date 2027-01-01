"""scripts/docker-disk-guard.py against a fake `docker` and `colima`; no real Docker is touched."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "docker-disk-guard.py"

pytestmark = pytest.mark.skipif(os.name == "nt", reason="unix sockets and bash fakes")

# Stateful: honours the status/volume/dangling filters, and `rm` really removes.
DOCKER = r"""
import json, os, sys, time
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(" ".join(args) + "\n")
state_file = os.environ["FAKE_STATE"]
state = json.load(open(state_file))
containers, volumes = state["containers"], state["volumes"]
filters = [args[i + 1].split("=", 1) for i, a in enumerate(args) if a in ("-f", "--filter") and i + 1 < len(args)
           and "=" in args[i + 1]]


def fail(msg):
    sys.exit(msg)


def broken(key):
    mode = os.environ.get(key, "")
    if mode == "hang":
        time.sleep(30)
    return mode


verb = " ".join(args[:2])
if verb == "context inspect":
    print(os.environ["FAKE_ENDPOINT"])
    sys.exit()
with open(os.environ["FAKE_LOG"] + ".env", "a") as log:
    log.write(f"{os.environ.get('DOCKER_HOST')} {os.environ.get('DOCKER_CONTEXT')}\n")
if os.environ.get("FAKE_FAILS") in (args[0], verb):
    fail("boom")
if args[0] == "version":
    mode = broken("FAKE_DAEMON")
    if mode == "refused":
        fail("Cannot connect to the Docker daemon at unix:///x. Is the docker daemon running?")
    if mode:
        fail("permission denied")
elif args[0] == "ps":
    statuses = [v for k, v in filters if k == "status"]
    wanted = [v for k, v in filters if k == "volume"]
    for cid, c in containers.items():
        if (not statuses or c["status"] in statuses) and (not wanted or set(wanted) & set(c["volumes"])):
            print(cid)
elif args[0] == "inspect":
    cid = args[-1]
    if cid == os.environ.get("FAKE_VANISHED"):
        fail("Error: No such object: " + cid)
    print(containers[cid]["finished"])
elif args[0] == "rm":
    if args[-1] == os.environ.get("FAKE_RM_HANGS"):
        print("still removing", file=sys.stderr, flush=True)
        time.sleep(30)
    if args[-1] == os.environ.get("FAKE_RESTARTED"):
        fail("cannot remove container: container is running: stop the container before removing")
    del containers[args[-1]]
    print(args[-1])
elif verb == "volume ls":
    used = {v for c in containers.values() for v in c["volumes"]}
    dangling = ["dangling", "true"] in filters
    print("\n".join(v for v in volumes if not (dangling and v in used)))
elif verb == "image prune" and os.environ.get("FAKE_PRUNE_FAILS"):
    fail("boom")
json.dump(state, open(state_file, "w"))
"""

COLIMA = r"""#!/bin/bash
echo "colima $*" >> "$FAKE_LOG"
if [ "$1" = status ]; then
  [ "$FAKE_VM" = hang ] && exec sleep 30
  [ "$FAKE_VM" = stopped ] && { echo 'level=fatal msg="colima is not running"' >&2; exit 1; }
  exit 0
fi
[ -n "$FAKE_FREE_GB" ] || exit 1
echo "Filesystem 1024-blocks Used Available Capacity Mounted"
echo "/dev/vdb1 100 1 $((FAKE_FREE_GB * 1024 * 1024)) 1% /var/lib/docker"
"""

OLD, NEW = "2000-01-01T00:00:00.123456789Z", "2999-01-01T00:00:00Z"
STATE = {
    "containers": {
        "old": {"status": "exited", "finished": OLD, "volumes": ["held"]},
        "dead": {"status": "dead", "finished": OLD, "volumes": []},
        "fresh": {"status": "exited", "finished": NEW, "volumes": ["recent"]},
        "live": {"status": "running", "finished": OLD, "volumes": ["in-use"]},
    },
    "volumes": ["allowed", "precious", "held", "recent", "in-use"],
}
DESTRUCTIVE = ("rm ", "image prune", "builder prune", "volume rm", "volume prune", "system prune")
REMOVE = {"DOCKER_GUARD_REMOVE_CONTAINERS": "1"}
DELETE = {"DOCKER_GUARD_DELETE_VOLUMES": "1", "DOCKER_GUARD_VOLUME_ALLOWLIST": "allowed held recent in-use"}
PRUNES = ["image prune -f --filter until=24h", "builder prune -f --filter until=24h"]


def guard(tmp_path: Path, script: Path = SCRIPT, **extra: str):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    for name, body in (("docker", f"#!{sys.executable}\n{DOCKER}"), ("colima", COLIMA)):
        tool = bindir / name
        tool.write_text(body)
        tool.chmod(0o755)
    log = tmp_path / "calls.log"
    log.write_text("")
    state = tmp_path / "state.json"
    state.write_text(json.dumps(STATE))
    env = {
        "PATH": f"{bindir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "FAKE_LOG": str(log),
        "FAKE_STATE": str(state),
        "FAKE_FREE_GB": "50",
        "DOCKER_HOST": f"unix://{tmp_path}/.colima/default/docker.sock",
        **extra,
    }
    result = subprocess.run([sys.executable, str(script)], env=env, capture_output=True, text=True, timeout=30)
    return result, log.read_text().splitlines()


def removals(calls):
    return [c for c in calls if c.startswith(DESTRUCTIVE)]


def test_default_run_keeps_containers_and_volumes(tmp_path):
    result, calls = guard(tmp_path)
    assert result.returncode == 0, result.stderr
    assert removals(calls) == PRUNES
    assert "would remove stopped container old" in result.stdout
    assert "fresh" not in result.stdout
    assert not any(c.startswith("volume") for c in calls)


def test_opt_in_removes_only_containers_stopped_long_enough(tmp_path):
    result, calls = guard(tmp_path, **REMOVE)
    assert result.returncode == 0, result.stderr
    assert removals(calls) == ["rm old", "rm dead", *PRUNES]
    assert "ran docker rm old" in result.stdout


@pytest.mark.parametrize("value", ["1", "true", "YES"])
def test_dry_run_lists_volumes_the_real_run_would_delete(tmp_path, value):
    dry, calls = guard(tmp_path, DOCKER_GUARD_DRY_RUN=value, **REMOVE, **DELETE)
    assert dry.returncode == 0, dry.stderr
    assert removals(calls) == []
    real, calls = guard(tmp_path, **REMOVE, **DELETE)
    deleted = [c for c in calls if c.startswith("volume rm")]
    assert deleted == ["volume rm allowed", "volume rm held"]
    assert [line.split("would run: docker ")[1] for line in dry.stdout.splitlines()
            if "would run: docker volume rm" in line] == deleted


def test_allowlisted_volume_is_only_reported_by_default(tmp_path):
    result, calls = guard(tmp_path, DOCKER_GUARD_VOLUME_ALLOWLIST="allowed,in-use")
    assert "would delete unused volume allowed" in result.stdout
    assert "in-use" not in result.stdout
    assert not any(c.startswith("volume rm") for c in calls)


def test_allowlist_file(tmp_path):
    listing = tmp_path / "allow"
    listing.write_text("# scratch data\nallowed  # cache\nin-use\n")
    result, calls = guard(tmp_path, DOCKER_GUARD_VOLUME_ALLOWLIST_FILE=str(listing), DOCKER_GUARD_DELETE_VOLUMES="1")
    assert result.returncode == 0, result.stderr
    assert [c for c in calls if c.startswith("volume rm")] == ["volume rm allowed"]


def test_failed_prune_step_exits_1(tmp_path):
    result, calls = guard(tmp_path, FAKE_PRUNE_FAILS="1")
    assert result.returncode == 1
    assert "FAILED docker image prune" in result.stderr
    assert removals(calls) == PRUNES  # the later step still runs


def test_vanished_or_restarted_container_is_not_a_failure(tmp_path):
    result, calls = guard(tmp_path, FAKE_VANISHED="old", FAKE_RESTARTED="dead", **REMOVE)
    assert result.returncode == 0, result.stderr
    assert removals(calls) == ["rm dead", *PRUNES]
    assert "kept dead" in result.stdout


def test_timed_out_removal_fails_but_the_run_continues(tmp_path):
    quick = tmp_path / "guard.py"  # same script with a 1s removal timeout
    quick.write_text(SCRIPT.read_text().replace("env, 300)", "env, 1)"))
    result, calls = guard(tmp_path, script=quick, FAKE_RM_HANGS="old", FAKE_FREE_GB="4", **REMOVE, **DELETE)
    assert result.returncode == 3, result.stderr
    assert "FAILED docker rm old: timed out" in result.stderr
    assert "Traceback" not in result.stderr
    assert removals(calls) == ["rm old", "rm dead", *PRUNES, "volume rm allowed"]


@pytest.mark.parametrize("value", ["on", "y", "0"])
def test_unrecognised_dry_run_value_removes_nothing(tmp_path, value):
    result, calls = guard(tmp_path, DOCKER_GUARD_DRY_RUN=value, **REMOVE, **DELETE)
    assert result.returncode == 2
    assert "DOCKER_GUARD_DRY_RUN" in result.stderr
    assert calls == []


def test_dry_run_without_removal_does_not_list_held_volumes(tmp_path):
    result, _ = guard(tmp_path, DOCKER_GUARD_DRY_RUN="1", **DELETE)
    assert "docker volume rm allowed" in result.stdout
    assert "held" not in result.stdout


@pytest.mark.parametrize("command", ["ps", "volume ls"])
def test_unreadable_docker_state_exits_1(tmp_path, command):
    result, _ = guard(tmp_path, FAKE_FAILS=command, **DELETE)
    assert result.returncode == 1
    assert "FAILED to read Docker's state" in result.stderr


def test_every_call_is_pinned_to_the_resolved_endpoint(tmp_path):
    endpoint = f"unix://{tmp_path}/.colima/default/docker.sock"
    result, _ = guard(tmp_path, DOCKER_HOST="", DOCKER_CONTEXT="other", FAKE_ENDPOINT=endpoint)
    assert result.returncode == 0, result.stderr
    assert set((tmp_path / "calls.log.env").read_text().splitlines()) == {f"{endpoint} None"}


@pytest.mark.parametrize("setting", [
    {"DOCKER_MIN_FREE_GB": "lots"},
    {"DOCKER_GUARD_VOLUME_ALLOWLIST_FILE": "/nonexistent/allow"},
])
def test_bad_setting_removes_nothing(tmp_path, setting):
    result, calls = guard(tmp_path, **setting)
    assert result.returncode == 1
    assert removals(calls) == []


def test_low_free_space_exits_3_and_names_the_profile(tmp_path):
    result, calls = guard(tmp_path, FAKE_FREE_GB="4")
    assert result.returncode == 3
    assert "LOW DISK: 4.0 GiB free in the Colima VM, profile default" in result.stderr
    assert "colima ssh -p default -- df -Pk /var/lib/docker" in calls
    assert guard(tmp_path, FAKE_FREE_GB="4", DOCKER_MIN_FREE_GB="3")[0].returncode == 0


@pytest.mark.parametrize("extra, code", [
    ({"FAKE_VM": "stopped", "FAKE_DAEMON": "refused", "FAKE_FREE_GB": ""}, 0),
    ({"FAKE_DAEMON": "refused"}, 1),  # VM up with space, daemon dead
    ({"FAKE_DAEMON": "refused", "FAKE_FREE_GB": "0"}, 3),
    ({"FAKE_DAEMON": "refused", "FAKE_FREE_GB": ""}, 1),
    ({"FAKE_FREE_GB": ""}, 1),  # daemon up, VM unreadable
    ({"DOCKER_HOST": "unix:///nonexistent/docker.sock", "FAKE_DAEMON": "refused"}, 0),
    ({"DOCKER_HOST": "unix:///nonexistent/docker.sock", "FAKE_DAEMON": "denied"}, 1),
])
def test_daemon_down_exit_codes(tmp_path, extra, code):
    result, calls = guard(tmp_path, **extra)
    assert result.returncode == code, result.stdout + result.stderr
    assert removals(calls) == ([] if "FAKE_DAEMON" in extra else PRUNES)


@pytest.mark.parametrize("host", ["colima", "other"])
def test_hung_daemon_is_never_reported_as_stopped(tmp_path, host):
    quick = tmp_path / "guard.py"  # same script with 1s timeouts
    quick.write_text(re.sub(r"(timeout=|env, )(30|60)\b", r"\g<1>1", SCRIPT.read_text()))
    extra = {"FAKE_DAEMON": "hang", "FAKE_VM": "hang", "FAKE_FREE_GB": ""}
    if host == "other":
        extra["DOCKER_HOST"] = "unix:///nonexistent/docker.sock"
    result, _ = guard(tmp_path, script=quick, **extra)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "not confirmed stopped" in result.stderr


def test_missing_docker_cli_is_not_success(tmp_path):
    result = subprocess.run([sys.executable, str(SCRIPT)], env={"PATH": str(tmp_path)}, capture_output=True,
                            text=True, timeout=30)
    assert result.returncode == 1


def test_other_runtimes_skip_the_space_check(tmp_path):
    result, calls = guard(tmp_path, DOCKER_HOST="unix:///var/run/other.sock")
    assert result.returncode == 0
    assert "free-space check skipped" in result.stdout
    assert not any(c.startswith("colima") for c in calls)


def test_remote_daemon_is_left_alone(tmp_path):
    result, calls = guard(tmp_path, DOCKER_HOST="tcp://example.invalid:2375")
    assert result.returncode == 0
    assert calls == []
