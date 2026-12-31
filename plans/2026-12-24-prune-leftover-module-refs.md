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

The shared proof must also carry what the checked-out path requires today: no linked worktrees (the module repo's own
`worktrees/` directory) and no stash.

**Enumeration must fail closed (found in review).** The checked-out path reads the refs through a `while read` over a process
substitution (`git rev-parse HEAD; git for-each-ref ...`, around lines 347-355) and never checks that the enumeration
succeeded. A repo git cannot read (for example `core.worktree` pointing at a missing path, which removing a submodule
leaves behind) emits nothing, the loop never runs, and the proof passes with no refs checked. The shared proof must test
that enumeration succeeded and that the ref set is non-empty before it can return "safe". Extracting it fixes the
checked-out path too; the test for it pins both paths.

## Affected surfaces

- `scripts/prune-merged-worktrees.sh`: the nested-repo check, the `modules` loop, and the header comment near lines 279-281
  ("every module repo must be one of the checked checkouts"), which goes stale.
- `tests/test_prune_merged_worktrees_script.py`: update the case at line 319 that pins the old reason string ("holds
  submodule repo old with no checked checkout"). Add the leftover-module shape (nothing ahead of a live remote branch →
  removed) and the unsafe shapes (a local commit no remote branch contains, an unreadable remote, a ref that is not a
  commit, an unreadable repo with no enumerable refs, a leftover repo with a linked worktree or a stash → kept).
- The Scripts entry for the prune script, in every generated agent file that carries it (`CLAUDE.md`, `AGENTS.md`,
  `GEMINI.md`, `QWEN.md`; one clause). Check whether `scripts/generate-agent-files.py` should own the text instead of
  four hand-kept copies.

## Open question

A hold (`PRUNE_HOLD_FILE`) on a submodule's path or branch is honoured while the submodule is checked out. A deinited
submodule has no checkout to match, so state whether the hold should apply to the leftover repo by its path; either answer
needs a test.

## Done when

Worktrees holding only a safe leftover module repo prune on the next scheduled run, and each unsafe shape above has a test that keeps the worktree.
