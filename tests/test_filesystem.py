"""Tests for aec.lib.filesystem module."""

import os
import platform
import stat
from pathlib import Path

import pytest

from aec.lib.filesystem import (
    ensure_directory,
    create_symlink,
    remove_symlink,
    is_symlink,
    get_symlink_target,
    copy_file,
    resolve_installed_path,
    installed_dst_path,
)


class TestEnsureDirectory:
    """Test ensure_directory function."""

    def test_creates_directory(self, temp_dir):
        """Should create a directory that doesn't exist."""
        new_dir = temp_dir / "new" / "nested" / "dir"
        assert not new_dir.exists()

        ensure_directory(new_dir)

        assert new_dir.exists()
        assert new_dir.is_dir()

    def test_handles_existing_directory(self, temp_dir):
        """Should not fail if directory already exists."""
        existing = temp_dir / "existing"
        existing.mkdir()

        # Should not raise
        ensure_directory(existing)

        assert existing.exists()

    def test_returns_none(self, temp_dir):
        """Should return None (creates in place)."""
        new_dir = temp_dir / "test"

        result = ensure_directory(new_dir)

        assert result is None
        assert new_dir.exists()


class TestSymlinks:
    """Test symlink operations."""

    def test_create_symlink_to_file(self, temp_dir):
        """Should create a symlink to a file."""
        source = temp_dir / "source.txt"
        source.write_text("test content")
        target = temp_dir / "link.txt"

        result = create_symlink(source, target)

        assert result is True
        assert target.exists()
        assert is_symlink(target)
        assert target.read_text() == "test content"

    def test_create_symlink_to_directory(self, temp_dir):
        """Should create a symlink to a directory."""
        source = temp_dir / "source_dir"
        source.mkdir()
        (source / "file.txt").write_text("content")
        target = temp_dir / "link_dir"

        result = create_symlink(source, target, is_directory=True)

        assert result is True
        assert target.exists()
        assert is_symlink(target)
        assert (target / "file.txt").read_text() == "content"

    def test_remove_symlink(self, temp_dir):
        """Should remove a symlink."""
        source = temp_dir / "source.txt"
        source.write_text("test")
        target = temp_dir / "link.txt"
        create_symlink(source, target)

        assert is_symlink(target)

        result = remove_symlink(target)

        assert result is True
        assert not target.exists()
        # Source should still exist
        assert source.exists()

    def test_get_symlink_target(self, temp_dir):
        """Should return the target of a symlink."""
        source = temp_dir / "source.txt"
        source.write_text("test")
        target = temp_dir / "link.txt"
        create_symlink(source, target)

        result = get_symlink_target(target)

        # Use resolve() to handle /var -> /private/var on macOS
        assert result.resolve() == source.resolve()

    def test_is_symlink_false_for_regular_file(self, temp_dir):
        """Should return False for regular files."""
        regular_file = temp_dir / "regular.txt"
        regular_file.write_text("test")

        assert is_symlink(regular_file) is False

    def test_is_symlink_false_for_nonexistent(self, temp_dir):
        """Should return False for nonexistent paths."""
        nonexistent = temp_dir / "nonexistent"

        assert is_symlink(nonexistent) is False


class TestCopyFile:
    """Test copy_file function."""

    def test_copies_file(self, temp_dir):
        """Should copy a file."""
        source = temp_dir / "source.txt"
        source.write_text("test content")
        target = temp_dir / "target.txt"

        result = copy_file(source, target)

        assert result is True
        assert target.exists()
        assert target.read_text() == "test content"

    def test_creates_parent_directory(self, temp_dir):
        """Should create parent directories if needed."""
        source = temp_dir / "source.txt"
        source.write_text("test")
        target = temp_dir / "nested" / "dir" / "target.txt"

        result = copy_file(source, target)

        assert result is True
        assert target.exists()

    def test_returns_false_for_nonexistent_source(self, temp_dir):
        """Should return False if source doesn't exist."""
        source = temp_dir / "nonexistent.txt"
        target = temp_dir / "target.txt"

        result = copy_file(source, target)

        assert result is False


class TestWindowsJunctions:
    """Test Windows-specific junction behavior."""

    @pytest.mark.skipif(platform.system() != "Windows", reason="Windows only")
    def test_directory_uses_junction(self, temp_dir):
        """On Windows, directory symlinks should use junctions."""
        source = temp_dir / "source_dir"
        source.mkdir()
        target = temp_dir / "link_dir"

        create_symlink(source, target, is_directory=True)

        # Junction should work like a directory
        assert target.is_dir()
        # But os.path.islink returns False for junctions
        # (junctions are not symlinks in the traditional sense)


@pytest.mark.skipif(platform.system() != "Windows", reason="Windows only: needs a native junction")
def test_catalog_cleanup_removes_native_junction_and_keeps_target(tmp_path):
    """A real junction at AEC's catalog path is detected, matched by its Windows target spelling and removed; its target survives."""
    import _winapi

    from aec.commands.install import _cleanup_agents_catalog_link, is_aec_agents_catalog_link
    from aec.lib import filesystem

    agent_tools = tmp_path / "agent-tools"
    target = agent_tools / "agents" / "agents-environment-config"
    target.mkdir(parents=True)
    (target / "keep.md").write_text("kept")
    claude_agents = tmp_path / "claude" / "agents"
    claude_agents.mkdir(parents=True)
    link = claude_agents / "agents-environment-config"
    _winapi.CreateJunction(str(target), str(link))

    assert filesystem._is_junction(link)
    assert os.readlink(link).removeprefix("\\\\?\\") == str(target)
    assert is_aec_agents_catalog_link(link, agent_tools)
    _cleanup_agents_catalog_link(claude_agents, agent_tools)
    assert not os.path.lexists(link)
    assert (target / "keep.md").read_text() == "kept"


def test_junction_removed_without_cmd(monkeypatch, tmp_path):
    """A junction under a path with & is removed by os.rmdir, never through cmd's parser."""
    from aec.lib import filesystem

    junction = tmp_path / "Dev&QA" / "agents-environment-config"
    junction.mkdir(parents=True)  # stands in for the junction: rmdir removes both the same way
    monkeypatch.setattr(filesystem, "IS_WINDOWS", True)
    monkeypatch.setattr(filesystem, "_is_junction", lambda p: True)
    monkeypatch.setattr(filesystem, "_forget_symlink", lambda p: None)

    def no_subprocess(*a, **k):
        raise AssertionError(f"subprocess called: {a}")

    monkeypatch.setattr(filesystem.subprocess, "run", no_subprocess)
    assert filesystem.remove_symlink(junction) is True
    assert not junction.exists()


IO_REPARSE_TAG_SYMLINK = 0xA000000C


class _WinStat:
    """A real lstat result with the Windows reparse fields added."""

    def __init__(self, st, tag):
        self._st, self.st_reparse_tag = st, tag
        self.st_file_attributes = getattr(st, "st_file_attributes", 0) | stat.FILE_ATTRIBUTE_REPARSE_POINT

    def __getattr__(self, name):
        return getattr(self._st, name)


def test_windows_file_symlink_removed_by_unlink(monkeypatch, tmp_path):
    """Windows sets the reparse-point attribute on file symlinks too; they are not junctions."""
    from aec.lib import filesystem

    source = tmp_path / "source.txt"
    source.write_text("x")
    link = tmp_path / "link.txt"
    link.symlink_to(source)
    real_lstat = os.lstat
    monkeypatch.setattr(filesystem, "IS_WINDOWS", True)
    monkeypatch.setattr(filesystem, "_forget_symlink", lambda p: None)
    monkeypatch.setattr(os, "lstat", lambda p, *a, **k: _WinStat(real_lstat(p, *a, **k), IO_REPARSE_TAG_SYMLINK))
    assert filesystem._is_junction(link) is False
    assert filesystem.remove_symlink(link) is True
    monkeypatch.setattr(os, "lstat", real_lstat)
    assert not link.is_symlink() and source.exists()


def test_mount_point_tag_is_junction():
    from aec.lib import filesystem
    from aec.lib.filesystem import _is_mount_point

    st = os.lstat(".")
    assert _is_mount_point(_WinStat(st, filesystem.IO_REPARSE_TAG_MOUNT_POINT)) is True
    assert _is_mount_point(_WinStat(st, IO_REPARSE_TAG_SYMLINK)) is False
    assert _is_mount_point(st) is False


class TestResolveInstalledPath:
    def test_returns_direct_when_exists(self, temp_dir):
        f = temp_dir / "my-agent"
        f.write_text("content")
        assert resolve_installed_path(temp_dir, "my-agent") == f

    def test_returns_md_when_only_md_exists(self, temp_dir):
        f = temp_dir / "my-agent.md"
        f.write_text("content")
        assert resolve_installed_path(temp_dir, "my-agent") == f

    def test_prefers_direct_over_md(self, temp_dir):
        direct = temp_dir / "my-agent"
        direct.write_text("old")
        md = temp_dir / "my-agent.md"
        md.write_text("new")
        assert resolve_installed_path(temp_dir, "my-agent") == direct

    def test_returns_direct_when_neither_exists(self, temp_dir):
        result = resolve_installed_path(temp_dir, "missing")
        assert result == temp_dir / "missing"
        assert not result.exists()


class TestInstalledDstPath:
    def test_file_src_appends_extension(self, temp_dir):
        src = temp_dir / "my-agent.md"
        src.write_text("")
        result = installed_dst_path(temp_dir / "dst", "my-agent", src)
        assert result == temp_dir / "dst" / "my-agent.md"

    def test_dir_src_uses_bare_name(self, temp_dir):
        src = temp_dir / "my-skill"
        src.mkdir()
        result = installed_dst_path(temp_dir / "dst", "my-skill", src)
        assert result == temp_dir / "dst" / "my-skill"

    def test_non_md_extension_preserved(self, temp_dir):
        src = temp_dir / "my-rule.txt"
        src.write_text("")
        result = installed_dst_path(temp_dir / "dst", "my-rule", src)
        assert result == temp_dir / "dst" / "my-rule.txt"
