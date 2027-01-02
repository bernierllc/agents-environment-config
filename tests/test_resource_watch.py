"""Parsers and decision rules in scripts/resource-watch.py (the memory/disk watch)."""

from __future__ import annotations

import importlib.util
import json
import shutil
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "resource-watch.py"
spec = importlib.util.spec_from_file_location("resource_watch", SCRIPT)
rw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rw)

TOP = """Processes: 900 total
PhysMem: 31G used

PID    MEM   COMMAND
33173  8213M com.apple.Virtua
1611   3320M+ node
1158   120M  npm exec @notionhq
68413  1.5G  T3 Code (Beta)
900    959K  tiny
"""


def test_mem_units():
    assert rw.mem_to_mb("8213M") == 8213
    assert rw.mem_to_mb("1.5G") == 1536
    assert rw.mem_to_mb("2053M+") == 2053
    assert rw.mem_to_mb("1024K") == 1
    with pytest.raises(ValueError):
        rw.mem_to_mb("n/a")


def test_parse_top_keeps_multiword_commands():
    top = rw.parse_top(TOP)
    assert top[68413] == (1536, "T3 Code (Beta)")
    assert len(top) == 5


def test_parse_top_rejects_missing_header():
    with pytest.raises(ValueError):
        rw.parse_top("garbage")


def test_label_footprint_sums_the_process_tree():
    # launchd -> npm exec (1158, the job pid) -> node (1611): the leak lives in the child.
    labels = rw.parse_launchctl("PID\tStatus\tLabel\n1158\t0\tcom.example.my-mcp\n-\t0\tcom.idle\n")
    ppids, _ = rw.parse_ps("1611 1158\n1158 1\n33173 1\n68413 1\n900 1\n")
    fp = rw.label_footprints(rw.parse_top(TOP), ppids, labels)
    assert fp == {"com.example.my-mcp": 3440}


def test_swap_and_pressure():
    assert rw.parse_swap("vm.swapusage: total = 5120.00M  used = 3917.38M  free = 1202.62M  (encrypted)") == (3917.38, 5120.0)
    assert rw.parse_free_pct("Pageouts: 1\n\nSystem-wide memory free percentage: 58%\n") == 58


def test_escalates_recurring_key_once_per_window():
    now = 10 * 86400.0
    ev = [{"ts": now - 3600 * i, "key": "restart:com.example.my-mcp"} for i in range(3)]
    ev += [{"ts": now - 8 * 86400, "key": "pressure"}] * 5  # outside the window
    ev += [{"ts": now, "key": "pressure"}] * 2  # under the threshold
    assert rw.due_escalations(ev, now) == [("restart:com.example.my-mcp", 3)]
    ev.append({"ts": now, "key": "escalated:restart:com.example.my-mcp"})
    assert rw.due_escalations(ev, now) == []


def test_restart_prefix_matches_whole_label_segments():
    assert rw.restart_eligible("com.example.my-mcp", ("com.example",))
    assert rw.restart_eligible("com.example.my-mcp", ("com.example.",))
    assert not rw.restart_eligible("com.exampleevil.x", ("com.example",))
    assert not rw.restart_eligible("com.example.my-mcp", ())


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """Run main() against a machine under memory pressure with a leaking launchd service."""
    calls = []
    outputs = {
        "top": TOP,
        "launchctl": "PID\tStatus\tLabel\n1158\t0\tcom.example.my-mcp\n",
        "ps": ("1611 1158 /usr/local/bin/node\n1158 1 /usr/local/bin/npm\n"
               "33173 1 /System/Library/Frameworks/Virtualization.framework/XPCServices/"
               "com.apple.Virtualization.VirtualMachine.xpc/Contents/MacOS/com.apple.Virtualization.VirtualMachine\n"
               "68413 1 /Applications/T3 Code (Beta).app/Contents/MacOS/T3 Code (Beta)\n900 1 tiny\n"),
        "sysctl": "vm.swapusage: total = 5120.00M  used = 4900.00M  free = 220.00M",
        "memory_pressure": "System-wide memory free percentage: 9%\n",
        "df": "Filesystem 1024-blocks Used Available Capacity Mounted\n/dev/x 100 50 50 50% /\n",
    }

    def fake_run(cmd, timeout=60, stdin=None, env=None):
        calls.append(cmd)
        return outputs.get(cmd[0], "")

    logs = tmp_path / "logs"
    monkeypatch.setattr(rw, "run", fake_run)
    monkeypatch.setattr(rw, "LOG_DIR", logs)
    monkeypatch.setattr(rw, "SAMPLES", logs / "samples.jsonl")
    monkeypatch.setattr(rw, "EVENTS", logs / "events.jsonl")
    monkeypatch.setattr(rw, "RESTART_PREFIXES", ())
    monkeypatch.setattr(rw, "ESCALATE_CMD", "")
    monkeypatch.setattr(rw, "GUARDIAN_CMD", "")
    monkeypatch.setattr(rw, "DRY_RUN", False)
    return calls, logs


def test_default_env_only_reports(machine):
    calls, logs = machine
    assert rw.main() == 0
    assert {c[0] for c in calls} <= {"top", "launchctl", "ps", "sysctl", "memory_pressure", "df", "osascript"}
    assert not [c for c in calls if c[:2] == ["launchctl", "kickstart"]]
    assert "pressure" in (logs / "events.jsonl").read_text()


def test_opted_in_restart(machine, monkeypatch):
    calls, logs = machine
    monkeypatch.setattr(rw, "RESTART_PREFIXES", ("com.example.",))
    assert rw.main() == 0
    assert ["launchctl", "kickstart", "-k", f"gui/{rw.os.getuid()}/com.example.my-mcp"] in calls
    assert "restart:com.example.my-mcp" in (logs / "events.jsonl").read_text()


def test_dry_run_writes_nothing(machine, monkeypatch):
    calls, logs = machine
    monkeypatch.setattr(rw, "RESTART_PREFIXES", ("com.example.",))
    monkeypatch.setattr(rw, "DRY_RUN", True)
    assert rw.main() == 0
    assert not [c for c in calls if c[:2] == ["launchctl", "kickstart"] or c[0] == "osascript"]
    assert not logs.exists()


def test_dry_run_previews_the_escalation_this_run_would_trigger(machine, monkeypatch, capsys):
    _, logs = machine
    logs.mkdir()
    now = rw.time.time()
    stored = "".join(f'{{"ts": {now - 3600 * i}, "key": "pressure"}}\n' for i in (1, 2))
    (logs / "events.jsonl").write_text(stored)
    monkeypatch.setattr(rw, "DRY_RUN", True)
    assert rw.main() == 0
    assert "DRY-RUN would escalate" in capsys.readouterr().out  # the third event is this run's
    assert (logs / "events.jsonl").read_text() == stored


def test_real_run_escalates_once(machine):
    _, logs = machine
    for _ in range(3):
        assert rw.main() == 0
    keys = [json_line["key"] for json_line in rw.read_jsonl(logs / "events.jsonl", rw.EVENT_SHAPE)]
    assert keys.count("escalated:pressure") == 1
    assert "recurred 3x" in (logs / "recurring.log").read_text()
    assert rw.main() == 0
    keys = [json_line["key"] for json_line in rw.read_jsonl(logs / "events.jsonl", rw.EVENT_SHAPE)]
    assert keys.count("escalated:pressure") == 1


def test_sample_uses_full_process_names(machine):
    _, logs = machine
    assert rw.main() == 0
    top = rw.read_jsonl(logs / "samples.jsonl", rw.SAMPLE_SHAPE)[-1]["top"]
    assert top[0] == ["com.apple.Virtualization.VirtualMachine", 8213]
    assert ["T3 Code (Beta)", 1536] in top


def test_failed_action_logs_stderr(monkeypatch, capsys):
    def failing(cmd, *a, **k):
        raise rw.subprocess.CalledProcessError(113, cmd, stderr="Could not find service in domain\n")

    monkeypatch.setattr(rw, "run", failing)
    monkeypatch.setattr(rw, "DRY_RUN", False)
    assert rw.act("restart x", ["launchctl", "kickstart", "-k", "gui/1/x"]) is False
    assert "Could not find service in domain" in capsys.readouterr().err


def test_malformed_rows_are_skipped_not_fatal(machine, capsys):
    _, logs = machine
    logs.mkdir()
    (logs / "events.jsonl").write_text('[]\n"x"\n{"key": "no-ts"}\n{"ts": 1, "key": "old"}\nnot json\n')
    assert rw.main() == 0
    assert "skipping malformed row" in capsys.readouterr().err
    assert all(isinstance(r, dict) for r in rw.read_jsonl(logs / "events.jsonl", rw.EVENT_SHAPE))


def test_rows_of_the_wrong_shape_never_reach_the_rules(machine, capsys):
    """bool ts, missing/non-str key, samples without labels: skipped on read, so no KeyError later."""
    _, logs = machine
    logs.mkdir()
    now = rw.time.time()
    (logs / "events.jsonl").write_text(
        f'{{"ts": true, "key": "pressure"}}\n{{"ts": {now}}}\n{{"ts": {now}, "key": 7}}\n'
        + "".join(f'{{"ts": {now - i}, "key": "restart:com.example.svc"}}\n' for i in range(3)))
    (logs / "samples.jsonl").write_text(f'{{"ts": {now}}}\n{{"ts": {now}, "labels": {{}}}}\n')
    assert rw.main() == 0
    assert capsys.readouterr().err.count("skipping malformed row") == 5
    assert all(rw.has_shape(r, rw.EVENT_SHAPE) for r in rw.read_jsonl(logs / "events.jsonl", rw.EVENT_SHAPE))
    assert len((logs / "events.jsonl").read_text().splitlines()) == len(
        rw.read_jsonl(logs / "events.jsonl", rw.EVENT_SHAPE))  # bad rows were rewritten away


def test_failure_log_names_the_command_not_its_argv():
    fake_secret = "tok" + "en-" + "abc123"  # built at runtime so no secret-shaped literal sits in the file
    secret_cmd = ["/usr/local/bin/notifier", "--password", fake_secret]
    failed = rw.why(rw.subprocess.CalledProcessError(22, secret_cmd, stderr="notifier: rejected\n"))
    assert failed == "notifier exited 22: notifier: rejected"
    timed_out = rw.why(rw.subprocess.TimeoutExpired(secret_cmd, 120, stderr=b"partial\n"))
    assert timed_out == "notifier timed out after 120s: partial"
    assert fake_secret not in failed + timed_out


def test_rows_that_would_crash_evidence_are_rejected_on_read(machine, capsys):
    """Huge, inf and NaN timestamps and non-numeric label values never reach gmtime() or max()."""
    _, logs = machine
    logs.mkdir()
    now = rw.time.time()
    good = f'"swap_used_mb": 1, "swap_total_mb": 2, "mem_free_pct": 3, "disk_free_pct": 4'
    (logs / "events.jsonl").write_text(
        '{"ts": 1e18, "key": "restart:com.example.svc"}\n{"ts": NaN, "key": "pressure"}\n'
        '{"ts": Infinity, "key": "pressure"}\n'
        + "".join(f'{{"ts": {now - i}, "key": "restart:com.example.svc"}}\n' for i in range(3)))
    (logs / "samples.jsonl").write_text(
        f'{{"ts": {now}, "labels": {{"com.example.svc": "9000"}}, {good}}}\n'
        f'{{"ts": {now}, "labels": {{"com.example.svc": null}}, {good}}}\n'
        f'{{"ts": {now}, "labels": {{"com.example.svc": 9000}}, {good}}}\n')
    assert rw.main() == 0
    err = capsys.readouterr().err
    assert err.count("skipping malformed row") == 5  # NaN is logged too, not dropped silently
    assert "peak footprint in 7d of samples: 9000 MB" in (logs / "recurring.log").read_text()


def test_undecodable_bytes_do_not_abort_the_run(machine, capsys):
    _, logs = machine
    logs.mkdir()
    (logs / "events.jsonl").write_bytes(b'\xff\xfe garbage\n{"ts": 1, "key": "old"}\n')
    assert rw.main() == 0
    assert "skipping corrupt line" in capsys.readouterr().err


def test_write_is_atomic(tmp_path, monkeypatch):
    target = tmp_path / "events.jsonl"
    target.write_text('{"ts": 1, "key": "kept"}\n')

    def killed(src, dst):
        raise KeyboardInterrupt  # the process dies between writing the temp file and the rename

    monkeypatch.setattr(rw.os, "replace", killed)
    with pytest.raises(KeyboardInterrupt):
        rw.write_jsonl(target, [{"ts": 2, "key": "new"}])
    assert target.read_text() == '{"ts": 1, "key": "kept"}\n'


def test_failed_notification_fails_the_run(machine, monkeypatch):
    fake, _ = machine
    inner = rw.run

    def no_osascript(cmd, *a, **k):
        if cmd[0] == "osascript":
            raise rw.subprocess.CalledProcessError(1, cmd, stderr="not allowed\n")
        return inner(cmd, *a, **k)

    monkeypatch.setattr(rw, "run", no_osascript)
    assert rw.main() == 1  # the pressure notification could not be shown


def test_notification_text_is_passed_as_argv(machine, monkeypatch, tmp_path):
    """Non-ASCII process names and log dirs reach osascript untouched; the run converges."""
    calls, _ = machine
    logs = tmp_path / "Logs Café"
    monkeypatch.setattr(rw, "LOG_DIR", logs)
    monkeypatch.setattr(rw, "SAMPLES", logs / "samples.jsonl")
    monkeypatch.setattr(rw, "EVENTS", logs / "events.jsonl")
    monkeypatch.setattr(rw, "parse_ps", lambda text: ({}, {1611: 'Café "q" \\ app'}))
    for _ in range(3):
        assert rw.main() == 0
    notes = [c for c in calls if c[0] == "osascript"]
    assert all(c[1:-2] == rw.NOTIFY_SCRIPT for c in notes)
    assert any('Café "q" \\ app' in c[-2] for c in notes)
    assert any(str(logs) in c[-2] for c in notes)
    keys = [e["key"] for e in rw.read_jsonl(logs / "events.jsonl", rw.EVENT_SHAPE)]
    assert keys.count("escalated:pressure") == 1


@pytest.mark.skipif(not shutil.which("osascript"), reason="macOS only")
def test_osascript_passes_non_ascii_argv_through():
    """Validates the mechanism NOTIFY_SCRIPT relies on against the real osascript."""
    text = 'Café "q" \\ ünï'
    out = rw.subprocess.run(["osascript", "-e", "on run argv", "-e", "return item 1 of argv", "-e", "end run",
                             text], capture_output=True, text=True, check=True).stdout
    assert out.strip() == text


def test_bad_timestamps_and_label_values_are_rejected(machine, capsys):
    _, logs = machine
    logs.mkdir()
    now = rw.time.time()
    good = '"swap_used_mb": 1, "swap_total_mb": 2, "mem_free_pct": 3, "disk_free_pct": 4'
    (logs / "events.jsonl").write_text(
        "".join(f'{{"ts": {now + 30 * 86400}, "key": "restart:com.example.svc"}}\n' for _ in range(3))
        + '{"ts": -1, "key": "pressure"}\n')
    (logs / "samples.jsonl").write_text(
        f'{{"ts": {now}, "labels": {{"com.example.svc": NaN}}, {good}}}\n'
        f'{{"ts": {now}, "labels": {{"com.example.svc": Infinity}}, {good}}}\n'
        f'{{"ts": {now}, "labels": {{"com.example.svc": -Infinity}}, {good}}}\n')
    assert rw.main() == 0
    assert capsys.readouterr().err.count("skipping malformed row") == 7
    assert "restart:com.example.svc" not in (logs / "events.jsonl").read_text()  # future rows never escalate


def test_stale_tmp_from_a_killed_write_is_replaced(machine):
    _, logs = machine
    logs.mkdir()
    (logs / "events.jsonl").write_text("")
    (logs / "events.jsonl.tmp").write_text("half a line")
    assert rw.main() == 0
    assert not (logs / "events.jsonl.tmp").exists()
    assert "pressure" in (logs / "events.jsonl").read_text()


def test_numbers_too_big_for_a_float_are_rejected_not_fatal(machine, capsys):
    _, logs = machine
    logs.mkdir()
    now, huge = rw.time.time(), "9" * 400
    good = '"swap_total_mb": 2, "mem_free_pct": 3, "disk_free_pct": 4'
    (logs / "events.jsonl").write_text(f'{{"ts": {huge}, "key": "pressure"}}\n')
    (logs / "samples.jsonl").write_text(
        f'{{"ts": {now}, "labels": {{"com.example.svc": {huge}}}, "swap_used_mb": 1, {good}}}\n'
        f'{{"ts": {now}, "labels": {{"com.example.svc": -5}}, "swap_used_mb": 1, {good}}}\n'
        f'{{"ts": {now}, "labels": {{}}, "swap_used_mb": {huge}, {good}}}\n')
    assert rw.main() == 0
    assert capsys.readouterr().err.count("skipping malformed row") == 4


def test_failed_banner_still_records_the_escalation(machine, monkeypatch):
    calls, logs = machine
    inner = rw.run

    def no_osascript(cmd, *a, **k):
        if cmd[0] == "osascript":
            raise rw.subprocess.CalledProcessError(1, cmd, stderr="not allowed\n")
        return inner(cmd, *a, **k)

    monkeypatch.setattr(rw, "run", no_osascript)
    for _ in range(5):
        assert rw.main() == 1  # the banner failure stays visible
    assert (logs / "recurring.log").read_text().count("recurred") == 1
    keys = [e["key"] for e in rw.read_jsonl(logs / "events.jsonl", rw.EVENT_SHAPE)]
    assert keys.count("escalated:pressure") == 1


def test_recurring_log_rotates(machine, monkeypatch):
    _, logs = machine
    logs.mkdir()
    (logs / "recurring.log").write_text("old report\n" * 10)
    monkeypatch.setattr(rw, "RECURRING_MAX_BYTES", 50)
    assert rw.escalate("pressure", 3, [], []) == (True, True)
    assert (logs / "recurring.log.1").read_text().startswith("old report")
    assert not (logs / "recurring.log.2").exists()  # one backup only, as documented
    assert "old report" not in (logs / "recurring.log").read_text()


def test_a_second_run_skips_while_one_holds_the_lock(machine):
    calls, logs = machine
    logs.mkdir()
    with (logs / ".lock").open("w") as held:
        rw.fcntl.flock(held, rw.fcntl.LOCK_EX | rw.fcntl.LOCK_NB)
        assert rw.main() == 0
    assert calls == [] and not (logs / "events.jsonl").exists()


@pytest.mark.skipif(not shutil.which("osascript"), reason="macOS only")
def test_osascript_double_dash_keeps_dash_text_as_argv():
    out = rw.subprocess.run(["osascript", "-e", "on run argv", "-e", "return item 1 of argv", "-e", "end run",
                             "--", "-e"], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "-e"


def test_crash_after_report_never_appends_it_twice(machine, monkeypatch):
    _, logs = machine
    logs.mkdir()
    now = rw.time.time()
    (logs / "events.jsonl").write_text("".join(f'{{"ts": {now - 3600 * i}, "key": "pressure"}}\n' for i in (1, 2)))
    inner = rw.write_jsonl

    def crash_on_events(path, rows):
        if path.name == "events.jsonl":
            raise KeyboardInterrupt  # killed after the report was appended, before the marker was saved
        inner(path, rows)

    monkeypatch.setattr(rw, "write_jsonl", crash_on_events)
    with pytest.raises(KeyboardInterrupt):
        rw.main()
    monkeypatch.setattr(rw, "write_jsonl", inner)
    assert rw.main() == 0
    assert (logs / "recurring.log").read_text().count("recurred") == 1
    keys = [e["key"] for e in rw.read_jsonl(logs / "events.jsonl", rw.EVENT_SHAPE)]
    assert keys.count("escalated:pressure") == 1


@pytest.mark.parametrize("age_h,code", [(0, 0), (2.9, 0), (4, 1)])
def test_a_skip_fails_only_when_the_holder_looks_wedged(machine, monkeypatch, age_h, code):
    calls, logs = machine
    logs.mkdir()
    monkeypatch.setattr(rw.time, "sleep", lambda s: None)
    lock = logs / ".lock"
    with lock.open("a") as held:
        rw.fcntl.flock(held, rw.fcntl.LOCK_EX | rw.fcntl.LOCK_NB)
        started = rw.time.time() - age_h * 3600
        rw.os.utime(lock, (started, started))
        assert [rw.main() for _ in range(5)] == [code] * 5  # skippers never change the answer
        assert abs(lock.stat().st_mtime - started) < 1  # nor the holder's start time
    assert calls == []


def test_a_holder_that_just_took_the_lock_is_not_wedged(machine, monkeypatch):
    _, logs = machine
    logs.mkdir()
    lock = logs / ".lock"
    with lock.open("a") as held:
        rw.fcntl.flock(held, rw.fcntl.LOCK_EX | rw.fcntl.LOCK_NB)
        old = rw.time.time() - 4 * 3600
        rw.os.utime(lock, (old, old))  # last run's time; the new holder has not touched it yet
        monkeypatch.setattr(rw.time, "sleep", lambda s: rw.os.utime(lock))  # ...and does so meanwhile
        assert rw.main() == 0


def test_known_limit_touching_the_lock_hides_a_wedged_holder(machine, monkeypatch):
    _, logs = machine
    logs.mkdir()
    monkeypatch.setattr(rw.time, "sleep", lambda s: None)
    lock = logs / ".lock"
    with lock.open("a") as held:
        rw.fcntl.flock(held, rw.fcntl.LOCK_EX | rw.fcntl.LOCK_NB)
        old = rw.time.time() - 4 * 3600
        rw.os.utime(lock, (old, old))
        assert rw.main() == 1
        rw.os.utime(lock)  # `touch .lock`: documented shortcut, the wedge is no longer reported
        assert rw.main() == 0


def test_the_holder_records_its_start_time(machine):
    _, logs = machine
    logs.mkdir()
    lock = logs / ".lock"
    lock.write_text("")
    rw.os.utime(lock, (1, 1))  # a stale time from an earlier run
    assert rw.main() == 0
    assert abs(lock.stat().st_mtime - rw.time.time()) < 60


def test_negative_or_out_of_range_sample_values_are_rejected(machine, capsys):
    _, logs = machine
    logs.mkdir()
    now = rw.time.time()
    base = {"ts": now, "labels": {}, "swap_used_mb": 1, "swap_total_mb": 2, "mem_free_pct": 3, "disk_free_pct": 4}
    bad = [dict(base, swap_used_mb=-1), dict(base, swap_total_mb=-1), dict(base, mem_free_pct=-1),
           dict(base, disk_free_pct=101)]
    (logs / "samples.jsonl").write_text("".join(rw.json.dumps(r) + "\n" for r in bad))
    assert rw.main() == 0
    assert capsys.readouterr().err.count("skipping malformed row") == 4


def test_bad_ceiling_setting_exits_1_with_a_clear_error(machine, monkeypatch, capsys):
    monkeypatch.setattr(rw, "RESTART_CEILING_MB", None)
    monkeypatch.setattr(rw, "CEILING_RAW", "nope")
    assert rw.main() == 1
    assert "must be a whole number" in capsys.readouterr().err


def test_df_with_no_blocks_exits_1_with_a_clear_error(machine, monkeypatch, capsys):
    inner = rw.run
    monkeypatch.setattr(rw, "run", lambda cmd, *a, **k: "F 1024-blocks Used Available\n/dev/x 0 0 0 0% /\n"
                        if cmd[0] == "df" else inner(cmd, *a, **k))
    assert rw.main() == 1
    assert "df reported no blocks" in capsys.readouterr().err


def test_empty_log_dir_setting_uses_the_default(monkeypatch):
    monkeypatch.setenv("RESOURCE_WATCH_DIR", "")
    monkeypatch.setenv("RESOURCE_WATCH_RESTART_CEILING_MB", "nope")
    fresh_spec = importlib.util.spec_from_file_location("resource_watch_env", SCRIPT)
    fresh = importlib.util.module_from_spec(fresh_spec)
    fresh_spec.loader.exec_module(fresh)  # a bad ceiling no longer crashes at import
    assert fresh.LOG_DIR == Path.home() / "Library/Logs/resource-watch"
    assert fresh.RESTART_CEILING_MB is None


def test_escalation_command_is_not_rerun_after_a_crash(machine, monkeypatch, tmp_path):
    _, logs = machine
    logs.mkdir()
    fired = tmp_path / "fired"
    inner = rw.run

    def real_bash(cmd, timeout=60, stdin=None, env=None):
        if cmd[0] == "/bin/bash":
            with fired.open("a") as f:
                f.write(f"fired key={env['RESOURCE_WATCH_KEY']}\n")
            return ""
        return inner(cmd, timeout, stdin, env)

    monkeypatch.setattr(rw, "run", real_bash)
    monkeypatch.setattr(rw, "ESCALATE_CMD", "file-an-issue")
    now = rw.time.time()
    (logs / "events.jsonl").write_text("".join(f'{{"ts": {now - 3600 * i}, "key": "pressure"}}\n' for i in (1, 2)))
    good_write = rw.write_jsonl

    def crash_on_events(path, rows):
        if path.name == "events.jsonl":
            raise KeyboardInterrupt
        good_write(path, rows)

    monkeypatch.setattr(rw, "write_jsonl", crash_on_events)
    with pytest.raises(KeyboardInterrupt):
        rw.main()
    monkeypatch.setattr(rw, "write_jsonl", good_write)
    assert rw.main() == 0
    assert fired.read_text().count("fired key=pressure") == 1
    keys = [e["key"] for e in rw.read_jsonl(logs / "events.jsonl", rw.EVENT_SHAPE)]
    assert keys.count("escalated:pressure") == 1


@pytest.mark.parametrize("raw", ["\u00b2", "0", "-5", "12.5"])
def test_unusable_ceiling_values_are_rejected_at_import(monkeypatch, raw):
    monkeypatch.setenv("RESOURCE_WATCH_RESTART_CEILING_MB", raw)
    spec_ = importlib.util.spec_from_file_location("resource_watch_ceiling", SCRIPT)
    fresh = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(fresh)
    assert fresh.RESTART_CEILING_MB is None


@pytest.mark.parametrize("broken", ["fails", "garbled", "bad used"])
def test_sampling_failures_exit_1_without_a_traceback(machine, monkeypatch, capsys, broken):
    inner = rw.run

    def bad_df(cmd, *a, **k):
        if cmd[0] == "df":
            if broken == "fails":
                raise rw.subprocess.CalledProcessError(1, cmd, stderr="df: no such file\n")
            if broken == "bad used":
                return "Filesystem 1024-blocks Used Available Capacity Mounted\n/dev/x 100 foo 50 50% /\n"
            return "nonsense\n"
        return inner(cmd, *a, **k)

    monkeypatch.setattr(rw, "run", bad_df)
    assert rw.main() == 1
    assert "cannot sample the machine" in capsys.readouterr().err


def test_failed_restarts_are_recorded_so_they_escalate(machine, monkeypatch):
    calls, logs = machine
    monkeypatch.setattr(rw, "RESTART_PREFIXES", ("com.example.",))
    inner = rw.run

    def kickstart_fails(cmd, *a, **k):
        if cmd[:2] == ["launchctl", "kickstart"]:
            raise rw.subprocess.CalledProcessError(1, cmd, stderr="denied\n")
        return inner(cmd, *a, **k)

    monkeypatch.setattr(rw, "run", kickstart_fails)
    for _ in range(3):
        assert rw.main() == 1
    keys = [e["key"] for e in rw.read_jsonl(logs / "events.jsonl", rw.EVENT_SHAPE)]
    assert keys.count("restart:com.example.my-mcp") == 3
    assert keys.count("escalated:restart:com.example.my-mcp") == 1
    assert "peak footprint" in (logs / "recurring.log").read_text()


def test_alternating_failed_and_working_restarts_share_one_key(machine, monkeypatch):
    calls, logs = machine
    monkeypatch.setattr(rw, "RESTART_PREFIXES", ("com.example.",))
    inner, n = rw.run, []

    def every_other_kickstart_fails(cmd, *a, **k):
        if cmd[:2] == ["launchctl", "kickstart"]:
            n.append(1)
            if len(n) % 2:
                raise rw.subprocess.CalledProcessError(1, cmd, stderr="denied\n")
        return inner(cmd, *a, **k)

    monkeypatch.setattr(rw, "run", every_other_kickstart_fails)
    assert [rw.main() for _ in range(3)] == [1, 0, 1]
    keys = [e["key"] for e in rw.read_jsonl(logs / "events.jsonl", rw.EVENT_SHAPE)]
    assert keys.count("escalated:restart:com.example.my-mcp") == 1


def pressure_history(logs):
    logs.mkdir()
    now = rw.time.time()
    (logs / "events.jsonl").write_text("".join(f'{{"ts": {now - 3600 * i}, "key": "pressure"}}\n' for i in (1, 2)))


def disk_full_on_recurring_log(monkeypatch):
    real_open = rw.Path.open

    def full(self, mode="r", *a, **k):
        if self.name == "recurring.log" and "a" in mode:
            raise OSError(28, "No space left on device")
        return real_open(self, mode, *a, **k)

    monkeypatch.setattr(rw.Path, "open", full)


def test_a_sent_report_that_cannot_be_logged_is_not_sent_again(machine, monkeypatch, tmp_path, capsys):
    _, logs = machine
    pressure_history(logs)
    fired = tmp_path / "fired"
    inner = rw.run

    def bash(cmd, timeout=60, stdin=None, env=None):
        if cmd[0] == "/bin/bash":
            with fired.open("a") as f:
                f.write("fired\n")
            return ""
        return inner(cmd, timeout, stdin, env)

    monkeypatch.setattr(rw, "run", bash)
    monkeypatch.setattr(rw, "ESCALATE_CMD", "file-an-issue")
    disk_full_on_recurring_log(monkeypatch)
    assert rw.main() == 1
    assert "was sent but could not be written" in capsys.readouterr().err
    assert rw.main() == 0  # the escalated: marker landed, so nothing is due and nothing is resent
    assert fired.read_text().count("fired") == 1


def test_a_report_that_cannot_be_logged_fails_without_a_traceback(machine, monkeypatch, capsys):
    _, logs = machine
    pressure_history(logs)
    disk_full_on_recurring_log(monkeypatch)
    assert rw.main() == 1
    assert "could not write the report for pressure" in capsys.readouterr().err
    keys = [e["key"] for e in rw.read_jsonl(logs / "events.jsonl", rw.EVENT_SHAPE)]
    assert "escalated:pressure" not in keys  # not recorded, so a later run tries again


def test_events_are_written_before_samples(machine, monkeypatch):
    order = []
    inner = rw.write_jsonl
    monkeypatch.setattr(rw, "write_jsonl", lambda path, rows: (order.append(path.name), inner(path, rows)))
    assert rw.main() == 0
    assert order == ["events.jsonl", "samples.jsonl"]


# ---------- agent threads over the memory ceiling ----------

def test_main_run_merges_the_test_guards_events_once(machine):
    _, logs = machine
    row = {"ts": rw.time.time() - 60, "key": "test-guard", "detail": "9000 MB in /repo/a"}
    pending = logs / rw.PENDING_DIR_NAME
    pending.mkdir(parents=True)
    (pending / "1-1.json").write_text(json.dumps(row))
    (pending / "2-1.json").write_text(json.dumps(row))  # a copy left by a crash after an earlier merge
    (pending / "3-1.tmp").write_text("{half")  # a guard mid-write: not read, not removed
    assert rw.main() == 0
    rows = [json.loads(line) for line in (logs / "events.jsonl").read_text().splitlines()]
    assert rows.count(row) == 1
    assert [p.name for p in pending.iterdir()] == ["3-1.tmp"]


def test_two_equal_stops_in_the_same_second_stay_two_events(machine):
    _, logs = machine
    row = {"ts": int(rw.time.time()) - 60, "key": "test-guard", "detail": "9000 MB in /repo/a"}
    assert rw.drop_event(row) and rw.drop_event(row)
    assert rw.main() == 0
    rows = [json.loads(line) for line in (logs / "events.jsonl").read_text().splitlines()]
    assert len([r for r in rows if r["key"] == "test-guard"]) == 2


def test_parse_session_threads_reads_only_the_thread_id():
    text = ("2037 claude --model x HOME=/h T3CODE_THREAD_ID=thread:abc PATH=/bin\n"
            "2040 claude --model y HOME=/h\n"
            "junk line\n")
    assert rw.parse_session_threads(text) == {2037: "thread:abc"}


@pytest.fixture
def agent_machine(machine, monkeypatch):
    """The pressure machine plus one agent session whose tsc child pushes it over the ceiling."""
    calls, logs = machine
    inner = rw.run
    top = TOP.replace("900    959K  tiny\n", "900    959K  tiny\n2037   200M  claude\n2100   4.5G  node\n")
    ps = ("2037 68413 /usr/local/bin/claude\n2100 2050 /usr/local/bin/node\n2050 2037 /bin/bash\n"
          "2200 68413 /usr/local/bin/claude\n")

    def fake(cmd, timeout=60, stdin=None, env=None):
        if cmd[0] == "top":
            calls.append(cmd)
            return top
        if cmd[:2] == ["ps", "-Eww"]:
            calls.append(cmd)
            return "2037 claude T3CODE_THREAD_ID=thread:heavy\n2200 claude T3CODE_THREAD_ID=thread:light\n"
        if cmd[0] == "ps":
            calls.append(cmd)
            return inner(cmd, timeout, stdin, env) + ps
        return inner(cmd, timeout, stdin, env)

    monkeypatch.setattr(rw, "run", fake)
    monkeypatch.setattr(rw, "THREAD_ALERT_CMD", "")
    monkeypatch.setattr(rw, "THREAD_CEILING_MB", 4096)
    return calls, logs


def test_heavy_thread_is_reported_once_an_hour_and_never_stopped(agent_machine, capsys):
    calls, logs = agent_machine
    assert rw.main() == 0
    out = capsys.readouterr().out
    assert "thread=thread:heavy" in out and "node 4.5G" in out
    assert "thread:light" not in out
    assert any(c[0] == "osascript" and "thread:heavy uses 4.7 GiB" in " ".join(c) for c in calls)
    assert not [c for c in calls if c[0] in ("kill", "pkill") or c[:2] == ["launchctl", "kickstart"]]
    assert rw.main() == 0  # same hour: recorded, not reported again
    keys = [e["key"] for e in rw.read_jsonl(logs / "events.jsonl", rw.EVENT_SHAPE)]
    assert keys.count("thread:thread:heavy") == 1
    assert not [k for k in keys if k.startswith("escalated:thread")]


def test_two_heavy_threads_are_each_reported_once(agent_machine, monkeypatch, capsys):
    _, logs = agent_machine
    inner = rw.run
    monkeypatch.setattr(rw, "run", lambda cmd, *a, **k: inner(cmd, *a, **k) + ("2200   300M  claude\n" if cmd[0] == "top" else ""))
    monkeypatch.setattr(rw, "THREAD_CEILING_MB", 100)  # both sessions are over it
    assert rw.main() == 0
    assert rw.main() == 0
    keys = [e["key"] for e in rw.read_jsonl(logs / "events.jsonl", rw.EVENT_SHAPE)]
    assert keys.count("thread:thread:heavy") == 1 and keys.count("thread:thread:light") == 1


def test_thread_alert_command_gets_the_report_and_thread_id(agent_machine, monkeypatch):
    calls, _ = agent_machine
    seen = {}
    inner = rw.run

    def bash(cmd, timeout=60, stdin=None, env=None):
        if cmd[0] == "/bin/bash":
            seen.update(cmd=cmd[2], stdin=stdin, tid=env["RESOURCE_WATCH_THREAD_ID"])
            return ""
        return inner(cmd, timeout, stdin, env)

    monkeypatch.setattr(rw, "run", bash)
    monkeypatch.setattr(rw, "THREAD_ALERT_CMD", "wake-the-manager")
    assert rw.main() == 0
    assert seen["cmd"] == "wake-the-manager" and seen["tid"] == "thread:heavy"
    assert seen["stdin"].startswith("MEMORY ALERT work:thread-memory | thread=thread:heavy")


def test_failed_thread_alert_fails_the_run_and_retries(agent_machine, monkeypatch, capsys):
    _, logs = agent_machine
    inner = rw.run

    def broken(cmd, timeout=60, stdin=None, env=None):
        if cmd[0] == "/bin/bash":
            raise rw.subprocess.CalledProcessError(7, cmd)
        return inner(cmd, timeout, stdin, env)

    monkeypatch.setattr(rw, "run", broken)
    monkeypatch.setattr(rw, "THREAD_ALERT_CMD", "wake-the-manager")
    assert rw.main() == 1
    assert "thread alert command failed for thread:heavy" in capsys.readouterr().err
    keys = [e["key"] for e in rw.read_jsonl(logs / "events.jsonl", rw.EVENT_SHAPE)]
    assert "thread:thread:heavy" not in keys  # not recorded, so the next run tries again


def test_invalid_thread_ceiling_exits_1(monkeypatch, capsys):
    monkeypatch.setattr(rw, "THREAD_CEILING_MB", None)
    assert rw.main() == 1
    assert "RESOURCE_WATCH_THREAD_CEILING_MB" in capsys.readouterr().err


def test_parse_session_threads_takes_the_environment_not_prompt_text():
    text = "2037 claude -p fix T3CODE_THREAD_ID=abc; please HOME=/h T3CODE_THREAD_ID=thread:real\n"
    assert rw.parse_session_threads(text) == {2037: "thread:real"}


def test_label_top_counts_every_session_of_a_thread():
    # a nested claude (same thread) under the session: the parent's tsc must still be listed
    top = {200: (200.0, "claude"), 300: (4500.0, "tsc"), 400: (200.0, "claude"), 500: (900.0, "node")}
    ppids = {300: 200, 400: 200, 500: 400}
    labels = {200: "thread:x", 400: "thread:x"}
    names = {200: "claude", 300: "tsc", 400: "claude", 500: "node"}
    assert rw.label_top(top, ppids, labels, names, n=2) == {"thread:x": "tsc 4.4G, node 0.9G"}
    assert rw.label_footprints(top, ppids, labels) == {"thread:x": 5800.0}


def test_thread_alerts_never_escalate():
    now = 1_000_000.0
    events = [{"ts": now - i * 7200, "key": "thread:thread:heavy", "detail": "5000 MB"} for i in range(5)]
    assert rw.due_escalations(events, now) == []


def test_heavy_thread_is_reported_again_after_an_hour(agent_machine, capsys):
    _, logs = agent_machine
    assert rw.main() == 0
    path = logs / "events.jsonl"
    rows = rw.read_jsonl(path, rw.EVENT_SHAPE)
    rw.write_jsonl(path, [dict(r, ts=r["ts"] - rw.THREAD_REALERT_S - 60) for r in rows])
    assert rw.main() == 0
    keys = [e["key"] for e in rw.read_jsonl(path, rw.EVENT_SHAPE)]
    assert keys.count("thread:thread:heavy") == 2


def guardian(machine, monkeypatch, fail=False):
    """Route run() through a recorder that captures what the guardian command receives."""
    inner, sent = rw.run, []

    def recording(cmd, timeout=60, stdin=None, env=None):
        if cmd[:2] == ["/bin/bash", "-c"] and cmd[2] == "guardian-cmd":
            if fail:
                raise rw.subprocess.CalledProcessError(1, cmd, stderr="server down\n")
            sent.append(stdin)
            return ""
        return inner(cmd, timeout, stdin, env)

    monkeypatch.setattr(rw, "run", recording)
    monkeypatch.setattr(rw, "GUARDIAN_CMD", "guardian-cmd")
    return sent


def test_guardian_gets_each_alert_once_per_window(machine, monkeypatch):
    sent = guardian(machine, monkeypatch)
    assert rw.main() == 0
    assert len(sent) == 1 and "Memory pressure" in sent[0] and "MACHINE ALERT" in sent[0]
    assert rw.main() == 0  # pressure persists: no second ping within 30 min
    assert len(sent) == 1


def test_failed_guardian_ping_fails_the_run_but_the_banner_shows(machine, monkeypatch):
    calls, _ = machine
    guardian(machine, monkeypatch, fail=True)
    assert rw.main() == 1
    assert any(c[0] == "osascript" for c in calls)


def test_no_guardian_cmd_means_banner_only(machine):
    calls, logs = machine
    assert rw.main() == 0
    assert not [c for c in calls if c[:2] == ["/bin/bash", "-c"]]
    assert not (logs / "guardian-pings.jsonl").exists()


def test_each_thread_reaches_the_guardian(machine, monkeypatch):
    sent = guardian(machine, monkeypatch)
    monkeypatch.setattr(rw, "THREAD_ALERT_CMD", "")
    assert rw.thread_alert("thread:a", 9000, "vitest") == rw.thread_alert("thread:b", 9000, "tsc") == (True, True)
    assert rw.flush_guardian()
    assert len(sent) == 2 and "thread:a" in sent[0] and "thread:b" in sent[1]


def test_a_sent_alert_forwarded_by_its_own_command_still_reaches_the_guardian(machine, monkeypatch):
    sent = guardian(machine, monkeypatch)
    inner = rw.run
    monkeypatch.setattr(rw, "run", lambda cmd, *a, **k: "" if cmd[2:] == ["alert-cmd"] else inner(cmd, *a, **k))
    monkeypatch.setattr(rw, "THREAD_ALERT_CMD", "alert-cmd")
    assert rw.thread_alert("thread:a", 9000, "vitest") == (True, True) and rw.flush_guardian()
    assert len(sent) == 1 and "biggest: vitest" in sent[0]  # the evidence travels with the ping


def test_unreadable_ledger_still_sends_and_fails_the_run(machine, monkeypatch):
    _, logs = machine
    sent = guardian(machine, monkeypatch)
    (logs / "guardian-pings.jsonl").mkdir(parents=True)
    assert rw.main() == 1
    assert len(sent) == 1


def test_ping_window_starts_when_the_send_finishes(machine, monkeypatch):
    _, logs = machine
    clock = [1_000_000.0]
    monkeypatch.setattr(rw.time, "time", lambda: clock[0])
    inner = rw.run

    def slow(cmd, *a, **k):
        if cmd[:2] == ["/bin/bash", "-c"]:
            clock[0] += 59  # a guardian that takes 59 s to answer
        return inner(cmd, *a, **k)

    monkeypatch.setattr(rw, "run", slow)
    monkeypatch.setattr(rw, "GUARDIAN_CMD", "guardian-cmd")
    rw.queue_guardian("k", "t", "m")
    assert rw.flush_guardian()
    assert rw.read_jsonl(logs / "guardian-pings.jsonl", rw.PING_SHAPE) == [{"ts": 1_000_059.0, "title": "k"}]


def test_the_ledger_is_reread_at_send_time(machine, monkeypatch):
    """Records already in the ledger survive the write that adds a new one."""
    _, logs = machine
    sent = guardian(machine, monkeypatch)
    rw.queue_guardian("Memory pressure", "Memory pressure", "m")
    rw.write_jsonl(logs / "guardian-pings.jsonl", [{"ts": rw.time.time(), "title": "Test run stopped"}])
    assert rw.flush_guardian() and len(sent) == 1
    titles = [r["title"] for r in rw.read_jsonl(logs / "guardian-pings.jsonl", rw.PING_SHAPE)]
    assert titles == ["Test run stopped", "Memory pressure"]


def test_failed_ping_is_retried_next_run(machine, monkeypatch):
    _, logs = machine
    guardian(machine, monkeypatch, fail=True)
    assert rw.main() == 1
    assert len(list((logs / rw.GUARDIAN_SPOOL_NAME).glob("*.json"))) == 1  # kept for the retry
    sent = guardian(machine, monkeypatch)
    assert rw.main() == 0
    assert any("Memory pressure" in b for b in sent)
    assert not list((logs / rw.GUARDIAN_SPOOL_NAME).glob("*.json"))


def test_escalation_reaches_the_guardian_with_evidence_even_if_the_log_append_fails(machine, monkeypatch):
    _, logs = machine
    sent = guardian(machine, monkeypatch)
    inner = rw.run
    monkeypatch.setattr(rw, "run", lambda cmd, *a, **k: "" if cmd[2:] == ["esc-cmd"] else inner(cmd, *a, **k))
    monkeypatch.setattr(rw, "ESCALATE_CMD", "esc-cmd")
    logs.mkdir(parents=True)
    (logs / "recurring.log").write_text("")
    (logs / "recurring.log").chmod(0o444)  # the append fails
    assert rw.escalate("pressure", 4, [{"ts": rw.time.time(), "key": "pressure", "detail": "swap 96%"}], []) == (True, False)
    assert rw.flush_guardian()
    assert len(sent) == 1 and "swap 96%" in sent[0]


def test_dry_run_and_no_command_leave_the_spool_alone(machine, monkeypatch):
    _, logs = machine
    sent = guardian(machine, monkeypatch)
    rw.queue_guardian("k", "t", "m")
    monkeypatch.setattr(rw, "DRY_RUN", True)
    assert rw.flush_guardian()
    monkeypatch.setattr(rw, "DRY_RUN", False)
    monkeypatch.setattr(rw, "GUARDIAN_CMD", "")
    assert rw.flush_guardian()
    assert sent == [] and len(list((logs / rw.GUARDIAN_SPOOL_NAME).glob("*.json"))) == 1
    assert not (logs / "guardian-pings.jsonl").exists()


def test_a_failed_send_stops_the_flush_and_keeps_every_ping(machine, monkeypatch):
    _, logs = machine
    calls = []
    inner = rw.run

    def failing(cmd, *a, **k):
        if cmd[:2] == ["/bin/bash", "-c"]:
            calls.append(cmd)
            raise rw.subprocess.TimeoutExpired(cmd, 60)
        return inner(cmd, *a, **k)
    monkeypatch.setattr(rw, "GUARDIAN_CMD", "guardian-cmd")
    monkeypatch.setattr(rw, "run", failing)
    for i in range(16):
        rw.queue_guardian(f"k{i}", "t", "m")
    assert not rw.flush_guardian()
    assert len(calls) == 1  # one timeout, not sixteen
    assert len(list((logs / rw.GUARDIAN_SPOOL_NAME).glob("*.json"))) == 16


def test_the_flush_stops_at_its_time_budget(machine, monkeypatch):
    _, logs = machine
    sent = guardian(machine, monkeypatch)
    for i in range(3):
        rw.queue_guardian(f"k{i}", "t", "m")
    clock = iter([0, 0, 0, rw.GUARDIAN_FLUSH_BUDGET_S + 1])  # deadline, check, timeout, check
    monkeypatch.setattr(rw.time, "monotonic", lambda: next(clock))
    assert not rw.flush_guardian()
    assert len(sent) == 1 and len(list((logs / rw.GUARDIAN_SPOOL_NAME).glob("*.json"))) == 2


def test_an_unreadable_ping_is_kept_for_the_next_run(machine, monkeypatch):
    _, logs = machine
    sent = guardian(machine, monkeypatch)
    rw.queue_guardian("k", "t", "m")
    (f,) = (logs / rw.GUARDIAN_SPOOL_NAME).glob("*.json")
    f.chmod(0)
    assert not rw.flush_guardian()
    assert f.exists() and sent == []
    f.chmod(0o644)
    assert rw.flush_guardian() and len(sent) == 1


def test_failed_primary_routes_still_forward_the_evidence(machine, monkeypatch):
    sent = guardian(machine, monkeypatch)
    inner = rw.run

    def primary_fails(cmd, *a, **k):
        if cmd[2:] in (["esc-cmd"], ["thread-cmd"]):
            raise rw.subprocess.CalledProcessError(1, cmd)
        return inner(cmd, *a, **k)
    monkeypatch.setattr(rw, "run", primary_fails)
    monkeypatch.setattr(rw, "ESCALATE_CMD", "esc-cmd")
    monkeypatch.setattr(rw, "THREAD_ALERT_CMD", "thread-cmd")
    rw.escalate("pressure", 4, [{"ts": rw.time.time(), "key": "pressure", "detail": "swap 96%"}], [])
    rw.thread_alert("t-1", 9000, "vitest 4000MB")
    assert rw.flush_guardian()
    assert any("swap 96%" in b for b in sent) and any("biggest: vitest" in b for b in sent)


def test_no_send_outlives_the_flush_budget(machine, monkeypatch):
    timeouts = []
    inner = rw.run

    def record(cmd, timeout=None, *a, **k):
        if cmd[:2] == ["/bin/bash", "-c"]:
            timeouts.append(timeout)
            return ""
        return inner(cmd, timeout, *a, **k)
    monkeypatch.setattr(rw, "GUARDIAN_CMD", "guardian-cmd")
    monkeypatch.setattr(rw, "run", record)
    rw.queue_guardian("k", "t", "m")
    clock = iter([0, rw.GUARDIAN_FLUSH_BUDGET_S - 10, rw.GUARDIAN_FLUSH_BUDGET_S - 10])
    monkeypatch.setattr(rw.time, "monotonic", lambda: next(clock))
    assert rw.flush_guardian()
    assert timeouts == [10]


def test_a_failing_ping_goes_to_the_back_so_the_next_one_gets_its_turn(machine, monkeypatch):
    _, logs = machine
    sent = []
    inner = rw.run

    def reject_big(cmd, *a, stdin="", **k):
        if cmd[:2] == ["/bin/bash", "-c"]:
            if "big" in stdin:
                raise rw.subprocess.CalledProcessError(1, cmd)
            sent.append(stdin)
            return ""
        return inner(cmd, *a, stdin=stdin, **k)
    monkeypatch.setattr(rw, "GUARDIAN_CMD", "guardian-cmd")
    monkeypatch.setattr(rw, "run", reject_big)
    rw.queue_guardian("big", "t", "big report")
    rw.queue_guardian("sandboxd", "t", "stall")
    assert not rw.flush_guardian()
    assert rw.flush_guardian() is False  # big is back in front only after sandboxd went out
    assert any("stall" in b for b in sent)


def test_a_failed_sample_still_delivers_queued_pings(machine, monkeypatch):
    sent = guardian(machine, monkeypatch)
    rw.queue_guardian("Test run stopped", "Test run stopped", "vitest")
    inner = rw.run
    monkeypatch.setattr(rw, "run", lambda cmd, *a, **k: (_ for _ in ()).throw(rw.subprocess.TimeoutExpired(cmd, 1))
                        if cmd[0] == "top" else inner(cmd, *a, **k))
    assert rw.main() == 1
    assert any("vitest" in b for b in sent)


def test_a_run_that_cannot_save_its_logs_still_delivers(machine, monkeypatch):
    sent = guardian(machine, monkeypatch)
    rw.queue_guardian("Test run stopped", "Test run stopped", "vitest")

    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(rw, "write_jsonl", full)
    with pytest.raises(OSError):
        rw.main()
    assert any("vitest" in b for b in sent)


def test_no_send_starts_after_the_deadline(machine, monkeypatch):
    sent = guardian(machine, monkeypatch)
    rw.queue_guardian("k", "t", "m")
    clock = iter([0, 0, rw.GUARDIAN_FLUSH_BUDGET_S + 0.5])  # deadline, loop check, then late before the send
    monkeypatch.setattr(rw.time, "monotonic", lambda: next(clock))
    assert not rw.flush_guardian() and sent == []


def test_a_spool_failure_still_records_a_delivered_thread_alert(machine, monkeypatch):
    monkeypatch.setattr(rw, "GUARDIAN_CMD", "guardian-cmd")
    monkeypatch.setattr(rw, "THREAD_ALERT_CMD", "thread-cmd")
    inner = rw.run
    monkeypatch.setattr(rw, "run", lambda cmd, *a, **k: "" if cmd[2:] == ["thread-cmd"] else inner(cmd, *a, **k))
    monkeypatch.setattr(rw, "drop_file", lambda *a: False)
    assert rw.thread_alert("t-1", 9000, "vitest") == (True, False)


def test_a_shown_banner_is_delivered_even_if_the_spool_fails(machine, monkeypatch):
    monkeypatch.setattr(rw, "GUARDIAN_CMD", "guardian-cmd")
    monkeypatch.setattr(rw, "THREAD_ALERT_CMD", "")
    monkeypatch.setattr(rw, "drop_file", lambda *a: False)
    assert rw.thread_alert("t-1", 9000, "vitest") == (True, False)  # cooldown starts; the run still fails

def test_stale_pings_are_dropped(machine, monkeypatch):
    _, logs = machine
    sent = guardian(machine, monkeypatch)
    rw.drop_file(rw.GUARDIAN_SPOOL_NAME, {"ts": rw.time.time() - rw.GUARDIAN_MAX_AGE_S - 1, "key": "k", "title": "t", "msg": "m"})
    assert rw.flush_guardian() and sent == []
    assert not list((logs / rw.GUARDIAN_SPOOL_NAME).glob("*.json"))


def sandboxd_top(mem):
    return TOP.replace("900    959K  tiny", f"900    959K  tiny\n429    {mem}  sandboxd")


def test_stalled_sandboxd_is_reported(machine, monkeypatch):
    calls, logs = machine
    monkeypatch.setattr(rw, "parse_ps", lambda text: ({429: 1}, {429: "/usr/libexec/sandboxd"}))
    inner = rw.run
    monkeypatch.setattr(rw, "run", lambda cmd, *a, **k: sandboxd_top("2509M") if cmd[0] == "top" else inner(cmd, *a, **k))
    assert rw.main() == 0
    assert '"sandboxd"' in (logs / "events.jsonl").read_text()
    assert any(c[0] == "osascript" and "macOS permission stall" in c for c in calls)


def test_idle_sandboxd_is_quiet(machine, monkeypatch):
    calls, logs = machine
    monkeypatch.setattr(rw, "parse_ps", lambda text: ({429: 1}, {429: "/usr/libexec/sandboxd"}))
    inner = rw.run
    monkeypatch.setattr(rw, "run", lambda cmd, *a, **k: sandboxd_top("3248K") if cmd[0] == "top" else inner(cmd, *a, **k))
    assert rw.main() == 0
    assert '"sandboxd"' not in (logs / "events.jsonl").read_text()
