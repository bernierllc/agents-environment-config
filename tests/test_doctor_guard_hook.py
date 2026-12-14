"""aec doctor reports the version the hand-wired gh-api-write-guard command itself prints."""

import json
import stat
import sys
from pathlib import Path

import pytest

from aec.commands.doctor import GUARD_INSTALL_KEYS, _check_gh_api_write_guard


@pytest.fixture
def home(temp_dir, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: temp_dir)
    (temp_dir / ".claude").mkdir()
    return temp_dir


def _wire(home, command):
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]}}
    (home / ".claude" / "settings.json").write_text(json.dumps(settings))


def _stub_hook(home, body):
    script = home / "gh-api-write-guard.py"
    script.write_text(body)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return f"{sys.executable} {script}"


def _write_install(home, **overrides):
    values = {key: "x" for key in GUARD_INSTALL_KEYS}
    values.update(overrides)
    target = home / ".config" / "gh-api-write-guard"
    target.mkdir(parents=True)
    (target / "install.json").write_text(json.dumps({k: v for k, v in values.items() if v is not None}))


VERSION_STUB = "import sys\nprint('9.8.7' if sys.argv[1:] == ['--version'] else 'blocked')\n"


def test_no_settings_file_is_not_an_issue(home):
    (home / ".claude").rmdir()
    assert _check_gh_api_write_guard() == []


def test_settings_without_the_hook_is_not_an_issue(home):
    _wire(home, "echo other-hook")
    assert _check_gh_api_write_guard() == []


def test_reports_the_version_the_wired_command_prints(home, capsys):
    _wire(home, _stub_hook(home, VERSION_STUB))
    assert _check_gh_api_write_guard() == []
    assert "hook version 9.8.7" in capsys.readouterr().out


def test_wired_command_that_fails_is_an_issue(home):
    _wire(home, _stub_hook(home, "import sys\nsys.exit(3)\n"))
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "did not report a version" in issues[0]


def test_wired_command_that_cannot_run_is_an_issue(home):
    _wire(home, str(home / "missing" / "gh-api-write-guard.py"))
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "cannot run" in issues[0]


def test_malformed_settings_is_an_issue(home):
    (home / ".claude" / "settings.json").write_text("{not json")
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "cannot read" in issues[0]


def test_no_installation_file_means_create_off_and_no_issue(home, capsys):
    _wire(home, _stub_hook(home, VERSION_STUB))
    assert _check_gh_api_write_guard() == []
    assert "create is off" in capsys.readouterr().out


def test_incomplete_installation_file_names_the_missing_key(home):
    _wire(home, _stub_hook(home, VERSION_STUB))
    _write_install(home, authority_key=None)
    issues = _check_gh_api_write_guard()
    assert len(issues) == 1 and "authority_key" in issues[0]


def test_complete_installation_file_passes(home, capsys):
    _wire(home, _stub_hook(home, VERSION_STUB))
    _write_install(home)
    assert _check_gh_api_write_guard() == []
    assert "all five values" in capsys.readouterr().out


def test_shipped_guard_surfaces_stay_generic():
    """Plan item 12: doctor code and the hook docs carry no maintainer, org or cop vocabulary."""
    import re

    root = Path(__file__).resolve().parent.parent
    text = (root / "aec/commands/doctor.py").read_text() + (root / "docs/users/hand-installed-user-hooks.md").read_text()
    banned = r"traffic cop|ack[- ]log|program cop|platform[- ]ops|bernier|nevar|mattbernier"
    assert re.search(banned, text, re.IGNORECASE) is None
