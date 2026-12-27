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
2. The existing sweep (`scripts/cleanup-hung-processes.sh`) is the only entry point; no second cleaner. For the AEC root it removes a run directory only when the marker proves AEC created it, the heartbeat is older than the window, and no live process has it as its working directory or an open file. Age is read from the newest file in the tree and the heartbeat, never from the directory's own mtime, which deeper writes do not update. This also tightens the existing `$TMPDIR/claude-*` loop, which today removes by the top directory's mtime alone.
3. Scratch-shaped directories directly under `$HOME` that are outside the root (names matching `tmp*`, `.tmp*`, `review*.??????`) are report-only. They have no marker, so nothing can prove they are disposable. The report lists every such candidate at any age and keeps listing it until it is dispositioned (removed after the proof in step 4, adopted, or recorded as keep). The report exits non-zero so a monitor sees it.
4. Removing a reported directory is a separate, explicit step. It needs positive proof for the exact directory: a marker, or the creator's own statement that it made it as scratch, plus no git repository with unpushed commits or dirty paths and no file newer than the creating run. Registered git worktrees go only through `scripts/prune-merged-worktrees.sh`. Anything unverifiable stays report-only.
5. Prohibited in every step: recursive force deletion outside a proven scratch root, deleting by age alone, and writing a `destructive-ok` marker by hand.

## First slice and pass criteria

First step, due 2026-12-28 12:00Z: the report-only slice (step 3) plus the reproducer test. It changes no deletion behaviour. Effort about 3 hours; waits are the review round and the merge queue.

Pass criteria:

- The reproducer test fails on the current script and passes after the change.
- A scratch-shaped directory 90 days old under a fake `$HOME` is still listed.
- A directory holding a git repository with an unpushed commit is never removed in any mode.
- The sweep exits non-zero while any candidate is listed and zero when none is.

Steps 1, 2 and 4 follow in separate pull requests; the tightened `$TMPDIR/claude-*` removal (step 2) ships with its own test that a run directory with a recently written deep file survives.

## Affected surfaces

- `scripts/cleanup-hung-processes.sh` and its tests.
- `scripts/prune-merged-worktrees.sh`, only as the existing path for registered worktrees (no change planned).
- The adversarial-review skill and reviewer delegate briefs (scratch location).
- The destructive-guard scratch allow-list, only if the new root is not already inside it. Matching an existing root needs no hook change; widening the allow-list needs the hook owner's approval.

## Not in scope

Deleting scratch directories that already exist. Each stays until step 4 shows it holds no unique work.

## Priority

Normal. No customer impact; it stops disk and clutter growth and closes a guard gap.
