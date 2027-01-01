"""prune-merged-worktrees.sh: untracked installer output does not keep a merged worktree."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_prune_merged_worktrees_script import add_worktree, age, env, git, run  # noqa: F401


def install(wt: Path) -> None:
    for rel in (".aec/installed-hooks/skill.x.json", ".gemini/settings.json"):
        (wt / rel).parent.mkdir(parents=True, exist_ok=True)
        (wt / rel).write_text("{}")


def merged_worktree(env, name: str) -> Path:
    wt = add_worktree(env["repo"], name, push=True)
    env["merged"].write_text(f"{name} {git(wt, 'rev-parse', 'HEAD')}\n")
    return wt


def test_merged_worktree_with_only_installer_folders_is_removed(env):
    wt = merged_worktree(env, "inst")
    install(wt)
    out = run(env)
    assert not wt.exists(), out
    assert not git(env["repo"], "branch", "--list", "inst")


# a bare `.aec` is a file of that name, not the installer folder
@pytest.mark.parametrize("rel", ["notes.txt", ".aecx/a", "src/.gemini/a", ".claude/skills/x/test_x.py", ".aec"])
def test_any_other_untracked_file_keeps_the_worktree(env, rel):
    wt = merged_worktree(env, "mixed")
    if rel != ".aec":
        install(wt)
    (wt / rel).parent.mkdir(parents=True, exist_ok=True)
    (wt / rel).write_text("mine")
    out = run(env)
    assert (wt / rel).exists() and (wt / rel).read_text() == "mine", out
    assert "uncommitted changes or untracked files" in out


def test_modified_tracked_file_in_an_installer_folder_keeps_the_worktree(env):
    wt = add_worktree(env["repo"], "tracked", push=True)
    install(wt)
    git(wt, "add", ".gemini")
    git(wt, "commit", "-qm", "gemini")
    env["merged"].write_text(f"tracked {git(wt, 'rev-parse', 'HEAD')}\n")
    (wt / ".gemini/settings.json").write_text("edited")
    out = run(env)
    assert (wt / ".gemini/settings.json").read_text() == "edited", out


def test_installer_folders_still_keep_a_worktree_without_a_merged_pr(env):
    wt = add_worktree(env["repo"], "pushed-only", push=True)
    install(wt)
    age(wt)
    out = run(env)
    assert wt.exists(), out
    assert "uncommitted changes or untracked files" in out


def test_worktree_under_t3_worktrees_is_scanned_and_removed(env):
    wt = Path(env["env"]["PROJECTS_ROOT"]) / ".t3-worktrees" / "app" / "t3-abc"
    git(env["repo"], "worktree", "add", "-q", "-b", "t3-abc", str(wt), "main")
    (wt / "work.txt").write_text("w")
    git(wt, "add", ".")
    git(wt, "commit", "-qm", "work")
    env["merged"].write_text(f"t3-abc {git(wt, 'rev-parse', 'HEAD')}\n")
    install(wt)
    out = run(env)
    assert not wt.exists(), out
