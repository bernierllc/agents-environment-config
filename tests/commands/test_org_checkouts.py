"""Per-checkout "behind its org" tracking: marker, status, check, apply scope, session start.

Real git remote, real ``~/.aec`` and real checkouts under ``tmp_path``. Nothing AEC owns is mocked.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

import aec.commands.org as org_cmd
from aec.cli import app
from aec.lib.org_config import checkouts
from aec.lib.preferences import get_pending_prompts, set_preference
from aec.lib.org_config.state import read_state
from tests.lib.org_config.test_git_source import commit_file
from tests.commands.test_org_git_refresh import (  # noqa: F401
    SOURCE,
    UNSIGNED,
    _enroll_unsigned,
    _push_unsigned,
    home,
    paths,
    remote,
)

runner = CliRunner()
FIXTURE = Path(__file__).parents[1] / "lib" / "org_config" / "fixtures" / "valid-minimal.yaml"


def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path.resolve()


def _apply(repo: Path, *args, org: str = "my-org"):
    result = runner.invoke(app, ["org", "apply", "--yes", "--org", org, "--repo", str(repo), *args])
    assert result.exit_code == 0, result.output
    return result


def _check(repo: Path, *args):
    return runner.invoke(app, ["org", "check", "--repo", str(repo), *args])


def _state(paths, root: Path) -> str:
    return checkouts.status(root, read_state(paths, "my-org"))


def _upstream_change(paths):
    assert org_cmd.refresh_remote_orgs(paths) == [("my-org", "pending review")]


@pytest.fixture
def two(remote, paths, tmp_path):
    """An enrolled org applied in two checkouts."""
    _enroll_unsigned(remote)
    one, other = _repo(tmp_path / "code" /"my-project"), _repo(tmp_path / "code" /"my-app")
    _apply(one)
    _apply(other)
    return one, other


def test_first_check_without_a_marker_says_no_recorded_check(remote, paths, tmp_path):
    _enroll_unsigned(remote)
    repo = _repo(tmp_path / "my-project")

    result = _check(repo, "--stale")

    assert "no recorded check" in result.output
    assert "STALE" not in result.output


def test_apply_records_the_marker_and_keeps_it_out_of_git(two):
    repo = two[0]
    marker = json.loads((repo / checkouts.MARKER).read_text())
    assert marker["my-org"]["applied_revision"].startswith("sha256:")
    ignored = [
        subprocess.run(["git", "-C", str(repo), "check-ignore", "-q", path]).returncode == 0
        for path in (".aec/org-applied.json", ".aec/.gitignore")
    ]
    assert ignored == [True, False]  # the ignore rule itself can be committed


def test_staged_change_makes_every_applied_checkout_stale(remote, paths, two):
    one, other = two
    plain = _check(one)
    _push_unsigned(remote, "2.0.0")
    _upstream_change(paths)

    assert [_state(paths, one), _state(paths, other)] == ["stale", "stale"]
    stale = _check(one, "--stale")
    assert stale.exit_code == org_cmd.EXIT_PENDING
    assert f"STALE org=my-org repo={one}" in stale.output and f"repo={other}" in stale.output
    status = runner.invoke(app, ["org", "status"])
    assert str(one) in status.output and str(other) in status.output
    assert "STALE" not in plain.output and "STALE" not in _check(one).output


def test_applying_one_checkout_leaves_the_other_stale(remote, paths, two):
    one, other = two
    _push_unsigned(remote, "2.0.0")
    _upstream_change(paths)

    result = _apply(one)

    assert [_state(paths, one), _state(paths, other)] == ["current", "stale"]
    assert "--all-repos" in result.output
    # Revision difference alone (nothing pending) is enough to flag it.
    assert read_state(paths, "my-org").pending is None
    assert _check(one, "--stale").exit_code == org_cmd.EXIT_PENDING


def test_all_repos_updates_recorded_checkouts_only(remote, paths, two, tmp_path):
    one, other = two
    unrecorded = _repo(tmp_path / "code" /"my-api")
    _push_unsigned(remote, "2.0.0")
    _upstream_change(paths)

    _apply(one, "--all-repos")

    assert [_state(paths, one), _state(paths, other)] == ["current", "current"]
    assert not (unrecorded / ".aec").exists()


def test_failed_checkout_stays_stale_and_a_retry_updates_it(remote, paths, two):
    one, other = two
    _push_unsigned(remote, "2.0.0")
    _upstream_change(paths)
    (other / ".aec").chmod(0o500)
    try:
        failed = runner.invoke(
            app, ["org", "apply", "--yes", "--org", "my-org", "--repo", str(one), "--all-repos"]
        )
        assert failed.exit_code == org_cmd.EXIT_VALIDATION, failed.output
        assert "could not record" in failed.output
        assert [_state(paths, one), _state(paths, other)] == ["current", "stale"]
    finally:
        (other / ".aec").chmod(0o700)

    _apply(one, "--all-repos")
    assert _state(paths, other) == "current"


def test_a_corrupt_marker_does_not_hide_the_other_checkouts(remote, paths, two):
    one, other = two
    _push_unsigned(remote, "2.0.0")
    _upstream_change(paths)
    (other / checkouts.MARKER).write_text("not json", encoding="utf-8")

    result = _check(one, "--stale")

    assert f"STALE org=my-org repo={one}" in result.output
    assert f"repo={other} unreadable" in result.output


def test_removed_checkout_is_reported_and_dropped(paths, two):
    one, other = two
    shutil.rmtree(other)

    result = _apply(one)

    assert "is gone; dropped" in result.output
    assert checkouts.recorded(paths, "my-org") == [one]


def test_two_orgs_only_update_their_own_checkouts(remote, paths, tmp_path):
    _enroll_unsigned(remote)
    mine, theirs = _repo(tmp_path / "my-project"), _repo(tmp_path / "my-app")
    enrolled = runner.invoke(app, ["org", "enroll", str(FIXTURE), "--allow-unsigned", "--yes"])
    assert enrolled.exit_code == 0, enrolled.output
    _apply(mine)
    _apply(theirs, org="minimal")
    _push_unsigned(remote, "2.0.0")
    _upstream_change(paths)

    _apply(mine, "--all-repos")

    assert "my-org" not in (theirs / checkouts.MARKER).read_text()
    assert checkouts.recorded(paths, "minimal") == [theirs]


def test_fetch_failure_is_an_error_and_not_stale(remote, paths, two):
    one = two[0]
    # The rewritten test URL points at the bare repo beside the work tree.
    [bare] = [p for p in remote.parent.iterdir() if p.name.endswith(".git")]
    shutil.rmtree(bare)
    [(_, outcome)] = org_cmd.refresh_remote_orgs(paths)
    assert outcome.startswith("verify_failed")

    result = _check(one, "--stale")

    assert result.exit_code == org_cmd.EXIT_PENDING
    assert "FAIL" in result.output and "STALE" not in result.output


def test_session_start_line_uses_local_state_only(remote, paths, two, monkeypatch):
    one = two[0]
    monkeypatch.chdir(one)
    assert runner.invoke(app, ["org", "check", "--session-start"]).output == ""
    _push_unsigned(remote, "2.0.0")
    _upstream_change(paths)
    shutil.rmtree(remote)  # no remote to reach

    result = runner.invoke(app, ["org", "check", "--session-start"])

    assert result.exit_code == 0
    assert result.output == "org my-org is behind here; run aec org apply --org my-org\n"


def test_apply_installs_the_session_start_hook_once(remote, paths, home, tmp_path):
    (home / ".claude").mkdir()
    _enroll_unsigned(remote)
    repo = _repo(tmp_path / "my-project")

    _apply(repo)
    _apply(repo)

    settings = (home / ".claude" / "settings.json").read_text()
    assert settings.count("aec org check --session-start") == 1


def test_managed_delivery_is_never_flagged_or_recorded(remote, paths, tmp_path):
    commit_file(remote, "org/my-org.yaml", UNSIGNED.format(version="1.0.0"))
    result = runner.invoke(
        app, ["org", "enroll", SOURCE, "--allow-unsigned", "--yes", "--delivery", "managed"]
    )
    assert result.exit_code == 0, result.output
    repo = _repo(tmp_path / "my-project")
    _apply(repo)
    _push_unsigned(remote, "2.0.0")
    _upstream_change(paths)

    assert not (repo / ".aec").exists()
    assert "STALE" not in _check(repo, "--stale").output


def test_unknown_delivery_is_rejected(remote, paths):
    commit_file(remote, "org/my-org.yaml", UNSIGNED.format(version="1.0.0"))
    result = runner.invoke(
        app, ["org", "enroll", SOURCE, "--allow-unsigned", "--yes", "--delivery", "mdm"]
    )
    assert result.exit_code == org_cmd.EXIT_VALIDATION
    assert read_state(paths, "my-org") is None


def test_discover_lists_candidates_and_linked_worktrees_and_writes_nothing(two, tmp_path):
    one = two[0]
    candidate = _repo(tmp_path / "code" /"my-api")
    git = ["git", "-C", str(candidate), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "init"], check=True)
    linked = candidate / ".worktrees" / "topic"
    subprocess.run([*git, "worktree", "add", "-q", str(linked)], check=True)

    plain, discovered = _check(one), _check(one, "--discover")

    assert f"CANDIDATE repo={candidate} org membership unknown" in discovered.output
    assert f"CANDIDATE repo={linked}" in discovered.output
    assert f"CANDIDATE repo={one}" not in discovered.output
    assert discovered.exit_code == plain.exit_code
    assert not (candidate / ".aec").exists()


@pytest.mark.parametrize("name", ["MY-ORG", " my-org", "my-org ", "my-*"])
def test_org_is_matched_exactly_and_approves_nothing_otherwise(remote, paths, two, name):
    _push_unsigned(remote, "2.0.0")
    _upstream_change(paths)

    result = runner.invoke(app, ["org", "apply", "--yes", "--org", name])

    assert result.exit_code == org_cmd.EXIT_VALIDATION, result.output
    assert read_state(paths, "my-org").pending["kind"] == "review"


def test_enroll_does_not_excuse_an_unknown_org(remote, paths):
    result = runner.invoke(
        app,
        ["org", "apply", "--enroll", str(FIXTURE), "--allow-unsigned", "--yes", "--org", "my-api"],
    )

    assert result.exit_code == org_cmd.EXIT_VALIDATION, result.output
    assert "not enrolled: my-api" in result.output


@pytest.mark.skipif(sys.platform == "win32", reason="needs a pseudo-terminal")
@pytest.mark.parametrize("flags, env", [(["--non-interactive"], {}), ([], {"AEC_NONINTERACTIVE": "1"})])
def test_non_interactive_on_a_terminal_still_needs_org(remote, paths, two, home, flags, env):
    import pty

    _push_unsigned(remote, "2.0.0")
    _upstream_change(paths)
    controller, terminal = pty.openpty()
    try:
        result = subprocess.run(
            [sys.executable, "-c", "from aec.cli import app; app()", *flags, "org", "apply", "--yes"],
            stdin=terminal, capture_output=True, text=True, timeout=60, cwd=two[0],
            env={**os.environ, "HOME": str(home), "PYTHONPATH": str(Path(__file__).parents[2]), **env},
        )
    finally:
        os.close(controller)
        os.close(terminal)

    assert result.returncode == org_cmd.EXIT_PENDING, result.stdout + result.stderr
    assert "left untouched" in result.stdout
    assert read_state(paths, "my-org").pending["kind"] == "review"


def test_managed_install_mode_enrolled_by_hand_is_still_flagged(remote, paths, tmp_path):
    def config(version):
        head, tail = UNSIGNED.format(version=version).rsplit("---", 1)
        return head + "install:\n  mode: managed\n---" + tail

    commit_file(remote, "org/my-org.yaml", config("1.0.0"))
    result = runner.invoke(app, ["org", "enroll", SOURCE, "--allow-unsigned", "--yes"])
    assert result.exit_code == 0, result.output
    repo = _repo(tmp_path / "my-project")
    _apply(repo)
    commit_file(remote, "org/my-org.yaml", config("2.0.0"))
    _upstream_change(paths)

    assert _state(paths, repo) == "stale"


def test_existing_aec_gitignore_gains_the_marker(remote, paths, tmp_path):
    _enroll_unsigned(remote)
    repo = _repo(tmp_path / "my-project")
    (repo / ".aec").mkdir()
    (repo / ".aec" / ".gitignore").write_text("cache/", encoding="utf-8")

    _apply(repo)
    _apply(repo)

    ignored = (repo / ".aec" / ".gitignore").read_text()
    assert ignored == "cache/\n" + checkouts.MARKER.name + "\n"


def test_one_unreadable_state_does_not_hide_the_other_orgs(remote, paths, two, monkeypatch):
    enrolled = runner.invoke(app, ["org", "enroll", str(FIXTURE), "--allow-unsigned", "--yes"])
    assert enrolled.exit_code == 0, enrolled.output
    _push_unsigned(remote, "2.0.0")
    _upstream_change(paths)
    # "minimal" sorts before "my-org", so its bad state is read first.
    (paths.orgs_dir / "minimal.state.json").write_text("not json", encoding="utf-8")
    monkeypatch.chdir(two[0])

    result = runner.invoke(app, ["org", "check", "--session-start"])

    assert result.exit_code == 0
    assert "org my-org is behind here" in result.output


def test_a_mistyped_org_leaves_the_enroll_uncommitted(paths):
    result = runner.invoke(
        app,
        ["org", "apply", "--enroll", str(FIXTURE), "--allow-unsigned", "--yes", "--org", "my-api"],
    )

    assert result.exit_code == org_cmd.EXIT_VALIDATION, result.output
    assert read_state(paths, "minimal") is None
    assert not paths.config_for("minimal").exists()


def test_switching_to_managed_delivery_removes_the_markers(remote, paths, two):
    result = runner.invoke(
        app, ["org", "enroll", SOURCE, "--allow-unsigned", "--yes", "--delivery", "managed"]
    )

    assert result.exit_code == 0, result.output
    assert [(repo / checkouts.MARKER).exists() for repo in two] == [False, False]
    assert checkouts.recorded(paths, "my-org") == []


def test_a_refused_apply_claims_nothing_and_stamps_nothing(remote, paths, two):
    _push_unsigned(remote, "2.0.0")
    _upstream_change(paths)
    before = read_state(paths, "my-org").last_applied_at

    result = runner.invoke(app, ["org", "apply", "--yes", "--repo", str(two[0])])

    assert result.exit_code == org_cmd.EXIT_PENDING, result.output
    assert "Nothing was applied" in result.output
    assert "Org policy applied" not in result.output
    assert read_state(paths, "my-org").last_applied_at == before


@pytest.mark.skipif(sys.platform == "win32", reason="needs a pseudo-terminal")
def test_yes_on_a_terminal_still_asks_the_repo_scope(remote, paths, two, home, monkeypatch):
    import pty

    _push_unsigned(remote, "2.0.0")
    _upstream_change(paths)
    # A terminal is asked about optional features first; answer them in the child's home.
    aec_home = home / ".agents-environment-config"
    monkeypatch.setattr("aec.lib.preferences.AEC_HOME", aec_home)
    monkeypatch.setattr("aec.lib.preferences.AEC_PREFERENCES", aec_home / "preferences.json")
    for name in get_pending_prompts():
        set_preference(name["key"], False)
    controller, terminal = pty.openpty()
    try:
        os.write(controller, b"all\n")
        result = subprocess.run(
            [sys.executable, "-c", "from aec.cli import app; app()",
             "org", "apply", "--yes", "--org", "my-org"],
            stdin=terminal, capture_output=True, text=True, timeout=60, cwd=two[0],
            env={**os.environ, "HOME": str(home), "PYTHONPATH": str(Path(__file__).parents[2])},
        )
    finally:
        os.close(controller)
        os.close(terminal)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Just this repo or all repos" in result.stdout
    assert [_state(paths, repo) for repo in two] == ["current", "current"]


def test_managed_switch_removes_the_marker_when_the_list_is_lost(remote, paths, two, monkeypatch):
    (paths.orgs_dir / "org-checkouts.json").unlink()
    monkeypatch.chdir(two[0])

    result = runner.invoke(
        app, ["org", "enroll", SOURCE, "--allow-unsigned", "--yes", "--delivery", "managed"]
    )

    assert result.exit_code == 0, result.output
    assert not (two[0] / checkouts.MARKER).exists()
    assert (two[1] / checkouts.MARKER).exists()  # known limit: unlisted, untracked, not current


def test_remove_clears_the_markers_and_the_list(paths, two):
    result = runner.invoke(app, ["org", "remove", "my-org", "--yes"])

    assert result.exit_code == 0, result.output
    assert [(repo / checkouts.MARKER).exists() for repo in two] == [False, False]
    assert "my-org" not in json.loads((paths.orgs_dir / "org-checkouts.json").read_text())


def test_install_with_org_config_records_the_repo(remote, paths, tmp_path, monkeypatch):
    commit_file(remote, "org/my-org.yaml", UNSIGNED.format(version="1.0.0"))
    repo = _repo(tmp_path / "my-project")
    monkeypatch.chdir(repo)

    result = runner.invoke(app, ["install", "--org-config", SOURCE, "--allow-unsigned", "--yes"])

    assert result.exit_code == 0, result.output
    assert _state(paths, repo) == "current"
    assert checkouts.recorded(paths, "my-org") == [repo]
