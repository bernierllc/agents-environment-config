"""Updater-staging pruning in scripts/cleanup-hung-processes.sh, on real directories."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from tests.test_cleanup_hung_processes_script import _helper_prelude

OLD = time.time() - 30 * 86400


def _call(fn_call: str) -> str:
    r = subprocess.run(["bash", "-c", _helper_prelude() + "\n" + fn_call], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout


def _mkdir(p: Path, old: bool) -> Path:
    p.mkdir(parents=True)
    (p / "f").write_text("x")
    if old:
        os.utime(p, (OLD, OLD))
    return p


@pytest.mark.skipif(shutil.which("lsof") is None, reason="pruning is skipped without lsof")
def test_updater_staging_removes_old_entries_and_keeps_newest(tmp_path):
    staging = tmp_path / "com.example.app.ShipIt"
    older = _mkdir(staging / "update.AAA", old=True)
    newest_but_old = _mkdir(staging / "update.BBB", old=True)
    os.utime(newest_but_old, (OLD + 3600, OLD + 3600))
    (staging / "ShipItState.plist").write_text("state")  # touched now, as on every check
    _call(f'prune_updater_staging "{staging}"')
    assert not older.exists()
    assert newest_but_old.exists()  # may be waiting to install on quit
    assert (staging / "ShipItState.plist").exists()


def test_updater_staging_keeps_recent_entries(tmp_path):
    staging = tmp_path / "Installation"
    a = _mkdir(staging / "a", old=False)
    b = _mkdir(staging / "b", old=False)
    _call(f'prune_updater_staging "{staging}"')
    assert a.exists() and b.exists()


@pytest.mark.skipif(shutil.which("lsof") is None, reason="needs lsof to see the open file")
def test_updater_staging_keeps_an_old_entry_a_process_has_open(tmp_path):
    staging = tmp_path / "Installation"
    held = _mkdir(staging / "a", old=True)
    os.utime(held, (OLD, OLD))
    newest = _mkdir(staging / "b", old=False)
    proc = subprocess.Popen(["tail", "-f", str(held / "f")])
    try:
        time.sleep(0.5)
        os.utime(held, (OLD, OLD))
        out = _call(f'prune_updater_staging "{staging}"')
    finally:
        proc.kill()
    assert held.exists() and newest.exists(), out


def test_updater_staging_is_left_alone_when_lsof_cannot_list_files(tmp_path):
    staging = tmp_path / "Installation"
    old = _mkdir(staging / "a", old=True)
    _mkdir(staging / "b", old=False)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "lsof").write_text("#!/bin/bash\nexit 1\n")
    (bindir / "lsof").chmod(0o755)
    out = _call(f'PATH="{bindir}:$PATH"; prune_updater_staging "{staging}"')
    assert old.exists(), out
    assert "cannot list open files" in out


def _reclaim_guard_run(tmp_path: Path, guard: str | None) -> tuple[subprocess.CompletedProcess, Path]:
    from tests.test_cleanup_hung_processes_script import _fake_df, _run_low_disk_check

    marker = tmp_path / "prune-env"
    prune = tmp_path / "fake-prune.sh"
    prune.write_text(f'#!/bin/bash\necho "guard=${{AEC_RECLAIM_ACTIVE:-unset}}" >> "{marker}"\n')
    prune.chmod(0o755)
    extra = {"CLEANUP_PRUNE_ON_LOW_DISK": "1", "CLEANUP_PRUNE_SCRIPT": str(prune)}
    if guard:
        extra["AEC_RECLAIM_ACTIVE"] = guard
    return _run_low_disk_check(_fake_df(tmp_path, used_kb=900, avail_kb=100), extra), marker


def test_low_disk_check_marks_the_nested_prune_so_it_cannot_run_cleanup_again(tmp_path):
    result, marker = _reclaim_guard_run(tmp_path, guard=None)
    assert marker.read_text() == "guard=1\n", result.stdout


def test_low_disk_check_does_not_prune_when_it_runs_under_the_prune(tmp_path):
    result, marker = _reclaim_guard_run(tmp_path, guard="1")
    assert not marker.exists(), result.stdout
