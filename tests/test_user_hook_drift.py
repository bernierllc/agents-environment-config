"""`aec hooks verify --user`: user-global hooks against shipped guards, in a temp HOME."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aec.cli import app
from aec.lib.hooks import user_drift
from aec.lib.hooks.drift import Drift
from aec.lib.hooks.user_drift import shipped_guards, verify_user_hooks
from aec.lib.sources import get_source_dirs


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _wire(home: Path, *commands: str, settings: str = ".claude/settings.json") -> None:
    hooks = [{"matcher": "Bash", "hooks": [{"type": "command", "command": c}]} for c in commands]
    _write(home / settings, json.dumps({"hooks": {"PreToolUse": hooks}}))


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setenv("HOME", str(path))
    monkeypatch.setenv("USERPROFILE", str(path))
    return path


@pytest.fixture
def skills(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "skills"
    monkeypatch.setattr(user_drift, "_SHIPPED_HOOKS", {
        "alpha": ("alpha-guard.py",), "pair": ("pair-guard.py", "pair_helper_guard.py"),
    })
    _write(root / "alpha" / "SKILL.md", "---\nversion: 2.0.0\n---\n")
    _write(root / "alpha" / "scripts" / "alpha-guard.py", "HOOK_VERSION = '2.0.0'\n")
    _write(root / "pair" / "scripts" / "pair-guard.py", "a\n")
    _write(root / "pair" / "scripts" / "pair_helper_guard.py", "b\n")
    return root


def _statuses(home, skills):
    return {h.path.name if h.path else "inline": h.status for h in verify_user_hooks(home, skills)}


@pytest.mark.parametrize("installed,expected", [
    ("HOOK_VERSION = '2.0.0'\n", Drift.OK),
    ("HOOK_VERSION = '2.0.0'\r\n", Drift.OK),
    ("HOOK_VERSION = '1.9.0'\n", Drift.OUTDATED),
    ("HOOK_VERSION = '2.0.0'\nimport sys\n", Drift.MODIFIED),
    ("HOOK_VERSION = '3.0.0'\n", Drift.MODIFIED),
    ("print()\n", Drift.MODIFIED),
    (None, Drift.MISSING),
])
def test_referenced_guard_is_classified(home, skills, installed, expected):
    if installed is not None:
        path = home / ".claude" / "hooks" / "alpha-guard.py"
        path.parent.mkdir(parents=True)
        path.write_bytes(installed.encode())
    _wire(home, "python3 ~/.claude/hooks/alpha-guard.py")

    assert _statuses(home, skills) == {"alpha-guard.py": expected}


@pytest.mark.parametrize("command", [
    "python3 $HOME/.claude/hooks/alpha-guard.py",
    'python3 "${HOME}/.claude/hooks/alpha-guard.py"',
    "test -d /tmp && python3 ~/.claude/hooks/alpha-guard.py; exit $?",
])
def test_command_spellings_resolve(home, skills, command):
    _wire(home, command)
    assert _statuses(home, skills) == {"alpha-guard.py": Drift.MISSING}


def test_run_script_reference_checks_the_installed_skill_copy(home, skills):
    _write(home / ".claude/skills/alpha/SKILL.md", "---\nversion: 1.0.0\n---\n")
    _write(home / ".claude/skills/alpha/scripts/alpha-guard.py", "HOOK_VERSION = '1.0.0'\n")
    _wire(home, "aec run-script skill:alpha alpha-guard.py")

    [hook] = verify_user_hooks(home, skills)

    assert (hook.status, hook.version, hook.source_version) == (Drift.OUTDATED, "1.0.0", "2.0.0")
    assert len(hook.sha256) == 64


def test_extra_unmanaged_project_and_inline_hooks(home, skills):
    _write(home / ".claude/hooks/alpha-guard.py", "HOOK_VERSION = '2.0.0'\n")
    _write(home / ".claude/hooks/mine.sh", "echo\n")
    _wire(home, "~/.claude/hooks/mine.sh", "echo hello",
          "python3 $CLAUDE_PROJECT_DIR/.claude/hooks/repo.py")

    hooks = verify_user_hooks(home, skills)

    assert [(h.path.name if h.path else None, h.status) for h in hooks] == [
        ("mine.sh", Drift.UNMANAGED),
        (None, Drift.UNMANAGED),
        (None, Drift.UNMANAGED),
        ("alpha-guard.py", Drift.EXTRA),
    ]


def test_missing_sibling_guard_is_reported(home, skills):
    _write(home / ".claude/hooks/pair-guard.py", "a\n")
    _wire(home, "python3 ~/.claude/hooks/pair-guard.py")

    assert _statuses(home, skills) == {
        "pair-guard.py": Drift.OK, "pair_helper_guard.py": Drift.MISSING,
    }


def test_gemini_settings_are_read(home, skills):
    _wire(home, "python3 ~/x/alpha-guard.py", settings=".gemini/settings.json")
    assert _statuses(home, skills) == {"alpha-guard.py": Drift.MISSING}


def _cursor(home: Path, *commands: str) -> None:
    entries = [{"command": c} for c in commands]
    _write(home / ".cursor/hooks.json",
           json.dumps({"version": 1, "hooks": {"beforeShellExecution": entries}}))


@pytest.mark.parametrize("command", ["./hooks/alpha-guard.py", "python3 hooks/alpha-guard.py"])
@pytest.mark.parametrize("installed,expected", [
    ("HOOK_VERSION = '2.0.0'\n", Drift.OK),
    ("HOOK_VERSION = '2.0.0'\nimport sys\n", Drift.MODIFIED),
])
def test_cursor_relative_paths_resolve_against_its_config_dir(home, skills, command,
                                                              installed, expected):
    _write(home / ".cursor/hooks/alpha-guard.py", installed)
    _cursor(home, command)
    assert [(h.path.name, h.status) for h in verify_user_hooks(home, skills)] == [
        ("alpha-guard.py", expected)
    ]


def test_cursor_run_script_name_is_not_a_relative_path(home, skills):
    _cursor(home, "aec run-script skill:alpha alpha-guard.py")
    assert [h.path for h in verify_user_hooks(home, skills)] == [
        home / ".claude/skills/alpha/scripts/alpha-guard.py"
    ]


def test_claude_local_settings_are_read(home, skills):
    _write(home / ".claude/settings.json", "{}")
    _wire(home, "python3 ~/.claude/hooks/alpha-guard.py", settings=".claude/settings.local.json")

    [hook] = verify_user_hooks(home, skills)

    assert hook.status is Drift.MISSING and "settings.local.json" in hook.detail


@pytest.mark.parametrize("flag_file", [".claude/settings.json", ".claude/settings.local.json"])
def test_disable_all_hooks_is_reported(home, skills, flag_file):
    _write(home / ".claude/hooks/alpha-guard.py", "HOOK_VERSION = '2.0.0'\n")
    _wire(home, "python3 ~/.claude/hooks/alpha-guard.py")
    path = home / flag_file
    data = json.loads(path.read_text()) if path.exists() else {}
    _write(path, json.dumps({**data, "disableAllHooks": True}))

    _assert_error(home, skills)


def test_unreadable_inputs_are_errors_not_passes(home, skills, tmp_path):
    _write(home / ".claude/settings.json", "{not json")
    _wire(home, "python3 'unclosed", settings=".gemini/settings.json")

    hooks = verify_user_hooks(home, skills)

    assert [h.status for h in hooks] == [Drift.ERROR, Drift.ERROR]
    assert verify_user_hooks(home, tmp_path / "nothing")[-1].status is Drift.ERROR


def _assert_error(home, skills):
    assert Drift.ERROR in [h.status for h in verify_user_hooks(home, skills)]
    result = CliRunner().invoke(app, ["hooks", "verify", "--user"])
    assert result.exit_code == 1 and "ERROR" in result.output, result.output


@pytest.mark.parametrize("text", [
    "[]",
    '"x"',
    '{"hooks": null}',
    '{"hooks": "python3 x.py"}',
    '{"hooks": {"PreToolUse": "python3 x.py"}}',
    '{"hooks": {"PreToolUse": ["python3 x.py"]}}',
    '{"hooks": {"PreToolUse": [{"hooks": null}]}}',
    '{"hooks": {"PreToolUse": [{"hooks": [{"command": ["python3", "x.py"]}]}]}}',
    '{"hooks":' + '{"a":' * 100000 + "1" + "}" * 100001,
], ids=["list-root", "string-root", "null", "string", "event-string", "entry-string",
        "nested-null", "list-command", "deep-nesting"])
def test_malformed_settings_are_errors(home, skills, text):
    _write(home / ".claude/settings.json", text)
    _assert_error(home, skills)


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs POSIX non-root")
@pytest.mark.parametrize("locked", [".claude", ".claude/hooks"])
def test_unsearchable_directory_is_an_error(home, skills, locked):
    _write(home / ".claude/settings.json", "{}")
    (home / ".claude/hooks").mkdir()
    (home / locked).chmod(0)
    try:
        _assert_error(home, skills)
    finally:
        (home / locked).chmod(0o755)


@pytest.mark.parametrize("link", [".claude/settings.json", ".claude", ".claude/hooks"])
def test_dangling_link_is_an_error(home, skills, link):
    path = home / link
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(home / "gone")
    _assert_error(home, skills)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
@pytest.mark.parametrize("fifo", [".claude/settings.json", ".claude/hooks/alpha-guard.py"])
def test_fifo_is_refused_not_read(home, skills, fifo):
    _wire(home, "python3 ~/.claude/hooks/alpha-guard.py")
    path = home / fifo
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    os.mkfifo(path)
    _assert_error(home, skills)


def test_shipped_hook_list_matches_the_catalog():
    skills_dir = get_source_dirs()["skills"]
    listed = shipped_guards(skills_dir)
    assert len(listed) == sum(map(len, user_drift._SHIPPED_HOOKS.values()))
    # A new guard script has to be listed.
    assert {p.name for p in skills_dir.glob("*/scripts/*guard*.py")} <= set(listed)


def test_every_file_a_shipped_hook_names_is_listed():
    # Named in the source but not loaded when the hook runs.
    not_loaded = {"lint-review-body.py", "doctor-review-gate.py", "install-workflow.py",
                  "refresh-review-gate.py", "reply-close.py", "railway-backup.py"}
    listed = shipped_guards(get_source_dirs()["skills"])
    for name, source in listed.items():
        named = set(re.findall(r"""["']([\w-]+\.py)["']""", source.read_text(encoding="utf-8")))
        siblings = {n for n in named if (source.parent / n).is_file()}
        assert siblings - set(listed) - not_loaded == set(), name


def _install(home: Path, skill: str, *names: str) -> None:
    listed = shipped_guards(get_source_dirs()["skills"])
    for name in names:
        _write(home / ".claude/hooks" / name, listed[name].read_text(encoding="utf-8"))


@pytest.mark.parametrize("skill", ["pr-merge-flow", "review-gate"])
def test_lone_guard_reports_each_missing_companion(home, skill):
    guard, *companions = user_drift._SHIPPED_HOOKS[skill]
    _install(home, skill, guard)
    _wire(home, f"python3 ~/.claude/hooks/{guard}")

    assert _statuses(home, get_source_dirs()["skills"]) == {
        guard: Drift.OK, **{name: Drift.MISSING for name in companions},
    }


@pytest.mark.parametrize("guard,expected", [("merge-guard.py", Drift.OK),
                                            ("pr-guard.py", Drift.MISSING)])
def test_symlinked_guard_looks_where_it_loads_from(home, guard, expected):
    skills_dir = get_source_dirs()["skills"]
    link = home / ".claude/hooks" / guard
    link.parent.mkdir(parents=True)
    link.symlink_to(shipped_guards(skills_dir)[guard])
    _wire(home, f"python3 ~/.claude/hooks/{guard}")

    statuses = [h.status for h in verify_user_hooks(home, skills_dir)]

    assert statuses[0] is Drift.OK and set(statuses[1:]) == {expected}


def test_listed_file_missing_from_catalog_is_an_error(home, skills):
    (skills / "pair/scripts/pair_helper_guard.py").unlink()
    _write(home / ".claude/settings.json", "{}")

    [hook] = verify_user_hooks(home, skills)

    assert hook.status is Drift.ERROR and hook.path.name == "pair_helper_guard.py"


@pytest.mark.parametrize("value", ["true", "false", None, 1])
def test_non_boolean_disable_all_hooks_is_an_error(home, skills, value):
    hooks = {"PreToolUse": [{"hooks": [{"command": "echo hi"}]}]}
    _write(home / ".claude/settings.json",
           json.dumps({"hooks": hooks, "disableAllHooks": value}))
    _assert_error(home, skills)


@pytest.mark.parametrize("file_link", [False, True])
def test_merge_guard_under_a_linked_home_is_listed_once(home, tmp_path, file_link):
    skills_dir = get_source_dirs()["skills"]
    names = user_drift._SHIPPED_HOOKS["review-gate"]
    _install(home, "review-gate", *names)
    if file_link:
        guard = home / ".claude/hooks/merge-guard.py"
        guard.unlink()
        guard.symlink_to(shipped_guards(skills_dir)["merge-guard.py"])
    alias = tmp_path / "alias"
    alias.symlink_to(home, target_is_directory=True)
    _wire(home, "python3 ~/.claude/hooks/merge-guard.py")

    hooks = verify_user_hooks(alias, skills_dir)

    assert sorted(h.path.name for h in hooks) == sorted(names)
    assert {h.status for h in hooks} == {Drift.OK}


def test_catalog_gap_is_reported_for_an_empty_home(home, skills):
    (skills / "pair/scripts/pair_helper_guard.py").unlink()

    [hook] = verify_user_hooks(home, skills)

    assert hook.status is Drift.ERROR and hook.path.name == "pair_helper_guard.py"


def test_non_boolean_disable_all_hooks_without_hooks_is_an_error(home, skills):
    _write(home / ".claude/settings.json", json.dumps({"disableAllHooks": "true"}))
    _assert_error(home, skills)


def test_relative_claude_path_is_unmanaged_and_extra(home, skills):
    _write(home / ".claude/hooks/alpha-guard.py", "HOOK_VERSION = '2.0.0'\n")
    _wire(home, "python3 .claude/hooks/alpha-guard.py")

    assert [h.status for h in verify_user_hooks(home, skills)] == [Drift.UNMANAGED, Drift.EXTRA]


@pytest.mark.parametrize("settings", [".claude/settings.json", ".cursor/hooks.json"])
def test_sh_c_wiring_is_extra_but_not_called_unwired(home, skills, settings):
    agent_dir = settings.split("/")[0]
    _write(home / agent_dir / "hooks/alpha-guard.py", "HOOK_VERSION = '2.0.0'\n")
    command = f"sh -c 'python3 ~/{agent_dir}/hooks/alpha-guard.py'"
    if agent_dir == ".cursor":
        _cursor(home, command)
    else:
        _wire(home, command)

    hooks = verify_user_hooks(home, skills)

    assert [h.status for h in hooks] == [Drift.UNMANAGED, Drift.EXTRA]
    assert hooks[1].detail.startswith("could not tell")


@pytest.mark.parametrize("args", [["doctor"], ["hooks", "verify", "--user"]])
def test_package_without_the_repo_reports_and_continues(home, tmp_path, args):
    package = tmp_path / "only-package"
    shutil.copytree(Path(user_drift.__file__).parents[2], package / "aec",
                    ignore=shutil.ignore_patterns("__pycache__"))

    result = subprocess.run(
        [sys.executable, "-m", "aec", *args], cwd=tmp_path, capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": str(package), "PYTHONDONTWRITEBYTECODE": "1"},
        stdin=subprocess.DEVNULL, timeout=120)

    output = result.stdout + result.stderr
    assert "Traceback" not in output, output
    assert "AEC repository not found" in output
    if args == ["doctor"]:
        assert output.index("Summary") > output.index("User-Global Hooks")
    else:
        assert result.returncode == 1


@pytest.mark.parametrize("command", [
    "python3 ~/.claude/hooks/not-alpha-guard.py",
    "echo alpha-guard.py.bak",
])
def test_similar_name_leaves_the_guard_plainly_unwired(home, skills, command):
    _write(home / ".claude/hooks/alpha-guard.py", "HOOK_VERSION = '2.0.0'\n")
    _wire(home, command)

    [extra] = [h for h in verify_user_hooks(home, skills) if h.status is Drift.EXTRA]

    assert extra.detail == "installed but not wired in settings"


def test_cli_reports_drift_without_writing_or_printing_commands(home):
    guard = _write(home / ".claude/hooks/gh-api-write-guard.py", "edited\n")
    _wire(home, "TOKEN=s3cret python3 ~/.claude/hooks/gh-api-write-guard.py")
    before = {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}

    result = CliRunner().invoke(app, ["hooks", "verify", "--user"])

    assert result.exit_code == 1, result.output
    assert "MODIFIED" in result.output and str(guard) in result.output
    assert "s3cret" not in result.output
    assert before == {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}


def test_cli_clean_home_exits_zero(home):
    result = CliRunner().invoke(app, ["hooks", "verify", "--user"])
    assert result.exit_code == 0, result.output


def test_cli_refuses_repair(home):
    assert CliRunner().invoke(app, ["hooks", "verify", "--user", "--repair"]).exit_code == 2


def test_doctor_reports_user_hook_drift(home, capsys):
    from aec.commands.doctor import run_doctor

    _wire(home, "python3 ~/.claude/hooks/gh-api-write-guard.py")

    passed, issues = run_doctor()

    assert not passed
    assert any("user-global hook" in issue for issue in issues), issues
