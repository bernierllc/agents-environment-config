---
status: planned
owner: AEC
---

# Scratch directory sweep

## Root cause

Reviewer and test runs created scratch directories directly in the home directory (names such as `review<N>.<random>`, `tmp-r<N>` and `.tmp-<project>-tests`) and nothing removed them. `scripts/cleanup-hung-processes.sh` sweeps only `/tmp/claude*` and `$TMPDIR/claude-*`, so a scratch directory anywhere else is never seen. The destructive guard allows recursive removal only inside scratch directories, so an agent cannot clean these up itself either, and they stay.

## Correct fix

1. One scratch root that AEC names and owns, under `$TMPDIR` and matched by the existing sweep. Reviewer and test-runner briefs and skills create scratch directories only inside it.
2. The sweep reports, without deleting, any scratch-shaped directory directly under `$HOME` that is outside that root (names matching `tmp*`, `.tmp*`, `review*.??????`, modified in the last 30 days). The report exits non-zero so a monitor sees it.
3. Removing a reported directory is a separate step that first proves no unique work (no git repository with unpushed commits or dirty paths, no files newer than the creating run), then deletes through the guard-approved path.

## Affected surfaces

- `scripts/cleanup-hung-processes.sh` and its tests.
- The adversarial-review skill and reviewer delegate briefs (scratch location).
- The destructive-guard scratch allow-list, only if the new root is not already inside it. Matching an existing root needs no hook change; widening the allow-list needs the hook owner's approval.

## Not in scope

Deleting scratch directories that already exist. Each stays until step 3 shows it holds no unique work.

## Priority

Normal. No customer impact; it stops disk and clutter growth and closes a guard gap.
