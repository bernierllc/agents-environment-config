"""Pick and stop rules in scripts/stop-settled-sessions.py."""

from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "stop-settled-sessions.py"
spec = importlib.util.spec_from_file_location("stop_settled_sessions", SCRIPT)
sss = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sss)

H = 3600.0
START = "Fri Jan  1 21:00:00 2027"
# macOS hides the environment of system binaries such as /bin/sleep from ps -E; a python child shows it
SLEEPER = [sys.executable, "-c", "import time; time.sleep(60)"]

PS = f"""  100     1 {START} /Applications/T3.app/Contents/MacOS/T3
  200   100 {START} claude --output-format stream-json T3CODE_THREAD_ID=thread-a PATH=/usr/bin
  201   200 {START} /bin/sh -c read -r _ T3CODE_THREAD_ID=thread-a
  300   100 {START} doppler run -- railway mcp T3CODE_THREAD_ID=thread-a
  400   100 {START} claude --output-format stream-json T3CODE_THREAD_ID=thread-b
  500     1 {START} /usr/bin/python3 something.py
"""


def test_parse_ps_reads_pid_parent_start_and_thread():
    procs = sss.parse_ps(PS)
    assert procs[200] == (100, " ".join(START.split()), "thread-a")
    assert procs[500] == (1, " ".join(START.split()), None)


def test_session_roots_are_the_top_processes_of_each_thread():
    assert sss.session_roots(sss.parse_ps(PS)) == {"thread-a": [200, 300], "thread-b": [400]}


def test_env_thread_reads_only_a_whole_entry():
    assert sss.env_thread(["PATH=/bin", "T3CODE_THREAD_ID=thread-a"]) == "thread-a"
    assert sss.env_thread(["NOTE=x T3CODE_THREAD_ID=thread-a", "PATH=/bin"]) is None
    assert sss.env_thread(None) is None and sss.env_thread(["T3CODE_THREAD_ID="]) is None


@pytest.mark.skipif(sys.platform != "darwin", reason="reads process environments from the kernel")
def test_thread_text_in_an_argument_or_another_variable_does_not_tag_a_process():
    tid = f"t-{os.getpid()}-spoof"
    env = {k: v for k, v in os.environ.items() if k != "T3CODE_THREAD_ID"}
    p = subprocess.Popen(SLEEPER + [f"T3CODE_THREAD_ID={tid}"], env={**env, "NOTE": f"x T3CODE_THREAD_ID={tid}"})
    try:
        time.sleep(0.3)
        assert sss.read_procs()[p.pid][2] is None
    finally:
        p.kill()
        p.wait()


def test_descendants_follow_children_with_the_same_thread():
    procs = sss.parse_ps(PS)
    assert sss.descendants(procs, [200, 300], "thread-a") == [201]
    assert sss.descendants(procs, [400], "thread-b") == []


def test_alive_raises_when_ps_fails(monkeypatch):
    monkeypatch.setattr(sss.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 2, stdout="", stderr="boom"))
    with pytest.raises(subprocess.SubprocessError):
        sss.alive(1, START)
    monkeypatch.setattr(sss.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 1, stdout="", stderr="ps: bad option"))
    with pytest.raises(subprocess.SubprocessError):
        sss.alive(1, START)
    monkeypatch.setattr(sss.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, stdout="", stderr=""))
    assert sss.alive(1, START) is False


def test_read_threads_opens_a_path_with_hash_read_only(tmp_path, monkeypatch):
    db = tmp_path / "a#b" / "state.sqlite"
    db.parent.mkdir()
    make_db(db, [("t", json.dumps({"settledAt": "2027-01-01T00:00:00Z"}), None, None)])
    monkeypatch.setattr(sss, "DB", db)
    assert list(sss.read_threads()[0]) == ["t"]
    assert not (tmp_path / "a").exists()


def test_pick_needs_settled_long_enough_and_no_active_run():
    roots = {"old": [1], "fresh": [2], "busy": [3], "unsettled": [4]}
    settled = {"old": 0.0, "fresh": 1.5 * H, "busy": 0.0}
    assert sss.pick(settled, {"busy"}, roots, 2 * H, H) == {"old": [1]}


@pytest.mark.parametrize("raw", ["0", "0.1", "nan", "inf", "-1", "x"])
def test_parse_hours_rejects_bad_values(raw):
    with pytest.raises(ValueError):
        sss.parse_hours(raw)


def test_iso_ts_reads_t3_timestamps():
    assert sss.iso_ts("2027-01-01T21:54:22.273Z") == pytest.approx(
        datetime(2027, 1, 1, 21, 54, 22, 273000, tzinfo=timezone.utc).timestamp())
    assert sss.iso_ts("2027-01-01T21:54:22") == sss.iso_ts("2027-01-01T21:54:22Z")  # no offset = UTC
    assert sss.iso_ts(None) is None and sss.iso_ts("junk") is None


def make_db(path: Path, rows, runs=()):
    db = sqlite3.connect(path)
    db.execute("create table orchestration_v2_projection_threads (thread_id text, payload_json text,"
               " archived_at text, deleted_at text)")
    db.execute("create table orchestration_v2_projection_runs (thread_id text, status text)")
    db.executemany("insert into orchestration_v2_projection_threads values (?, ?, ?, ?)", rows)
    db.executemany("insert into orchestration_v2_projection_runs values (?, ?)", runs)
    db.commit()
    db.close()


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


@pytest.mark.skipif(sys.platform != "darwin", reason="reads process environments with ps -E")
def test_main_stops_only_the_long_settled_idle_thread(tmp_path, monkeypatch, capsys):
    now = time.time()
    tag = f"t-{os.getpid()}-{int(now)}"
    old, fresh, archived, busy = (f"{tag}-{k}" for k in ("old", "fresh", "archived", "busy"))
    make_db(tmp_path / "state.sqlite", [
        (old, json.dumps({"settledAt": iso(now - 2 * H)}), None, None),
        (fresh, json.dumps({"settledAt": iso(now - 600)}), None, None),
        (archived, json.dumps({"settledAt": iso(now - 2 * H)}), iso(now - H), None),
        (busy, json.dumps({"settledAt": iso(now - 2 * H)}), None, None),
    ], runs=[(busy, "running")])
    procs = {tid: subprocess.Popen(SLEEPER, env={**os.environ, "T3CODE_THREAD_ID": tid})
             for tid in (old, fresh, archived, busy)}
    try:
        time.sleep(0.3)  # let ps see them
        monkeypatch.setattr(sss, "DB", tmp_path / "state.sqlite")
        monkeypatch.setattr(sss, "TERM_GRACE_S", 1)
        assert sss.main() == 0
        assert procs[old].wait(timeout=5) == -15
        assert all(procs[t].poll() is None for t in (fresh, archived, busy))
        assert f"stopped pid {procs[old].pid} of {old}" in capsys.readouterr().out
    finally:
        for p in procs.values():
            p.kill()
            p.wait()


@pytest.mark.skipif(sys.platform != "darwin", reason="reads process environments with ps -E")
def test_dry_run_stops_nothing(tmp_path, monkeypatch, capsys):
    tid = f"t-{os.getpid()}-dry"
    make_db(tmp_path / "state.sqlite", [(tid, json.dumps({"settledAt": iso(time.time() - 2 * H)}), None, None)])
    p = subprocess.Popen(SLEEPER, env={**os.environ, "T3CODE_THREAD_ID": tid})
    try:
        time.sleep(0.3)
        monkeypatch.setattr(sss, "DB", tmp_path / "state.sqlite")
        monkeypatch.setattr(sss, "DRY_RUN", True)
        assert sss.main() == 0
        assert p.poll() is None
        assert f"would stop {tid}" in capsys.readouterr().out
    finally:
        p.kill()
        p.wait()


def test_missing_database_is_nothing_to_do(tmp_path, monkeypatch):
    monkeypatch.setattr(sss, "DB", tmp_path / "absent.sqlite")
    assert sss.main() == 0
