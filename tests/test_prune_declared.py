"""scripts/prune-merged-worktrees.sh: PRUNE_DECLARED_FILE removes a no-PR worktree its owner declared done.

Real git repos; `gh` is the one third-party boundary and is stubbed on PATH (no PR is merged or open).
"""

import os
import subprocess

import pytest

from tests.test_prune_branch_pass import GIT_ENV, SCRIPT, git, make_branch, setup_repo
from tests.test_prune_squash_and_presync import add_worktree

URL = "https://example.com/declared/1"

FAKE_GH = """#!/bin/bash
[ "$1" = api ] && { echo "5000 2000-01-01T00:00:00Z"; exit 0; }
[ "$1" = repo ] && { printf main; exit 0; }
exit 0
"""


def run(root, tmp_path, declared=None, dry_run="0", check=True):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "gh").write_text(FAKE_GH)
    (bin_dir / "gh").chmod(0o755)
    env = {**os.environ, **GIT_ENV, "PATH": f"{bin_dir}:{os.environ['PATH']}", "PROJECTS_ROOT": str(root),
           "DRY_RUN": dry_run, "LOW_DISK_GB": "0", "XDG_STATE_HOME": str(tmp_path / "state")}
    env.pop("PRUNE_HOLD_FILE", None)
    env.pop("PRUNE_DECLARED_FILE", None)
    if declared is not None:
        env["PRUNE_DECLARED_FILE"] = str(declared)
    return subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, env=env, check=check)


def declare(tmp_path, repo, branch, patch_text=None, url=URL):
    patch = tmp_path / "saved.patch"
    patch.write_text(git(repo, "format-patch", "--stdout", f"main..{branch}") + "\n"
                     if patch_text is None else patch_text)
    declared = tmp_path / "declared"
    declared.write_text(f"{branch}\t{url}\t{patch}\n")
    return declared, patch


@pytest.fixture
def fixture(tmp_path):
    root, repo = setup_repo(tmp_path)
    make_branch(repo, "feat/done")
    wt = add_worktree(repo, tmp_path, "wt", "feat/done")
    return root, repo, wt


def test_declared_with_patch_is_removed_with_its_branch(fixture, tmp_path):
    root, repo, wt = fixture
    declared, _ = declare(tmp_path, repo, "feat/done")
    out = run(root, tmp_path, declared).stdout
    assert not wt.exists() and f"declared done ({URL})" in out, out
    assert "feat/done" not in git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").split()


def test_dry_run_previews_and_removes_nothing(fixture, tmp_path):
    root, repo, wt = fixture
    declared, _ = declare(tmp_path, repo, "feat/done")
    out = run(root, tmp_path, declared, dry_run="1").stdout
    assert wt.exists() and "would   " in out and f"declared done ({URL})" in out, out


def test_without_a_declaration_it_is_kept(fixture, tmp_path):
    root, _, wt = fixture
    out = run(root, tmp_path).stdout
    assert wt.exists() and "no merged PR" in out, out


def test_declaration_for_another_branch_keeps_it(fixture, tmp_path):
    root, repo, wt = fixture
    make_branch(repo, "feat/other")
    declared, _ = declare(tmp_path, repo, "feat/other")
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and "no merged PR" in out, out


def test_missing_patch_keeps_it(fixture, tmp_path):
    root, repo, wt = fixture
    declared, patch = declare(tmp_path, repo, "feat/done")
    patch.unlink()
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and "declared done but the patch file" in out and "missing or unreadable" in out, out


def test_empty_patch_keeps_it(fixture, tmp_path):
    root, repo, wt = fixture
    declared, _ = declare(tmp_path, repo, "feat/done", patch_text="")
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and "declared done but the patch file" in out and "is empty" in out, out


def test_commit_beyond_the_patch_keeps_it(fixture, tmp_path):
    root, repo, wt = fixture
    declared, _ = declare(tmp_path, repo, "feat/done")
    (wt / "extra.txt").write_text("unpushed")
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "unpushed extra")
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and "neither in the saved patch nor on origin" in out, out


def test_dirty_tree_keeps_it(fixture, tmp_path):
    root, repo, wt = fixture
    declared, _ = declare(tmp_path, repo, "feat/done")
    (wt / "scratch.txt").write_text("uncommitted")
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and "uncommitted changes" in out, out


def test_head_already_on_the_base_needs_no_patch_match(tmp_path):
    root, repo = setup_repo(tmp_path)
    make_branch(repo, "feat/landed")
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(repo), str(bare)], check=True)
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "merge", "-q", "--ff-only", "feat/landed")
    (repo / "later.txt").write_text("later")  # main moves on, so HEAD is no live branch tip (not the "pushed" proof)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "later")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "push", "-q", "origin", "--delete", "feat/landed")  # the clone copied it; only main may advertise the commit
    git(repo, "fetch", "-q", "origin")
    wt = add_worktree(repo, tmp_path, "wt", "feat/landed")
    patch = tmp_path / "other.patch"
    patch.write_text("From 0000000000000000000000000000000000000000 Mon Sep 17 00:00:00 2001\n")
    declared = tmp_path / "declared"
    declared.write_text(f"feat/landed\t{URL}\t{patch}\n")
    out = run(root, tmp_path, declared).stdout
    assert not wt.exists() and "declared done" in out, out


@pytest.mark.parametrize("content", [
    "feat/done\thttps://example.com/x\n",                      # two fields
    "feat/done\thttp://example.com/x\t/tmp/p\n",               # not https
    "feat/done\thttps://example.com/x\trelative.patch\n",      # relative patch path
    "feat/done\thttps://example.com/x\t/tmp/p\nfeat/done\thttps://example.com/y\t/tmp/p\n",  # duplicate
    "feat/done\thttps://example.com/x\t/tmp/p\textra\n",      # four fields
])
def test_malformed_file_exits_2_and_removes_nothing(fixture, tmp_path, content):
    root, _, wt = fixture
    declared = tmp_path / "declared"
    declared.write_text(content)
    res = run(root, tmp_path, declared, check=False)
    assert res.returncode == 2 and wt.exists(), res.stdout + res.stderr
    assert "declarations file" in res.stderr + res.stdout


def test_missing_file_exits_2_and_removes_nothing(fixture, tmp_path):
    root, _, wt = fixture
    res = run(root, tmp_path, tmp_path / "nope", check=False)
    assert res.returncode == 2 and wt.exists()
    assert "declarations file" in res.stdout and "removing and stripping nothing" in res.stdout


def test_nul_byte_exits_2(fixture, tmp_path):
    root, _, wt = fixture
    declared = tmp_path / "declared"
    declared.write_bytes(b"feat/done\thttps://example.com/x\t/tmp/p\x00\n")
    res = run(root, tmp_path, declared, check=False)
    assert res.returncode == 2 and wt.exists() and "NUL byte" in res.stderr
