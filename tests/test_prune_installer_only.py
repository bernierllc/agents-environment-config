"""prune-merged-worktrees.sh: untracked installer output does not keep a merged worktree."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from aec.lib.hooks.state import ItemHookState, save_state
from tests.test_prune_merged_worktrees_script import add_worktree, age, env, git, run  # noqa: F401

STATE = ".aec/installed-hooks/skill.x.json"  # written only by the hook installer
SHARED = ".gemini/settings.json"  # written by the installer and by hand
DIRTY = "uncommitted changes or untracked files"


def write(root: Path, rel: str, text: str = "{}") -> Path:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text)
    return root / rel


def install(env, wt: Path) -> None:
    save_state(wt, ItemHookState(item_type="skill", item_key="x"))  # the real writer pins the accepted shape
    write(wt, SHARED)
    write(env["repo"], SHARED)


def merged_worktree(env, name: str) -> Path:
    wt = add_worktree(env["repo"], name, push=True)
    env["merged"].write_text(f"{name} {git(wt, 'rev-parse', 'HEAD')}\n")
    return wt


def test_merged_worktree_with_only_installer_files_is_removed(env):
    wt = merged_worktree(env, "inst")
    install(env, wt)
    out = run(env)
    assert not wt.exists(), out
    assert not git(env["repo"], "branch", "--list", "inst")


# a bare `.aec` is a file of that name, not the installer folder
@pytest.mark.parametrize(
    "rel",
    [
        "notes.txt",
        ".aecx/a",
        "src/.gemini/a",
        ".claude/skills/x/test_x.py",
        ".aec",
        ".gemini/styleguide.md",
        ".gemini/commands/release.toml",
        ".aec/my notes.md",
        ".aec/directories.json",
        ".aec/installed-hooks/notes.md",
        ".aec/installed-hooks/sub/skill.x.json",
    ],
)
def test_any_other_untracked_file_keeps_the_worktree(env, rel):
    wt = merged_worktree(env, "mixed")
    if rel != ".aec":
        install(env, wt)
    write(wt, rel, "mine")
    out = run(env)
    assert (wt / rel).exists() and (wt / rel).read_text() == "mine", out
    assert DIRTY in out


def test_shared_file_that_differs_from_the_primary_keeps_the_worktree(env):
    wt = merged_worktree(env, "differs")
    install(env, wt)
    (wt / SHARED).write_text("edited here")
    out = run(env)
    assert (wt / SHARED).read_text() == "edited here", out
    assert DIRTY in out


def test_modified_tracked_file_in_an_installer_folder_keeps_the_worktree(env):
    wt = add_worktree(env["repo"], "tracked", push=True)
    write(wt, SHARED)
    git(wt, "add", ".gemini")
    git(wt, "commit", "-qm", "gemini")
    env["merged"].write_text(f"tracked {git(wt, 'rev-parse', 'HEAD')}\n")
    (wt / SHARED).write_text("edited")
    out = run(env)
    assert (wt / SHARED).read_text() == "edited", out


def test_staged_file_with_installer_files_keeps_the_worktree(env):
    wt = merged_worktree(env, "staged")
    install(env, wt)
    write(wt, "new.txt", "mine")
    git(wt, "add", "new.txt")
    out = run(env)
    assert (wt / "new.txt").exists(), out
    assert DIRTY in out


def test_open_pr_with_installer_files_is_kept_and_says_why(env):
    wt = merged_worktree(env, "reopened")
    env["open"].write_text(f"reopened {git(wt, 'rev-parse', 'HEAD')}\n")
    install(env, wt)
    out = run(env)
    assert wt.exists(), out
    assert "an open PR uses the branch name" in out and DIRTY not in out


def test_unpushed_commit_with_installer_files_is_kept_and_says_why(env):
    wt = merged_worktree(env, "ahead")
    write(wt, "more.txt", "more")
    git(wt, "add", "more.txt")
    git(wt, "commit", "-qm", "more")
    install(env, wt)
    out = run(env)
    assert wt.exists(), out
    assert "HEAD is not the commit GitHub merged" in out and DIRTY not in out


def test_installer_files_still_keep_a_worktree_without_a_merged_pr(env):
    wt = add_worktree(env["repo"], "pushed-only", push=True)
    install(env, wt)
    age(wt)
    out = run(env)
    assert wt.exists(), out
    assert DIRTY in out


def fail_when(env, tool: str, pattern: str) -> None:
    """Put a `tool` on the script's PATH that exits 2 when its arguments match the shell pattern."""
    shim = Path(env["env"]["FAKE_GH_MERGED"]).parent / "bin" / tool
    shim.write_text(f'#!/bin/bash\ncase "$*" in {pattern}) exit 2 ;; esac\nexec "{shutil.which(tool)}" "$@"\n')
    shim.chmod(0o755)


def test_failing_status_read_keeps_the_worktree(env):
    wt = merged_worktree(env, "nostatus")
    install(env, wt)  # would be removed if the read succeeded
    fail_when(env, "git", '*"status --porcelain -z"*')
    out = run(env)
    assert wt.exists(), out
    assert DIRTY in out


def test_failing_compare_keeps_the_worktree(env):
    wt = merged_worktree(env, "nocmp")
    install(env, wt)  # would be removed if the compare succeeded
    fail_when(env, "cmp", "*")
    out = run(env)
    assert (wt / SHARED).exists(), out
    assert DIRTY in out


@pytest.mark.parametrize(
    "text",
    [
        '{"mine": true}',
        "not json",
        "[]",
        '{"schema_version": 1, "item_type": "skill", "item_key": "other", "hooks_installed": []}',
        '{"schema_version": 1, "item_type": "my", "item_key": "notes", "hooks_installed": [], "mine": 1}',
    ],
)
def test_hand_written_file_named_like_hook_state_keeps_the_worktree(env, text):
    wt = merged_worktree(env, "notes")
    install(env, wt)
    mine = write(wt, ".aec/installed-hooks/my.notes.json", text)
    out = run(env)
    assert mine.exists() and mine.read_text() == text, out
    assert DIRTY in out


@pytest.mark.parametrize("rel", [STATE, SHARED])
def test_untracked_symlink_keeps_the_worktree(env, tmp_path, rel):
    wt = merged_worktree(env, "linked")
    install(env, wt)
    target = tmp_path / "target.json"
    target.write_bytes((wt / rel).read_bytes())  # same content: the link itself is the only reason to keep
    (wt / rel).unlink()
    (wt / rel).symlink_to(target)
    out = run(env)
    assert (wt / rel).is_symlink(), out
    assert DIRTY in out


def test_idle_merged_pr_head_with_installer_files_is_removed(env):
    wt = add_worktree(env["repo"], "renamed", push=True)
    env["merged"].write_text(f"original-name {git(wt, 'rev-parse', 'HEAD')}\n")
    install(env, wt)
    age(wt)
    out = run(env)
    assert not wt.exists(), out
    assert "merged PR head, idle" in out


@pytest.mark.parametrize(
    "item_type, item_key, schema",
    [
        ("sub/skill", "x", 1),
        ("a\\b", "x", 1),
        ("..", "x", 1),
        ("", "x", 1),
        ("skill", "a\\b", 1),
        ("skill", "y", 2),
        ("skill", "y", "1"),
        ("skill", "y", True),
    ],
)
def test_state_the_installer_would_not_write_keeps_the_worktree(env, item_type, item_key, schema):
    wt = merged_worktree(env, "badstate")
    install(env, wt)
    state = {"schema_version": schema, "item_type": item_type, "item_key": item_key, "hooks_installed": []}
    mine = write(wt, f".aec/installed-hooks/{item_type}.{item_key}.json", json.dumps(state))
    out = run(env)
    assert mine.exists(), out
    assert DIRTY in out


def test_file_added_after_the_check_is_caught_before_forced_removal(env):
    wt = merged_worktree(env, "late")
    install(env, wt)  # installer files make the removal use --force, which skips git's own dirty check
    # `du` runs between the first check and the removal: write a file at that moment
    shim = Path(env["env"]["FAKE_GH_MERGED"]).parent / "bin" / "du"
    shim.write_text(
        f'#!/bin/bash\ncase "$*" in *"/.worktrees/late") echo mine > "{wt}/late.txt" ;; esac\n'
        f'exec "{shutil.which("du")}" "$@"\n'
    )
    shim.chmod(0o755)
    out = run(env)
    assert (wt / "late.txt").exists(), out
    assert "changed while it was being checked" in out


def test_worktree_under_t3_worktrees_is_scanned_and_removed(env):
    wt = Path(env["env"]["PROJECTS_ROOT"]) / ".t3-worktrees" / "app" / "t3-abc"
    git(env["repo"], "worktree", "add", "-q", "-b", "t3-abc", str(wt), "main")
    write(wt, "work.txt", "w")
    git(wt, "add", ".")
    git(wt, "commit", "-qm", "work")
    env["merged"].write_text(f"t3-abc {git(wt, 'rev-parse', 'HEAD')}\n")
    install(env, wt)
    out = run(env)
    assert not wt.exists(), out
