"""scripts/prune-merged-worktrees.sh: PRUNE_DECLARED_FILE removes a no-PR worktree its owner declared done.

Real git repos; `gh` is the one third-party boundary and is stubbed on PATH (no PR is merged or open).
"""

import os
import subprocess
from pathlib import Path

import pytest

from tests.test_prune_branch_pass import GIT_ENV, SCRIPT, git, make_branch, setup_repo
from tests.test_prune_squash_and_presync import add_worktree

URL = "https://example.com/declared/1"

FAKE_GH = """#!/bin/bash
[ "$1" = api ] && { echo "5000 2000-01-01T00:00:00Z"; exit 0; }
[ "$1" = repo ] && { printf main; exit 0; }
if [ "$1" = pr ] && [ "$2" = list ]; then
  case " $* " in
    *" .[].number "*) [ -n "${FAKE_PR_NUMBER:-}" ] && echo "$FAKE_PR_NUMBER"; exit "${FAKE_PR_EXIT:-0}" ;;
    *" open "*) [ -n "${FAKE_OPEN:-}" ] && echo "$FAKE_OPEN"; exit 0 ;;
  esac
fi
exit 0
"""


def run(root, tmp_path, declared=None, dry_run="0", check=True, hold=None, **fake):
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
    if hold is not None:
        env["PRUNE_HOLD_FILE"] = str(hold)
    env.update({k.upper(): str(v) for k, v in fake.items()})
    return subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, env=env, check=check)


def declare(tmp_path, repo, branch, patch_text=None, url=URL):
    patch = tmp_path / "saved.patch"
    patch.write_text(git(repo, "format-patch", "--stdout", f"main..{branch}") + "\n"
                     if patch_text is None else patch_text)
    declared = tmp_path / "declared"
    declared.write_text(f"{branch}\t{url}\t{patch}\n")
    return declared, patch


def make_idle(wt):
    """Age the worktree's git files again after a commit, so the idle threshold does not mask the reason under test."""
    gitdir = Path(git(wt, "rev-parse", "--absolute-git-dir"))
    for f in (wt, gitdir / "index", gitdir / "HEAD", gitdir / "logs" / "HEAD"):
        if f.exists():
            os.utime(f, (1_000_000, 1_000_000))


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
    make_idle(wt)
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and "nor rebuilt by the saved patch" in out, out


def test_dirty_tree_keeps_it(fixture, tmp_path):
    root, repo, wt = fixture
    declared, _ = declare(tmp_path, repo, "feat/done")
    (wt / "scratch.txt").write_text("uncommitted")
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and "uncommitted changes or untracked files" in out and "declared done but" not in out, out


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
    "feat/done\thttps://example.com/x\t/tmp/p\r\n",          # CRLF line ending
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


def test_stale_local_origin_ref_is_not_trusted(tmp_path):
    root, repo = setup_repo(tmp_path)
    first = git(repo, "rev-parse", "main")
    make_branch(repo, "feat/landed")
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(repo), str(bare)], check=True)
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "merge", "-q", "--ff-only", "feat/landed")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "push", "-q", "origin", "--delete", "feat/landed")
    git(repo, "fetch", "-q", "origin")  # refs/remotes/origin/main now contains feat/landed
    git(repo, "push", "-q", "-f", "origin", f"{first}:refs/heads/main")  # the remote moves back: the commit is on no live ref
    wt = add_worktree(repo, tmp_path, "wt", "feat/landed")
    patch = tmp_path / "junk.patch"
    patch.write_text("From 0000000000000000000000000000000000000000 Mon Sep 17 00:00:00 2001\n")
    declared = tmp_path / "declared"
    declared.write_text(f"feat/landed\t{URL}\t{patch}\n")
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and "declared done but" in out, out


def test_patch_of_only_the_last_commit_keeps_a_two_commit_branch(tmp_path):
    root, repo = setup_repo(tmp_path)
    make_branch(repo, "feat/two", extra_commit=True)
    wt = add_worktree(repo, tmp_path, "wt", "feat/two")
    declared, _ = declare(tmp_path, repo, "feat/two", patch_text=git(repo, "format-patch", "--stdout", "-1", "feat/two") + "\n")
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and "nor rebuilt by the saved patch" in out, out


def test_patch_with_only_the_from_header_keeps_it(fixture, tmp_path):
    root, repo, wt = fixture
    head = git(wt, "rev-parse", "HEAD")
    declared, _ = declare(tmp_path, repo, "feat/done", patch_text=f"From {head} Mon Sep 17 00:00:00 2001\n")
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and "nor rebuilt by the saved patch" in out, out


def test_another_branchs_patch_quoting_the_head_sha_keeps_it(fixture, tmp_path):
    root, repo, wt = fixture
    head = git(wt, "rev-parse", "HEAD")
    make_branch(repo, "feat/other")
    foreign = git(repo, "format-patch", "--stdout", "main..feat/other") + f"\nFrom {head} quoted in a message\n"
    declared, _ = declare(tmp_path, repo, "feat/done", patch_text=foreign)
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and "nor rebuilt by the saved patch" in out, out


def test_merge_commit_in_the_branch_keeps_it(tmp_path):
    root, repo = setup_repo(tmp_path)
    make_branch(repo, "feat/side")
    make_branch(repo, "feat/merged")
    git(repo, "checkout", "-q", "feat/merged")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge side", "feat/side")
    git(repo, "checkout", "-q", "main")
    wt = add_worktree(repo, tmp_path, "wt", "feat/merged")
    declared, _ = declare(tmp_path, repo, "feat/merged")  # a format-patch of the non-merge commits rebuilds the same tree
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and "a merge commit" in out, out


def test_patch_saved_inside_the_worktree_keeps_it(fixture, tmp_path):
    root, repo, wt = fixture
    (repo / ".git" / "info" / "exclude").write_text("*.patch\n")  # an ignored patch leaves the tree clean
    patch = wt / "saved.patch"
    patch.write_text(git(repo, "format-patch", "--stdout", "main..feat/done") + "\n")
    declared = tmp_path / "declared"
    declared.write_text(f"feat/done\t{URL}\t{patch}\n")
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and patch.exists() and "inside the worktree" in out, out


def test_patch_reached_through_a_symlink_into_the_worktree_keeps_it(fixture, tmp_path):
    root, repo, wt = fixture
    (repo / ".git" / "info" / "exclude").write_text("*.patch\n")
    (wt / "saved.patch").write_text(git(repo, "format-patch", "--stdout", "main..feat/done") + "\n")
    alias = tmp_path / "alias.patch"
    alias.symlink_to(wt / "saved.patch")
    declared = tmp_path / "declared"
    declared.write_text(f"feat/done\t{URL}\t{alias}\n")
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and "inside the worktree" in out, out


def test_branch_name_that_is_a_suffix_of_another_is_not_a_duplicate(fixture, tmp_path):
    root, repo, wt = fixture
    _, patch = declare(tmp_path, repo, "feat/done")
    declared = tmp_path / "declared"
    declared.write_text(f"team/feat/done\t{URL}\t{patch}\nfeat/done\t{URL}\t{patch}\n")
    res = run(root, tmp_path, declared, check=False)
    assert res.returncode == 0 and not wt.exists(), res.stdout + res.stderr


def test_not_idle_long_enough_keeps_it(tmp_path):
    root, repo = setup_repo(tmp_path)
    make_branch(repo, "feat/done")
    wt = add_worktree(repo, tmp_path, "wt", "feat/done", idle=False)
    declared, _ = declare(tmp_path, repo, "feat/done")
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and "declared done but idle only" in out, out


def test_branch_with_a_pr_in_any_state_follows_the_normal_rules(fixture, tmp_path):
    root, repo, wt = fixture
    declared, _ = declare(tmp_path, repo, "feat/done")
    out = run(root, tmp_path, declared, fake_pr_number="7").stdout
    assert wt.exists() and "has PR #7" in out, out


def test_gh_failing_on_the_pr_check_keeps_it(fixture, tmp_path):
    root, repo, wt = fixture
    declared, _ = declare(tmp_path, repo, "feat/done")
    out = run(root, tmp_path, declared, fake_pr_exit="1").stdout
    assert wt.exists() and "could not say whether the branch has a PR" in out, out


def test_open_pr_keeps_it(fixture, tmp_path):
    root, repo, wt = fixture
    declared, _ = declare(tmp_path, repo, "feat/done")
    out = run(root, tmp_path, declared, fake_open="feat/done 1111111111111111111111111111111111111111").stdout
    assert wt.exists() and "an open PR uses the branch name" in out, out


def test_held_worktree_is_kept(fixture, tmp_path):
    root, repo, wt = fixture
    declared, _ = declare(tmp_path, repo, "feat/done")
    hold = tmp_path / "hold"
    hold.write_text("feat/done\n")
    out = run(root, tmp_path, declared, hold=hold).stdout
    assert wt.exists() and "held" in out, out


def test_busy_worktree_is_kept(fixture, tmp_path):
    root, repo, wt = fixture
    declared, _ = declare(tmp_path, repo, "feat/done")
    proc = subprocess.Popen(["sleep", "60"], cwd=wt)
    try:
        out = run(root, tmp_path, declared).stdout
    finally:
        proc.terminate()
        proc.wait()
    assert wt.exists() and "running inside" in out, out


def test_long_lived_branch_is_kept(tmp_path):
    root, repo = setup_repo(tmp_path)
    make_branch(repo, "staging")
    wt = add_worktree(repo, tmp_path, "wt", "staging")
    declared, _ = declare(tmp_path, repo, "staging")
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and "long-lived branch" in out, out


def _patch_in_tree(fixture, tmp_path):
    root, repo, wt = fixture
    (repo / ".git" / "info" / "exclude").write_text("*.patch\n")
    patch = wt / "saved.patch"
    patch.write_text(git(repo, "format-patch", "--stdout", "main..feat/done") + "\n")
    return root, repo, wt, patch


def test_patch_declared_with_other_letter_case_keeps_it(fixture, tmp_path):
    root, repo, wt, patch = _patch_in_tree(fixture, tmp_path)
    if not (tmp_path / "WT").exists():
        pytest.skip("case-sensitive filesystem: the other spelling is a different path")
    declared = tmp_path / "declared"
    declared.write_text(f"feat/done\t{URL}\t{tmp_path / 'WT' / 'saved.patch'}\n")
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and patch.exists() and "inside the worktree" in out, out


def test_patch_declared_through_the_data_volume_firmlink_keeps_it(fixture, tmp_path):
    root, repo, wt, patch = _patch_in_tree(fixture, tmp_path)
    real = os.path.realpath(patch)
    alt = "/System/Volumes/Data" + real
    if not os.path.exists(alt):
        pytest.skip("no /System/Volumes/Data firmlink here")
    declared = tmp_path / "declared"
    declared.write_text(f"feat/done\t{URL}\t{alt}\n")
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and patch.exists() and "inside the worktree" in out, out


def test_newline_in_the_worktree_path_still_detects_a_patch_inside(tmp_path):
    root, repo = setup_repo(tmp_path)
    make_branch(repo, "feat/done")
    wt = add_worktree(repo, tmp_path, "w\nt", "feat/done")
    (repo / ".git" / "info" / "exclude").write_text("*.patch\n")
    (wt / "saved.patch").write_text(git(repo, "format-patch", "--stdout", "main..feat/done") + "\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    alias = outside / "alias.patch"
    alias.symlink_to(wt / "saved.patch")
    declared = tmp_path / "declared"
    declared.write_text(f"feat/done\t{URL}\t{alias}\n")
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and (wt / "saved.patch").exists() and "inside the worktree" in out, out


def test_worktree_name_ending_in_a_newline_still_detects_a_patch_inside(tmp_path):
    root, repo = setup_repo(tmp_path)
    make_branch(repo, "feat/done")
    wt = add_worktree(repo, tmp_path, "wt\n", "feat/done")
    (repo / ".git" / "info" / "exclude").write_text("*.patch\n")
    (wt / "saved.patch").write_text(git(repo, "format-patch", "--stdout", "main..feat/done") + "\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    alias = outside / "alias.patch"
    alias.symlink_to(wt / "saved.patch")
    declared = tmp_path / "declared"
    declared.write_text(f"feat/done\t{URL}\t{alias}\n")
    out = run(root, tmp_path, declared).stdout
    assert wt.exists() and (wt / "saved.patch").exists() and "inside the worktree" in out, out


def test_a_plain_net_diff_is_accepted_as_the_saved_content(fixture, tmp_path):
    root, repo, wt = fixture
    declared, _ = declare(tmp_path, repo, "feat/done", patch_text=git(repo, "diff", "main", "feat/done") + "\n")
    out = run(root, tmp_path, declared).stdout
    assert not wt.exists() and "declared done" in out, out
