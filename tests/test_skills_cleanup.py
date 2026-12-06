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

        from aec.commands.install import _cleanup_legacy_symlinks

        _cleanup_legacy_symlinks(
            claude_skills_dir=claude_skills,
            agent_tools_skills_dir=agent_tools_skills,
            dry_run=True,
        )

        assert link.exists()


class TestAgentsCatalogLinkCleanup:
    """The whole-catalog link at ~/.claude/agents/agents-environment-config: only AEC's exact link goes."""

    def _dirs(self, temp_dir: Path):
        claude_skills = temp_dir / ".claude" / "skills"
        claude_agents = temp_dir / ".claude" / "agents"
        tools = temp_dir / ".agent-tools"
        for d in (claude_skills, claude_agents, tools / "skills", tools / "agents" / "agents-environment-config"):
            d.mkdir(parents=True)
        return claude_skills, claude_agents, tools

    def _run(self, claude_skills: Path, tools: Path, dry_run: bool = False):
        from aec.commands.install import _cleanup_legacy_symlinks

        _cleanup_legacy_symlinks(claude_skills_dir=claude_skills, agent_tools_skills_dir=tools / "skills", dry_run=dry_run)

    def test_removes_link_to_agent_tools_catalog(self, temp_dir: Path):
        claude_skills, claude_agents, tools = self._dirs(temp_dir)
        link = claude_agents / "agents-environment-config"
        link.symlink_to(tools / "agents" / "agents-environment-config")
        self._run(claude_skills, tools)
        assert not os.path.lexists(link)

    def test_removes_old_direct_link_to_checkout(self, temp_dir: Path, monkeypatch):
        claude_skills, claude_agents, tools = self._dirs(temp_dir)
        repo = temp_dir / "checkout"
        (repo / ".claude" / "agents").mkdir(parents=True)
        monkeypatch.setattr("aec.commands.install.get_repo_root", lambda: repo)
        link = claude_agents / "agents-environment-config"
        link.symlink_to(repo / ".claude" / "agents")
        self._run(claude_skills, tools)
        assert not os.path.lexists(link)

    @pytest.mark.parametrize("spelling", ["user-catalog", "hop/../.agent-tools/agents/agents-environment-config", "relative"])
    def test_keeps_any_other_link(self, temp_dir: Path, spelling: str):
        claude_skills, claude_agents, tools = self._dirs(temp_dir)
        (temp_dir / "user-catalog").mkdir()
        (temp_dir / "hop").mkdir()
        target = {
            "user-catalog": str(temp_dir / "user-catalog"),
            "hop/../.agent-tools/agents/agents-environment-config": str(temp_dir / "hop" / ".." / ".agent-tools" / "agents" / "agents-environment-config"),
            "relative": "../../.agent-tools/agents/agents-environment-config",
        }[spelling]
        link = claude_agents / "agents-environment-config"
        os.symlink(target, link)
        self._run(claude_skills, tools)
        assert os.readlink(link) == target

    def test_keeps_dot_segment_spelling(self, temp_dir: Path):
        claude_skills, claude_agents, tools = self._dirs(temp_dir)
        link = claude_agents / "agents-environment-config"
        target = str(tools / "agents") + "/./agents-environment-config"
        os.symlink(target, link)
        self._run(claude_skills, tools)
        assert os.readlink(link) == target

    def test_alias_to_checkout_catalog_is_reported_not_removed(self, temp_dir: Path, monkeypatch, capsys):
        claude_skills, claude_agents, tools = self._dirs(temp_dir)
        repo = temp_dir / "checkout"
        (repo / ".claude" / "agents").mkdir(parents=True)
        alias = temp_dir / "checkout-alias"
        alias.symlink_to(repo)
        monkeypatch.setattr("aec.commands.install.get_repo_root", lambda: repo)
        link = claude_agents / "agents-environment-config"
        os.symlink(str(alias / ".claude" / "agents"), link)
        self._run(claude_skills, tools)
        assert os.path.lexists(link)
        out = capsys.readouterr().out
        assert str(link) in out and "delete that link" in out

    def test_link_to_private_catalog_behind_agent_tools_slot_is_not_reported(self, temp_dir: Path, monkeypatch, capsys):
        """The shared ~/.agent-tools slot may point at a user's own catalog; a link to that is theirs."""
        claude_skills, claude_agents, tools = self._dirs(temp_dir)
        private = temp_dir / "my-agents"
        private.mkdir()
        slot = tools / "agents" / "agents-environment-config"
        slot.rmdir()
        slot.symlink_to(private)
        repo = temp_dir / "checkout"
        (repo / ".claude" / "agents").mkdir(parents=True)
        monkeypatch.setattr("aec.commands.install.get_repo_root", lambda: repo)
        link = claude_agents / "agents-environment-config"
        link.symlink_to(private)
        self._run(claude_skills, tools)
        assert os.readlink(link) == str(private)
        assert "reaches AEC's whole agent catalog" not in capsys.readouterr().out

    @pytest.mark.skipif(os.name == "nt", reason="the \\\\?\\ prefix is only stripped for Windows junctions")
    def test_posix_keeps_link_spelled_with_windows_prefix(self, temp_dir: Path):
        claude_skills, claude_agents, tools = self._dirs(temp_dir)
        link = claude_agents / "agents-environment-config"
        target = "\\\\?\\" + str(tools / "agents" / "agents-environment-config")
        os.symlink(target, link)
        self._run(claude_skills, tools)
        assert os.readlink(link) == target

    def test_case_variant_of_catalog_is_reported_not_removed(self, temp_dir: Path, monkeypatch, capsys):
        claude_skills, claude_agents, tools = self._dirs(temp_dir)
        repo = temp_dir / "checkout"
        (repo / ".claude" / "agents").mkdir(parents=True)
        variant = temp_dir / "CHECKOUT"
        if not variant.exists():
            pytest.skip("case-sensitive filesystem")
        monkeypatch.setattr("aec.commands.install.get_repo_root", lambda: repo)
        link = claude_agents / "agents-environment-config"
        os.symlink(str(variant / ".claude" / "agents"), link)
        self._run(claude_skills, tools)
        assert os.path.lexists(link)
        assert "reaches AEC's whole agent catalog" in capsys.readouterr().out

    def test_keeps_aec_skills_target_in_agents_slot(self, temp_dir: Path):
        claude_skills, claude_agents, tools = self._dirs(temp_dir)
        (tools / "skills" / "agents-environment-config").mkdir()
        link = claude_agents / "agents-environment-config"
        link.symlink_to(tools / "skills" / "agents-environment-config")
        self._run(claude_skills, tools)
        assert os.path.lexists(link)

    def test_dry_run_keeps_link(self, temp_dir: Path):
        claude_skills, claude_agents, tools = self._dirs(temp_dir)
        link = claude_agents / "agents-environment-config"
        link.symlink_to(tools / "agents" / "agents-environment-config")
        self._run(claude_skills, tools, dry_run=True)
        assert os.path.lexists(link)

    def test_setup_does_not_create_agents_catalog_link(self, temp_dir: Path, monkeypatch):
        from aec.commands import agent_tools

        claude = temp_dir / ".claude"
        claude.mkdir()
        monkeypatch.setattr(agent_tools, "CLAUDE_DIR", claude)
        monkeypatch.setattr(agent_tools, "AGENT_TOOLS_DIR", temp_dir / ".agent-tools")
        agent_tools.setup(dry_run=False)
        assert not os.path.lexists(claude / "agents" / "agents-environment-config")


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
