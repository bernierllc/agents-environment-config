"""scripts/docker-disk-guard.py against a fake `docker` and `colima`; no real Docker is touched."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "docker-disk-guard.py"

pytestmark = pytest.mark.skipif(os.name == "nt", reason="unix sockets and bash fakes")

DOCKER = r"""#!/bin/bash
echo "$*" >> "$FAKE_LOG"
case "$1 $2" in
  "info ") exit "${FAKE_INFO_EXIT:-0}" ;;
  "ps -aq") echo old; echo fresh ;;
  "inspect --format") echo "old 2000-01-01T00:00:00.123456789Z"; echo "fresh 2999-01-01T00:00:00Z" ;;
  "volume ls") echo allowed; echo precious ;;
esac
"""

COLIMA = r"""#!/bin/bash
echo "colima $*" >> "$FAKE_LOG"
[ -n "$FAKE_FREE_GB" ] || exit 1
echo "Filesystem 1024-blocks Used Available Capacity Mounted"
echo "/dev/vdb1 100 1 $((FAKE_FREE_GB * 1024 * 1024)) 1% /var/lib/docker"
"""

DESTRUCTIVE = ("rm ", "image prune", "builder prune", "volume rm", "volume prune", "system prune")


def guard(tmp_path: Path, **extra: str):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    for name, body in (("docker", DOCKER), ("colima", COLIMA)):
        tool = bindir / name
        tool.write_text(body)
        tool.chmod(0o755)
    log = tmp_path / "calls.log"
    env = {
        "PATH": f"{bindir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "FAKE_LOG": str(log),
        "FAKE_FREE_GB": "50",
        "DOCKER_HOST": f"unix://{tmp_path}/.colima/default/docker.sock",
        **extra,
    }
    result = subprocess.run([sys.executable, str(SCRIPT)], env=env, capture_output=True, text=True, timeout=30)
    return result, log.read_text().splitlines() if log.exists() else []


def removals(calls):
    return [c for c in calls if c.startswith(DESTRUCTIVE)]


def test_default_run_prunes_old_and_dangling_only_and_never_volumes(tmp_path):
    result, calls = guard(tmp_path)
    assert result.returncode == 0, result.stderr
    assert removals(calls) == [
        "rm old",
        "image prune -f --filter until=24h",
        "builder prune -f --filter until=24h",
    ]
    assert not any(c.startswith("volume") for c in calls)


def test_dry_run_removes_nothing(tmp_path):
    result, calls = guard(tmp_path, DOCKER_GUARD_DRY_RUN="1", DOCKER_GUARD_VOLUME_ALLOWLIST="allowed",
                          DOCKER_GUARD_DELETE_VOLUMES="1")
    assert result.returncode == 0, result.stderr
    assert removals(calls) == []
    assert "would run: docker volume rm allowed" in result.stdout


def test_allowlisted_volume_is_only_reported_by_default(tmp_path):
    result, calls = guard(tmp_path, DOCKER_GUARD_VOLUME_ALLOWLIST="allowed,in-use")
    assert "would delete unused volume allowed" in result.stdout
    assert not any(c.startswith("volume rm") for c in calls)


def test_delete_takes_only_unused_allowlisted_volumes(tmp_path):
    listing = tmp_path / "allow"
    listing.write_text("# scratch data\nallowed  # cache\nin-use\n")
    result, calls = guard(tmp_path, DOCKER_GUARD_VOLUME_ALLOWLIST_FILE=str(listing),
                          DOCKER_GUARD_DELETE_VOLUMES="1")
    assert result.returncode == 0, result.stderr
    assert [c for c in calls if c.startswith("volume rm")] == ["volume rm allowed"]


@pytest.mark.parametrize("setting", [
    {"DOCKER_MIN_FREE_GB": "lots"},
    {"DOCKER_GUARD_VOLUME_ALLOWLIST_FILE": "/nonexistent/allow"},
])
def test_bad_setting_removes_nothing(tmp_path, setting):
    result, calls = guard(tmp_path, **setting)
    assert result.returncode == 1
    assert removals(calls) == []


def test_low_free_space_exits_3_on_stderr(tmp_path):
    result, calls = guard(tmp_path, FAKE_FREE_GB="4")
    assert result.returncode == 3
    assert "LOW DISK: 4.0 GiB" in result.stderr
    assert "colima ssh -p default -- df -Pk /var/lib/docker" in "\n".join(calls)
    assert guard(tmp_path, FAKE_FREE_GB="4", DOCKER_MIN_FREE_GB="3")[0].returncode == 0


def test_low_disk_is_reported_when_the_daemon_is_down(tmp_path):
    result, calls = guard(tmp_path, FAKE_INFO_EXIT="1", FAKE_FREE_GB="0")
    assert result.returncode == 3
    assert removals(calls) == []


def test_stopped_colima_is_quiet_but_unreadable_running_vm_fails(tmp_path):
    assert guard(tmp_path, FAKE_INFO_EXIT="1", FAKE_FREE_GB="")[0].returncode == 0
    assert guard(tmp_path, FAKE_FREE_GB="")[0].returncode == 1


def test_other_runtimes_skip_the_space_check(tmp_path):
    result, calls = guard(tmp_path, DOCKER_HOST="unix:///var/run/docker.sock")
    assert result.returncode == 0
    assert "free-space check skipped" in result.stdout
    assert not any(c.startswith("colima") for c in calls)


def test_remote_daemon_is_left_alone(tmp_path):
    result, calls = guard(tmp_path, DOCKER_HOST="tcp://example.invalid:2375")
    assert result.returncode == 0
    assert calls == []
