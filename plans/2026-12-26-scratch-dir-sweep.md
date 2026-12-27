---
status: planned
owner: AEC
---

# Scratch directory sweep

## Root cause

Reviewer and test runs created scratch directories directly in the home directory (names such as `review<N>.<random>`, `tmp-r<N>` and `.tmp-<project>-tests`) and nothing removed them. `scripts/cleanup-hung-processes.sh` sweeps only `/tmp/claude*` and `$TMPDIR/claude-*`, so a scratch directory anywhere else is never seen. The destructive guard allows recursive removal only inside scratch directories, so an agent cannot clean these up itself either, and they stay.

Reproducer (observed 2026-12-26): a delegated review of one pull request created `review<N>.<random>` and `tmp-r<N>` directly under `$HOME`, and a test run created `.tmp-<project>-tests` there. All three were still present days later, none was a registered git worktree, and the sweep never listed them. The first slice below writes the reproducer as a test: create a scratch-shaped directory under a fake `$HOME` and assert the sweep reports it.

## Correct fix

1. One scratch root that AEC names and owns, under `$TMPDIR`. Each run directory inside it carries an ownership marker file written at creation (creator, run id, creation time) and is kept alive by the run touching a heartbeat file. Reviewer and test-runner briefs and skills create scratch directories only inside that root.
2. One deletion gate, in one function in `scripts/cleanup-hung-processes.sh` (the only entry point; no second cleaner). Every removal of a scratch directory goes through it, for all three places that delete today or will: the AEC root, the `/tmp/claude*` loop and the `$TMPDIR/claude-*` loop. The gate removes a directory only when all of these hold, and otherwise keeps it and reports why:
   - the directory carries the ownership marker, and a directory with no marker is kept in every loop (this changes today's `/tmp/claude*` and `$TMPDIR/claude-*` behaviour, which removes unmarked directories by their own mtime; the parent directory matched by the glob is never removed, only marked run directories inside it);
   - the heartbeat and the newest file anywhere in the tree are older than the window (never the directory's own mtime, which deeper writes do not update);
   - no live process has the directory as its working directory or an open file;
   - the current contents hold no unique work: no git repository anywhere in the tree (including nested clones) with unpushed commits, stashes or dirty paths, and no file that is not a regular file or directory. If inspection fails for any reason, the directory is kept;
   - the checks are repeated immediately before deletion, and deletion renames the directory to a name inside the root first, so a run that resumes in between loses nothing silently and the second check sees it.
3. Scratch-shaped directories directly under `$HOME` that are outside the root (names matching `tmp*`, `.tmp*`, `review*.??????`) are report-only, with no deletion path in the sweep. They have no marker, so nothing can prove they are disposable. The report lists every such candidate at any age and keeps listing it until it is dispositioned (adopted into the root, removed by hand after step 4, or recorded as keep). The report runs through its own side-effect-free invocation (`--report-scratch`), which touches nothing else, ignores Docker, Colima, disk and process cleanup, and exits 0 when no candidate is listed and 4 when any is. The full sweep surfaces the same count but keeps its own exit codes.
4. Removing a reported directory is a separate, explicit, human-approved step on the current contents, never on a recorded timestamp or on the creator's say-so alone: the same content checks as the gate (no unpushed or dirty git work at any depth, no non-regular files), plus a listing of the directory that the approver reads. A registered git worktree is removed only through `scripts/prune-merged-worktrees.sh`; a worktree the pruner does not discover (it finds linked trees through their primary repositories and takes no target path) stays report-only until its repository is registered with the pruner.
5. Prohibited in every step: recursive force deletion outside a marked, gate-approved run directory, deleting by age alone, and writing a `destructive-ok` marker by hand.

## First slice and pass criteria

First step, due 2026-12-28 12:00Z: the report-only slice (step 3, `--report-scratch`) plus the reproducer test. It changes no deletion behaviour. Effort about 3 hours; waits are the review round and the merge queue.

Pass criteria:

- The reproducer test runs through `--report-scratch` with a fake `$HOME`, fails on the current script and passes after the change.
- A scratch-shaped directory 90 days old under the fake `$HOME` is still listed.
- `--report-scratch` exits 4 while any candidate is listed and 0 when none is, regardless of Docker, Colima or disk state.
- Nothing is removed in any mode of the first slice.

Later pull requests, one per item: the shared gate and the marker (steps 1 and 2) with tests that an unmarked directory survives in both legacy loops, that a marked directory holding a nested clone with an unpushed commit survives, that a recently written deep file keeps its run directory, and that a run resuming between the check and the rename keeps its files; then the human-approved removal procedure (step 4).

## Affected surfaces

- `scripts/cleanup-hung-processes.sh` and its tests.
- `scripts/prune-merged-worktrees.sh`, only as the existing path for registered worktrees (no change planned).
- The adversarial-review skill and reviewer delegate briefs (scratch location).
- The destructive-guard scratch allow-list, only if the new root is not already inside it. Matching an existing root needs no hook change; widening the allow-list needs the hook owner's approval.

## Not in scope

Deleting scratch directories that already exist. Each stays until step 4 shows it holds no unique work.

## Priority

Normal. No customer impact; it stops disk and clutter growth and closes a guard gap.
