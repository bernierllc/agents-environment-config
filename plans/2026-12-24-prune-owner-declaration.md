# prune-merged-worktrees: delete a branch its owner declared done and superseded

**Status:** not started.
**Priority:** P2. Finished work is kept, not lost (the script fails closed), but a superseded branch that never merged is never removed, and agents are blocked from hand-deleting it.
**Owner:** AEC maintainers.

## Root cause

`scripts/prune-merged-worktrees.sh` proves a branch is safe to delete through a merged PR whose head equals the branch tip, or (pass 1, idle worktrees only) a tip that is a live remote head. Work that was abandoned or superseded by a different PR, and that was never pushed, has neither proof, so the script keeps it forever. Extending the pushed-idle proof to pass 2 would not help: an unpushed branch has no remote head to match, and pushing it only to delete it is the wrong cure. The only other deleter is a hand-run `git branch -D`, which the destructive guard blocks by design. The result is leftover branches and worktrees that every session has to re-report.

## Fix

A third proof: an owner declaration file, read through a new `PRUNE_DECLARATIONS_FILE` setting (unset means the proof is off, so a first-time user sees no change).

1. **Format.** One tab-separated line per branch: `<repo-path>\t<branch>\t<full 40-hex tip sha>\t<superseding PR url>`, `#` comments and blank lines ignored. Tabs, not spaces, so a repo path with spaces parses. The repo path must be the exact real path of a scanned main checkout; a line matching no scanned checkout is skipped and reported. One PR url per line: the PR that superseded the work, which must be `MERGED` (see 2). The same branch name in another repo is never touched. Written by whoever owns the branch.
2. **Delete only when all hold:**
   - the branch tip equals the declared sha (a commit added after the declaration keeps the branch);
   - the PR url belongs to the same GitHub repo as the checkout, and the PR is `MERGED`, read live with `gh`. A `CLOSED` PR proves nothing about where the work went, so it never qualifies; the owner of closed-unmerged work has no merged successor to name and keeps the branch (a later plan can add a second proof if that case matters). A failed `gh` read keeps the branch, as `can_remove` does. A declaration naming the branch's own merged PR gets no shortcut: the existing "tip is not the merged head" keep still applies to it;
   - no process or open PR holds the branch; any worktree on it is clean and has no process inside it (the same busy check as pass 1; the idle-hours clock does not apply to a declared branch, see item 9) and is then removed with the branch; and no `PRUNE_HOLD_FILE` entry names it (a hold beats a declaration);
   - the branch is not main, master, staging, develop or the default branch. The default branch is read before pass 1 so the guard applies to worktree removal too.
3. **Reversible, with a clock.** Before deleting, pin the tip under `refs/prune-archive/<tip sha>` (keyed by sha, so branch names that collide as ref paths, such as `a` and `a/b`, or differ only by case on APFS, never overwrite each other). The pin is an annotated tag object created with an explicit tagger identity (so it works under cron with no git identity configured); its tagger date is the pin date and its message names the repo and branch. A later run drops pins whose tagger date is over 30 days old. The delete runs only after the pin is created and `git rev-parse` of the pin resolves to the tip; a failed pin keeps the branch. Nothing is lost for a month, and a tip authored long ago is not dropped early.
4. **Fail closed.** A declaration file that is set but missing, unreadable or containing a NUL byte removes nothing and exits 2 before any removal, like `PRUNE_HOLD_FILE`. A malformed line names its line number and is skipped with that error reported; the run exits 2 at the end but still processes valid lines, because a declaration only grants permission, so skipping one is safe (unlike a hold, which restricts). If the default branch cannot be read, pass 1 skips only declaration-based removal and keeps its existing behavior.
5. **Stale lines are fine.** Once the script deletes a declared branch its line is stale. A line whose branch no longer exists is skipped quietly (unlike a hold entry, which exits 2), so a finished declaration never wedges later runs. The script never rewrites the file; the owner prunes it.
6. **Scope.** Local branches and their worktrees (same removal checks as pass 1, including a clean tree). A remote branch is not deleted by this proof; item 8 adds an opt-in remote deletion under its own, stricter guards.

## Further gaps reported by a repo owner (same script, same removal path)

A repo owner who ran the script after a stack of squash-merged PRs reported three more cases it left behind. They share the removal path with the declaration proof, so they ship with it, each as its own slice with its own tests.

7. **Squash-merged or restacked PR whose content is on the base.** Today a merged PR proves deletion only when the branch tip equals the merged head. A squash merge, or a GitHub restack of a stacked PR, can leave a tip that differs from the merged head while every change is already on the base. Add a proof, all of which must hold:
   - every guard of item 2 also applies here (no open PR or process, clean worktree, no `PRUNE_HOLD_FILE` entry, never main, master, staging, develop or the default branch);
   - at least one `MERGED` PR whose head repository is the checkout's own repository (a fork PR with the same head name never counts) and whose head branch name is the branch's name, read live with `gh` (all merged PRs per name are listed, not only the first, because a reused name has several). The PR only shows the work went through review; the tree check below is the proof of content, so the branch tip need not equal or descend from the PR's head (a restack or a local rebase or amend after the push rewrites it);
   - "the base" is the default branch's live remote head, read as the script already reads it, never the PR's own base ref (a stacked parent may itself be unmerged or deleted) and never a stale local branch;
   - the base sha is fetched first (the script reads the remote head with `ls-remote`, which gives only a sha, so the object may be absent locally; a failed fetch keeps the branch);
   - the branch's content is already on that base, proven by a tree check, not patch-ids: `git merge-tree --write-tree <base> <tip>` exits 0 and prints the base's own tree. Exit 1 (a conflict) also prints a tree-like first line, so the exit status is required, not just the output. This needs git 2.38 or later; an older git keeps the branch, and the script says so. `git cherry` compares per-commit patch-ids, which a squash always changes, so it would almost never fire; and `git diff <base>...<tip>` is the branch's own change by definition, so it is never the empty-diff proof;
   - a failed `gh`, fetch or git read, a conflict, or any resulting tree other than the base's keeps the branch. A tip that carries commits not yet on the base therefore always stays, whatever the PR says;
   - every deletion under this proof pins the tip under `refs/prune-archive/` first, exactly as item 3 does, with the same 30-day clock. A declaration is not required for this proof, and item 2's "the existing 'tip is not the merged head' keep still applies" applies to a declaration only, not to this proof.
8. **Remote head of a proven-merged branch.** Pass 2 removes only local branches, so the remote head of a merged PR stays on the remote and agents are tempted to delete it by hand. Delete the remote head only when the same proof that removes the local branch holds (the declaration proof, item 7, or the existing merged-head proof) and also:
   - the branch was removed under the declaration proof (items 1 to 6) or item 7, or already met the merged-head proof; the remote head is judged on the same proof, not a new one;
   - the remote is the checkout's own `origin`, never a fork remote;
   - no open PR names the branch as its head **or as its base**: deleting the base of an open stacked PR makes GitHub close that PR, so the open-PR read must list `baseRefName` as well as `headRefName`;
   - the remote tip still equals the proven tip, enforced at delete time with `git push --force-with-lease=<ref>:<sha> --delete`, so a commit pushed between the check and the delete wins and the branch stays;
   - not a protected or default branch, and no `PRUNE_HOLD_FILE` entry.

   Opt-in through a setting (default off) because it changes shared state; `DRY_RUN=1` lists what it would delete. This replaces item 6's "a remote branch is not deleted by this proof" for this opt-in only; item 6 says so.
9. **Idle clock versus live process.** Today the idle clock gates only the "pushed, idle" proof and idle `node_modules` stripping; the merged-head proof already ignores it, and the busy check reads the working directories of running processes (an editor writing by absolute path from another directory looks idle-free). Once an owner declaration (items 1 to 6) names the branch, the declaration proof does not require the worktree to be idle: only a process whose cwd is under the worktree keeps it, as `is_busy` does today. Item 2 above is written to match: a declared branch's worktree must be clean with no process in it, and no idle clock applies. It does not add open-file detection; if that is wanted it is a separate change with its own tests. Without a declaration nothing changes.

## Affected surfaces

`scripts/prune-merged-worktrees.sh` (new proof, shared worktree and branch deletion helpers), `tests/` for the script (item 7: squash-merged tip with an empty tree result, conflict exit 1, tip with a commit not on the base, base object absent locally, git older than 2.38, reused branch name with an old merged PR and a unique unmerged commit (kept), a fresh branch cut from the base that reuses a merged name (empty merge result, removed, tip pinned), a fork PR with the same head name (ignored), failed fetch, failed `gh` read, stacked parent unmerged; item 8: open stacked PR naming the branch as its base, open PR naming it as head, held branch, default branch, fork remote, commit pushed between check and delete, setting off, and remote deletion after the existing merged-head proof; item 9: declared branch in a worktree with a recent idle clock, with a process inside it; declaration matches, sha mismatch, open PR, closed-only PR, PR in another repo, held branch beating a declaration, missing file, NUL byte, stale line, same branch name in another repo, failed `gh` read, archive pin, 30-day expiry by tag date), the README and `AGENTINFO.md` Scripts entry, and `scripts/cleanup-hung-processes.sh` only if it passes the setting through.

## Order

Follows `2026-12-24-prune-leftover-module-refs.md` because both edit the script's removal path. Slice one: the declaration proof with the archive pin and tests. Slice two: item 7 (content-on-base proof). Slice three: item 8 (remote head deletion, opt-in) and item 9 (declared-done skips the idle clock).

## Done when

A branch declared done with a merged superseding PR is removed by the script on its next run, the tip is recoverable from `refs/prune-archive/` for 30 days, a tip that moved after the declaration is kept, and the full test suite passes.
