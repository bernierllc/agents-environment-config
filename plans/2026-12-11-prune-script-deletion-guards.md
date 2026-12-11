# Prune script: deletion guards that Codex high found on PR 252

Status: planned, not started. Owner: Traffic Cop (agents-environment-config). Priority: follows PR 252.

Found by the Codex high review of PR 252 (head 3e172231). Each item predates that PR. The dry-run registration prune and the
`show-ref --exists` / argument / repository-count items were fixed in PR 252 itself; the three below are not.

## Root cause

`scripts/prune-merged-worktrees.sh` proves "safe to delete" with checks that git can bypass or that race:

1. **Hidden tracked edits.** `git update-index --assume-unchanged` (or `skip-worktree`) hides a tracked edit from
   `git status --porcelain`, so `tree_clean` passes and `git worktree remove` deletes the edit.
2. **Branch deletion race.** `branch -D` deletes whatever the ref points to now. A commit landing between the tip check and the
   delete is lost (both in `remove_worktree` and in the branch-only pass).
3. **Self-referencing remote.** A remote whose URL is the repo's own path advertises the local tip, so the pushed-tip check
   passes for an unpushed branch.

## Correct fix

1. `tree_clean` also fails on any path listed by `git ls-files -v` with a lowercase flag (assume-unchanged) or `S` (skip-worktree).
2. Delete with `git update-ref -d refs/heads/<b> <expected-tip>` after `worktree remove` has released the branch, and in the
   remove_worktree path recheck the tip against the proven one (it never rechecks today).
3. The pushed check resolves each remote URL to a real path and ignores any that equals the repo's git dir or a worktree.

## Affected surfaces

`scripts/prune-merged-worktrees.sh` (`tree_clean`, `remove_worktree`, branch-only pass, pushed-tip check) and
`tests/test_prune_merged_worktrees_script.py` (one fixture test per item, offline).

## Steps

1. Fixture tests that fail on the current script (one per item).
2. The three fixes above; rerun the prune tests.
