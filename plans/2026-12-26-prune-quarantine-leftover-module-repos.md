# prune-merged-worktrees: hardening requirements from five review rounds of PR #285

**Status:** not started.
**Priority:** P1 for the one bug that exists on `staging` today (it loses unpushed work); P2 for the rest.
**Owner:** AEC maintainers.

Continues [prune: a leftover submodule repo always keeps the worktree](2026-12-24-prune-leftover-module-refs.md). PR #285
tried to implement that plan: a live-remote ancestry proof, then a delete, then a quarantine move. Five Codex rounds each
found another window between a proof and an irreversible step, so PR #285 ships no script change. This file holds what
the rounds found as requirements for one designed change, not a series of patches. The script and its tests on
`staging` are untouched by the PR.

## Bug that exists on staging today

Reproduced on 2026-12-26 against the unmodified `scripts/prune-merged-worktrees.sh` on `staging` (git 2.56.1), in temporary
repos with a stub `gh`. It is independent of the leftover-module feature and is the first thing to fix.

1. **P1: the existing prune pass deletes an unpushed submodule commit.** A deinitialised submodule with a local-only commit
   sits in the worktree's private `.git/worktrees/<wt>/modules/<name>` repo. When the linked checkout is moved aside, the
   script's `git worktree prune` deletes that private module repo, unreported. Repro: add a submodule to a linked
   worktree and run `git submodule update --init` there; commit in the submodule without pushing; run
   `git submodule deinit -f <name>` (plain `deinit` exits 128 with "local modifications"); move the worktree directory
   away; run the script with `DRY_RUN=0`. Result: the script prints only "submodule is not initialised, its worktrees
   cannot be scanned" for the main repo, the module repo under the admin dir is gone, and `git cat-file -e <commit>`
   fails. Requirement: before any `git worktree prune` or removal, enumerate the repo's `worktrees/*/modules/**` repos,
   and report and keep a worktree admin dir whose module repo holds a commit no live remote branch contains.

## Branch-delete requirements (not staging bugs; they bind any new delete path)

Staging deletes branches with `git branch -D`, which carries git's checkout protection. Two round-5 findings were checked
against it and are **not bugs on `staging`**. They stay as requirements because a design that deletes through
`git update-ref -d <ref> <sha>` (the compare-and-delete rounds 3 and 4 used) loses that protection.

2. **A paused rebase reads as detached in `git worktree list --porcelain`** (no `branch` line). On `staging` this is
   harmless: the script's `git branch -D` is refused ("git refused to delete it, e.g. a worktree holds it"), the branch
   stays, and `git rebase --continue` succeeds (repro: a merged branch whose worktree stopped in a conflicted rebase;
   the worktree is also kept as dirty). Requirement for a new delete path that has no checkout protection: build the
   checked-out set also from each worktree's `HEAD` and from `rebase-merge/head-name` and `rebase-apply/head-name` in its
   admin dir; a worktree whose branch cannot be determined keeps every branch of the repo.
   *Unreproduced:* a checkout added after the final listing leaving an unborn HEAD. `git branch -D` refuses a branch a
   worktree holds, so this only matters for a delete without that protection; verify it with a real-git test when such a
   path is built.
3. **A branch that is a symbolic ref to another branch.** On `staging`, a branch `x` made a symbolic ref to
   `refs/heads/main` and named by a merged PR at main's sha is deleted as the alias only (`removed branch x`); `main` and
   its sha are intact (repro run). The race (the alias inserted after the tip check) was not reproduced here; Codex
   reported that staging deletes only the alias in that case too. Requirement for a compare-and-delete design:
   `update-ref -d` follows symbolic refs, so refuse any branch for which `git symbolic-ref -q refs/heads/<b>` succeeds,
   and make the delete itself refuse a symbolic ref (or run it in a transaction that verifies the ref is a regular ref
   at commit time); a check followed by a separate delete leaves a window.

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

Item 1 is fixed first, with a real-git test that fails without its guard. Items 2 and 3 are tested as soon as a delete
path without `git branch -D`'s checkout protection exists. Items 4 to 8 follow in the same design. A Codex round on the resulting head has no P1.
