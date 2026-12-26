# prune-merged-worktrees: hardening requirements from five review rounds of PR #285

**Status:** not started.
**Priority:** P1 for the three bugs that exist on `staging` today (they can lose unpushed work); P2 for the rest.
**Owner:** AEC maintainers.

Continues [prune: a leftover submodule repo always keeps the worktree](2026-12-24-prune-leftover-module-refs.md). PR #285
tried to implement that plan: a live-remote ancestry proof, then a delete, then a quarantine move. Five Codex rounds each
found another window between a proof and an irreversible step, so PR #285 ships no script change. This file holds what
the rounds found as requirements for one designed change, not a series of patches. The script and its tests on
`staging` are untouched by the PR.

## Bugs that exist on staging today

Each reproduces against the unmodified `scripts/prune-merged-worktrees.sh` on `staging`. They are independent of the
leftover-module feature and are the first things to fix.

1. **P1: a paused rebase reads as detached, so its branch is deleted.** `git worktree list --porcelain` prints a worktree
   in a paused `git rebase` as `detached` with no `branch` line. The branch pass's checked-out set therefore lacks that
   branch, and `branch -D` deletes it; `git rebase --continue` then fails. Repro: a merged branch with a worktree in a
   stopped rebase of that branch. A checkout added after the final listing leaves an unborn HEAD the same way.
   Requirement: the checked-out set must also come from each worktree's `HEAD` and from
   `rebase-merge/head-name` and `rebase-apply/head-name` in its admin dir; any worktree whose branch cannot be
   determined keeps every branch of the repo.
2. **P1: a symbolic branch ref makes the delete hit the wrong ref.** A branch changed to a symbolic ref to `main` after the
   check (or one that already was) makes a ref delete remove `main`'s ref, which a checkout holds. Repro: replace
   `refs/heads/feat/x` with a symbolic ref to `refs/heads/main` between the tip read and the delete. Requirement: refuse any
   branch for which `git symbolic-ref -q refs/heads/<b>` succeeds, and delete through a single compare-and-delete
   (`git update-ref -d <ref> <proven sha>`) so a moved tip fails the delete. The symbolic-ref check and the delete are two
   steps, so the check alone does not close this race: the design must make the delete itself refuse symbolic refs, or
   delete through a transaction that verifies the ref is a regular ref at commit time.
3. **P1: the existing prune pass deletes an unpushed submodule commit.** A deinitialised submodule with a local-only commit
   sits in the worktree's private `modules/<name>` repo. When the linked checkout is moved aside, `git worktree prune`
   (run by the script and by git itself) deletes that private module repo, unreported. Repro: add a submodule to a linked
   worktree, commit in it without pushing, deinit it, move the worktree directory away, run the script. Requirement: before
   any `git worktree prune` or removal, enumerate the repo's `worktrees/*/modules/**` repos, and report and keep a
   worktree admin dir whose module repo holds a commit no live remote branch contains.

## Requirements from the removed designs

4. **P2: deleting a branch leaves its tracking config.** `branch.<name>.remote`, `.merge` and `.pushRemote` stay in the
   repo config, so a branch recreated with the same name inherits the old upstream. Requirement: delete them with the
   branch (`git branch -D` does; a bare `update-ref -d` does not), or use `git branch -D` where its checkout protection
   suffices.
5. **P3: a symlinked absolute path in `PRUNE_HOLD_FILE` is rejected (exit 2).** The parser needs the physical root, so an
   absolute path through a symlink fails the whole run. Requirement: either resolve the entry with the same `physical` helper
   the scan uses, or document the limit (the Scripts clause in CLAUDE.md, AGENTS.md, GEMINI.md and QWEN.md now says the
   path must be the exact real path).
6. **P3: the initial worktree registry count is not fail-closed.** `[ "$(git worktree list --porcelain | grep -c ...)" = 1 ]`
   treats a failed listing as a count the gate can pass for a repo with several branches. Requirement: capture the listing
   with its exit status and keep on failure.
7. **Quarantine move (for the leftover-module feature).** Move the worktree and its private git dir with `mv` on one
   volume (atomic rename, nothing deleted) into a quarantine directory. Round 4 found four P1s in the move itself, each
   a requirement with a real-git test:
   - **Lock/prune race.** Between the two moves a concurrent `git worktree prune` sees an admin dir whose `gitdir` file
     points nowhere and removes it. Lock the worktree (`git worktree lock`) before moving and keep the pair together, or
     refuse a prunable or foreign-locked worktree.
   - **Name collision.** `<date>/<name>-<epoch>-<pid>` can collide across processes or a recycled pid. Create the
     destination with `mktemp -d` (never reuse).
   - **Restore leaves an unborn HEAD.** Moving one half back, or restoring after the branch ref was deleted, leaves an unborn
     HEAD. Ship a restore script that moves both halves back, runs `git worktree repair` and recreates the branch at the
     proven tip; delete no branch until the move succeeded and the pair is verified.
   - **Cross-volume.** `mv` across volumes is copy-then-delete. Require one device for the worktree, its git dir and the
     quarantine directory (also through bind mounts and symlinked components), with a per-volume quarantine dir. Otherwise
     keep the tree.
8. **Ancestry proof.** `info/grafts` is honored by git even with `GIT_NO_REPLACE_OBJECTS=1`, so any proof needs an
   explicit check; a replace ref is itself an unpublished ref and needs none. Enumeration of refs must fail closed (any
   stderr from `rev-parse` or `for-each-ref` means unreadable), and a staged index in a module repo keeps the tree.

## Design rule

Every irreversible step (a delete, a prune) needs its proof and the step in one atomic operation, or the step must be a
move that can be undone. Do not add a recheck between a proof and a delete: round 3 showed there is always a later gap.

## Done when

Items 1 to 3 are fixed first, each with a real-git test that fails without its guard. Items 4 to 8 follow in the same
design. A Codex round on the resulting head has no P1.
