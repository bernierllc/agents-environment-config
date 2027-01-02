"""scripts/prune-merged-worktrees.sh: one run at a time, and no removal without GraphQL quota.

The real script; `gh` is the only fake and logs every call.
"""

import json
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from tests.test_prune_merged_worktrees_script import age

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "prune-merged-worktrees.sh"

FAKE_GH = """#!/bin/bash
echo "$*" >>"$GH_LOG"
if [ "$1 $2" = "api rate_limit" ]; then
  while [ -e "$GH_BLOCK" ]; do sleep 0.1; done
  [ -z "$GH_NO_LIMITS" ] || { echo "gh: Rate limiting is not enabled. (HTTP 404)" >&2; exit 1; }
  [ -z "$GH_QUOTA_FAIL" ] || { echo "HTTP 401" >&2; exit 1; }
  # the script's own -q filter runs on a response shaped like GitHub's
  printf '%s' "$GH_RATE_JSON" | jq -r "$4"
  exit
fi
[ "$1" != pr ] || [ -z "$GH_HANG_PR" ] || exec sleep 60
[ "$1" = repo ] && echo main
exit 0
"""


def rate_json(remaining):
    bucket = {"limit": 5000, "used": 0, "remaining": remaining, "reset": 946684800}
    return json.dumps({"resources": {"core": {**bucket, "remaining": 4999}, "graphql": bucket}, "rate": bucket})


@pytest.fixture
def fx(tmp_path: Path):
    root, bindir, log = tmp_path / "projects", tmp_path / "bin", tmp_path / "gh.log"
    app = root / "app"
    git = ["git", "-C", str(app), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", str(app)], check=True)
    # a second branch, held by a worktree, makes the script ask gh about this repo
    (app / ".gitignore").write_text("node_modules/\n")
    subprocess.run([*git, "add", ".gitignore"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "x"], check=True)
    subprocess.run([*git, "worktree", "add", "-q", "-b", "topic", str(tmp_path / "wt")], check=True)
    bindir.mkdir()
    (bindir / "osascript").write_text("#!/bin/bash\n")  # no real notification from the low-disk test
    (bindir / "osascript").chmod(0o755)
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
        "GH_RATE_JSON": rate_json(5000),
        "GH_QUOTA_FAIL": "",
        "GH_HANG_PR": "",
        "GH_NO_LIMITS": "",
    }
    env.pop("PRUNE_HOLD_FILE", None)
    for name in ("PRUNE_MIN_GRAPHQL", "PRUNE_GH_TIMEOUT", "LOW_DISK_CLEANUP"):
        env.pop(name, None)
    lock = tmp_path / "state" / "aec" / "prune-merged-worktrees.lock"
    return {"env": env, "log": log, "lock": lock, "block": tmp_path / "block", "wt": tmp_path / "wt"}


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
        (fx["lock"] / f"pid.{dead_pid() if owner == 'dead' else os.getpid()}.otherstart").touch()
    r = run(fx)
    assert r.returncode == 0, r.stderr
    assert "scanned 1 repositories" in r.stdout
    assert not fx["lock"].exists()


def test_new_ownerless_lock_is_respected(fx):
    fx["lock"].mkdir(parents=True)
    r = run(fx)
    assert r.returncode == 0 and "holds the lock" in r.stdout
    assert calls(fx) == [] and fx["lock"].is_dir()


@pytest.mark.parametrize("old,code,message", [(False, 0, "holds the lock"), (True, 1, "looks wedged")])
def test_failing_ps_still_checks_for_a_wedged_holder(fx, old, code, message):
    ps = Path(fx["env"]["PATH"].split(":")[0]) / "ps"
    ps.write_text("#!/bin/bash\nexit 1\n")
    ps.chmod(0o755)
    fx["lock"].mkdir(parents=True)
    holder = fx["lock"] / f"pid.{os.getpid()}.somestart"
    holder.touch()
    if old:
        os.utime(holder, (1_000_000, 1_000_000))
    r = run(fx)
    assert r.returncode == code
    assert message in r.stdout + r.stderr
    assert calls(fx) == [] and holder.exists()


@pytest.mark.parametrize("remaining,minimum", [(1499, None), (10, "11"), (0, None)])
def test_low_quota_removes_nothing_and_spends_nothing(fx, remaining, minimum):
    extra = {"GH_RATE_JSON": rate_json(remaining)}
    if minimum:
        extra["PRUNE_MIN_GRAPHQL"] = minimum
    r = run(fx, **extra)
    assert r.returncode == 0, r.stderr
    assert f"remaining={remaining}," in r.stdout and "resets 2000-01-01T00:00:00Z" in r.stdout
    assert len(calls(fx)) == 1 and calls(fx)[0].startswith("api rate_limit")
    assert fx["wt"].is_dir()
    assert not fx["lock"].exists()


@pytest.mark.parametrize("extra,code", [
    ({"GH_RATE_JSON": rate_json(0)}, 0),
    ({"GH_QUOTA_FAIL": "1"}, 1),
])
def test_without_quota_low_disk_still_strips_node_modules(fx, extra, code):
    (fx["wt"] / "node_modules" / "pkg").mkdir(parents=True)
    age(fx["wt"])
    r = run(fx, LOW_DISK_GB="999999999", **extra)
    assert r.returncode == code, r.stderr
    assert not (fx["wt"] / "node_modules").exists(), r.stdout
    assert "Free space was" in r.stdout
    assert fx["wt"].is_dir()


def test_quota_at_the_minimum_runs_and_checks_before_any_other_gh_call(fx):
    r = run(fx, GH_RATE_JSON=rate_json(1500))
    assert r.returncode == 0, r.stderr
    assert calls(fx)[0].startswith("api rate_limit")
    assert any(c.startswith("pr list") for c in calls(fx))


def test_server_without_rate_limiting_is_unlimited(fx):
    r = run(fx, GH_NO_LIMITS="1")
    assert r.returncode == 0, r.stderr
    assert "no GraphQL quota" not in r.stderr and "quota is low" not in r.stdout
    assert any(c.startswith("pr list") for c in calls(fx))


@pytest.mark.parametrize("extra", [
    {"GH_QUOTA_FAIL": "1"},
    {"GH_RATE_JSON": ""},
    {"GH_RATE_JSON": '{"resources": {}}'},
])
def test_unreadable_quota_fails_loudly_and_removes_nothing(fx, extra):
    r = run(fx, **extra)
    assert r.returncode == 1
    assert "no GraphQL quota" in r.stderr
    assert len(calls(fx)) == 1
    assert fx["wt"].is_dir() and not fx["lock"].exists()


@pytest.mark.parametrize("extra,message", [
    ({"PRUNE_MIN_GRAPHQL": "lots"}, "not a whole number"),
    ({"PRUNE_MIN_GRAPHQL": "99999999999999999999"}, "not a whole number"),
    *[({"PRUNE_GH_TIMEOUT": v}, "not a positive whole number") for v in ("0", "00", "abc", "2m", "-1")],
    ({"GH_RATE_JSON": rate_json(0), "PRUNE_HOLD_FILE": "/nonexistent/hold"}, "missing or unreadable"),
])
def test_bad_configuration_still_exits_2(fx, extra, message):
    r = run(fx, **extra)
    assert r.returncode == 2
    assert message in r.stdout + r.stderr


def test_hung_gh_call_is_killed_and_the_lock_released(fx):
    r = run(fx, GH_HANG_PR="1", PRUNE_GH_TIMEOUT="1")
    assert r.returncode == 0, r.stderr
    assert "gh pr list --state merged failed" in r.stdout
    assert fx["wt"].is_dir() and not fx["lock"].exists()


def test_wedged_holder_makes_a_later_run_fail(fx):
    holder = start_holder(fx)
    try:
        (owner,) = fx["lock"].iterdir()
        os.utime(owner, (1_000_000, 1_000_000))
        r = run(fx)
        assert r.returncode == 1 and "looks wedged" in r.stderr
        assert fx["lock"].is_dir()
    finally:
        fx["block"].unlink()
        holder.wait(timeout=30)


def test_old_lock_with_unknown_files_fails_loudly(fx):
    fx["lock"].mkdir(parents=True)
    (fx["lock"] / "stray").touch()
    os.utime(fx["lock"], (1_000_000, 1_000_000))
    r = run(fx)
    assert r.returncode == 1 and "unknown files" in r.stderr


def test_holder_started_under_another_name_is_respected(fx, tmp_path: Path):
    link = tmp_path / "nightly"
    link.symlink_to(SCRIPT)
    fx["block"].touch()
    holder = subprocess.Popen(["/bin/bash", str(link)], env=fx["env"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.time() + 30
        while not calls(fx):
            assert time.time() < deadline and holder.poll() is None, "holder never reached gh"
            time.sleep(0.05)
        r = run(fx)
        assert r.returncode == 0 and "holds the lock" in r.stdout, r.stdout + r.stderr
    finally:
        fx["block"].unlink()
        holder.wait(timeout=30)


def test_taken_over_lock_is_not_reported_as_wedged(fx):
    fx["lock"].mkdir(parents=True)
    old = fx["lock"] / f"pid.{dead_pid()}.otherstart"
    old.touch()
    os.utime(old, (1_000_000, 1_000_000))
    holder = start_holder(fx)
    try:
        r = run(fx)
        assert r.returncode == 0 and "holds the lock" in r.stdout, r.stdout + r.stderr
    finally:
        fx["block"].unlink()
        holder.wait(timeout=30)


def test_losing_an_ownerless_takeover_race_backs_off(fx, tmp_path: Path):
    # another live run's file lands in the directory this run has just re-created
    shim = tmp_path / "bin" / "mkdir"
    shim.write_text('#!/bin/bash\n/bin/mkdir "$@" || exit\n'
                    f'[ "${{!#}}" != "{fx["lock"]}" ] || : >"{fx["lock"]}/pid.{os.getpid()}.x"\n')
    shim.chmod(0o755)
    fx["lock"].mkdir(parents=True)
    os.utime(fx["lock"], (1_000_000, 1_000_000))
    r = run(fx)
    assert r.returncode == 0 and "holds the lock" in r.stdout, r.stdout + r.stderr
    assert calls(fx) == []
    assert [f.name for f in fx["lock"].iterdir()] == [f"pid.{os.getpid()}.x"]
