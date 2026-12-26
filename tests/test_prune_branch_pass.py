"""scripts/prune-merged-worktrees.sh: the worktree-less pass deletes only proven-merged branches.

Runs the real script against real git repos. `gh` is the one third-party boundary, so a stub
on PATH answers `gh pr list --state merged|open` from environment variables.
"""

import os
import shutil
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "prune-merged-worktrees.sh"

FAKE_GH = """#!/bin/bash
state=""
[ "$1" = repo ] && { printf '%s' "${FAKE_GH_DEFAULT-main}"; exit 0; }
while [ $# -gt 0 ]; do
  [ "$1" = "--state" ] && state="$2"
  shift
done
if [ "$state" = merged ]; then printf '%s' "$FAKE_GH_MERGED"; else printf '%s' "$FAKE_GH_OPEN"; fi
"""

GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
}


def git(repo, *args):
    out = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                         text=True, env={**os.environ, **GIT_ENV})
    return out.stdout.strip()


def make_branch(repo, name, extra_commit=False):
    git(repo, "checkout", "-q", "-b", name, "main")
    (repo / f"{name.replace('/', '_')}.txt").write_text(name)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", name)
    tip = git(repo, "rev-parse", "HEAD")
    if extra_commit:
        (repo / "more.txt").write_text(name)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", f"{name} more")
    git(repo, "checkout", "-q", "main")
    return tip


def run_script(root, tmp_path, merged, open_, dry_run="0", default="main"):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh = bin_dir / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "PROJECTS_ROOT": str(root),
           "DRY_RUN": dry_run, "FAKE_GH_MERGED": merged, "FAKE_GH_OPEN": open_,
           "FAKE_GH_DEFAULT": default}
    return subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, env=env, check=True).stdout


def setup_repo(tmp_path):
    root = tmp_path / "projects"
    repo = root / "proj"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    (repo / "README").write_text("x")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    return root, repo


def branches(repo):
    return set(git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").split())


def test_worktreeless_pass_deletes_only_proven_merged_branches(tmp_path):
    root, repo = setup_repo(tmp_path)
    merged_tip = make_branch(repo, "feat/merged")
    # the PR merged feat/moved at its first commit (what make_branch returns), so the local tip is
    # past it: unpushed work
    merged_moved_sha = make_branch(repo, "feat/moved", extra_commit=True)
    assert git(repo, "rev-parse", "feat/moved") != merged_moved_sha
    reused_tip = make_branch(repo, "feat/reused")
    make_branch(repo, "feat/unmerged")

    merged = (f"feat/merged {merged_tip}\nfeat/moved {merged_moved_sha}\n"
              f"feat/reused {reused_tip}\n")
    open_ = "feat/reused deadbeef\n"
    out = run_script(root, tmp_path, merged, open_)

    assert branches(repo) == {"main", "feat/moved", "feat/reused", "feat/unmerged"}
    assert "removed branch feat/merged" in out
    assert "keep    branch feat/moved" in out
    assert "keep    branch feat/reused" in out


def test_worktreeless_pass_dry_run_deletes_nothing(tmp_path):
    root, repo = setup_repo(tmp_path)
    tip = make_branch(repo, "feat/merged")
    out = run_script(root, tmp_path, f"feat/merged {tip}\n", "", dry_run="1")
    assert "would   branch feat/merged" in out
    assert "feat/merged" in branches(repo)


def test_long_lived_branch_named_by_a_merged_promotion_pr_is_never_deleted(tmp_path):
    root, repo = setup_repo(tmp_path)
    # a staging -> main promotion PR is a merged PR whose head branch is "staging"
    git(repo, "branch", "staging")
    tip = git(repo, "rev-parse", "staging")
    out = run_script(root, tmp_path, f"staging {tip}\n", "")
    assert "staging" in branches(repo)
    assert "removed branch staging" not in out


def test_default_branch_with_a_nonstandard_name_is_never_deleted(tmp_path):
    # no origin remote, so there is no local origin/HEAD to read; GitHub names the default branch
    root, repo = setup_repo(tmp_path)
    git(repo, "branch", "trunk")
    tip = git(repo, "rev-parse", "trunk")
    out = run_script(root, tmp_path, f"trunk {tip}\n", "", default="trunk")
    assert "trunk" in branches(repo)
    assert "removed branch trunk" not in out


def test_branch_pass_fails_closed_when_the_default_branch_is_unknown(tmp_path):
    root, repo = setup_repo(tmp_path)
    tip = make_branch(repo, "feat/merged")
    out = run_script(root, tmp_path, f"feat/merged {tip}\n", "", default="")
    assert "feat/merged" in branches(repo)
    assert "could not determine the default branch" in out


def test_branch_held_by_a_worktree_is_left_to_the_worktree_pass(tmp_path):
    root, repo = setup_repo(tmp_path)
    tip = make_branch(repo, "feat/held")
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", str(wt), "feat/held")
    (wt / "dirty.txt").write_text("uncommitted")
    out = run_script(root, tmp_path, f"feat/held {tip}\n", "")
    assert "feat/held" in branches(repo)
    # the worktree pass keeps the dirty tree (and so its branch); the branch pass must not touch it
    assert (wt / "dirty.txt").read_text() == "uncommitted"
    assert "removed branch feat/held" not in out


def test_branch_whose_tip_moves_after_the_check_is_not_deleted(tmp_path):
    # another process lands a commit on the branch after the tip snapshot was taken; the compare-and-delete
    # (update-ref -d with the proven sha) must refuse it (the wrapper advances the ref just before the delete)
    root, repo = setup_repo(tmp_path)
    tip = make_branch(repo, "feat/merged")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    wrapper = bin_dir / "git"
    wrapper.write_text(f"""#!/bin/bash
REAL={shutil.which("git")}
for a in "$@"; do [ "$a" = update-ref ] && adv=1; done
if [ -n "$adv" ] && [ ! -e "{tmp_path}/advanced" ]; then
  touch "{tmp_path}/advanced"
  export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.com GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.com
  new=$($REAL -C "{repo}" commit-tree -p {tip} -m late "{tip}^{{tree}}")
  $REAL -C "{repo}" update-ref refs/heads/feat/merged "$new"
fi
exec $REAL "$@"
""")
    wrapper.chmod(0o755)
    out = run_script(root, tmp_path, f"feat/merged {tip}\n", "")
    assert (tmp_path / "advanced").exists()
    assert "feat/merged" in branches(repo)
    assert git(repo, "rev-parse", "feat/merged") != tip
    assert "removed branch feat/merged" not in out


def test_a_symbolic_branch_ref_is_kept_and_its_target_is_not_deleted_through_it(tmp_path):
    # refs/heads/feat/alias -> refs/heads/feat/merged: a delete through the alias would remove the target's ref
    root, repo = setup_repo(tmp_path)
    tip = make_branch(repo, "feat/merged")
    git(repo, "symbolic-ref", "refs/heads/feat/alias", "refs/heads/feat/merged")
    out = run_script(root, tmp_path, f"feat/alias {tip}\n", "")
    assert {"feat/merged", "feat/alias"} <= branches(repo), out
    assert git(repo, "rev-parse", "feat/merged") == tip
    assert "removed branch" not in out and "keep    branch feat/alias" in out, out


def test_a_branch_checked_out_after_the_snapshot_is_not_deleted(tmp_path):
    # a worktree is created on the branch after the pass listed the checked-out branches; the occupancy check
    # right before the delete must see it (update-ref -d has no checkout protection of its own)
    root, repo = setup_repo(tmp_path)
    tip = make_branch(repo, "feat/merged")
    wt = tmp_path / "late-wt"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    wrapper = bin_dir / "git"
    wrapper.write_text(f"""#!/bin/bash
REAL={shutil.which("git")}
for a in "$@"; do [ "$a" = symbolic-ref ] && adv=1; done
if [ -n "$adv" ] && [ ! -e "{tmp_path}/advanced" ]; then
  touch "{tmp_path}/advanced"
  $REAL -C "{repo}" worktree add -q "{wt}" feat/merged
fi
exec $REAL "$@"
""")
    wrapper.chmod(0o755)
    out = run_script(root, tmp_path, f"feat/merged {tip}\n", "")
    assert (tmp_path / "advanced").exists() and wt.exists(), out
    assert "feat/merged" in branches(repo) and "removed branch feat/merged" not in out, out
