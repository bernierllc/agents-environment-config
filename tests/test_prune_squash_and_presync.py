"""scripts/prune-merged-worktrees.sh: merged proof by head SHA, and the origin backup/<n>-pre-sync* pass.

Real git repos with a real bare origin; `gh` is the one third-party boundary and is stubbed on PATH.
"""

import os
import subprocess
from pathlib import Path

import pytest

from tests.test_prune_branch_pass import GIT_ENV, SCRIPT, git, make_branch, setup_repo

FAKE_GH = """#!/bin/bash
[ "$1" = repo ] && { printf main; exit 0; }
[ "$2" = view ] && { cat "$FAKE_GH_DIR/pr$3"; exit; }
state=""; head=""
while [ $# -gt 0 ]; do
  [ "$1" = "--state" ] && state="$2"
  [ "$1" = "--head" ] && head="$2"
  shift
done
if [ -n "$head" ]; then awk -v b="$head" '$1==b{print $2}' "$FAKE_GH_DIR/by_head" 2>/dev/null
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
    # same patch as the PR's first commit under another sha: contained by patch-id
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
