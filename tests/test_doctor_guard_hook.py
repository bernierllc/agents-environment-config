"""aec doctor reports the version the hand-wired gh-api-write-guard command itself prints."""

import json
import os
import re
import stat
import sys
from pathlib import Path

import pytest

from aec.commands import doctor
from aec.commands.doctor import GUARD_INSTALL_KEYS, _check_gh_api_write_guard

SENTINEL = "sentinel-secret-value-123"
VERSION_STUB = "import sys\nprint('9.8.7' if sys.argv[1:] == ['--version'] else 'blocked')\n"


@pytest.fixture
def home(temp_dir, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: temp_dir)
    monkeypatch.setattr(doctor, "_account_home", lambda: temp_dir)
    monkeypatch.setenv("HOME", str(temp_dir))
    (temp_dir / ".claude").mkdir()
    return temp_dir


def _wire(home, command, matcher="Bash"):
    settings = {"hooks": {"PreToolUse": [{"matcher": matcher, "hooks": [{"type": "command", "command": command}]}]}}
    (home / ".claude" / "settings.json").write_text(json.dumps(settings))


def _stub_hook(home, body):
    script = home / "gh-api-write-guard.py"
    script.write_text(body)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return f"{sys.executable} {script}"


def _write_install(home, **overrides):
    values = {key: "x" for key in GUARD_INSTALL_KEYS}
    values["ask_repository"] = "my-org/my-asks"
    values.update(overrides)
    target = home / ".config" / "gh-api-write-guard"
    target.mkdir(parents=True)
    (target / "install.json").write_text(json.dumps({k: v for k, v in values.items() if v is not None}))


def test_no_settings_file_is_not_an_issue(home):
    (home / ".claude").rmdir()
    assert _check_gh_api_write_guard() == []


def test_settings_without_the_hook_is_not_an_issue(home):
    _wire(home, "echo other-hook")
    assert _check_gh_api_write_guard() == []


def test_command_that_only_mentions_the_name_is_not_wiring(home):
    _wire(home, "/bin/echo gh-api-write-guard")
    assert _check_gh_api_write_guard() == []


def test_hook_on_another_matcher_is_not_wiring(home):
    _wire(home, _stub_hook(home, VERSION_STUB), matcher="Read")
    assert _check_gh_api_write_guard() == []


def test_matcher_that_is_not_bash_is_not_wiring(home):
    _wire(home, _stub_hook(home, VERSION_STUB), matcher="^NotBash$")
    assert _check_gh_api_write_guard() == []


def test_matcher_listing_bash_among_others_is_wiring(home, capsys):
    _wire(home, _stub_hook(home, VERSION_STUB), matcher="Edit|Bash")
    assert _check_gh_api_write_guard() == []
    assert "hook version 9.8.7" in capsys.readouterr().out


@pytest.mark.parametrize(
    "template",
    ["{py} '$HOME/gh-api-write-guard.py'", "{py} $HOME/gh-api-write-guard.py; true", "{py} \"$HOME/gh-api-write-guard.py\""],
)
def test_command_form_doctor_cannot_verify_is_an_issue_not_a_guess(home, template):
    (home / "gh-api-write-guard.py").write_text(VERSION_STUB)
    _wire(home, template.format(py=sys.executable))
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "cannot verify" in issues[0]


@pytest.mark.parametrize(
    "template",
    ["{py} ./gh-api-write-guard.py", "{py} hooks/gh-api-write-guard.py", "gh-api-write-guard.py", "./py {abs}"],
)
def test_relative_path_is_not_verifiable(home, template):
    (home / "gh-api-write-guard.py").write_text(VERSION_STUB)
    _wire(home, template.format(py=sys.executable, abs=home / "gh-api-write-guard.py"))
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "cannot verify" in issues[0]


def test_unset_home_variable_is_not_verifiable(home, monkeypatch):
    (home / "gh-api-write-guard.py").write_text(VERSION_STUB)
    _wire(home, f"{sys.executable} $HOME/gh-api-write-guard.py")
    monkeypatch.delenv("HOME")
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "cannot verify" in issues[0]


@pytest.mark.parametrize("matcher,timeout", [(["Bash"], 10), ("Bash", "10"), ("Bash", True)])
def test_settings_claude_code_would_reject_is_not_verifiable(home, matcher, timeout):
    command = _stub_hook(home, VERSION_STUB)
    hook = {"type": "command", "command": command, "timeout": timeout}
    settings = {"hooks": {"PreToolUse": [{"matcher": matcher, "hooks": [hook]}]}}
    (home / ".claude" / "settings.json").write_text(json.dumps(settings))
    issues = _check_gh_api_write_guard()
    assert any("cannot verify" in i for i in issues) and any("rejects" in i for i in issues)


def test_numeric_timeout_is_fine(home, capsys):
    command = _stub_hook(home, VERSION_STUB)
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command, "timeout": 10}]}]}}
    (home / ".claude" / "settings.json").write_text(json.dumps(settings))
    assert _check_gh_api_write_guard() == []
    assert "hook version 9.8.7" in capsys.readouterr().out


def test_deeply_nested_json_never_crashes_doctor(home, monkeypatch):
    # Older Pythons raise RecursionError on deep nesting; simulate it so every version covers the handler.
    def too_deep(*args, **kwargs):
        raise RecursionError

    (home / ".claude" / "settings.json").write_text("{}")
    monkeypatch.setattr(json, "loads", too_deep)
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "cannot read" in issues[0]


def test_async_hook_is_not_verifiable(home):
    command = _stub_hook(home, VERSION_STUB)
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command, "async": True}]}]}}
    (home / ".claude" / "settings.json").write_text(json.dumps(settings))
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "cannot verify" in issues[0]


def test_bare_interpreter_needs_an_absolute_path(home, monkeypatch, capsys):
    bin_dir = home / "bin"
    bin_dir.mkdir()
    (bin_dir / "python3").symlink_to(sys.executable)
    script = home / "gh-api-write-guard.py"
    script.write_text(VERSION_STUB)
    _wire(home, f"python3 {script}")
    monkeypatch.setenv("PATH", str(bin_dir))
    assert _check_gh_api_write_guard() == []
    assert "hook version 9.8.7" in capsys.readouterr().out
    for bad in (f"rel-bin{os.pathsep}{bin_dir}", f"{bin_dir}{os.pathsep}"):
        monkeypatch.setenv("PATH", bad)
        issues = _check_gh_api_write_guard()
        assert len(issues) == 1 and "cannot verify" in issues[0]
    monkeypatch.setenv("PATH", str(bin_dir))
    (bin_dir / "python3").unlink()
    (bin_dir / "fixture-python").symlink_to(sys.executable)
    _wire(home, f"fixture-python {script}")
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "cannot verify" in issues[0]


def test_account_home_with_an_unmapped_uid_falls_back(monkeypatch):
    import pwd

    def no_account(uid):
        raise KeyError(uid)

    monkeypatch.setattr(pwd, "getpwuid", no_account)
    assert doctor._account_home() == Path.home()


def test_account_home_without_a_user_database_falls_back(monkeypatch):
    monkeypatch.setitem(sys.modules, "pwd", None)
    assert doctor._account_home() == Path.home()


def test_reports_the_version_the_wired_command_prints(home, capsys):
    _wire(home, _stub_hook(home, VERSION_STUB))
    assert _check_gh_api_write_guard() == []
    assert "hook version 9.8.7" in capsys.readouterr().out


def test_home_variable_in_the_command_is_expanded(home, capsys):
    (home / "gh-api-write-guard.py").write_text(VERSION_STUB)
    _wire(home, f"{sys.executable} $HOME/gh-api-write-guard.py")
    assert _check_gh_api_write_guard() == []
    assert "hook version 9.8.7" in capsys.readouterr().out


def test_home_variable_with_a_space_in_home_is_not_verifiable(temp_dir, monkeypatch):
    spaced = temp_dir / "my home"
    (spaced / ".claude").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: spaced)
    monkeypatch.setattr(doctor, "_account_home", lambda: spaced)
    monkeypatch.setenv("HOME", str(spaced))
    (spaced / "gh-api-write-guard.py").write_text(VERSION_STUB)
    _wire(spaced, f"{sys.executable} $HOME/gh-api-write-guard.py")
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "cannot verify" in issues[0]


def test_settings_removed_after_the_first_read_does_not_crash(home, monkeypatch):
    _wire(home, _stub_hook(home, VERSION_STUB))
    real = Path.read_text
    calls = []

    def read_once(self, *a, **k):
        if self.name == "settings.json":
            calls.append(1)
            if len(calls) > 1:
                raise FileNotFoundError
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", read_once)
    assert _check_gh_api_write_guard() == []
    assert len(calls) == 1


def test_wired_command_that_fails_is_an_issue(home):
    _wire(home, _stub_hook(home, "import sys\nsys.exit(3)\n"))
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "did not report a version" in issues[0]


def test_non_version_output_is_an_issue_and_never_echoed(home, capsys):
    _wire(home, _stub_hook(home, f"print('{SENTINEL}')\n"))
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1
    assert SENTINEL not in capsys.readouterr().out + issues[0]


def test_invalid_utf8_output_is_an_issue_not_a_crash(home):
    _wire(home, _stub_hook(home, "import sys\nsys.stdout.buffer.write(b'\\xff\\xfe')\n"))
    assert len(_check_gh_api_write_guard()) == 1


def test_wired_command_that_cannot_run_is_an_issue(home):
    _wire(home, str(home / "missing" / "gh-api-write-guard.py"))
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "cannot run" in issues[0]


def test_timeout_is_an_issue_and_never_echoes_the_command(home, capsys, monkeypatch):
    import subprocess

    def hang(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 10)

    monkeypatch.setattr(subprocess, "run", hang)
    _wire(home, f"{sys.executable} {home}/gh-api-write-guard.py")
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "timed out" in issues[0]
    assert str(home) not in capsys.readouterr().out + issues[0]


def test_command_arguments_are_never_printed(home, capsys):
    _wire(home, _stub_hook(home, VERSION_STUB))
    _check_gh_api_write_guard()
    assert str(home) not in capsys.readouterr().out


def test_malformed_settings_is_an_issue(home):
    (home / ".claude" / "settings.json").write_text("{not json")
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "cannot read" in issues[0]


@pytest.mark.parametrize(
    "payload",
    ["[]", '"text"', '{"hooks": []}', '{"hooks": 1}', '{"hooks": {"PreToolUse": 1}}', '{"hooks": {"PreToolUse": [1, "x"]}}'],
)
def test_wrong_shaped_settings_never_crash_doctor(home, payload):
    (home / ".claude" / "settings.json").write_text(payload)
    assert _check_gh_api_write_guard() == []


def test_unparseable_command_naming_the_script_is_an_issue(home):
    _wire(home, "python3 'unclosed gh-api-write-guard.py")
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "cannot verify" in issues[0]


@pytest.mark.parametrize("separator", ["\n", "\t", "  ", "\r"])
def test_non_single_space_separator_is_an_issue(home, separator):
    stub = _stub_hook(home, VERSION_STUB).split(" ")
    _wire(home, separator.join(stub))
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "cannot verify" in issues[0]


def test_disable_all_hooks_is_an_issue(home):
    _wire(home, _stub_hook(home, VERSION_STUB))
    path = home / ".claude" / "settings.json"
    data = json.loads(path.read_text())
    data["disableAllHooks"] = True
    path.write_text(json.dumps(data))
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "disableAllHooks" in issues[0]


def test_settings_that_is_a_fifo_is_not_opened(home):
    os.mkfifo(home / ".claude" / "settings.json")
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "not a regular file" in issues[0]


def test_no_installation_file_means_create_off_and_no_issue(home, capsys):
    _wire(home, _stub_hook(home, VERSION_STUB))
    assert _check_gh_api_write_guard() == []
    assert "create is off" in capsys.readouterr().out


def test_incomplete_installation_file_names_the_missing_key(home):
    _wire(home, _stub_hook(home, VERSION_STUB))
    _write_install(home, authority_key=None)
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "authority_key" in issues[0]


def test_installation_values_must_have_the_guards_types_and_shape(home):
    _wire(home, _stub_hook(home, VERSION_STUB))
    _write_install(home, authority_key=True, ask_repository="not-a-repo-pair")
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1
    assert "authority_key" in issues[0] and "ask_repository" in issues[0]


@pytest.mark.parametrize(
    "override",
    [{"owner": "my org"}, {"ask_repository": "my-org/my?asks"}, {"doppler_project": "-bad"}, {"authority_key": "a b"}, {"gh_path": "gh"}],
)
def test_values_the_guard_would_refuse_are_issues(home, override):
    _wire(home, _stub_hook(home, VERSION_STUB))
    _write_install(home, **override)
    assert len(_check_gh_api_write_guard()) == 1


def test_installation_file_that_is_not_an_object_is_an_issue(home):
    _wire(home, _stub_hook(home, VERSION_STUB))
    target = home / ".config" / "gh-api-write-guard"
    target.mkdir(parents=True)
    (target / "install.json").write_text("[1]")
    assert len(_check_gh_api_write_guard()) == 1


def test_installation_file_that_is_a_fifo_is_not_opened(home):
    _wire(home, _stub_hook(home, VERSION_STUB))
    target = home / ".config" / "gh-api-write-guard"
    target.mkdir(parents=True)
    os.mkfifo(target / "install.json")
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "regular file" in issues[0]


def test_complete_installation_file_passes(home, capsys):
    _wire(home, _stub_hook(home, VERSION_STUB))
    _write_install(home)
    assert _check_gh_api_write_guard() == []
    assert "all five values" in capsys.readouterr().out


def test_shipped_guard_surfaces_stay_generic():
    """Plan item 12: doctor code and the hook docs carry no maintainer, org or cop vocabulary."""
    root = Path(__file__).resolve().parent.parent
    text = (root / "aec/commands/doctor.py").read_text() + (root / "docs/users/hand-installed-user-hooks.md").read_text()
    banned = r"traffic cop|ack[- ]log|program cop|platform[- ]ops|bernier|nevar|\bmatt\b"
    assert re.search(banned, text, re.IGNORECASE) is None


@pytest.mark.parametrize("timeout", [0, -1, 1e400])
def test_timeout_claude_code_rejects_is_not_verifiable(home, timeout):
    command = _stub_hook(home, VERSION_STUB)
    hook = {"type": "command", "command": command, "timeout": timeout}
    (home / ".claude" / "settings.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [hook]}]}}).replace("Infinity", "1e400")
    )
    issues = _check_gh_api_write_guard()
    assert any("cannot verify" in i for i in issues) and any("rejects" in i for i in issues)


@pytest.mark.parametrize(
    "extra",
    [
        {"hooks": {"PreToolUse": [{"matcher": "Read", "hooks": [{"type": "command", "command": "/bin/true", "timeout": "bad"}]}]}},
        {"disableAllHooks": "false"},
    ],
)
def test_invalid_sibling_setting_unloads_the_guard_so_it_is_an_issue(home, extra):
    command = _stub_hook(home, VERSION_STUB)
    guard = {"matcher": "Bash", "hooks": [{"type": "command", "command": command, "timeout": 10}]}
    settings = {"hooks": {"PreToolUse": [guard]}}
    if "hooks" in extra:
        settings["hooks"]["PreToolUse"] += extra["hooks"]["PreToolUse"]
    else:
        settings.update(extra)
    (home / ".claude" / "settings.json").write_text(json.dumps(settings))
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "rejects" in issues[0]


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="needs a non-root POSIX user")
def test_inaccessible_install_directory_is_an_issue_not_a_crash(home):
    command = _stub_hook(home, VERSION_STUB)
    _wire(home, command)
    config = home / ".config"
    config.mkdir()
    config.chmod(0)
    try:
        issues = _check_gh_api_write_guard()
    finally:
        config.chmod(0o700)
    assert len(issues) == 1 and "cannot be accessed" in issues[0]


def _guard_with_sibling(home, sibling_entry=None, hooks_extra=None):
    command = _stub_hook(home, VERSION_STUB)
    guard = {"matcher": "Bash", "hooks": [{"type": "command", "command": command, "timeout": 10}]}
    settings = {"hooks": {"PreToolUse": [guard] + ([sibling_entry] if sibling_entry else [])}}
    settings["hooks"].update(hooks_extra or {})
    (home / ".claude" / "settings.json").write_text(json.dumps(settings))


def test_huge_integer_timeout_never_crashes_doctor(home):
    command = _stub_hook(home, VERSION_STUB)
    raw = '{"hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[{"type":"command","command":%s,"timeout":1%s}]}]}}'
    (home / ".claude" / "settings.json").write_text(raw % (json.dumps(command), "0" * 309))
    issues = _check_gh_api_write_guard()
    assert any("cannot verify" in i for i in issues)


def test_non_boolean_async_in_a_sibling_unloads_the_guard(home):
    _guard_with_sibling(home, {"matcher": "Read", "hooks": [{"type": "command", "command": "/bin/true", "async": "true"}]})
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "rejects" in issues[0]


def test_unknown_event_is_skipped_by_claude_code_so_not_an_issue(home):
    _guard_with_sibling(home, hooks_extra={"MadeUpEvent": 42})
    assert _check_gh_api_write_guard() == []


def test_success_says_the_rest_of_settings_is_not_checked(home, capsys):
    _wire(home, _stub_hook(home, VERSION_STUB))
    assert _check_gh_api_write_guard() == []
    assert "claude doctor" in capsys.readouterr().out
