"""Tests for skills symlink cleanup during install."""

import os
from pathlib import Path

import pytest


class TestSymlinkCleanup:
    """Test legacy symlink removal."""

    def test_removes_aec_skills_symlink_from_claude(self, temp_dir: Path):
        claude_skills = temp_dir / ".claude" / "skills"
        claude_skills.mkdir(parents=True)
        agent_tools_skills = temp_dir / ".agent-tools" / "skills"
        agent_tools_skills.mkdir(parents=True)

        # Create the AEC symlink
        target = agent_tools_skills / "agents-environment-config"
        target.mkdir()
        link = claude_skills / "agents-environment-config"
        link.symlink_to(target)
        from aec.lib.managed_symlinks import record_symlink
        record_symlink(link, target)  # create_symlink records every link it makes

        from aec.commands.install import _cleanup_legacy_symlinks

        _cleanup_legacy_symlinks(
            claude_skills_dir=claude_skills,
            agent_tools_skills_dir=agent_tools_skills,
            dry_run=False,
        )

        assert not link.exists()

    def test_does_not_remove_non_aec_symlinks(self, temp_dir: Path):
        claude_skills = temp_dir / ".claude" / "skills"
        claude_skills.mkdir(parents=True)
        agent_tools_skills = temp_dir / ".agent-tools" / "skills"
        agent_tools_skills.mkdir(parents=True)

        # Create a non-AEC symlink at the same name but pointing elsewhere
        other_target = temp_dir / "some-other-place"
        other_target.mkdir()
        link = claude_skills / "agents-environment-config"
        link.symlink_to(other_target)

        from aec.commands.install import _cleanup_legacy_symlinks

        _cleanup_legacy_symlinks(
            claude_skills_dir=claude_skills,
            agent_tools_skills_dir=agent_tools_skills,
            dry_run=False,
        )

        # Should NOT be removed — it doesn't point to agent-tools
        assert link.exists()

    def test_leaves_real_directories_alone(self, temp_dir: Path):
        claude_skills = temp_dir / ".claude" / "skills"
        claude_skills.mkdir(parents=True)
        agent_tools_skills = temp_dir / ".agent-tools" / "skills"
        agent_tools_skills.mkdir(parents=True)

        # Real directory, not a symlink
        real = claude_skills / "braingrid-cli"
        real.mkdir()

        from aec.commands.install import _cleanup_legacy_symlinks

        _cleanup_legacy_symlinks(
            claude_skills_dir=claude_skills,
            agent_tools_skills_dir=agent_tools_skills,
            dry_run=False,
        )

        assert real.exists()

    def test_removes_agent_tools_skills_symlink(self, temp_dir: Path):
        claude_skills = temp_dir / ".claude" / "skills"
        claude_skills.mkdir(parents=True)
        agent_tools_skills = temp_dir / ".agent-tools" / "skills"
        agent_tools_skills.mkdir(parents=True)

        # Create an AEC symlink in agent-tools pointing to repo
        # (In real use, repo path contains "agents-environment-config")
        repo_skills = temp_dir / "agents-environment-config" / ".claude" / "skills"
        repo_skills.mkdir(parents=True)
        link = agent_tools_skills / "agents-environment-config"
        link.symlink_to(repo_skills)
        from aec.lib.managed_symlinks import record_symlink
        record_symlink(link, repo_skills)  # create_symlink records every link it makes

        from aec.commands.install import _cleanup_legacy_symlinks

        _cleanup_legacy_symlinks(
            claude_skills_dir=claude_skills,
            agent_tools_skills_dir=agent_tools_skills,
            dry_run=False,
        )

        assert not link.exists()

    def test_dry_run_does_not_remove(self, temp_dir: Path):
        claude_skills = temp_dir / ".claude" / "skills"
        claude_skills.mkdir(parents=True)
        agent_tools_skills = temp_dir / ".agent-tools" / "skills"
        agent_tools_skills.mkdir(parents=True)

        target = agent_tools_skills / "agents-environment-config"
        target.mkdir()
        link = claude_skills / "agents-environment-config"
        link.symlink_to(target)
        from aec.lib.managed_symlinks import record_symlink
        record_symlink(link, target)  # create_symlink records every link it makes

        from aec.commands.install import _cleanup_legacy_symlinks

        _cleanup_legacy_symlinks(
            claude_skills_dir=claude_skills,
            agent_tools_skills_dir=agent_tools_skills,
            dry_run=True,
        )

        assert link.exists()


class TestParseSelection:
    """Test range/selection parsing for skill install prompt."""

    def test_parse_all(self):
        from aec.commands.skills import _parse_selection

        assert _parse_selection("a", 10) == set(range(1, 11))
        assert _parse_selection("all", 10) == set(range(1, 11))

    def test_parse_none(self):
        from aec.commands.skills import _parse_selection

        assert _parse_selection("n", 10) == set()
        assert _parse_selection("none", 10) == set()

    def test_parse_single_numbers(self):
        from aec.commands.skills import _parse_selection

        assert _parse_selection("1,3,5", 10) == {1, 3, 5}

    def test_parse_ranges(self):
        from aec.commands.skills import _parse_selection

        assert _parse_selection("1-3,7", 10) == {1, 2, 3, 7}

    def test_parse_mixed(self):
        from aec.commands.skills import _parse_selection

        assert _parse_selection("1,3-5,8", 10) == {1, 3, 4, 5, 8}

    def test_ignores_out_of_range(self):
        from aec.commands.skills import _parse_selection

        assert _parse_selection("1,99", 5) == {1}

    def test_empty_input_returns_empty(self):
        from aec.commands.skills import _parse_selection

        assert _parse_selection("", 10) == set()


class TestAgentCatalogLink:
    """The whole-catalog Claude agents link put ~300 agents into every prompt; aec no longer makes it."""

    def test_cleanup_removes_aec_claude_agents_link(self, temp_dir: Path):
        claude = temp_dir / ".claude"
        (claude / "skills").mkdir(parents=True)
        (claude / "agents").mkdir()
        catalog = temp_dir / ".agent-tools" / "agents" / "agents-environment-config"
        catalog.mkdir(parents=True)
        link = claude / "agents" / "agents-environment-config"
        link.symlink_to(catalog)
        from aec.lib.managed_symlinks import record_symlink
        record_symlink(link, catalog)  # create_symlink records every link it makes
        kept = claude / "agents" / "engineering-code-reviewer.md"
        kept.write_text("installed one at a time")

        from aec.commands.install import _cleanup_legacy_symlinks

        _cleanup_legacy_symlinks(
            claude_skills_dir=claude / "skills",
            agent_tools_skills_dir=temp_dir / ".agent-tools" / "skills",
            dry_run=False,
        )

        assert not link.is_symlink()
        assert catalog.is_dir()  # the catalog itself is untouched
        assert kept.exists()  # individually installed agents stay

    def test_setup_does_not_link_agent_catalog_into_claude(self, temp_dir: Path, monkeypatch):
        from aec.commands import agent_tools

        checkout = temp_dir / "agents-environment-config"
        for sub in (".agent-rules", ".claude/agents", ".cursor/commands"):
            (checkout / sub).mkdir(parents=True)
        claude = temp_dir / ".claude"
        monkeypatch.setattr(agent_tools, "AGENT_TOOLS_DIR", temp_dir / ".agent-tools")
        monkeypatch.setattr(agent_tools, "CLAUDE_DIR", claude)
        monkeypatch.setattr(agent_tools, "_is_claude_installed", lambda: True)
        monkeypatch.setattr(agent_tools, "_is_cursor_installed", lambda: False)
        monkeypatch.setattr("aec.lib.config.get_repo_root", lambda: checkout)

        agent_tools.setup()

        assert (claude / "agents").is_dir()
        assert not (claude / "agents" / "agents-environment-config").is_symlink()

    def _cleanup(self, claude: Path, temp_dir: Path) -> None:
        from aec.commands.install import _cleanup_legacy_symlinks

        _cleanup_legacy_symlinks(
            claude_skills_dir=claude / "skills",
            agent_tools_skills_dir=temp_dir / ".agent-tools" / "skills",
            dry_run=False,
        )

    def test_cleanup_removes_recorded_link_whatever_the_checkout_name(self, temp_dir: Path):
        from aec.lib.managed_symlinks import record_symlink

        claude = temp_dir / ".claude"
        (claude / "skills").mkdir(parents=True)
        (claude / "agents").mkdir()
        catalog = temp_dir / "renamed-checkout" / ".claude" / "agents"  # no telltale substring
        catalog.mkdir(parents=True)
        link = claude / "agents" / "agents-environment-config"
        link.symlink_to(catalog)
        record_symlink(link, catalog)

        self._cleanup(claude, temp_dir)

        assert not link.is_symlink()
        assert catalog.is_dir()

    def test_cleanup_keeps_users_own_link_at_that_path(self, temp_dir: Path):
        from aec.lib.managed_symlinks import record_symlink

        claude = temp_dir / ".claude"
        (claude / "skills").mkdir(parents=True)
        (claude / "agents").mkdir()
        record_symlink(temp_dir / "unrelated", temp_dir)  # the record exists, so no legacy adoption
        mine = temp_dir / "my-agent-tools" / "custom-agents"
        mine.mkdir(parents=True)
        link = claude / "agents" / "agents-environment-config"
        link.symlink_to(mine)

        self._cleanup(claude, temp_dir)

        assert link.is_symlink()

    def test_cleanup_uses_junction_aware_helpers(self, temp_dir: Path, monkeypatch):
        """A Windows junction is not Path.is_symlink(); cleanup must ask aec's link helpers."""
        claude = temp_dir / ".claude"
        (claude / "skills").mkdir(parents=True)
        junction = claude / "agents" / "agents-environment-config"
        junction.mkdir(parents=True)  # stands in for a junction: a dir that is_symlink() misses
        catalog = temp_dir / ".agent-tools" / "agents" / "agents-environment-config"
        removed = []
        monkeypatch.setattr("aec.lib.is_symlink", lambda p: Path(p) == junction)
        monkeypatch.setattr("aec.lib.get_symlink_target", lambda p: catalog)
        monkeypatch.setattr("aec.lib.remove_symlink", lambda p: removed.append(Path(p)) or True)

        self._cleanup(claude, temp_dir)

        assert removed == [junction]

    def test_cleanup_without_record_keeps_link_that_only_looks_like_aec(self, temp_dir: Path):
        """No record file: only an exact AEC target counts, not a substring like .agent-tools."""
        claude = temp_dir / ".claude"
        (claude / "skills").mkdir(parents=True)
        (claude / "agents").mkdir()
        mine = temp_dir / "archive" / ".agent-tools" / "custom-agents"
        mine.mkdir(parents=True)
        link = claude / "agents" / "agents-environment-config"
        link.symlink_to(mine)

        self._cleanup(claude, temp_dir)

        assert link.is_symlink()

    def test_cleanup_removes_old_shell_installer_link_when_record_exists(self, temp_dir: Path, monkeypatch):
        """The old shell installer never recorded its links; its exact target still marks them AEC's."""
        from aec.lib.managed_symlinks import record_symlink

        tools = temp_dir / ".agent-tools"
        monkeypatch.setattr("aec.lib.AGENT_TOOLS_DIR", tools)
        claude = temp_dir / ".claude"
        (claude / "skills").mkdir(parents=True)
        (claude / "agents").mkdir()
        record_symlink(temp_dir / "unrelated", temp_dir)  # the record file exists
        links = []
        for kind in ("agents", "skills"):
            catalog = tools / kind / "agents-environment-config"
            catalog.mkdir(parents=True)
            link = claude / kind / "agents-environment-config"
            link.symlink_to(catalog)
            links.append(link)

        self._cleanup(claude, temp_dir)

        assert not any(link.is_symlink() for link in links)

        from aec.commands.install import is_aec_catalog_link
        link = links[0]
        link.symlink_to(tools / "agents" / "agents-environment-config")
        assert is_aec_catalog_link(link)  # doctor's check agrees

class TestOneOwnershipRule:
    """is_aec_catalog_link is the only ownership check; every entry point uses it."""

    @pytest.fixture
    def env(self, temp_dir: Path, monkeypatch):
        import aec.commands.agent_tools as at

        repo = temp_dir / "repo"
        for sub in (".claude/agents", ".claude/skills", ".cursor/rules", ".cursor/commands", ".agent-rules"):
            (repo / sub).mkdir(parents=True)
        home = temp_dir / "home"
        tools, claude, cursor = home / ".agent-tools", home / ".claude", home / ".cursor"
        for d in (claude / "agents", claude / "skills", cursor / "rules", cursor / "commands"):
            d.mkdir(parents=True)
        mine = home / "my-catalog"
        mine.mkdir()
        monkeypatch.setattr(Path, "home", lambda: home)
        monkeypatch.setattr("aec.lib.get_repo_root", lambda: repo)
        monkeypatch.setattr("aec.lib.AGENT_TOOLS_DIR", tools)
        for name, value in (("AGENT_TOOLS_DIR", tools), ("CLAUDE_DIR", claude), ("CURSOR_DIR", cursor)):
            monkeypatch.setattr(at, name, value)
        monkeypatch.setattr(at, "require_repo_root", lambda: repo)
        monkeypatch.setattr(at, "setup", lambda *a, **k: None)
        monkeypatch.setattr(at, "prompt", lambda *a, **k: "y")
        return {"repo": repo, "tools": tools, "claude": claude, "cursor": cursor, "mine": mine}

    def test_any_spelling_of_an_aec_target_counts(self, env):
        import os
        from aec.commands.install import is_aec_catalog_link

        link = env["claude"] / "skills" / "agents-environment-config"
        link.symlink_to(os.path.relpath(env["repo"] / ".claude" / "skills", link.parent) + "/")
        assert is_aec_catalog_link(link)
        link.unlink()
        link.symlink_to(env["mine"])
        assert not is_aec_catalog_link(link)

    def test_setup_record_then_cleanup_keeps_a_users_link(self, env):
        """setup persists the legacy (substring) adoption; cleanup still keeps the user's link."""
        from aec.commands.install import _cleanup_legacy_symlinks
        from aec.lib.managed_symlinks import MANAGED_SYMLINKS_PATH, record_symlink

        lookalike = env["mine"] / "agents-environment-config-old"
        lookalike.mkdir()
        link = env["claude"] / "skills" / "agents-environment-config"
        link.symlink_to(lookalike)
        record_symlink(link, lookalike)  # what a persisted substring adoption leaves behind
        assert MANAGED_SYMLINKS_PATH.exists()

        _cleanup_legacy_symlinks(
            claude_skills_dir=env["claude"] / "skills",
            agent_tools_skills_dir=env["tools"] / "skills",
            dry_run=False,
        )
        assert link.is_symlink()

    def test_python_migrate_keeps_users_links(self, env):
        from aec.commands.agent_tools import migrate

        ours = env["claude"] / "agents" / "agents-environment-config"
        ours.symlink_to(env["repo"] / ".claude" / "agents")
        user_claude = env["claude"] / "skills" / "agents-environment-config"
        user_claude.symlink_to(env["mine"])
        user_cursor = env["cursor"] / "rules" / "agents-environment-config"
        user_cursor.symlink_to(env["mine"])

        migrate()

        assert not ours.is_symlink()
        assert user_claude.is_symlink() and user_cursor.is_symlink()

    def test_python_rollback_keeps_users_links_and_occupied_paths(self, env):
        from aec.commands.agent_tools import rollback

        backup = env["mine"].parent / "backup"
        backup.mkdir()
        ours = env["cursor"] / "commands" / "agents-environment-config"
        ours.symlink_to(env["tools"] / "commands" / "agents-environment-config")
        user = env["claude"] / "skills" / "agents-environment-config"
        user.symlink_to(env["mine"])
        (backup / "symlinks.txt").write_text(f"{user} -> {env['repo'] / '.claude' / 'skills'}")

        rollback(str(backup))

        assert not ours.is_symlink()
        assert user.is_symlink() and os_readlink(user) == str(env["mine"])

    def test_doctor_skills_check_ignores_a_users_link(self, env, monkeypatch, capsys):
        import aec.commands.doctor as doctor

        link = env["claude"] / "skills" / "agents-environment-config"
        link.symlink_to(env["mine"])
        monkeypatch.setattr(doctor, "CLAUDE_DIR", env["claude"])
        from aec.commands.install import is_aec_catalog_link

        assert not is_aec_catalog_link(link)
        link.unlink()
        link.symlink_to(env["repo"] / ".claude" / "skills")
        assert is_aec_catalog_link(link)


def os_readlink(p: Path) -> str:
    import os

    return os.readlink(p)
