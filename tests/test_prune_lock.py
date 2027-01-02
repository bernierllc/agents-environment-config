"""scripts/prune-merged-worktrees.sh: one run at a time.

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
while [ -e "$GH_BLOCK" ]; do sleep 0.1; done
[ "$1" = repo ] && echo main
exit 0
"""


@pytest.fixture
def fx(tmp_path: Path):
    root, bindir, log = tmp_path / "projects", tmp_path / "bin", tmp_path / "gh.log"
    app = root / "app"
    git = ["git", "-C", str(app), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", str(app)], check=True)
    # a second branch makes the script ask gh about this repo
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    subprocess.run([*git, "branch", "topic"], check=True)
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
    }
    env.pop("PRUNE_HOLD_FILE", None)
    lock = tmp_path / "state" / "aec" / "prune-merged-worktrees.lock"
    return {"env": env, "log": log, "lock": lock, "block": tmp_path / "block"}


def run(fx, **extra):
    return subprocess.run(["/bin/bash", str(SCRIPT)], env={**fx["env"], **extra},
                          capture_output=True, text=True, timeout=60)


def calls(fx):
    return fx["log"].read_text().splitlines() if fx["log"].exists() else []


def start_holder(fx, **extra):
    """A real run that stays inside its first gh call until the block file goes."""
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
