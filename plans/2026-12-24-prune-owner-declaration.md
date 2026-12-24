# prune-merged-worktrees: delete a branch its owner declared done and superseded

**Status:** not started.
**Priority:** P2. Finished work is kept, not lost (the script fails closed), but a superseded branch that never merged is never removed, and agents are blocked from hand-deleting it.
**Owner:** AEC maintainers.

## Root cause

`scripts/prune-merged-worktrees.sh` proves a branch is safe to delete through a merged PR whose head equals the branch tip, or (pass 1, idle worktrees only) a tip that is a live remote head. Work that was abandoned or superseded by a different PR, and that was never pushed, has neither proof, so the script keeps it forever. Extending the pushed-idle proof to pass 2 would not help: an unpushed branch has no remote head to match, and pushing it only to delete it is the wrong cure. The only other deleter is a hand-run `git branch -D`, which the destructive guard blocks by design. The result is leftover branches and worktrees that every session has to re-report.

## Fix

A third proof: an owner declaration file, read through a new `PRUNE_DECLARATIONS_FILE` setting (unset means the proof is off, so a first-time user sees no change).

1. **Format.** One line per branch: `<repo-path> <branch> <full 40-hex tip sha> <superseding PR url>`, `#` comments and blank lines ignored. The repo path ties the line to one scanned checkout, so the same branch name in another repo is never touched. Written by whoever owns the branch.
2. **Delete only when all hold:**
   - the branch tip equals the declared sha (a commit added after the declaration keeps the branch);
   - the PR url belongs to the same GitHub repo as the checkout, and the PR is `MERGED`, read live with `gh`. A `CLOSED` PR proves nothing about where the work went, so it does not qualify unless the declaration line names a second, `MERGED` superseding PR; a failed `gh` read keeps the branch, as `can_remove` does;
   - no worktree, process or open PR holds the branch, and no `PRUNE_HOLD_FILE` entry names it (a hold beats a declaration);
   - the branch is not main, master, staging, develop or the default branch. The default branch is read before pass 1 so the guard applies to worktree removal too.
3. **Reversible, with a clock.** Before deleting, pin the tip under `refs/prune-archive/<branch>` and record the pin date in `refs/prune-archive/` metadata (an annotated tag object whose tagger date is the pin date, not the tip's commit date). A later run drops pins whose tag date is over 30 days old. Nothing is lost for a month, and a tip authored long ago is not dropped early.
4. **Fail closed.** A declaration file that is set but missing, unreadable or containing a NUL byte removes nothing and exits 2 before any removal, like `PRUNE_HOLD_FILE`. A malformed line names its line number and removes nothing.
5. **Stale lines are fine.** Once the script deletes a declared branch its line is stale. A line whose branch no longer exists is skipped quietly (unlike a hold entry, which exits 2), so a finished declaration never wedges later runs. The script never rewrites the file; the owner prunes it.
6. **Scope.** Local branches and their worktrees (same removal checks as pass 1, including a clean tree). A remote branch is not deleted by this proof.

## Affected surfaces

`scripts/prune-merged-worktrees.sh` (new proof, shared worktree and branch deletion helpers), `tests/` for the script (declaration matches, sha mismatch, open PR, closed-only PR, PR in another repo, held branch beating a declaration, missing file, NUL byte, stale line, same branch name in another repo, failed `gh` read, archive pin, 30-day expiry by tag date), the README and `AGENTINFO.md` Scripts entry, and `scripts/cleanup-hung-processes.sh` only if it passes the setting through.

## Order

Follows `2026-12-24-prune-leftover-module-refs.md` because both edit the script's removal path. Slice one: the declaration proof with the archive pin and tests. Slice two, only if wanted: delete a remote branch under the same proof.

## Done when

A branch declared done with a merged or closed superseding PR is removed by the script on its next run, the tip is recoverable from `refs/prune-archive/` for 30 days, a tip that moved after the declaration is kept, and the full test suite passes.
