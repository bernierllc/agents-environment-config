"""scripts/prune-merged-worktrees.sh: one run at a time, and no run when the GraphQL quota is low.

The real script; `gh` is the only fake and logs every call.
"""

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "prune-merged-worktrees.sh"

FAKE_GH = """#!/bin/bash
echo "$*" >>"$GH_LOG"
if [ "$1 $2" = "api rate_limit" ]; then
  while [ -e "$GH_BLOCK" ]; do sleep 0.1; done
  [ -z "$GH_QUOTA_FAIL" ] || { echo "HTTP 401" >&2; exit 1; }
  echo "$GH_QUOTA"
fi
"""


@pytest.fixture
def fx(tmp_path: Path):
    root, bindir, log = tmp_path / "projects", tmp_path / "bin", tmp_path / "gh.log"
    subprocess.run(["git", "init", "-q", str(root / "app")], check=True)
    bindir.mkdir()
    (bindir / "gh").write_text(FAKE_GH)
    (bindir / "gh").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "PROJECTS_ROOT": str(root),
        "LOW_DISK_GB": "0",
        "XDG_STATE_HOME": str(tmp_path / "state"),
        "GH_LOG": str(log),
        "GH_BLOCK": str(tmp_path / "block"),
        "GH_QUOTA": "5000 2000-01-01T00:00:00Z",
        "GH_QUOTA_FAIL": "",
    }
    env.pop("PRUNE_HOLD_FILE", None)
    env.pop("PRUNE_MIN_GRAPHQL", None)
    lock = tmp_path / "state" / "aec" / "prune-merged-worktrees.lock"
    return {"env": env, "log": log, "lock": lock, "block": tmp_path / "block"}


def run(fx, **extra):
    return subprocess.run(["/bin/bash", str(SCRIPT)], env={**fx["env"], **extra},
                          capture_output=True, text=True, timeout=60)


def calls(fx):
    return fx["log"].read_text().splitlines() if fx["log"].exists() else []


def start_holder(fx, **extra):
    """A real run that stays inside the preflight until the block file goes."""
    fx["block"].touch()
    p = subprocess.Popen(["/bin/bash", str(SCRIPT)], env={**fx["env"], **extra},
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    deadline = time.time() + 30
    while not calls(fx):
        assert time.time() < deadline and p.poll() is None, "holder never reached gh"
        time.sleep(0.05)
    return p


@pytest.mark.parametrize("dry_run", ["0", "1"])
def test_second_run_exits_at_once_without_calling_gh(fx, dry_run):
    holder = start_holder(fx, DRY_RUN=dry_run)
    try:
        before = calls(fx)
        r = run(fx, DRY_RUN=dry_run)
        assert r.returncode == 0, r.stderr
        assert len(r.stdout.splitlines()) == 1 and "holds the lock" in r.stdout
        assert calls(fx) == before
        assert fx["lock"].is_dir()  # the loser must not release the holder's lock
    finally:
        fx["block"].unlink()
        holder.wait(timeout=30)
    assert not fx["lock"].exists()


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_lock_is_released_on_a_signal(fx, sig):
    holder = start_holder(fx)
    os.killpg(holder.pid, sig)
    holder.wait(timeout=30)
    assert not fx["lock"].exists()


def dead_pid():
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


@pytest.mark.parametrize("owner", ["dead", "reused", "ownerless"])
def test_stale_lock_is_taken_over(fx, owner):
    fx["lock"].mkdir(parents=True)
    if owner == "ownerless":
        os.utime(fx["lock"], (1_000_000, 1_000_000))
    else:
        # "reused": a live process that is not this script (pytest itself)
        (fx["lock"] / f"pid.{dead_pid() if owner == 'dead' else os.getpid()}").touch()
    r = run(fx)
    assert r.returncode == 0, r.stderr
    assert "scanned 1 repositories" in r.stdout
    assert not fx["lock"].exists()


def test_new_ownerless_lock_is_respected(fx):
    fx["lock"].mkdir(parents=True)
    r = run(fx)
    assert r.returncode == 0 and "holds the lock" in r.stdout
    assert calls(fx) == [] and fx["lock"].is_dir()


@pytest.mark.parametrize("remaining,minimum", [("1499", None), ("10", "11"), ("0", None)])
def test_low_quota_skips_the_whole_run(fx, remaining, minimum):
    extra = {"GH_QUOTA": f"{remaining} 2000-01-01T00:00:00Z"}
    if minimum:
        extra["PRUNE_MIN_GRAPHQL"] = minimum
    r = run(fx, **extra)
    assert r.returncode == 0, r.stderr
    assert len(r.stdout.splitlines()) == 1
    assert f"remaining={remaining}," in r.stdout and "resets 2000-01-01T00:00:00Z" in r.stdout
    assert len(calls(fx)) == 1 and calls(fx)[0].startswith("api rate_limit")
    assert not fx["lock"].exists()


def test_quota_at_the_minimum_runs_and_checks_before_any_other_gh_call(fx):
    r = run(fx, GH_QUOTA="1500 2000-01-01T00:00:00Z")
    assert r.returncode == 0, r.stderr
    assert "scanned 1 repositories" in r.stdout
    assert calls(fx)[0].startswith("api rate_limit")


@pytest.mark.parametrize("extra,code", [
    ({"GH_QUOTA_FAIL": "1"}, 1),
    ({"GH_QUOTA": ""}, 1),
    ({"GH_QUOTA": "null null"}, 1),
    ({"PRUNE_MIN_GRAPHQL": "lots"}, 2),
])
def test_unreadable_quota_fails_loudly(fx, extra, code):
    r = run(fx, **extra)
    assert r.returncode == code
    assert "nothing was scanned" in r.stderr
    assert "scanned 1" not in r.stdout
    assert not fx["lock"].exists()
