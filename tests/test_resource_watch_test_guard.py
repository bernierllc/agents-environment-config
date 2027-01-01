"""resource-watch.py --test-guard: stop the biggest test runs when test runs together exceed a memory budget."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "resource-watch.py"
spec = importlib.util.spec_from_file_location("resource_watch_guard", SCRIPT)
rw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rw)

# Two vitest runs (100 under an agent's bash, 200 via npm exec), a jest run, and look-alikes that are not tests.
PS = """\
  50     1 /bin/bash -c npx vitest run && echo done
 100    50 node /repo/a/node_modules/.bin/vitest run
 101   100 /opt/node/bin/node /repo/a/node_modules/vitest/dist/workers/forks.js
 102   100 /opt/node/bin/node /repo/a/node_modules/vitest/dist/workers/forks.js
 103   100 /repo/a/node_modules/@esbuild/darwin-arm64/bin/esbuild --service
 200     1 npm exec vitest run apps/api/test/x.test.ts
 201   200 node /repo/b/node_modules/.bin/vitest run apps/api/test/x.test.ts
 202   201 node /repo/b/node_modules/vitest/dist/workers/forks.js
 300     1 node /repo/c/node_modules/.bin/jest
 301   300 node /repo/c/node_modules/jest-worker/build/processChild.js
 400     1 node /repo/d/server.js --name vitest-dashboard
 500     1 grep vitest
"""

TOP = """PID    MEM   COMMAND
100    300M  node
101    3.8G  node
102    3.7G  node
103    50M   esbuild
200    20M   npm
201    200M  node
202    2000M node
300    100M  node
301    900M  node
400    4G    node
"""


def test_only_node_launched_vitest_and_jest_count():
    procs = rw.parse_ps_args(PS)
    runners = {pid for pid, (_, args) in procs.items() if rw.is_test_runner(args)}
    assert runners == {100, 101, 102, 200, 201, 202, 300, 301}


def test_runs_group_workers_under_their_topmost_runner_biggest_first():
    runs = rw.test_runs(rw.parse_top(TOP), rw.parse_ps_args(PS))
    assert [(root, pids) for root, _, pids in runs] == [(100, [100, 101, 102]), (200, [200, 201, 202]), (300, [300, 301])]
    assert [round(mb) for _, mb, _ in runs] == [300 + 3891 + 3789, 2220, 1000]


def test_stops_biggest_runs_until_the_rest_fit():
    runs = rw.test_runs(rw.parse_top(TOP), rw.parse_ps_args(PS))
    assert rw.runs_to_stop(runs, 20000) == []
    assert [r[0] for r in rw.runs_to_stop(runs, 5000)] == [100]
    assert [r[0] for r in rw.runs_to_stop(runs, 1000)] == [100, 200]
    assert [r[0] for r in rw.runs_to_stop(runs, 100)] == [100, 200, 300]


@pytest.fixture
def guard(tmp_path, monkeypatch):
    calls, stopped = [], []
    outputs = {"ps": PS, "top": TOP, "lsof": "p100\nfcwd\nn/repo/a\n"}

    def fake_run(cmd, timeout=60, stdin=None, env=None):
        calls.append(cmd)
        return outputs[cmd[0]]

    logs = tmp_path / "logs"
    monkeypatch.setattr(rw, "run", fake_run)
    monkeypatch.setattr(rw, "stop_pids", lambda pids: stopped.append(pids) or True)
    monkeypatch.setattr(rw, "notify", lambda title, msg: calls.append(["notify", msg]) or True)
    monkeypatch.setattr(rw, "LOG_DIR", logs)
    monkeypatch.setattr(rw, "EVENTS", logs / "events.jsonl")
    monkeypatch.setattr(rw, "DRY_RUN", False)
    monkeypatch.setattr(rw, "TEST_BUDGET_MB", 5000)
    return calls, stopped, outputs, logs


def test_over_budget_stops_the_biggest_run_notifies_and_records(guard):
    calls, stopped, _, logs = guard
    assert rw.test_guard() == 0
    assert stopped == [[100, 101, 102]]
    assert any(c[0] == "notify" and "/repo/a" in c[1] for c in calls)
    rows = [json.loads(line) for line in (logs / "events.jsonl").read_text().splitlines()]
    assert [r["key"] for r in rows] == ["test-guard"] and "/repo/a" in rows[0]["detail"]


def test_under_budget_does_nothing(guard, monkeypatch):
    calls, stopped, _, logs = guard
    monkeypatch.setattr(rw, "TEST_BUDGET_MB", 20000)
    assert rw.test_guard() == 0
    assert stopped == [] and not (logs / "events.jsonl").exists()


def test_no_test_runs_skips_top(guard):
    calls, stopped, outputs, _ = guard
    outputs["ps"] = " 400 1 node /repo/d/server.js\n"
    assert rw.test_guard() == 0
    assert [c[0] for c in calls] == ["ps"] and stopped == []


def test_dry_run_stops_nothing(guard, monkeypatch):
    _, stopped, _, logs = guard
    monkeypatch.setattr(rw, "DRY_RUN", True)
    assert rw.test_guard() == 0
    assert stopped == [] and not (logs / "events.jsonl").exists()


def test_failed_stop_fails_the_run_and_is_recorded(guard, monkeypatch):
    _, _, _, logs = guard
    monkeypatch.setattr(rw, "stop_pids", lambda pids: False)
    assert rw.test_guard() == 1
    assert "stop failed" in (logs / "events.jsonl").read_text()


@pytest.mark.parametrize("raw", ["0", "abc", "-5", "²"])
def test_invalid_budget_exits_1(monkeypatch, raw):
    monkeypatch.setenv("RESOURCE_WATCH_TEST_BUDGET_MB", raw)
    r = subprocess.run([sys.executable, str(SCRIPT), "--test-guard"], capture_output=True, text=True)
    assert r.returncode == 1 and "RESOURCE_WATCH_TEST_BUDGET_MB" in r.stderr


def test_stop_pids_terms_then_kills_a_process_that_ignores_term(monkeypatch):
    monkeypatch.setattr(rw, "TERM_GRACE_S", 0.5)
    polite = subprocess.Popen(["sleep", "30"])
    stubborn = subprocess.Popen([sys.executable, "-c",
                                 "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(1, flush=True); time.sleep(30)"],
                                stdout=subprocess.PIPE)
    stubborn.stdout.readline()  # its SIGTERM handler is installed
    t = time.time()
    assert rw.stop_pids([polite.pid, stubborn.pid, 99999999]) is True
    assert polite.wait(5) == -15 and stubborn.wait(5) == -9
    assert time.time() - t < 5
