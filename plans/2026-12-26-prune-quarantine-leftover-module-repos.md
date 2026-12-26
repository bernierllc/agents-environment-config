# prune-merged-worktrees: quarantine a worktree that holds a leftover submodule repo

**Status:** not started.
**Priority:** P2. Finished work stays on disk (no data loss; the script keeps and reports such a worktree).
**Owner:** AEC maintainers.

Continues [prune: a leftover submodule repo always keeps the worktree](2026-12-24-prune-leftover-module-refs.md). Its
live-remote ancestry proof, then a delete, went through four review rounds (PR #285) and each round found another
window between the proof and the delete. PR #285 therefore ships only the branch delete hardening, and a worktree that
holds a deinited submodule's repo stays kept and reported, as before.

## Root cause

A tree that holds submodule repos cannot be removed by `git worktree remove`: the repos live in the worktree's private
git dir (`.git/worktrees/<wt>/modules/<name>`), which git deletes with it. Any proof ("every ref is on a live remote
branch, no stash, no staged index, no other worktree") is read at one moment and the delete happens at a later one, and
the repo can change in between (a new ref, `CHERRY_PICK_HEAD`, an untracked file in a checked-out submodule, a linked
checkout). A delete cannot be undone, so every such window is a data-loss window. Patching the windows one by one did
not converge.

## Correct fix: move, never delete

Move the worktree and its private git dir with `mv` on the same volume (atomic rename; nothing copied or deleted) into a
quarantine directory, and delete nothing for this class. Whatever changed after the proof travels with the move and
stays recoverable. A later, separate step (a retention policy the owner sets) may remove old quarantine entries.

Round 3 (head `2f3eb10`) implemented this and Codex round 4 found four P1s in the move itself. They are the requirements
a correct design must meet, each with a real-git test:

1. **Lock/prune race.** Between the two `mv` calls the worktree and its admin dir are apart. A concurrent
   `git worktree prune` (or any git command in the repo) sees an admin dir whose gitdir file points to a missing path,
   and can prune the admin dir before or after the move. The move must be one step from git's view: take the repo's
   worktree lock (`git worktree lock --reason`) before moving and keep the pair together until restore, or
   refuse to move when git reports the worktree prunable or locked by someone else.
2. **Name collision.** The destination is `<date>/<name>-<epoch>-<pid>`; two worktrees with the same name in one second
   from different processes, or a rerun with a recycled pid, can collide. The destination must be created with `mkdir`
   (fails if it exists) under a unique name (`mktemp -d`), never reused.
3. **Restore leaves an unborn HEAD.** `RESTORE.txt` tells the reader to `mv` the pair back. After moving only one half back,
   or after the repo's own `worktrees/<wt>` entry is gone, `git worktree repair` is needed and the branch ref may have
   been deleted by the branch pass, which leaves an unborn HEAD. Restore must be a script (`aec`-owned or shipped
   beside the quarantine) that moves both halves back, runs `git worktree repair`, and recreates the branch at the
   proven tip when it is gone. The branch must not be deleted until the move has succeeded and the pair is verified.
4. **Cross-volume.** `mv` across volumes is copy-then-delete, which is exactly what this design forbids. The check that
   worktree, git dir and quarantine share one device must also hold for every bind mount and symlinked path component,
   and the quarantine directory must be on the volume of the worktree (a per-volume quarantine dir such as
   `<volume root>/.aec-prune-quarantine`, not only `$HOME`). Otherwise the tree is kept.

## Also keep from round 3

- Compare-and-delete for branches (`update-ref -d <ref> <sha>`), shipped in PR #285.
- An unlistable worktree registry must never read as empty. PR #285 keeps the base check (`git worktree list` count),
  which already fails closed; a new `ls`-based check must do the same.
- `info/grafts` is honored by git even with `GIT_NO_REPLACE_OBJECTS=1`: any ancestry proof needs an explicit check.

## Done when

The worktrees reported kept by this bug are quarantined by a real run, and the four requirements above each have
a failing-without-the-guard real-git test. A Codex round on that head has no P1.
