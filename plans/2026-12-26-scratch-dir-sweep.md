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
   - no live process, including the sweep itself, has the directory as its working directory or any file inside it open, with no exemption of any kind (the lock file lives outside the run directory, as a sibling `<run>.lock` in the same root, so the sweep never holds a descriptor inside the tree it checks);
   - the tree holds no git repository at any depth (a `.git` file or directory anywhere, or any bare or relocated repository layout, treated broadly on purpose: a directory holding a `HEAD` file, a `commondir` file, a `gitdir` file, or an `objects` or `refs` directory counts, so a bare repository whose objects and refs live elsewhere through `commondir` is still caught; over-keeping is the safe error) and no file that is not a regular file or directory. A directory holding any repository is always kept and reported, never judged clean, because a clone can carry unpushed work and a linked worktree elsewhere can depend on its `.git`. If inspection fails for any reason, the directory is kept;
   - the producer holds an exclusive lock on the sibling lock file `<run>.lock` for the whole run (never a file inside the run directory), and the sweep takes the same lock without waiting, then runs every other check in this list (marker, age, open files, repository and file-type scan) while holding it, and removes only if all still pass. A run directory whose producer does not use the lock protocol is kept. A producer takes the lock first, then confirms the run directory it opened is still the one it recorded when it created the lock (device and inode match) and stops if it is gone, so a producer that resumes after the sweep either holds the lock before the checks or finds the directory missing;
   - run names are unique and never reused (a random component is part of the name), and nobody but the sweep ever unlinks a `<run>.lock`; the sweep unlinks it only after it has removed the run directory, while still holding it. Under the lock the sweep also checks that its open descriptor is the file now at the `<run>.lock` path (device and inode match) and that the marker inside the run directory names this run id, and keeps the directory if either differs. Inside the AEC-owned root only, a `<run>.lock` whose name matches the AEC run-name pattern, with no run directory and no live holder, is an orphan and is removed by the sweep under the same lock; in the two legacy roots the sweep never touches a lock file or any other file that is not a marked run directory;
   - with the lock held, the directory is renamed inside its own parent directory (the same filesystem) and then removed. If the rename fails, the directory is kept and reported; there is no copy-and-remove fallback.
3. Scratch-shaped directories directly under `$HOME` that are outside the root (names matching `tmp*`, `.tmp*`, `review*.??????`) are report-only, with no deletion path in the sweep. They have no marker, so nothing can prove they are disposable. The report lists every such candidate at any age and keeps listing it until it is dispositioned (adopted into the root, removed by hand after step 4, or recorded as keep). The report runs through its own side-effect-free invocation (`--report-scratch`), which touches nothing else, ignores Docker, Colima, disk and process cleanup, and exits 0 when no candidate is listed and 4 when any is. The full sweep surfaces the same count but keeps its own exit codes.
4. Removing a reported directory, or any directory the gate keeps because it holds a git repository, is a separate, explicit, human-approved step on the current contents, never on a recorded timestamp or on the creator's say-so alone. The approver reads a listing of the directory and the state of every repository in it (unpushed commits, stashes, dirty paths, linked worktrees elsewhere). A git worktree stays report-only: `scripts/prune-merged-worktrees.sh` scans every linked worktree of a repository it discovers and cannot act on one approved target, so it is not used for this until it accepts an exact target (its own plan item, not part of this plan).
5. Prohibited in every step: recursive force deletion outside a marked, gate-approved run directory, deleting by age alone, and writing a `destructive-ok` marker by hand.

## First slice and pass criteria

First step, due 2026-12-28 12:00Z: the report-only slice (step 3, `--report-scratch`) plus the reproducer test. It changes no deletion behaviour. Effort about 3 hours; waits are the review round and the merge queue.

Pass criteria:

- The reproducer test runs through `--report-scratch` with a fake `$HOME`, fails on the current script and passes after the change.
- A scratch-shaped directory 90 days old under the fake `$HOME` is still listed.
- `--report-scratch` exits 4 while any candidate is listed and 0 when none is, regardless of Docker, Colima or disk state.
- `--report-scratch` removes, renames and writes nothing (asserted by a before-and-after tree comparison). The existing sweep's behaviour is unchanged in the first slice.

Later pull requests, one per item: the shared gate, marker and lock protocol (steps 1 and 2) with tests that an unmarked directory survives in both legacy loops, that a marked directory holding any nested repository, including a bare one and one whose objects and refs are reached through `commondir`, survives, that an otherwise clean marked directory is removed while the sweep holds its sibling lock file open, that any open file inside a run directory, including one held by the sweep process itself or two descriptors on one path, keeps it, and that the sweep keeps a directory it is using as its own working directory, that a sweep holding a stale lock descriptor (the path now names a different inode) keeps the directory, that a marker naming another run id keeps it, that an orphan lock file in the AEC root is removed, and that an unrelated `.lock` file (or one outside the run-name pattern) in the AEC root or in a legacy root survives, that a recently written deep file keeps its run directory, that a run holding the lock keeps its files, and that a failed rename keeps the directory; then the human-approved removal procedure (step 4).

## Affected surfaces

- `scripts/cleanup-hung-processes.sh` and its tests.
- `scripts/prune-merged-worktrees.sh`, only as the existing path for registered worktrees (no change planned).
- The adversarial-review skill and reviewer delegate briefs (scratch location).
- The destructive-guard scratch allow-list, only if the new root is not already inside it. Matching an existing root needs no hook change; widening the allow-list needs the hook owner's approval.

## Not in scope

Deleting scratch directories that already exist. Each stays until step 4 shows it holds no unique work.

## Priority

Normal. No customer impact; it stops disk and clutter growth and closes a guard gap.
