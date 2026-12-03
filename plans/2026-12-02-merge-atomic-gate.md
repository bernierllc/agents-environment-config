# Merge-atomic required checks on a shared head SHA

Status: planned, not started. Priority: follows S2b of `2026-11-16-unforgeable-required-checks.md`.

## Root cause

GitHub evaluates a required status check against the commit, not the pull request, and reads the latest check
suite per workflow on that SHA. Two open PRs on one head SHA share their checks. A later successful suite for the
second PR displaces the target's newer failed attempt, and the merge API's `sha` condition only compares the target
head, so it cannot see the displacement. Any cop-side check (freshness script, shared-head refusal) runs before the
merge request and is not atomic with it.

## Affected surfaces

Every protected branch whose ruleset requires a guard context: `main` promotion on this repo and the repos that
adopt the same pins. The cop merge path and a direct human merge are both exposed.

## Correct fix (candidates to probe, none assumed)

1. A merge queue (`merge_group`): checks run on the queue's own temporary merge commit, so the SHA is unique per
   entry and no other PR can share it. Verify, on a probe repo, that it is available to this org and plan, that the
   guard and Review Gate run on `merge_group`, and that squash and `--merge` promotions both fit.
2. If a queue is unavailable: a server-side check that is bound to the PR number rather than the SHA, for example
   a required workflow in the ruleset whose conclusion is read for that PR's head by the App, so a second PR cannot
   write over it.

## Done when

Probe (d) of S2b step 4 (a second PR acquires the target's head after the preflight and before the merge) is shown
to be refused by GitHub's own merge check, on a probe PR, and the finding is recorded in
`2026-11-16-unforgeable-required-checks.md`.

## Until then

The residual is a known limit of the cop path. Re-pinning ruleset 27339513 to the App alone stays blocked, and the
guard's Actions job stays required as a liveness context.
