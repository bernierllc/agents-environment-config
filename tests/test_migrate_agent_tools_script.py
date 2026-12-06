"""scripts/migrate-to-agent-tools.sh: only the exact Claude links AEC wrote are removed, and reruns succeed."""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "migrate-to-agent-tools.sh"
REPO = SCRIPT.parent.parent

pytestmark = pytest.mark.skipif(os.name == "nt", reason="bash script")


def _run(home: Path, answer: str = "y\n") -> subprocess.CompletedProcess:
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    return subprocess.run(["bash", str(SCRIPT)], input=answer, env=env, capture_output=True, text=True)


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / ".claude" / "agents").mkdir(parents=True)
    (home / ".claude" / "skills").mkdir(parents=True)
    return home


def test_removes_exact_links_and_keeps_alias_across_reruns(tmp_path: Path):
    home = _home(tmp_path)
    exact = home / ".claude" / "skills" / "agents-environment-config"
    exact.symlink_to(REPO / ".claude" / "skills")
    private = tmp_path / "my-agents"
    private.mkdir()
    alias = home / ".claude" / "agents" / "agents-environment-config"
    alias.symlink_to(private)

    first = _run(home)
    assert first.returncode == 0, first.stdout + first.stderr
    assert not os.path.lexists(exact)
    assert os.readlink(alias) == str(private)
    assert "Left alone: Claude agents" in first.stdout

    second = _run(home)  # marker now exists; the Claude skills link is absent
    assert second.returncode == 0, second.stdout + second.stderr
    assert os.readlink(alias) == str(private)


@pytest.mark.parametrize("kind", ["agents", "skills"])
def test_target_with_trailing_newline_is_not_aecs(tmp_path: Path, kind: str):
    """$(readlink) would strip the newline and match AEC's target; the link must stay."""
    home = _home(tmp_path)
    link = home / ".claude" / kind / "agents-environment-config"
    target = str(REPO / ".claude" / kind) + "\n"
    link.symlink_to(target)

    result = _run(home)
    assert result.returncode == 0, result.stdout + result.stderr
    assert os.readlink(link) == target


def test_rerun_with_nothing_to_record_advertises_no_rollback(tmp_path: Path):
    home = _home(tmp_path)
    (home / ".claude" / "skills" / "agents-environment-config").symlink_to(REPO / ".claude" / "skills")

    first = _run(home)
    assert first.returncode == 0, first.stdout + first.stderr
    assert "rollback-agent-tools.sh" in first.stdout
    second = _run(home)  # may land in the same second, so the same backup directory name
    assert second.returncode == 0, second.stdout + second.stderr
    assert "rollback-agent-tools.sh" not in second.stdout
    assert "nothing to roll back" in second.stdout
    assert str(home / ".agent-tools-backup-") not in second.stdout  # no banner naming a backup that is never made


@pytest.mark.parametrize("script", ["setup.sh", "setup-agent-tools.sh"])
def test_claude_summary_line_prints_literally(script):
    """The summary line runs as shell: backticks in it would execute, not print."""
    line = next(l.strip() for l in (REPO / "scripts" / script).read_text().splitlines()
                if "~/.claude/agents/, ~/.claude/skills/:" in l and l.strip().startswith("echo"))
    out = subprocess.run(["bash", "-c", line], capture_output=True, text=True)
    assert out.returncode == 0 and out.stderr == ""
    assert "aec install agent <name> -g or aec install skill <name> -g" in out.stdout


SETUP = SCRIPT.parent / "setup-agent-tools.sh"


def test_setup_removes_exact_catalog_links_and_keeps_foreign_across_reruns(tmp_path: Path):
    """setup.sh hands an existing install to setup-agent-tools.sh, so it must clean the legacy links too."""
    home = _home(tmp_path)
    tools = home / ".agent-tools"
    agents = home / ".claude" / "agents" / "agents-environment-config"
    agents.symlink_to(tools / "agents" / "agents-environment-config")  # the ~/.agent-tools spelling
    skills = home / ".claude" / "skills" / "agents-environment-config"
    skills.symlink_to(REPO / ".claude" / "skills")  # the direct-to-repo spelling
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}

    for _ in range(2):
        result = subprocess.run(["bash", str(SETUP)], input="", env=env, capture_output=True, text=True)
        assert result.returncode == 0, result.stdout + result.stderr
        assert not os.path.lexists(agents) and not os.path.lexists(skills)

    private = tmp_path / "my-agents"
    private.mkdir()
    agents.symlink_to(private)
    result = subprocess.run(["bash", str(SETUP)], input="", env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert os.readlink(agents) == str(private)
    assert "Left alone" in result.stdout


ROLLBACK = SCRIPT.parent / "rollback-agent-tools.sh"


def test_rollback_restores_only_what_migration_changed(tmp_path: Path):
    """A private Claude link migration left alone survives rollback with its raw target; the exact link comes back."""
    home = _home(tmp_path)
    private_target = str(tmp_path / "my-agents") + "\n"  # a name ending in a newline does not survive a manifest line
    os.mkdir(private_target)
    private = home / ".claude" / "agents" / "agents-environment-config"
    private.symlink_to(private_target)
    exact = home / ".claude" / "skills" / "agents-environment-config"
    exact.symlink_to(REPO / ".claude" / "skills")

    migrated = _run(home)
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    backups = list(home.glob(".agent-tools-backup-*"))
    assert len(backups) == 1
    assert str(private) not in (backups[0] / "symlinks.txt").read_text()

    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    rolled = subprocess.run(["bash", str(ROLLBACK), str(backups[0])], input="y\n", env=env, capture_output=True, text=True)
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    assert os.readlink(private) == private_target
    assert os.readlink(exact) == str(REPO / ".claude" / "skills")


def _migrate_then_rollback(home: Path) -> subprocess.CompletedProcess:
    backups = list(home.glob(".agent-tools-backup-*"))
    assert len(backups) == 1
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    return subprocess.run(["bash", str(ROLLBACK), str(backups[0])], input="y\n", env=env, capture_output=True, text=True)


def test_rollback_keeps_a_claude_link_made_after_migration(tmp_path: Path):
    """A link made in the vacated slot after migration, even with an older migration's exact target, survives rollback."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(REPO / ".claude" / "agents")
    migrated = _run(home)
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    assert not os.path.lexists(slot)
    new_target = str(home / ".agent-tools" / "agents" / "agents-environment-config")
    slot.symlink_to(new_target)

    rolled = _migrate_then_rollback(home)
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    assert os.readlink(slot) == new_target
    assert os.path.exists(slot)


def test_rollback_keeps_agent_tools_for_a_preserved_link(tmp_path: Path):
    """A relative Claude link through ~/.agent-tools that migration left in place still resolves after rollback."""
    home = _home(tmp_path)
    agents = home / ".claude" / "agents" / "agents-environment-config"
    agents.symlink_to("../../.agent-tools/agents/agents-environment-config")
    (home / ".claude" / "skills" / "agents-environment-config").symlink_to(REPO / ".claude" / "skills")
    migrated = _run(home)
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    assert os.path.exists(agents)

    rolled = _migrate_then_rollback(home)
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    assert os.readlink(agents) == "../../.agent-tools/agents/agents-environment-config"
    assert os.path.exists(agents), "preserved link must still resolve"


def test_migration_summary_describes_claude_removal(tmp_path: Path):
    """With no Cursor directory the summary names the Claude removal and per-item installs, not the retired layout."""
    home = _home(tmp_path)
    (home / ".claude" / "agents" / "agents-environment-config").symlink_to(REPO / ".claude" / "agents")
    migrated = _run(home)
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    assert "Updated agent-specific symlinks" not in migrated.stdout
    assert "aec install agent <name> -g" in migrated.stdout
