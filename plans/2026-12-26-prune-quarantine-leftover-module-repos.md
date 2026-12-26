# prune-merged-worktrees: hardening requirements from five review rounds of PR #285

**Status:** not started.
**Priority:** P1 for the known unpushed-submodule-commit loss paths on `staging` (they lose unpushed work); P2 for the rest.
**Owner:** AEC maintainers.

Continues [prune: a leftover submodule repo always keeps the worktree](2026-12-24-prune-leftover-module-refs.md). PR #285
tried to implement that plan: a live-remote ancestry proof, then a delete, then a quarantine move. Five Codex rounds each
found another window between a proof and an irreversible step, so PR #285 ships no script change. This file holds what
the rounds found as requirements for one designed change, not a series of patches. The script and its tests on
`staging` are untouched by the PR.

## Known loss paths on staging today (the list is not exhaustive)

Reproduced on 2026-12-26 against the unmodified `scripts/prune-merged-worktrees.sh` on `staging` (git 2.56.1), in temporary
repos with a stub `gh`. `staging` has known paths that lose an unpushed submodule commit; each round has found another, so
treat these as examples of one class (the script proves a submodule commit is safe with a check that has gaps, then
deletes) and not as a count. They are independent of the leftover-module feature and are the first things to fix.

L1. **P1: `git worktree prune` after a moved checkout deletes the private module repo.** A deinitialised submodule with a
   local-only commit sits in the worktree's private `.git/worktrees/<wt>/modules/<name>` repo. When the linked checkout is
   moved aside, the script's `git worktree prune` deletes that repo, unreported. Repro: add a submodule to a linked
   worktree and run `git submodule update --init` there; commit in the submodule without pushing; run
   `git submodule deinit -f <name>` (plain `deinit` exits 128 with "local modifications"); move the worktree directory
   away; run the script with `DRY_RUN=0`. Result: the script prints only "submodule is not initialised, its worktrees
   cannot be scanned" for the main repo, the module repo under the admin dir is gone, and `git cat-file -e <commit>`
   fails. A hold on the worktree's branch does not prevent it: with the branch held the script keeps the branch
   ("held: listed in the hold file") and the same `worktree prune` still deletes the module repo (repro run).
L2. **P1: the reachability check is fooled by grafts.** `nested_checkout_reason` proves a submodule commit is safe with
   `git merge-base --is-ancestor <commit> <advertised tip>`. A graft in the submodule's `info/grafts` that gives the
   advertised tip the private commit as a parent makes the check pass, and the script removes the worktree and its module
   repo. Repro: an initialised, clean submodule in a pushed worktree; make a parentless local commit in it, check it out
   detached, record it in the superproject and push; write `<advertised tip> <private commit>` to the submodule's
   `info/grafts`; age the worktree; run the script. Result: `removed ... (pushed, idle ...)` and the module repo is gone.
   The same fixture without the graft is kept ("submodule lib has a commit no live remote branch contains"). Git honors
   `info/grafts` even with `GIT_NO_REPLACE_OBJECTS=1`.
L3. **P2: the submodule's worktree-count check is not fail-closed.** `nested_checkout_reason` runs
   `[ "$(git -C "$d" worktree list --porcelain 2>/dev/null | grep -c '^worktree ')" = 1 ]` for each initialised submodule
   (the nested check, not the top-level registry). The exit status of `git` is lost in the pipeline, so a listing that
   prints its first record and exits 1 reads as one worktree. Repro (fault injection with a `git` shim on `PATH` that
   prints the first record for `git -C <submodule> worktree list --porcelain` and exits 1): a submodule with a second
   detached worktree holding a private commit. Without the shim the worktree is kept ("has other worktrees"); with it the
   parent is removed and the module repo, and the second worktree's admin data, are deleted. The regression test must
   exercise this nested check with a failing listing, not only the top-level registry.

Requirement for all three: item 8 below (the ancestry proof) covers the existing deletion path in
`nested_checkout_reason` and `git worktree prune`, not only a new one. Before any `git worktree prune`, removal or
`--force`, every private module repo under `worktrees/*/modules/**` is enumerated, and a repo holding a commit no live
remote branch contains (proven with grafts and replace refs disabled, and with every `git` call's exit status checked)
keeps its admin dir and is reported.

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
6. **P3: the top-level worktree registry count is not fail-closed either.** The same `grep -c` over a captured listing
   treats a failed listing as a count the gate can pass for a repo with several branches. Requirement: capture each
   listing with its exit status and keep on failure. The nested check (L3) is the one with a reproduced
   loss; its regression test must exercise it.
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
8. **Ancestry proof, for the existing deletion path and any new one.** `nested_checkout_reason` proves safety with a check that grafts fool (L2), and `git worktree prune` deletes with no proof at all (L1), so the fix is not limited to the new feature. `info/grafts` is honored by git even with `GIT_NO_REPLACE_OBJECTS=1`, so any proof needs an
   explicit check; a replace ref is itself an unpublished ref and needs none. Enumeration of refs must fail closed (any
   stderr from `rev-parse` or `for-each-ref` means unreadable), and a staged index in a module repo keeps the tree.

## Design rule

Every irreversible step (a delete, a prune) needs its proof and the step in one atomic operation, or the step must be a
move that can be undone. Do not add a recheck between a proof and a delete: round 3 showed there is always a later gap.

## Done when

The known loss paths (L1 to L3) are fixed first, each with a real-git test that fails without its guard, and the ancestry
proof (item 8) covers the existing deletion path. Items 2 and 3 are tested as soon as a
delete path without `git branch -D`'s checkout protection exists. Items 4 to 8 follow in the same design. A Codex round on the resulting head has no P1.
