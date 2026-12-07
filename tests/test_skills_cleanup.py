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

    def test_migrate_keeps_an_alias_that_carries_per_agent_links(self, temp_dir: Path, monkeypatch):
        """Codex r15: setup no longer relinks the slot, so an alias of the catalog stays and its per-agent links resolve."""
        from aec.commands import agent_tools
        from aec.lib import get_repo_root

        claude = temp_dir / ".claude"
        (claude / "agents").mkdir(parents=True)
        monkeypatch.setenv("HOME", str(temp_dir))
        monkeypatch.setattr(agent_tools, "CLAUDE_DIR", claude)
        monkeypatch.setattr(agent_tools, "CURSOR_DIR", temp_dir / ".cursor")
        monkeypatch.setattr(agent_tools, "AGENT_TOOLS_DIR", temp_dir / ".agent-tools")
        alias = temp_dir / "catalog-alias"
        alias.symlink_to(get_repo_root() / ".claude" / "agents")
        slot = claude / "agents" / "agents-environment-config"
        slot.symlink_to(alias)
        name = next((get_repo_root() / ".claude" / "agents").glob("*.md")).name
        mine = claude / "agents" / "my-agent.md"
        mine.symlink_to(f"agents-environment-config/{name}")
        rules = temp_dir / ".cursor" / "rules" / "agents-environment-config"
        rules.parent.mkdir(parents=True)
        rules.symlink_to(temp_dir)  # gives the backup a recorded link

        agent_tools.migrate(dry_run=False)
        assert os.readlink(slot) == str(alias)
        assert mine.exists(), "per-agent link must still resolve"

        # Codex r16: rollback of that migration must not remove the alias it never recorded
        backup = next(temp_dir.glob(".agent-tools-backup-*"))
        monkeypatch.setattr(agent_tools, "prompt", lambda *a, **k: "y")
        agent_tools.rollback(str(backup))
        assert os.readlink(slot) == str(alias)
        assert mine.exists(), "per-agent link must still resolve after rollback"

    def test_migrate_then_rollback_keeps_a_cursor_target_with_newlines(self, temp_dir: Path, monkeypatch):
        """Codex r36: setup replaces the Cursor link, so the backup keeps its exact target and rollback restores it."""
        from aec.commands import agent_tools

        monkeypatch.setenv("HOME", str(temp_dir))
        monkeypatch.setattr(agent_tools, "CLAUDE_DIR", temp_dir / ".claude")
        monkeypatch.setattr(agent_tools, "CURSOR_DIR", temp_dir / ".cursor")
        monkeypatch.setattr(agent_tools, "AGENT_TOOLS_DIR", temp_dir / ".agent-tools")
        old = str(temp_dir / "old\nrules") + "\n"
        os.mkdir(old)
        rules = temp_dir / ".cursor" / "rules" / "agents-environment-config"
        rules.parent.mkdir(parents=True)
        rules.symlink_to(old)

        agent_tools.migrate(dry_run=False)
        backup = next(temp_dir.glob(".agent-tools-backup-*"))
        assert (backup / "links" / "cursor-rules").read_bytes() == os.fsencode(old)
        monkeypatch.setattr(agent_tools, "prompt", lambda *a, **k: "y")
        agent_tools.rollback(str(backup))
        assert os.readlink(rules) == old

    def test_migrate_removes_aecs_exact_agents_link(self, temp_dir: Path, monkeypatch):
        from aec.commands import agent_tools
        from aec.lib import get_repo_root

        claude = temp_dir / ".claude"
        (claude / "agents").mkdir(parents=True)
        monkeypatch.setenv("HOME", str(temp_dir))
        monkeypatch.setattr(agent_tools, "CLAUDE_DIR", claude)
        monkeypatch.setattr(agent_tools, "CURSOR_DIR", temp_dir / ".cursor")
        monkeypatch.setattr(agent_tools, "AGENT_TOOLS_DIR", temp_dir / ".agent-tools")
        slot = claude / "agents" / "agents-environment-config"
        slot.symlink_to(get_repo_root() / ".claude" / "agents")

        agent_tools.migrate(dry_run=False)
        assert not os.path.lexists(slot)

    def test_migrate_keeps_a_link_swapped_in_after_the_check(self, temp_dir: Path, monkeypatch):
        """Codex r18: a private catalog link put in the slot after the backup is kept and named, not removed."""
        from aec.commands import agent_tools
        from aec.lib import get_repo_root

        claude = temp_dir / ".claude"
        (claude / "agents").mkdir(parents=True)
        monkeypatch.setenv("HOME", str(temp_dir))
        monkeypatch.setattr(agent_tools, "CLAUDE_DIR", claude)
        monkeypatch.setattr(agent_tools, "CURSOR_DIR", temp_dir / ".cursor")
        monkeypatch.setattr(agent_tools, "AGENT_TOOLS_DIR", temp_dir / ".agent-tools")
        slot = claude / "agents" / "agents-environment-config"
        slot.symlink_to(get_repo_root() / ".claude" / "agents")
        private = temp_dir / "private-catalog"
        private.mkdir()
        real_rename = os.rename

        def swap_then_rename(src, dst, *a, **k):
            if Path(src) == slot and os.readlink(slot) != str(private):
                slot.unlink()
                slot.symlink_to(private)
            return real_rename(src, dst, *a, **k)

        monkeypatch.setattr(os, "rename", swap_then_rename)
        agent_tools.migrate(dry_run=False)
        kept = list((claude / "agents").glob(".aec-aside.*/agents-environment-config"))
        assert len(kept) == 1 and os.readlink(kept[0]) == str(private)


class TestRemoveLinkIfFailures:
    """Codex r20: an aside directory or a rename that fails leaves the link and is reported, never raised."""

    @pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX permissions, not root")
    def test_read_only_directory(self, temp_dir: Path, capsys):
        from aec.commands.install import _cleanup_agents_catalog_link
        from aec.lib import remove_link_if

        agents, tools = temp_dir / ".claude" / "agents", temp_dir / ".agent-tools"
        agents.mkdir(parents=True)
        slot = agents / "agents-environment-config"
        slot.symlink_to(tools / "agents" / "agents-environment-config")
        agents.chmod(0o555)
        try:
            outcome, error = remove_link_if(slot, lambda raw: True)
            assert outcome == "failed" and isinstance(error, PermissionError)
            _cleanup_agents_catalog_link(agents, tools)
            assert os.path.islink(slot) and not list(agents.glob(".aec-aside.*"))
        finally:
            agents.chmod(0o755)
        printed = capsys.readouterr()
        assert "could not be removed" in printed.out + printed.err

    def test_rename_fails(self, temp_dir: Path, monkeypatch):
        from aec.lib import remove_link_if

        slot = temp_dir / "slot"
        slot.symlink_to("/aec/target")

        def busy(*a, **k):
            raise OSError(16, "Device or resource busy")

        monkeypatch.setattr(os, "rename", busy)
        outcome, error = remove_link_if(slot, lambda raw: True)
        assert outcome == "failed" and error.errno == 16
        assert os.readlink(slot) == "/aec/target" and not list(temp_dir.glob(".aec-aside.*"))

    def test_removed_even_when_aside_cleanup_fails(self, temp_dir: Path, monkeypatch):
        """Codex r22: an aside directory that cannot be removed after the unlink never aborts the removal."""
        from pathlib import Path as P

        from aec.lib import remove_link_if

        slot = temp_dir / "slot"
        slot.symlink_to("/aec/target")

        def denied(self):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(P, "rmdir", denied)
        outcome, error = remove_link_if(slot, lambda raw: True)
        assert outcome == "removed" and error is None
        assert not os.path.lexists(slot)

    def test_rename_and_cleanup_fail(self, temp_dir: Path, monkeypatch):
        """Codex r21: a cleanup failure never hides the rename error or raises."""
        from pathlib import Path as P

        from aec.lib import remove_link_if

        slot = temp_dir / "slot"
        slot.symlink_to("/aec/target")

        def busy(*a, **k):
            raise OSError(16, "Device or resource busy")

        def denied(self):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(os, "rename", busy)
        monkeypatch.setattr(P, "rmdir", denied)
        outcome, error = remove_link_if(slot, lambda raw: True)
        assert outcome == "failed" and error.errno == 16
        assert os.readlink(slot) == "/aec/target"

    @pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX permissions, not root")
    def test_unreadable_target_does_not_abort_cleanup(self, temp_dir: Path):
        """Codex r21: removing the exact AEC link never follows it, so an unreadable ~/.agent-tools cannot strand it aside."""
        from aec.commands.install import _cleanup_agents_catalog_link

        agents, tools = temp_dir / ".claude" / "agents", temp_dir / ".agent-tools"
        agents.mkdir(parents=True)
        (tools / "agents").mkdir(parents=True)
        slot = agents / "agents-environment-config"
        slot.symlink_to(tools / "agents" / "agents-environment-config")
        tools.chmod(0o000)
        try:
            _cleanup_agents_catalog_link(agents, tools)
        finally:
            tools.chmod(0o755)
        assert not os.path.lexists(slot) and not list(agents.glob(".aec-aside.*"))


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
