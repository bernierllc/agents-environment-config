# prune-merged-worktrees: hardening requirements from the review rounds of PR #285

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
   away; run the script with `DRY_RUN=0`. Result: the module repo under the admin dir is gone and `git cat-file -e
   <commit>` fails. (The "submodule is not initialised, its worktrees cannot be scanned" line appears only when the
   primary checkout also tracks the submodule without initialising it.) Applies to worktrees eligible for pruning: a
   locked worktree (`git worktree lock`) keeps its admin dir, and so its private module repo, after the checkout moves.
   A hold on the worktree's branch does not prevent it for an unlocked one: the script keeps the branch ("held: listed in
   the hold file") and the same `worktree prune` still deletes the module repo (repro run).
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

## Known hold-file (`PRUNE_HOLD_FILE`) defects on staging (the list is not exhaustive)

Behaviour that used to be described in the four agent files lives here, because each review round found another edge. A
hold is a best-effort keep list, not a guarantee. Reproduced 2026-12-26 on `staging`'s script.

- **H1. P1: a branch hold does not protect a detached worktree in an in-progress operation.** During a bisect the
  worktree is listed detached (the branch is only in `BISECT_START`), so a hold keyed by the branch never matches in the
  worktree pass. Repro: a merged branch with a worktree mid-bisect, the checkout idle and at the tip of a live remote
  branch, `PRUNE_HOLD_FILE` listing the branch. Result: the worktree and its admin dir (including `BISECT_START`) are
  removed (`removed ... (, pushed, idle ...)`) and the branch is then reported "held: listed in the hold file". The same
  applies to any operation that detaches HEAD (a paused rebase, `checkout --detach`; a conflicted cherry-pick on an attached branch keeps HEAD attached, so the branch hold still applies). Requirement: resolve a hold by
  every identity of a worktree (path, `HEAD`, and the branch recorded by an in-progress operation), and keep a worktree
  whose branch cannot be determined.
- **H2. P2: the hold guarantee depends on an inherited environment variable.** The file is read with
  `IFS= read -r -d '' hold_content <"$PRUNE_HOLD_FILE"`. If the redirect fails after validation (the file removed in
  between), `read` leaves `hold_content` as it was, so an empty `hold_content` in the caller's environment is parsed as
  an empty hold list and held worktrees are removed with exit 0 (the same line with `hold_content` unset exits 1 with
  "unbound variable"; both shown with bash directly, the reviewer reproduced the removal). Requirement: initialise the
  variable in the script before the read and treat a failed read as an error, whatever the environment holds.
- **H3. Not a guarantee once loaded.** The entries are cached after the one read, so a file removed later does not stop
  the run and entries stay held from the cached list; an unrelated eligible worktree or branch is still removed. A hold
  also does not protect a checkout that is already gone (L1).
- **H4. Scope of a hold.** A held entry bypasses worktree removal, branch deletion and idle `node_modules` stripping, also
  under low disk. A nonempty value pointing at a missing or unreadable file exits 2 at validation and removes nothing;
  `PRUNE_HOLD_FILE=""` disables holds.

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
   The same holds for a **bisect**: porcelain reports a detached HEAD and the original branch is only in `BISECT_START`.
   On `staging` the branch survives (repro: a merged branch with a worktree mid-bisect keeps both the worktree and the
   branch, "git refused to delete it", and `git bisect reset` succeeds). A compare-and-delete with `git update-ref -d`
   removed it, and `git bisect reset` then failed ("could not check out original HEAD") (repro run). Requirement: a
   replacement for `git branch -D` must give equivalent protection for every in-progress operation (rebase, bisect and any
   other), proven by a real-git test per operation, before it replaces `git branch -D`.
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
   the scan uses, or document the limit (the Scripts clause in CLAUDE.md, AGENTS.md, GEMINI.md and QWEN.md does not
   mention it yet: a hold entry naming a symlink to a valid worktree gives exit 2 with no cleanup).
6. **P3: the top-level worktree listings are not fail-closed either (same mechanism as L3, so not a fourth loss path).**
   The scan gate uses `git worktree list | wc -l`, and the checked-out set comes from `git worktree list --porcelain`;
   both lose git's exit status. Reproduced on `staging` with a `git` shim that fails every `worktree list`: a merged
   branch with no worktree is deleted, the same as without the shim (the branch count admits the repo), and a merged
   branch held by a worktree is kept only because `git branch -D` refuses it. So no loss on `staging`; the gate is an
   optimisation and the checkout protection is what saves the held branch. Requirement: capture each listing with its
   exit status and keep on failure, for any delete that lacks `git branch -D`'s protection. The listing that feeds
   removal (`git worktree list --porcelain -z`) is the same gap: with a `git` shim that prints the real, valid listing and
   then exits 1, `staging` still removed the listed merged worktree and its branch, exactly as without the shim (repro
   run). That shows a fail-closed gap, not a new loss path (the worktree met every other proof). Requirement: act on no
   listed record until the whole listing succeeded, including when the branch is then deleted with `git branch -D`. L3 is
   the nested check with a reproduced loss; its regression test must exercise it.
7. **Quarantine (for the leftover-module feature), requirements only.** If the feature moves a worktree aside instead of
   deleting it, the design must satisfy these; how is left to the design:
   - **Atomic move.** The move must use a rename operation that fails rather than falling back to copy-and-delete. Equal
     device IDs do not prove a rename: a bind mount of the same filesystem reports the same device, yet `mv` copied and
     unlinked the checkout and a write through an open file descriptor was lost.
   - **No prune race.** A concurrent `git worktree prune` must not be able to delete the admin dir while the checkout and
     the admin dir are apart.
   - **Unique destination.** A destination is never reused.
   - **Restore puts back both halves.** Restoring only the checkout leaves a gitfile pointing at a missing admin directory
     (an invalid repository, branch ref intact); restoring both halves, and repairing the link, is required. A branch ref
     still missing after both are restored is a separate failure. Restore must also bring back the original HEAD commit, not
     only a branch of the same name: if the branch is deleted and recreated at a different commit, restoring both halves
     opens the worktree at the replacement commit. Record the original HEAD commit when the move is made and verify it
     after restore. No branch is deleted before the move is verified.
8. **Ancestry proof, for the existing deletion path and any new one.** `nested_checkout_reason` proves safety with a check that grafts fool (L2), and `git worktree prune` deletes with no proof at all (L1), so the fix is not limited to the new feature. `info/grafts` is honored by git even with `GIT_NO_REPLACE_OBJECTS=1`, so any proof needs an
   explicit check; a replace ref is itself an unpublished ref and needs none. Enumeration of refs must fail closed (any
   stderr from `rev-parse` or `for-each-ref` means unreadable), and a staged index in a module repo keeps the tree.

## Design rule

Every irreversible step (a delete, a prune) needs its proof and the step in one atomic operation, or the step must be a
move that can be undone. Do not add a recheck between a proof and a delete: round 3 showed there is always a later gap.

## Done when

The known loss paths (L1 to L3) and hold defects (H1, H2) are fixed first, each with a real-git test that fails without its guard, and the ancestry
proof (item 8) covers the existing deletion path. Items 2 and 3 are tested as soon as a
delete path without `git branch -D`'s checkout protection exists. Items 4 to 8 follow in the same design. A Codex round on the resulting head has no P1.
