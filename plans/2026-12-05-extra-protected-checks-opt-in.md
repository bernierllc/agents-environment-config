---
status: approved
owner: agents-environment-config maintainers
---

# Let a repo opt extra check names into the promotion guard's forged-name scan

## Root cause

`.github/workflows/main-via-staging.yml` is the canonical promotion guard that repos vendor. Its detector step runs
`scripts/check-forged-gate-names.py` against the PR's check runs, and the script's built-in map names only the shared
gates. review-gate 3.10.1 dropped Notion Sync from that map and told any repo that relied on the old pin to set
`EXTRA_PROTECTED_CHECKS` on its own copy of the detector step. The canonical workflow has no place to carry that opt-in,
so a repo that needs it must edit its vendored copy, and the copy then differs from the canonical one.

Two consumer repos hit this and fixed it by hand: each added the opt-in line to its vendored `main-via-staging.yml`
plus tests that pin it. Until the first one did, a forged Notion Sync job from another `pull_request` workflow passed
its guard.

Each hand edit is a drift hazard: the next re-vendor of the canonical file silently drops the opt-in, and the guard
stops protecting that check name with no failing signal.

## Affected surfaces

- `.github/workflows/main-via-staging.yml` (canonical copy), its detector step.
- `scripts/check-forged-gate-names.py` consumers, which read `EXTRA_PROTECTED_CHECKS`.
- The pin list in the workflow (script sha256 pins) when the script changes.
- Every repo that vendors the file, including the two that already hand-edited it.
- The re-vendor path (`aec install` / the skill installer) that overwrites the vendored copy.

## S1 — Read the opt-in from a repo-owned file, not from the workflow

1. Decide where a repo declares extra protected names so a re-vendor of the workflow cannot erase them: a small
   repo-owned config file read by the detector step (for example `.github/promotion-guard.json`), loaded from the
   default-branch checkout the workflow already pins, never from the PR head.
2. The detector step passes the names to the script as `EXTRA_PROTECTED_CHECKS`. A missing file means no extras, and an
   unreadable or malformed file fails closed.
3. Keep the file out of the workflow's byte-pinned set so a repo can edit it without a re-vendor.

## S2 — Tests that pin the behaviour

1. A test where a forged job with an extra name, declared only in the config file, is rejected by the detector step.
2. A test that re-vendoring the canonical workflow over a repo that has the config file keeps the extra name protected.
3. A malformed config file makes the step fail, not pass.

## S3 — Migrate the two consumers

1. For each consumer that hand-edited its copy: move the opt-in into the config file and drop the hand edit so the
   workflow is byte-identical to canonical again.
2. Route each through its repo's owner; this plan only supplies the canonical change.

## Done when

The canonical workflow carries no per-repo edits, both consumers are byte-identical to it, and the S2 tests pass in aec
CI.
