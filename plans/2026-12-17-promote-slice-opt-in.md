---
status: approved
owner: agents-environment-config maintainers
---

# Make `promote/*` slice admission an explicit per-repo opt-in, default off

## Root cause

`scripts/check-main-source.sh` admitted any `promote/YYYY-MM-DD-N` head whose trusted replay held and whose main ruleset
had strict required checks. Every repo vendoring the guard therefore got slice admission without choosing it. A slice
is a second path into `main` besides `staging`, so it should exist only where a repo has decided to accept it
(Codex P1 on a consumer's promotion-cadence PR; Program Cop request `work:promotion-cadence`).

## Fix

- `.github/promotion-guard.json`, key `allow_promote_slices` (boolean), read from the trusted checkout (the workflow
  checks out `github.sha`, the default-branch commit recorded when the run was created, never the PR head). Same trust model as the proposed shared extra-protected-checks
  file (today the detector reads `EXTRA_PROTECTED_CHECKS`).
- Missing file or missing key: off. Unreadable, not an object, duplicate keys or a non-boolean value: reject, fail
  closed. `staging` needs no file.
- A symlink or other non-regular file at that path fails closed (a missing file or key, or an explicit `false`, is off).
- The file is read from the default-branch commit recorded when the run was created (`main` here), not the PR head and not necessarily the PR's
  base. A repo whose default branch is not `main` reads it from that branch. In this repo (default branch `main`) a change to it lands on `main`, and main's strict
  up-to-date rule then forces every open slice to be rebuilt and re-evaluated, so no earlier green decision outlives it.
  In a repo whose default branch is `staging`, the policy can change on `staging` while `main` stays at the same commit, so
  main's up-to-date rule alone does not force a fresh evaluation; that repo must fire a fresh `pull_request_target` event on each open slice after changing the file (edit the PR title)
  and check its result before merging: GitHub's Re-run jobs reuses the original `github.sha`, so a rerun can re-read the old
  policy and publish a new green check.
  This assumes `main` advances by a merge commit (the protected promotion path). A repo that lets `main` fast-forward to a
  commit already carrying the opt-out can keep an earlier green slice up to date, because the freshness check keys on
  PR, head SHA and run attempt, not on the base it evaluated; such a repo must not fast-forward `main`.
- This repo ships the file with `false`: ordinary `staging` -> `main` promotions are unchanged, and only slice admission is off.
- The `check-main-source.sh` pin in `main-via-staging.yml` moves with the script. The file sits outside the byte-pinned
  set because it is repo-owned.

## Affected surfaces

- `scripts/check-main-source.sh`, its sha256 pin in `.github/workflows/main-via-staging.yml`.
- `tests/test_check_main_source.py` (default-off contract test, missing, malformed, on), plus the slice tests that now
  declare the opt-in (`test_replay_promote_slice.py`, `test_check_slice_provenance.py`).
- Consumers that rely on slices today lose slice admission on re-vendor until they commit the file with `true`.

## Done when

The PR is merged to `staging`, consumers can pin the new script hash, and the default-off contract test passes.
