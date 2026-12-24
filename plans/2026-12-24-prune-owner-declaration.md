# prune-merged-worktrees: delete a branch its owner declared done and superseded

**Status:** not started.
**Priority:** P2. Finished work is kept, not lost (the script fails closed), but a superseded branch that never merged is never removed, and agents are blocked from hand-deleting it.
**Owner:** AEC maintainers.

## Root cause

`scripts/prune-merged-worktrees.sh` proves a branch is safe to delete only through a merged PR whose head equals the branch tip (pass 1 for worktrees, pass 2 for branches no worktree holds). Work that was abandoned or superseded by a different PR never has a merged PR for its own tip, so the script keeps it forever. The only other deleter is a hand-run `git branch -D`, which the destructive guard blocks by design. The result is leftover branches and worktrees that every session has to re-report.

## Fix

A third proof: an owner declaration file, read through a new `PRUNE_DECLARATIONS_FILE` setting (unset means the proof is off, so a first-time user sees no change).

1. **Format.** One line per branch: `<branch> <full 40-hex tip sha> <superseding PR url>`, `#` comments and blank lines ignored. Written by whoever owns the branch.
2. **Delete only when all hold:**
   - the branch tip equals the declared sha (a commit added after the declaration keeps the branch);
   - the linked PR is `MERGED` or `CLOSED`, read live with `gh`;
   - no worktree, process or open PR holds the branch;
   - the branch is not main, master, staging, develop or the default branch.
3. **Reversible.** Before deleting, pin the tip under `refs/prune-archive/<branch>`; a later run drops pins older than 30 days. Nothing is lost for a month.
4. **Fail closed.** A declaration file that is set but missing or unreadable removes nothing and exits 2, like `PRUNE_HOLD_FILE`. A malformed line names its line number and removes nothing.
5. **Scope.** Local branches and their worktrees (same removal checks as pass 1). A remote branch is not deleted by this proof.

## Affected surfaces

`scripts/prune-merged-worktrees.sh` (new proof, shared worktree and branch deletion helpers), `tests/` for the script (declaration matches, sha mismatch, open PR, held branch, missing file, archive pin, 30-day expiry), the README and `AGENTINFO.md` Scripts entry, and `scripts/cleanup-hung-processes.sh` only if it passes the setting through.

## Order

Follows `2026-12-24-prune-leftover-module-refs.md` because both edit the script's removal path. Slice one: the declaration proof with the archive pin and tests. Slice two, only if wanted: delete a remote branch under the same proof.

## Done when

A branch declared done with a merged or closed superseding PR is removed by the script on its next run, the tip is recoverable from `refs/prune-archive/` for 30 days, a tip that moved after the declaration is kept, and the full test suite passes.
