# Prune script: deletion guards that Codex high found on PR 252

Status: planned, not started. Owner: Project Manager (agents-environment-config; formerly Traffic Cop). Priority: follows PR 252.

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

4. **Linked worktrees are acted on wherever they live.** The worktree loop checks only that the registered path is a
   directory (`[ -d "$path" ] || continue`, unchanged from staging). That is deliberate for T3 worktrees kept outside
   `$PROJECTS_ROOT` (`~/.t3/worktrees`, `.t3-worktrees`), but a registration that was moved and replaced by an unrelated
   clone at the old path is not re-checked against its repo.
5. **A `.git` symlink or `gitdir:` file in the root can point at an outside clone**, whose registrations are then followed.
   Pre-existing: staging validated no `.git` entry at all.
6. **Hold enumeration** (`PRUNE_HOLD_FILE` branch names) listed branches of a candidate before the candidate validation that
   the cleanup pass applies. Fixed in this PR (both share `valid_candidate` and `submodule_entries`; hold enumeration
   mirrors the cleanup's submodule validation); kept here as the record.
7. **A symlink to a sibling whose name ends in a newline** passes the containment check, because command substitution strips
   the newline from the physical path.
8. **`SCANNED` is a newline-separated list**, so with a `PROJECTS_ROOT` containing a newline a repository can read as already
   scanned and be skipped by cleanup while a hold enumeration still accepts its branch. Unchanged from `origin/staging`;
   the cost is missed cleanup, not a deletion. Fix with the same validated-candidate path (a NUL-safe or per-repo set).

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
3. Items 4-7: after `git worktree list`, require that the worktree's own `.git` file names this repo's git dir
   (`git -C <path> rev-parse --git-common-dir` equals the repo's), and make one `validate_candidate` function (physical path
   under the root, `.git` belongs to the candidate, no newline) that the scan loop, the hold enumeration and the branch-only
   pass all call. Read physical paths with `printf x` sentinels or NUL-delimited output.
