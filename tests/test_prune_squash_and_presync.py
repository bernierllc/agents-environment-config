"""scripts/prune-merged-worktrees.sh: merged proof by head SHA, and the origin backup/<n>-pre-sync* pass.

Real git repos with a real bare origin; `gh` is the one third-party boundary and is stubbed on PATH.
"""

import os
import subprocess
from pathlib import Path

import pytest

from tests.test_prune_branch_pass import GIT_ENV, SCRIPT, git, make_branch, run_script, setup_repo

FAKE_GH = """#!/bin/bash
[ "$1" = api ] && { echo "5000 2000-01-01T00:00:00Z"; exit 0; }
[ "$1" = repo ] && { printf main; exit 0; }
[ "$2" = view ] && { [ ! -f "$FAKE_GH_DIR/on_view" ] || . "$FAKE_GH_DIR/on_view"; cat "$FAKE_GH_DIR/pr$3"; exit; }
state=""; head=""; search=""
while [ $# -gt 0 ]; do
  [ "$1" = "--state" ] && state="$2"
  [ "$1" = "--head" ] && head="$2"
  [ "$1" = "--search" ] && search="$2"
  shift
done
[ -f "$FAKE_GH_DIR/fail_$state" ] && exit 1
if [ -n "$search" ]; then grep -- " $search$" "$FAKE_GH_DIR/by_search" 2>/dev/null
elif [ -n "$head" ]; then awk -v b="$head" '$1==b{print $2}' "$FAKE_GH_DIR/by_head" 2>/dev/null
else cat "$FAKE_GH_DIR/$state" 2>/dev/null; fi
true
"""


def run(root, tmp_path, dry_run="0", hold=None, low_disk_gb="0", **files):
    bin_dir, data = tmp_path / "bin", tmp_path / "ghdata"
    bin_dir.mkdir(exist_ok=True)
    data.mkdir(exist_ok=True)
    (bin_dir / "gh").write_text(FAKE_GH)
    (bin_dir / "gh").chmod(0o755)
    for stale in data.iterdir():
        stale.unlink()
    for name, text in files.items():
        (data / name).write_text(text)
    env = {**os.environ, **GIT_ENV, "PATH": f"{bin_dir}:{os.environ['PATH']}", "PROJECTS_ROOT": str(root),
           "DRY_RUN": dry_run, "FAKE_GH_DIR": str(data), "LOW_DISK_GB": low_disk_gb}
    env.pop("PRUNE_HOLD_FILE", None)
    if hold is not None:
        (tmp_path / "hold").write_text(hold)
        env["PRUNE_HOLD_FILE"] = str(tmp_path / "hold")
    return subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, env=env, check=True).stdout


def add_worktree(repo, tmp_path, name, *args, idle=True):
    wt = tmp_path / name
    git(repo, "worktree", "add", "-q", str(wt), *args)
    if idle:
        gitdir = Path(git(wt, "rev-parse", "--absolute-git-dir"))
        for f in (wt, gitdir / "index", gitdir / "HEAD", gitdir / "logs" / "HEAD"):
            if f.exists():
                os.utime(f, (1_000_000, 1_000_000))
    return wt


def test_detached_and_renamed_worktrees_at_a_merged_head_are_removed(tmp_path):
    root, repo = setup_repo(tmp_path)
    tip = make_branch(repo, "feat/x")
    detached = add_worktree(repo, tmp_path, "detached", "--detach", tip)
    renamed = add_worktree(repo, tmp_path, "renamed", "-b", "local/name", tip)
    out = run(root, tmp_path, merged=f"feat/x {tip}\n")
    assert not detached.exists() and not renamed.exists(), out


@pytest.mark.parametrize("low_disk_gb", ["0", "1000000"])
def test_branch_without_own_commits_waits_the_idle_age(tmp_path, low_disk_gb):
    root, repo = setup_repo(tmp_path)
    tip = git(repo, "rev-parse", "main")
    # both proofs match: a reused name whose merged head is this tip, and a tip that is live on origin
    wt = add_worktree(repo, tmp_path, "fresh", "-b", "feat/next", tip, idle=False)
    out = run(root, tmp_path, low_disk_gb=low_disk_gb, merged=f"feat/next {tip}\n")
    assert wt.exists() and "no commits of its own" in out, out

    gitdir = Path(git(wt, "rev-parse", "--absolute-git-dir"))
    for f in (wt, gitdir / "index", gitdir / "HEAD", gitdir / "logs" / "HEAD"):
        os.utime(f, (1_000_000, 1_000_000))
    out = run(root, tmp_path, low_disk_gb=low_disk_gb, merged=f"feat/next {tip}\n")
    assert not wt.exists(), out


def test_recent_dirty_open_or_promotion_heads_are_kept(tmp_path):
    root, repo = setup_repo(tmp_path)
    tip = make_branch(repo, "feat/x")
    promo = make_branch(repo, "feat/promo")
    recent = add_worktree(repo, tmp_path, "recent", "--detach", tip, idle=False)
    dirty = add_worktree(repo, tmp_path, "dirty", "--detach", tip)
    (dirty / "new.txt").write_text("x")
    from_promo = add_worktree(repo, tmp_path, "promo", "-b", "new/work", promo)
    run(root, tmp_path, merged=f"feat/x {tip}\nstaging {promo}\n")
    assert recent.exists() and dirty.exists() and from_promo.exists()
    open_wt = add_worktree(repo, tmp_path, "open", "--detach", tip)
    run(root, tmp_path, merged=f"feat/x {tip}\n", open=f"feat/other {tip}\n")
    assert open_wt.exists()


def test_reused_branch_name_and_truncated_merged_list(tmp_path):
    root, repo = setup_repo(tmp_path)
    old = make_branch(repo, "feat/reused")
    far = make_branch(repo, "feat/far")
    reused = add_worktree(repo, tmp_path, "reused", "feat/reused", idle=False)
    beyond = add_worktree(repo, tmp_path, "beyond", "feat/far", idle=False)
    filler = "".join(f"feat/f{i} {'0' * 40}\n" for i in range(1000))
    out = run(root, tmp_path, merged=f"feat/reused {'1' * 40}\nfeat/reused {old}\n{filler}",
              by_head=f"feat/far {far}\n")
    assert not reused.exists() and not beyond.exists(), out


def commit(repo, name, text):
    (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", name)
    return git(repo, "rev-parse", "HEAD")


def presync_setup(tmp_path):
    """PR 7 was squash-merged and its branch deleted; returns (root, repo, origin, pr_head)."""
    root, repo = setup_repo(tmp_path)
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "-b", "pr")
    first = commit(repo, "a.py", "if x:\n    y()\n")
    head = commit(repo, "b.txt", "b\n")
    git(repo, "push", "-q", "origin", f"{first}:refs/heads/backup/7-pre-sync", "pr:refs/pull/7/head")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--squash", "pr")
    git(repo, "commit", "-q", "-m", "squash")
    git(repo, "push", "-q", "origin", "main")
    return root, repo, origin, head


def push_backup(repo, name, base, filename, text):
    git(repo, "checkout", "-q", "--detach", base)
    sha = commit(repo, filename, text)
    git(repo, "push", "-q", "origin", f"{sha}:refs/heads/{name}")
    git(repo, "checkout", "-q", "main")


def remote_branches(origin):
    return set(git(origin, "for-each-ref", "--format=%(refname:short)", "refs/heads").split())


def test_presync_backups_are_deleted_only_when_contained(tmp_path):
    root, repo, origin, head = presync_setup(tmp_path)
    init = git(repo, "rev-list", "--max-parents=0", "main")
    # the PR's first commit redone under another sha: its file is identical on main
    push_backup(repo, "backup/7-pre-sync2", init, "a.py", "if x:\n    y()\n")
    # differs only in indentation: not the same work
    push_backup(repo, "backup/7-pre-sync-3", init, "a.py", "if x:\n  y()\n")
    push_backup(repo, "backup/7-pre-sync-4", head, "only.txt", "unique\n")
    push_backup(repo, "backup/8-pre-sync", head, "open.txt", "x\n")
    pr = {"pr7": f"MERGED {head} main", "pr8": f"OPEN {head} main"}

    out = run(root, tmp_path, dry_run="1", **pr)
    assert "would   remote branch backup/7-pre-sync " in out, out
    assert len(remote_branches(origin)) == 6

    out = run(root, tmp_path, **pr)
    assert remote_branches(origin) == {"main", "backup/7-pre-sync-3", "backup/7-pre-sync-4", "backup/8-pre-sync"}, out
    assert "keep    remote branch backup/7-pre-sync-4  (unique work" in out


def test_held_presync_backup_is_kept(tmp_path):
    root, repo, origin, head = presync_setup(tmp_path)
    out = run(root, tmp_path, hold="backup/7-pre-sync\n", pr7=f"MERGED {head} main")
    assert "backup/7-pre-sync" in remote_branches(origin)
    assert "held" in out


@pytest.mark.parametrize("view", [
    "CLOSED {head} main",   # closed without merging
    None,                   # gh pr view fails
    "",                     # gh answers nothing
    "something unexpected",
])
def test_presync_backup_is_kept_without_a_merged_answer(tmp_path, view):
    root, repo, origin, head = presync_setup(tmp_path)
    files = {} if view is None else {"pr7": view.format(head=head)}
    out = run(root, tmp_path, **files)
    assert "backup/7-pre-sync" in remote_branches(origin), out
    assert "keep    remote branch backup/7-pre-sync " in out, out


def test_presync_pr_number_is_not_matched_by_prefix(tmp_path):
    root, repo, origin, head = presync_setup(tmp_path)
    push_backup(repo, "backup/70-pre-sync", head, "seventy.txt", "x\n")
    out = run(root, tmp_path, pr7=f"MERGED {head} main", pr70=f"OPEN {head} main")
    assert remote_branches(origin) == {"main", "backup/70-pre-sync"}, out


@pytest.mark.parametrize("main_edit, kept", [(None, False), ("top\nmiddle\nfeature\nlater\n", True)])
def test_rebased_snapshot_needs_identical_content_not_a_matching_patch(tmp_path, main_edit, kept):
    root, repo, origin, head = presync_setup(tmp_path)
    old = commit(repo, "same.txt", "top\nmiddle\n")
    git(repo, "push", "-q", "origin", "main")
    push_backup(repo, "backup/7-pre-sync-rebase", old, "same.txt", "top\nmiddle\nfeature\n")
    commit(repo, "other.txt", "main moved\n")
    commit(repo, "same.txt", "top\nmiddle\nfeature\n")  # the same patch lands on main
    if main_edit:
        commit(repo, "same.txt", main_edit)
    git(repo, "push", "-q", "origin", "main")
    out = run(root, tmp_path, pr7=f"MERGED {head} main")
    assert ("backup/7-pre-sync-rebase" in remote_branches(origin)) is kept, out


def test_same_patch_in_a_different_file_state_is_unique_work(tmp_path):
    root, repo, origin, head = presync_setup(tmp_path)
    lines = "".join(f"l{i}\n" for i in range(20))
    old = commit(repo, "same.txt", lines)
    git(repo, "push", "-q", "origin", "main")
    push_backup(repo, "backup/7-pre-sync-sameline", old, "same.txt", lines + "added\n")
    commit(repo, "same.txt", "new first line\n" + lines)
    commit(repo, "same.txt", "new first line\n" + lines + "added\n")  # same patch, other file state
    git(repo, "push", "-q", "origin", "main")
    out = run(root, tmp_path, pr7=f"MERGED {head} main")
    assert "backup/7-pre-sync-sameline" in remote_branches(origin), out


@pytest.mark.parametrize("found", [True, False])
def test_detached_worktree_beyond_the_truncated_merged_list(tmp_path, found):
    root, repo = setup_repo(tmp_path)
    tip = make_branch(repo, "feat/far")
    wt = add_worktree(repo, tmp_path, "far", "--detach", tip)
    filler = "".join(f"feat/f{i} {'0' * 40}\n" for i in range(1000))
    out = run(root, tmp_path, merged=filler, by_search=f"feat/far {tip}\n" if found else "")
    assert wt.exists() is not found, out
    assert found or f"keep    {wt}" in out, out


def test_hold_can_name_a_backup_that_only_a_submodule_origin_has(tmp_path):
    root, repo = setup_repo(tmp_path)
    lib, origin = tmp_path / "lib", tmp_path / "lib.git"
    subprocess.run(["git", "init", "-q", "-b", "main", str(lib)], check=True)
    commit(lib, "l.txt", "l\n")
    subprocess.run(["git", "clone", "-q", "--bare", str(lib), str(origin)], check=True)
    git(origin, "branch", "backup/9-pre-sync", "main")
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(origin), "vendor/lib")
    git(repo, "commit", "-q", "-m", "submodule")
    out = run(root, tmp_path, hold="backup/9-pre-sync\n")
    assert "keep    remote branch backup/9-pre-sync  (held" in out, out


@pytest.mark.parametrize("after", [None, "b\n"])
def test_backup_history_with_deleted_or_reverted_work_is_kept(tmp_path, after):
    root, repo, origin, head = presync_setup(tmp_path)
    name = "work.py" if after is None else "b.txt"
    git(repo, "checkout", "-q", "--detach", head)
    commit(repo, name, "hours of work\n")
    if after is None:
        git(repo, "rm", "-q", name)
        git(repo, "commit", "-q", "-m", "drop")
    else:
        commit(repo, name, after)
    git(repo, "push", "-q", "origin", "HEAD:refs/heads/backup/7-pre-sync-history")
    git(repo, "checkout", "-q", "main")
    out = run(root, tmp_path, pr7=f"MERGED {head} main")
    assert "backup/7-pre-sync-history" in remote_branches(origin), out


def test_backup_that_moves_after_the_check_survives_the_delete(tmp_path):
    root, repo, origin, head = presync_setup(tmp_path)
    move = f"git -C '{origin}' update-ref refs/heads/backup/7-pre-sync {head}\n"
    out = run(root, tmp_path, pr7=f"MERGED {head} main", on_view=move)
    assert "backup/7-pre-sync" in remote_branches(origin), out
    assert "FAILED  remote branch backup/7-pre-sync " in out and "removed remote" not in out, out


def test_refused_backup_delete_is_not_reported_as_removed(tmp_path):
    root, repo, origin, head = presync_setup(tmp_path)
    hook = origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    out = run(root, tmp_path, pr7=f"MERGED {head} main")
    assert "FAILED  remote branch backup/7-pre-sync " in out and "removed remote" not in out, out


def test_backup_is_kept_when_open_prs_cannot_be_listed(tmp_path):
    root, repo, origin, head = presync_setup(tmp_path)
    out = run(root, tmp_path, pr7=f"MERGED {head} main", fail_open="")
    assert "backup/7-pre-sync" in remote_branches(origin), out
    assert "gh pr list --state open failed" in out, out


def test_unreadable_origin_is_reported(tmp_path):
    root, repo, origin, head = presync_setup(tmp_path)
    git(repo, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    out = run(root, tmp_path, pr7=f"MERGED {head} main")
    assert "could not read origin" in out, out


@pytest.mark.parametrize("name", ["production", "trunk"])
def test_long_lived_and_default_branch_worktrees_are_kept(tmp_path, name):
    root, repo = setup_repo(tmp_path)
    tip = make_branch(repo, "feat/x")
    wt = add_worktree(repo, tmp_path, "long", "-b", name, tip)
    out = run_script(root, tmp_path, f"feat/x {tip}\n{name} {tip}\n", "", default="trunk")
    assert wt.exists() and "long-lived branch" in out, out


def test_detached_worktree_with_a_left_behind_commit_is_kept(tmp_path):
    root, repo = setup_repo(tmp_path)
    tip = make_branch(repo, "feat/x")
    wt = add_worktree(repo, tmp_path, "left", "--detach", tip, idle=False)
    commit(wt, "extra.txt", "only here\n")
    git(wt, "checkout", "-q", "--detach", tip)
    gitdir = Path(git(wt, "rev-parse", "--absolute-git-dir"))
    for f in (wt, gitdir / "index", gitdir / "HEAD", gitdir / "logs" / "HEAD"):
        os.utime(f, (1_000_000, 1_000_000))
    out = run(root, tmp_path, merged=f"feat/x {tip}\n")
    assert wt.exists() and "no ref contains" in out, out
