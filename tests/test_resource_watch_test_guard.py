"""resource-watch.py --test-guard: stop the biggest test runs when test runs together exceed a memory budget."""

from __future__ import annotations

import fcntl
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

START = "Fri Jan 15 04:00:00 2027"


def ps(rows: str) -> str:
    """'pid ppid args' rows -> `ps -axo pid=,ppid=,lstart=,args=` output, every process started at START."""
    out = []
    for row in rows.strip().splitlines():
        pid, ppid, args = row.split(None, 2)
        out.append(f"{pid:>5} {ppid:>5} {START}     {args}")
    return "\n".join(out) + "\n"


# A vitest run under an agent's bash with Vitest 3 worker titles and a shell between runner and tool, a vitest
# run via npm exec, a jest run via pnpm, a Vitest 3 CLI that retitled itself, and look-alikes that are not tests.
PS = ps("""
50 1 /bin/bash -c npx vitest run && echo done
100 50 node /repo/a/node_modules/.bin/vitest run
101 100 node (vitest 1)
102 100 node (vitest 2)
104 100 /bin/sh -c tsc --noEmit
105 104 /repo/a/node_modules/.bin/tsc --noEmit
200 1 npm exec vitest run apps/api/test/x.test.ts
201 200 node /repo/b/node_modules/.bin/vitest run apps/api/test/x.test.ts
202 201 node /repo/b/node_modules/vitest/dist/workers/forks.js
300 1 pnpm exec jest
301 300 node /repo/c/node_modules/.bin/jest
302 301 node /repo/c/node_modules/jest-worker/build/processChild.js
400 1 node /repo/d/server.js --config /repo/d/vitest.config.ts
401 1 node /repo/d/server.js --name vitest-dashboard
500 1 grep vitest
600 1 /bin/zsh -c vitest run
601 600 node (vitest)
602 601 node (vitest 1)
""")

TOP = """PID    MEM   COMMAND
100    300M  node
101    3.8G  node
102    3.7G  node
105    500M  tsc
200    20M   npm
201    200M  node
202    2000M node
300    100M  pnpm
301    900M  node
400    13G   node
401    4G    node
601    150M  node
602    16G   node
"""


REAL_NOTIFY = rw.notify
REAL_PROC_ARGV = rw.proc_argv  # the autouse fixture below replaces it in every test


@pytest.fixture(autouse=True)
def fixture_argv(monkeypatch):
    """The fixture's processes are not real: their argv is their ps line split on spaces, and a vitest
    title is a retitled argv (the title, then the emptied rest)."""
    argv = {pid: [args.strip(), ""] if rw.VITEST_TITLE.fullmatch(args.strip()) else args.split()
            for pid, (_, _, args) in rw.parse_ps_args(PS).items()}
    monkeypatch.setattr(rw, "proc_argv", argv.get)


@pytest.mark.parametrize("argv,expected", [
    ("node /repo/node_modules/.bin/vitest run", True),
    ("/opt/homebrew/bin/node /repo/node_modules/vitest/vitest.mjs", True),
    ("node node_modules/jest/bin/jest.js --runInBand", True),  # relative, as Jest's troubleshooting docs run it
    ("node node_modules/.bin/vitest", True),
    ("node -- /repo/node_modules/.bin/vitest", True),
    ("npx vitest", False),  # its node child running node_modules/.bin/vitest is the run
    ("npm exec --yes -- vitest run", False),
    ("pnpm exec jest --ci", False),
    ("bun /repo/node_modules/.bin/vitest", True),
    ("node -r ts-node/register /repo/node_modules/.bin/jest", True),
    ("node --env-file .env /repo/node_modules/.bin/vitest", True),
    ("node --max-old-space-size=4096 /repo/node_modules/jest-cli/bin/jest.js", True),
    ("node /repo/server.js --config /repo/vitest.config.ts", False),
    ("node /repo/server.js --runner /repo/node_modules/jest/bin/jest.js", False),  # only passes a runner along
    ("node /repo/server.js --name vitest-dashboard", False),
    ("node - vitest", False),  # stdin program given 'vitest' as an argument
    ("node -e 0 /repo/node_modules/.bin/vitest", False),
    ("node --eval=0 vitest", False),
    ("node -p 1 jest", False),
    (["node", "-pe", "vitest = 0", "/repo/node_modules/.bin/vitest"], False),
    ("node -r ts-node/register -pe 0 /repo/node_modules/jest/bin/jest.js", False),
    (["node", "/work/Project With Spaces/node_modules/.bin/vitest", "run"], True),
    (["node", "/tmp/Project - Copy/node_modules/vitest/vitest.mjs"], True),  # ' - ' inside a path is not stdin
    ("node /repo/node_modules/.bin/vitest-dashboard", False),
    ("node /repo/node_modules/jest-worker/build/processChild.js", False),
    (["/bin/bash", "-c", "npx vitest run"], False),
    ("grep vitest", False),
    ("pnpm test", False),  # the script's own node vitest child is the runner
    ("bun test", False),  # bun's own runner: not covered (see the shortcut in the script)
    ("node --redirect-warnings node_modules/jest/warnings.log server.js", False),  # option value, not entry
    ("node --inspect-port 9230 node_modules/jest/bin/jest.js --runInBand", True),
    ("node --some-future-flag node_modules/jest/bin/jest.js", False),  # unknown option: leave it alone
    ("node --inspect --max-old-space-size=4096 node_modules/.bin/vitest", True),
    ("node node_modules/jest/../../server.js", False),
    (["", "node", "node_modules/jest/bin/jest.js"], False),  # empty argv[0]: the script named 'node' runs
    ("node --run=serve -- node_modules/.bin/vitest", False),  # --run is not an allowlisted option
    (["node", "--eval=1\n", "node_modules/.bin/vitest"], False),  # a multi-line inline program
    ("node node_modules/vitest/vendor/server.js", False),  # inside the package, but not its entry file
    ("node /repo/node_modules/vitest/dist/workers/forks.js", False),  # a worker counts under its runner
    ("node /repo/node_modules/.pnpm/vitest@3.2.7/node_modules/vitest/vitest.mjs run", True),  # pnpm layout
    ("node --max-old-space-size=4096 node_modules/.bin/jest", True),
    ("node --inspect=9229 node_modules/.bin/vitest", True),
    ([], False),
])
def test_a_runner_is_node_or_bun_whose_entry_script_is_vitest_or_jest(argv, expected):
    assert rw.is_test_runner(argv.split() if isinstance(argv, str) else argv) is expected


@pytest.mark.parametrize("args,expected", [
    (["node (vitest)", "", ""], True),  # Vitest 3+ CLI after it retitles itself
    (["node (vitest 1)", ""], True),  # a worker: groups under its runner, or stands alone once orphaned
    (["node (vitest)"], True),
    (["node", "(vitest)"], False),  # a script file named '(vitest)' has the same ps line
    (["node (vitest)", "--inspect"], False),
])
def test_a_vitest_title_counts_only_as_a_retitled_argv(monkeypatch, args, expected):
    monkeypatch.setattr(rw, "proc_argv", lambda pid: args)
    assert rw.is_test_root(1234, " ".join(args)) is expected


def test_a_process_whose_argv_cannot_be_read_is_not_a_root(monkeypatch):
    monkeypatch.setattr(rw, "proc_argv", lambda pid: None)
    assert rw.is_test_root(1234, "node /repo/node_modules/.bin/vitest") is False


def test_argv_of_an_exited_process_is_none():
    proc = subprocess.Popen(["true"])
    proc.wait()
    assert REAL_PROC_ARGV(proc.pid) is None


@pytest.mark.skipif(sys.platform != "darwin", reason="Linux lets any user read /proc/1/cmdline")
def test_argv_of_another_users_process_is_none():
    assert REAL_PROC_ARGV(1) is None  # launchd, root's: EPERM


@pytest.mark.skipif(sys.platform != "darwin", reason="the KERN_PROCARGS2 padding is macOS only")
def test_real_argv_keeps_an_empty_argv0():
    proc = subprocess.Popen(["", "30"], executable="/bin/sleep")
    try:
        deadline = time.time() + 5
        while REAL_PROC_ARGV(proc.pid) != ["", "30"] and time.time() < deadline:
            time.sleep(0.05)
        assert REAL_PROC_ARGV(proc.pid) == ["", "30"]
    finally:
        proc.kill()
        proc.wait(5)


def test_real_argv_keeps_spaces_and_dashes_in_a_path(tmp_path):
    script = tmp_path / "Project - Copy With Spaces" / "node_modules" / ".bin" / "vitest"
    script.parent.mkdir(parents=True)
    script.write_text("import time\ntime.sleep(30)\n")
    proc = subprocess.Popen([sys.executable, str(script), "run"])
    try:
        deadline = time.time() + 5
        while REAL_PROC_ARGV(proc.pid) != [sys.executable, str(script), "run"] and time.time() < deadline:
            time.sleep(0.05)  # the child has forked but not exec'd yet
        assert REAL_PROC_ARGV(proc.pid) == [sys.executable, str(script), "run"]
    finally:
        proc.kill()
        proc.wait(5)


def test_runs_hold_every_descendant_of_their_topmost_runner_biggest_first():
    runs = rw.test_runs(rw.parse_top(TOP), rw.parse_ps_args(PS))
    assert [(root, sorted(members)) for root, _, members in runs] == [
        (601, [601, 602]), (100, [100, 101, 102, 104, 105]), (201, [201, 202]), (301, [301, 302])]
    assert [round(mb) for _, mb, _ in runs] == [150 + 16384, 300 + 3891 + 3789 + 500, 2200, 900]
    assert all(start == START for _, _, members in runs for start in members.values())


@pytest.fixture
def guard(tmp_path, monkeypatch):
    calls, stopped = [], []
    outputs = {"ps": PS, "top": TOP, "lsof": "p100\nfcwd\nn/repo/a\n"}

    def fake_run(cmd, timeout=60, stdin=None, env=None):
        calls.append(cmd)
        return outputs[cmd[0]]

    logs = tmp_path / "logs"
    monkeypatch.setattr(rw, "run", fake_run)
    monkeypatch.setattr(rw, "stop_pids", lambda members: stopped.append(sorted(members)) or True)
    monkeypatch.setattr(rw, "notify", lambda title, msg: calls.append(["notify", title, msg]) or True)
    monkeypatch.setattr(rw, "LOG_DIR", logs)
    monkeypatch.setattr(rw, "DRY_RUN", False)
    monkeypatch.setattr(rw, "TEST_BUDGET_MB", 5000)
    return calls, stopped, outputs, logs


def dropped(logs: Path):
    return [json.loads(p.read_text()) for p in sorted((logs / rw.PENDING_DIR_NAME).glob("*.json"))]


def test_over_budget_stops_the_biggest_run_notifies_and_records(guard):
    calls, stopped, _, logs = guard
    assert rw.test_guard() == 0
    assert stopped == [[601, 602], [100, 101, 102, 104, 105]]  # never the 13 GB server.js naming a vitest config
    assert any(c[0] == "notify" and "/repo/a" in c[2] for c in calls)
    rows = dropped(logs)
    assert [r["key"] for r in rows] == ["test-guard"] * 2 and "/repo/a" in rows[0]["detail"]


def test_under_budget_does_nothing(guard, monkeypatch):
    _, stopped, _, logs = guard
    monkeypatch.setattr(rw, "TEST_BUDGET_MB", 40000)
    assert rw.test_guard() == 0
    assert stopped == [] and not (logs / rw.PENDING_DIR_NAME).exists()


def test_a_big_node_process_that_is_not_a_test_is_never_stopped(guard, monkeypatch):
    _, stopped, outputs, _ = guard
    outputs["ps"] = ps("400 1 node /repo/d/server.js --config /repo/d/vitest.config.ts")
    monkeypatch.setattr(rw, "TEST_BUDGET_MB", 1)
    assert rw.test_guard() == 0 and stopped == []


def test_no_test_runs_skips_top(guard):
    calls, stopped, outputs, _ = guard
    outputs["ps"] = ps("400 1 node /repo/d/server.js")
    assert rw.test_guard() == 0
    assert [c[0] for c in calls] == ["ps"] and stopped == []


def test_dry_run_stops_nothing(guard, monkeypatch):
    _, stopped, _, logs = guard
    monkeypatch.setattr(rw, "DRY_RUN", True)
    assert rw.test_guard() == 0
    assert stopped == [] and not (logs / rw.PENDING_DIR_NAME).exists()


def test_a_run_that_will_not_stop_means_the_next_biggest_stops_too(guard, monkeypatch):
    calls, _, _, logs = guard
    tried = []
    monkeypatch.setattr(rw, "stop_pids", lambda members: (tried.append(min(members)), False)[1])
    monkeypatch.setattr(rw, "TEST_BUDGET_MB", 5000)  # stopping runs 601 and 100 would have been enough
    assert rw.test_guard() == 1
    assert tried == [601, 100, 201, 301]  # none stopped, so the total never came back under the budget
    assert all("stop failed" in r["detail"] for r in dropped(logs))
    assert any(c[0] == "notify" and c[1] == "Test run would not stop" for c in calls)


def test_the_guard_never_waits_on_the_main_runs_lock(guard):
    _, stopped, _, logs = guard
    logs.mkdir(parents=True)
    with (logs / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the main run, mid-escalation
        t = time.time()
        assert rw.test_guard() == 0
        assert time.time() - t < 5
    assert stopped and {r["key"] for r in dropped(logs)} == {"test-guard"}


def test_an_event_that_cannot_be_written_fails_the_run(guard, monkeypatch):
    _, _, _, logs = guard
    logs.mkdir(parents=True)
    (logs / rw.PENDING_DIR_NAME).write_text("not a directory")
    assert rw.test_guard() == 1


@pytest.mark.parametrize("raw", ["0", "abc", "-5", "²"])
def test_invalid_budget_exits_1(monkeypatch, raw):
    monkeypatch.setenv("RESOURCE_WATCH_TEST_BUDGET_MB", raw)
    r = subprocess.run([sys.executable, str(SCRIPT), "--test-guard"], capture_output=True, text=True)
    assert r.returncode == 1 and "RESOURCE_WATCH_TEST_BUDGET_MB" in r.stderr


def real_starts(*procs):
    return {p.pid: rw.start_times()[p.pid] for p in procs}


def test_stop_pids_terms_then_kills_a_process_that_ignores_term(monkeypatch):
    monkeypatch.setattr(rw, "TERM_GRACE_S", 0.5)
    polite = subprocess.Popen(["sleep", "30"])
    stubborn = subprocess.Popen([sys.executable, "-c",
                                 "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(1, flush=True); time.sleep(30)"],
                                stdout=subprocess.PIPE)
    stubborn.stdout.readline()  # its SIGTERM handler is installed
    members = {**real_starts(polite, stubborn), 99999999: START}
    t = time.time()
    assert rw.stop_pids(members) is True
    assert polite.wait(5) == -15 and stubborn.wait(5) == -9
    assert time.time() - t < 5


def test_stop_pids_never_signals_a_reused_pid(monkeypatch):
    monkeypatch.setattr(rw, "TERM_GRACE_S", 0.5)
    other = subprocess.Popen(["sleep", "30"])  # holds a pid the guard measured as a different process
    try:
        assert rw.stop_pids({other.pid: "Mon Jan  1 00:00:00 2001"}) is True
        assert other.poll() is None
    finally:
        other.kill()
        other.wait(5)


def test_stop_pids_keeps_going_past_a_pid_it_may_not_signal(monkeypatch):
    monkeypatch.setattr(rw, "TERM_GRACE_S", 0.5)
    refused, mine = subprocess.Popen(["sleep", "30"]), subprocess.Popen(["sleep", "30"])
    real_kill = rw.os.kill

    def kill(pid, sig):
        if pid == refused.pid and sig:
            raise PermissionError(1, "Operation not permitted")
        real_kill(pid, sig)

    monkeypatch.setattr(rw.os, "kill", kill)
    try:
        assert rw.stop_pids(real_starts(refused, mine)) is False  # refused is still running
        assert mine.wait(5) == -15
    finally:
        real_kill(refused.pid, 9)  # Popen.kill would go through the refusing fake
        refused.wait(5)


def test_zombies_count_as_stopped():
    text = f"  10 Z    {START}\n  11 S+   {START}\n  12 R    {START}\n"
    assert rw.parse_live_starts(text) == {11: START, 12: START}


def test_an_orphaned_worker_is_a_run_of_its_own(monkeypatch):
    monkeypatch.setattr(rw, "proc_argv", {700: ["node (vitest 3)", ""]}.get)
    procs = rw.parse_ps_args(ps("700 1 node (vitest 3)\n701 700 node /repo/tool.js"))
    top = rw.parse_top("PID    MEM   COMMAND\n700    6G    node\n701    1G    node\n")
    assert [(root, sorted(m)) for root, _, m in rw.test_runs(top, procs)] == [(700, [700, 701])]


def test_the_guard_reads_ps_in_the_c_locale(monkeypatch):
    envs = []

    def fake_run(cmd, timeout=60, stdin=None, env=None):
        envs.append((cmd[0], (env or {}).get("LC_ALL")))
        return ""

    monkeypatch.setattr(rw, "run", fake_run)
    monkeypatch.setattr(rw, "TEST_BUDGET_MB", 1)
    rw.start_times()
    rw.start_time(1)
    assert rw.test_guard() == 0
    assert envs == [("ps", "C")] * 3


def test_stop_pids_rechecks_each_pid_right_before_signalling_it(monkeypatch):
    """pid 20 passes the batch check, then is freed and reused after pid 10's signal."""
    monkeypatch.setattr(rw, "TERM_GRACE_S", 0)
    monkeypatch.setattr(rw.time, "sleep", lambda s: None)
    monkeypatch.setattr(rw, "start_times", lambda: {10: START, 20: START})
    monkeypatch.setattr(rw, "start_time", lambda pid: START if pid == 10 else "Mon Jan  1 00:00:00 2001")
    sent = []
    monkeypatch.setattr(rw.os, "kill", lambda pid, sig: sent.append(pid))
    assert rw.stop_pids({10: START, 20: START}) is False  # the fake start_times still lists both
    assert 20 not in sent and sent == [10, 10]


def test_start_time_of_a_missing_pid_is_none():
    gone = subprocess.Popen(["true"])
    gone.wait(5)
    assert rw.start_time(gone.pid) is None


def test_the_guard_spools_guardian_pings_and_never_sends_them(guard, monkeypatch):
    calls, _, outputs, logs = guard
    outputs["osascript"] = ""
    monkeypatch.setattr(rw, "notify", REAL_NOTIFY)
    monkeypatch.setattr(rw, "GUARDIAN_CMD", "guardian-cmd")
    assert rw.test_guard() == 0
    assert not [c for c in calls if c[:2] == ["/bin/bash", "-c"]]  # the main run sends; the guard never waits
    rows = [json.loads(p.read_text()) for p in (logs / rw.GUARDIAN_SPOOL_NAME).glob("*.json")]
    assert len(rows) == 2 and all(r["key"] == "Test run stopped" for r in rows)


def test_the_guard_says_when_the_guardian_is_not_told(guard, monkeypatch, capsys):
    _, _, outputs, _ = guard
    outputs["osascript"] = ""
    monkeypatch.setattr(rw, "GUARDIAN_CMD", "")
    assert rw.test_guard() == 0
    assert "RESOURCE_WATCH_GUARDIAN_CMD is not set" in capsys.readouterr().err
