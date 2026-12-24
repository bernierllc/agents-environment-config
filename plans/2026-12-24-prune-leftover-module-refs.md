# prune-merged-worktrees: a leftover submodule repo always keeps the worktree

**Status:** not started.
**Priority:** P2. Finished work is never cleaned up (no data loss; the script fails closed).
**Owner:** AEC maintainers.

## Root cause

`scripts/prune-merged-worktrees.sh`, in the nested-repo check (the `NESTED_WHY` branch around line 367), keeps a merged
worktree whenever `.git/worktrees/<wt>/modules/` holds a module repo that has no checked-out submodule: "holds submodule
repo X with no checked checkout (deinit or removed; its branches would be lost)". It never looks at what the module repo
contains. A checked-out submodule is proven safe by an ancestry check against its live remote branches (the loop just
above it); a deinited one gets no proof at all, so it is kept on every run even when it holds nothing unique.

Reported from a monorepo whose worktrees carry a submodule: four worktrees are MERGED with tip equal to the merged head,
and each holds only a leftover module repo (the submodule was deinited) with a detached HEAD and a `main` equal to
`origin/main`. They are never cleaned up.

## Correct fix

When a module repo has no checked checkout, apply the same proof the checked-out path uses: read the live heads of
every network remote, fetch any missing tip by id, and keep the worktree unless every local ref (HEAD and each
non-remote-tracking ref) is an ancestor of some live tip. A module repo with no network remote, an unreadable remote or an
unfetchable tip stays kept (fail closed). Share the proof between the two paths; do not duplicate it.

## Affected surfaces

- `scripts/prune-merged-worktrees.sh` (nested-repo check and the `modules` loop).
- `tests/test_prune_merged_worktrees_script.py`: add the leftover-module shape (nothing ahead of a live remote branch → removed)
  and the unsafe shapes (a local commit no remote branch contains, an unreadable remote, a ref that is not a commit →
  kept).
- `CLAUDE.md` Scripts entry for the prune script (one clause).

## Done when

Worktrees holding only a safe leftover module repo prune on the next scheduled run, and each unsafe shape above has a test that keeps the worktree.
