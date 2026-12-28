---
status: proposed
owner: agents-environment-config maintainers
---

# Org apply: one enrollment snapshot, owned markers, and plugin failures that are recorded

## Root cause

`aec org apply` and `aec org enroll` read the enrolled orgs several times and write state without checking that what they read is still current. Nothing recorded a failure when the plugin installer skipped a required plugin. `aec org check` (read-only PASS/FAIL, PR for `feat/org-check`) reports what state says, so it inherits these gaps. Five Codex rounds on that PR kept finding members of this class, so the check ships with its own readers hardened and these four are planned here instead of patched one at a time.

## Findings (Codex round 5 on `2e8baeab`, all pre-existing behaviour of apply and enroll)

1. An older apply, paused at confirmation, can resume after a newer apply and restore its older `projects_dir` while `org check` still reports the newer config. The stamp is skipped but execution is not.
2. The apply plan mixes enrollment snapshots. `effective._subject_status` and custom-source staging (`apply._catalog`, `sync_custom_sources`) rediscover enrolled orgs instead of using the snapshot passed to `effective_policy`.
3. Identical re-enrollment copies `pending` from a state read taken before verification and writes it back, so a failure an apply recorded in between is erased.
4. `apply_plugins` warns and skips a required plugin missing from the catalog without returning an error, so apply exits 0 and `org check` passes.

## Correct fix

1. Take one `EnrolledOrg` snapshot at the top of apply and pass it to policy, conflict detection, source staging and the stamp. Nothing below rediscovers.
2. An apply that finds its snapshot no longer current at the commit point (any org's `content_hash` differs) stops before executing, not only before stamping.
3. Enrollment reads state, verifies and writes under the per-org state lock, using the compare-and-update helper `state.settle_pending` pattern.
4. `apply_plugins` returns a failure for a required or pinned plugin that is missing, the same way items do.

## Affected surfaces

`aec/lib/org_config/apply.py`, `effective.py`, `aec/commands/org.py` (enroll), the plugin installer, and tests for each interleaving (paused apply, mid-enroll apply, missing required plugin).

## Priority

Medium. No live customers; the window is two concurrent AEC processes on one machine, and finding 4 is a plain missing error. `aec org check` documents that it certifies recorded state only.

## Done when

Each of the four has a test that reproduces the interleaving or the missing plugin and fails before the fix.

## Found in review round 9 (also pre-existing)

- `aec update` after a failed apply that ran under a `review`/`verify_failed`/`trust_change` marker keeps that marker and loses the apply failure, so once the source serves the same config `aec update` says "up to date" while `aec org check` correctly still asks for an apply. Correct fix: pending becomes a list (or a separate `last_apply_failed` field), so a failed apply and a trust or verify marker are both recorded. Until then `org check` is the stricter, safe reader.

## Remaining unlocked pending writers (pre-existing)

`aec org apply --accept` and `--decline` (org.py, the `write_state(paths, dataclasses.replace(st, pending=None))` calls) still write a pre-read state back outside the state lock. Move them to `update_pending` like the refresh path.

## Resolution of the race series (review rounds 2-12)

Each round closed one interleaving of concurrent aec processes and the next found another, because no lock covered a whole operation. Root-cause fix: a per-org operation lock (`org_operation` in state.py, non-blocking flock on a `.op` sibling of the state lock, re-entrant per process) held across a whole `aec org apply` (promotion, apply, decline) and each org's refresh in `aec update`. A busy apply exits with an error; a busy refresh is skipped with a message. `settle_pending` is now simple: success records the hash and drops this apply's own marker, keeping a foreign review/verify_failed/trust_change marker; failure keeps the hash cleared. The `--accept`/`--decline` unlocked writers above now run under the apply command's lock. Still open: the DNS refresh in the propagation gate and `aec org enroll` take only the state lock; owner AEC, due 2027-01-15.

### Round 13 (lock scope)
Refresh (fetch, promote, apply, apply_failed marker), `org check` and `trust-rotate` now hold the same per-org operation lock as apply, via the shared `file_lock` helper. `org check` FAILs (never PASSes) while an operation runs. Still open: DNS refresh in the propagation gate and `aec org enroll` take only the state lock (owner AEC, due 2027-01-15).

### Round 14 (membership and remove)

- org remove now runs under the org operation lock (lock files are kept).
- org check and refresh re-verify enrolled-org membership under the lock; a change or unreadable config is a FAIL or skip, never PASS.
- aec update exits non-zero when an org refresh was skipped.
- Open: aec org enroll takes only the state lock (owner AEC, due 2027-01-15); update still prints "Everything is up to date" when an org is skipped (only the exit code changed); a read-only org directory is reported as FAIL, not relocated.

### Round 15 (one org-operation lock)

Rounds 2 to 15 each found a membership race because orgs were discovered before their per-org locks were taken. Replaced the per-org locks with ONE lock file (`orgs/.org-operation.lock`), taken first by enroll, apply, refresh, check, remove, decline and trust-rotate; discovery happens only inside it. Removed the membership rechecks. The earlier open item (enroll took only the state lock) is closed. Still open: the "Everything is up to date" text prints when an org refresh was skipped (owner AEC, due 2027-01-15).

### Round 16 (enroll+apply under one lock; update honesty)

Decision after 16 rounds in the same area: stop widening #291.

- Enroll is back to the per-org state lock only (it can wait on a consent prompt and must not block checks and refreshes of other orgs). `org apply --enroll` and `install --org-config` hold the org-operation lock across enroll and apply, closing the gap where a removal could land between them.
- `aec update` now reports a key-rotation-blocked apply (`skipped_reason="locked"`) as a skipped org, so it exits non-zero instead of printing "re-fetched, verified, and applied".
- `org check` PASS means "recorded state as of the read". It is a snapshot; no read can be race-free against a later process. Documented, not patched.

Open items (pre-existing AEC behavior outside `org check`; owner AEC, due 2027-01-15):
1. The startup gate (`aec/cli.py`) can persist a legacy DNS migration, and `read_state()` can run rollback recovery, from callers that do not hold the org-operation lock (`org list`, `org status`, the pending scan after `update`).
2. `org resolve --list` can prune a resolution against config a dry-run apply has staged and will roll back.
3. "Everything is up to date" text can still print when a refresh was skipped.

### Round 17 (check writes no file)

- `aec org check` now uses `org_operation_shared`: it creates no lock file (no file means no operation ever ran), and otherwise share-locks the existing one read-only without blocking. An exclusive holder still makes check FAIL. The test no longer excludes the lock file from its no-write snapshot, and a read-only org directory is covered.
- State updates use the shared `atomic_write_text`, which removes its temp file on failure.
- Known and accepted: `org apply --enroll` and `install --org-config` hold the org lock across the consent prompt, so a concurrent check or update skips while a person answers it. Owner AEC, due 2027-01-15 (split consent from apply).
- Known and open: a refresh blocked by a rotation reports skipped once; a later update that fetches the same bytes says up to date while the promoted policy is unapplied. Same owner and date.

### Round 18 (lock-file race)

Check now fails busy when an operation creates the lock file during the read, so a PASS is never taken across an apply. Accepted: overlapping polling checks can starve a nonblocking apply or refresh (checks are short reads; owner AEC, due 2027-01-15, revisit if seen).
