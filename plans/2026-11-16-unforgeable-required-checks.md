# Unforgeable required checks (SEC-MVS-01)

**Status:** interim detector shipped; the owner chose **B** (own GitHub App) on 2026-12-02. S1 is the owner's App
setup (a runbook kept outside this repo); S2 to S4 wait on it.
**Priority:** assigned by the project's planning process.

## Root cause

A required status check is matched by NAME plus integration_id (15368 = GitHub Actions). Anything running as
the Actions app can publish that name on a commit:

1. an Actions **job** named like the check (a same-repo PR adds `jobs.x.name: <check>` with `run: true`);
2. a direct **Checks API** call from a PR workflow that has `checks: write` (`POST /check-runs`, no `details_url`).

`pull_request_target` loads our guard from the default branch, but it cannot stop another workflow from
publishing the same name. The name carries no provenance.

## What the interim covers (detection, fail closed)

**It detects Actions-job forgery only; a `checks: write` Checks-API POST is not detected; only A or B closes it.**

- Fail closed: the guard's job IS the named check, so it is `in_progress` from the moment the run starts and its
  exit code is the result. A rejection, a failed check-run listing, a failed detector run or a missing guard script
  on the base each fail the job, and so the check.
- `scripts/check-forged-gate-names.py` flags case 1: an Actions-job check run bearing a protected name whose
  workflow run is not the pinned trusted path + event (`.github/workflows/main-via-staging.yml` +
  `pull_request_target` for the guard name, `.github/workflows/review-gate.yml` + `pull_request_target` for
  `Review Gate`).
- Timing: the workflow checks once. A PR job that publishes its forged name after that check is not seen by it.
  Whoever merges must run the detector immediately before `gh pr merge`
  (`set -o pipefail; gh api "repos/$REPO/commits/$SHA/check-runs?per_page=100&filter=all" --paginate | REPO=$REPO python3 scripts/check-forged-gate-names.py`,
  exit 0 required; `pipefail` is mandatory so a failed or truncated listing fails the command instead of reaching the
  detector as empty input), which is the point that cannot race.

## Scope of the interim (stated plainly)

- The detector runs from `main-via-staging.yml`, which triggers on PRs **into main only**. A same-repo PR into
  `staging` can still publish an Actions job named `Review Gate` and no detector sees it at PR time.
- PRs into `staging` are covered only by the merger's pre-`gh pr merge` detector step (the `set -o pipefail` command
  above, exit 0 required).
- The Checks-API residual below is unchanged.
- Proper coverage for PRs into any branch is S5.

## What it cannot cover (the residual risk)

Case 2. A check run published through the Checks API is indistinguishable from a legacy guard's publication
(guards before the job-as-check shape published that way): same app, same name, no job URL. Reruns and `edited` events legitimately create several same-name check runs on
one sha, so counting or id-matching would break legitimate promotions. No detection can close it. Only
provenance can: A or B.

## Correct fix (chosen: B, 2026-12-02)

The owner chose B. A stays recorded below as the rejected alternative: it needs the CLI to hold the org-owner scope
`admin:org`, which the owner declined to grant, and the org's plan was never confirmed to offer the `workflows` rule.

**A. Org ruleset "Require workflows to pass"** (rule type `workflows`). GitHub runs the named workflow file from a
trusted ref and a PR cannot substitute it. Availability depends on the GitHub plan (unverified for Team; a
repo-level create returned 422).
1. Give the CLI org-owner scope: `gh auth refresh -h github.com -s admin:org`.
2. Confirm the org plan offers the rule by creating the ruleset below with `enforcement: disabled`; a 422 on the
   `workflows` rule means it is not offered, so use B.
3. `gh api -X POST orgs/<org>/rulesets --input ruleset.json` with: `name`, `target: branch`,
   `enforcement: disabled`, `conditions.ref_name.include: ["refs/heads/main"]`,
   `conditions.repository_name.include: ["<repo>"]`, and one rule
   `{"type":"workflows","parameters":{"do_not_enforce_on_create":false,"workflows":[{"repository_id":<numeric id of the repo holding the workflow>,"path":".github/workflows/main-via-staging.yml","ref":"refs/heads/main"}]}}`.
4. Move to `evaluate`, read the result in org Settings > Rules > Insights, then `active`.
5. The required workflow must fail its own job on rejection (it is matched by workflow, not check name).
6. Drop the by-name required check once the required workflow is active.

**B. Own GitHub App as the only publisher (CHOSEN).**
1. Create an org-owned App with only `Checks: Read and write` (add `Contents: Read and write` only if it also pushes
   release commits; the guard does not, so start without it); webhooks off; installable on this account only;
   install on the repos that carry the guard.
2. Store its App id (variable) and private key (secret) in an **Environment** restricted to
   the `main` and `staging` branches, never in repo secrets: a PR workflow runs on `refs/pull/N/merge`, which
   never matches that restriction.
3. Make the guard run in that environment, mint a token with `actions/create-github-app-token` (pinned version)
   and publish the named check with it.
4. Pin the required checks to the App's integration_id in the ruleset
   (`required_status_checks: [{"context": "<name>", "integration_id": <app id>}]`), so a check published by Actions
   never satisfies them. Only after step S2b (freshness enforcement, below) is deployed to the merge path.

Facts that shape B, verified against GitHub's documented behaviour:

- **Environments are per repository.** There is no org-level Environment, so steps 2 and 3 repeat in every repo that
  publishes the guard check. An org-level secret is not a substitute: any PR workflow in a repo it is shared with can
  read it, which is exactly the exposure B exists to remove.
- **The branch restriction is evaluated on the workflow's ref.** `pull_request` runs on `refs/pull/N/merge` and never
  matches `main` or `staging`; `pull_request_target` runs on the base ref and does. The token-minting job therefore
  runs under `pull_request_target`, and it must never check out or execute PR code: the guard scripts it runs come
  from the default branch (`github.sha`), as the rollout section above already requires.
- **`pull_request_target` needs an Actions event policy.** GitHub's default policy (enforced from 2026-12-02) blocks
  the event in public repositories unless an applicable Actions policy allows it. The repo's existing trusted
  `pull_request_target` workflows (Review Gate) depend on the same policy, so it is a prerequisite of S2, not new
  scope: confirm in each repo (Settings, Actions, event policies) that `pull_request_target` is allowed for the
  workflows that must keep it, before the App-token job ships.
- **Pin the action by full commit SHA**, not a tag: the job holds the App key, so a moved tag is a key leak.
- **The key is never pasted into a chat, an issue or a file.** It goes from the App's settings page straight into the
  Environment secret.
- **Who does what.** Creating the App, installing it and setting an Environment's branch restriction and secret are
  owner actions (the App and the protection rule are outside what an automation agent may change). Workflow edits
  follow once the App id exists. The ruleset re-pin follows only after step S2b (freshness enforcement, which itself
  includes a workflow edit) is deployed to the merge path.

## Affected surfaces

`main-via-staging.yml`, `review-gate.yml`, `check-main-source.sh`, `check-forged-gate-names.py`, every
downstream repo that copies the guard, and every ruleset requiring the guard check or `Review Gate`.

### The guard job is the required check

The guard workflow publishes no hand-made Checks-API run. Its job is named exactly
`PRs into main must come from staging` and its exit code is the result, the same shape as `review-gate.yml`, whose
`Review Gate` job already satisfies this repo's ruleset as a required check. A `pull_request_target` job's check run
lands on `pull_request.head.sha` in that run's own check suite, the suite the required-status rule reads; a Checks-API
POST lands in the head's oldest suite instead. The workflow has no `concurrency:` group: a cancelled newest run would
leave the required check cancelled or absent until re-run.

Default-branch rule (GitHub change effective 2025-12-08, verified against GitHub's docs): `pull_request_target`
takes the workflow file and the checkout commit from the repository default branch, whatever the PR base. So:

- **staging-default repo**: the canonical guard on `staging` governs PRs into `main` as soon as it merges there.
  No transitional trigger is needed.
- **main-default repo**: unchanged. The guard counts only once it is on `main`, so it lands on `main` first.

The guard's own `checkout` pins `github.sha`, which under `pull_request_target` is the default-branch commit GitHub
loaded the workflow from. The workflow and the scripts it runs are therefore one immutable revision: in a
staging-default repo the scripts come from `staging`, never from `main`. (Selecting `pull_request.base.sha` made them
come from `main`, whose old detector flagged the new guard job's own check as forged on the first promotion carrying
both: a deadlock. A moving branch name was rejected too, because staging could advance between workflow load and
checkout.)

### Workflow shapes: old, transitional, canonical

- **OLD**: `on: pull_request`, job id `source-branch` named for the check. The workflow file comes from the PR head,
  so any PR can rewrite it. The detector flags it (pinned path, wrong event).
- **CANONICAL**: `on: pull_request_target` (branches `[main]`), job named for the check, no `concurrency:`. This
  repo's `.github/workflows/main-via-staging.yml`.
- **TRANSITIONAL**: CANONICAL plus a 3-line block, only for a main-default repo whose guard has not reached `main`
  yet and whose `main` ruleset already requires the context:

  ```yaml
    pull_request:
      types: [opened, edited, synchronize, reopened]
      branches: [main]
  ```

  On the promotion that carries it to `main`, `main`'s old file has no `pull_request_target` trigger, so the
  `pull_request` run of the head's file is the only publisher. That run's own scan flags itself (pinned path, event
  `pull_request`), so the check is red on that one promotion and needs an owner waiver (below).

  Probe evidence (PR #176, a throwaway PR closed after the run, 2026-11-20): the transitional shape with its
  `pull_request` branch filter pointed at a throwaway base. In run 44877949889 (event `pull_request`) `github.sha`
  was the merge commit `96316cf`, and the scan for `pull_request.head.sha` `738fdb8` listed the job's own check run
  (`PRs into main must come from staging`, in progress, job 136766720792). A `pull_request` job's check run is
  listed under the PR head sha, not the merge commit, so the scan sees it; the detector flagged it as forged and the
  job exited 1. The waiver step cannot be bypassed by the scan missing its own job. The next
  `staging` PR deletes the 3 lines; from then on `main`'s file runs under `pull_request_target`, its job is the
  pinned pair, and promotions pass with no waiver. a staging-default repo needs no transitional shape.

### Rollout order for a repo adopting the guard

`main-via-staging.yml` runs under `pull_request_target`: GitHub loads the workflow from the repository's DEFAULT
branch, and the workflow's own checkout then takes the validator scripts from that same commit (`github.sha`). Which branch is
the default decides the order, so check it first (`gh api repos/<repo> --jq .default_branch`):

- **default=main**: the workflow publishes nothing until it is on `main`. If it reaches `main` before the scripts,
  the first promotion after that publishes a failing `PRs into main must come from staging` ("guard script missing
  on base"). Follow the order below.
- **default=staging**: the workflow is live on every main-targeted PR the moment it merges to `staging`, and it runs
  the scripts as they are on `staging`, so `main` lacking them does not matter. Follow "Rollout order when the
  default branch is staging" further down.

Which case a repo is in depends on three facts, all read-only to check: the default branch, the workflow type on
`main` and `staging`, and whether the `main` ruleset already requires the guard context
(`gh api repos/<repo>/rules/branches/main`). The waiver follows the legacy publisher plus the required context, not
the default branch alone:

| Default branch | `main-via-staging.yml` | `main` ruleset requires the context | Waiver needed |
|---|---|---|---|
| main | not yet on `main` | no | none: follow the default=main order below |
| main | legacy on `main` | yes | two, see "Bootstrap for a repo whose main ruleset already requires the context" |
| staging | legacy (`pull_request`) | yes | one, on the scripts promotion |
| staging | legacy (`pull_request`) | no | none: follow "Waiver-free variant when `main` does not require the context" (delete the legacy file first), not the waiver order |
| staging | canonical (`pull_request_target`) | either | none: the scripts run from `staging`, whether or not `main` has them yet |

Which downstream repo falls in which row is tracked outside this product repo.

The default=main order, for a repo whose `main` has the scripts last:

0. Look at what `main` requires (`gh api repos/<repo>/rules/branches/main`, the `required_status_checks`
   contexts) and at who publishes it today. A hand-rolled `main-via-staging.yml` whose **job** is named
   `PRs into main must come from staging` publishes that name as an Actions job, so the forged-gate scan flags it.
   - `main` does **not** require that context: delete the legacy workflow on `staging` first, re-run the scan,
     then continue with step 1.
   - `main` **already requires** it and the legacy job is its only publisher: do **not** delete it first and do
     **not** drop the context from the ruleset. Deleting the publisher leaves no promotion able to satisfy the
     required context, because the canonical workflow counts only once it is on `main`. Follow "Bootstrap for a
     repo whose main ruleset already requires the context" below instead of steps 1 to 4.
1. Scripts (`check-main-source.sh`, `check-forged-gate-names.py`) and their tests land on `staging`.
2. A `staging` to `main` promotion carries the scripts to `main`.
3. Only then the workflow (and its test) lands on `staging`.
4. Promote again.
5. Flip the required check to the guard name only after its first green run.

### Bootstrap for a repo whose main ruleset already requires the context

Not a free pass. This bootstrap needs two owner waivers, on two different promotions, and each one is the owner's to
grant (a directive or a cop never waives a gate); record each approval on its PR:

- **Waiver 1, the scripts promotion (step 1):** its head still carries the legacy `pull_request` job, so the
  merge-time scan flags that job. The owner waives the scan result on that PR.
- **Waiver 2, promotion P1 (step 3):** the TRANSITIONAL job's own scan flags itself, so the required check is red.
  The owner waives the guard check on that PR.

A main-default repo whose `main` already carries the canonical workflow is not in this section. It
does not inherently need a waiver for the first replacement promotion: `main`'s file runs under
`pull_request_target`, and GitHub evaluates a `pull_request_target` job's check for rulesets
(<https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks#checks-from-some-workflow-jobs-are-not-evaluated>).

An earlier version of this section put the canonical workflow at a temporary second path while the legacy file
stayed. That no longer works: the guard's job is now the required check, and a job from the temporary path is not
the pinned (`.github/workflows/main-via-staging.yml`, `pull_request_target`) pair, so its own scan flags it on every
promotion until the file moves. Use the TRANSITIONAL shape in place instead:

1. `staging`: scripts and their tests land first (default=main order steps 1 and 2 carry them to `main`), with the
   legacy workflow untouched. Waiver 1: the merge-time scan flags the legacy job on this scripts promotion; the
   owner waives it with the waiver text below, recorded on that PR.
2. `staging`: one PR replaces the legacy `main-via-staging.yml` with the TRANSITIONAL shape at the same path.
3. Promotion P1 to `main`. Only the head's `pull_request` run publishes the context, and its scan flags its own
   job, so the check is red. Waiver 2: the owner waives it, after hand-verifying and writing on the PR: head repo equals
   base repo, head ref is `staging`, every flagged run is this workflow's own job (path matches, event
   `pull_request`), and the promotion adds no other workflow.
4. A normal PR into `staging` deletes the 3-line `pull_request:` block. Open no further promotion before it lands.
5. Promotion P2: `main`'s file runs under `pull_request_target`, its job is the pinned pair, the scan exits 0 and
   the check is green. This is the first promotion that needs no waiver.

Status: derived from GitHub's event semantics, not yet run end to end. The first repo to adopt it records the
result here.

### Rollout order when the default branch is staging

The waiver rule is about the legacy workflow, not the default branch. Whenever `staging` still carries a legacy
`pull_request` `main-via-staging.yml` and `main` requires its context, every main-targeted PR head carries the legacy
job, the detector exits 1 on it, and the scripts promotion needs exactly one owner waiver. Repos already on the
canonical workflow need no scan waiver, and no guard waiver either when `main` lacks the scripts: the guard runs
them from `staging` (see "Canonical workflow already on staging, scripts missing on main").

No order is proven to avoid that waiver. The sequence below is the conservative recommendation, pending live
validation in a disposable repository:

- Delete the legacy file in the scripts PR: `main` has no publisher, the required context never appears, and the
  promotion is blocked.
- Scripts, legacy deletion and the canonical workflow in one `staging` PR: `staging` is the default branch, so the
  canonical workflow runs on main-targeted PRs at once. That shape has not been run end to end, and with the legacy
  job gone the required context depends on the canonical job alone, so a defect there leaves no promotion able to
  pass. Do not combine them until a disposable-repository probe has run that shape end to end.

The order:

1. `staging`: scripts and their tests, no canonical workflow, legacy untouched.
2. Scripts promotion, with one owner waiver (text below).
3. ONE `staging` PR that deletes the legacy file and adds the canonical workflow and its test. `main` already has the
   scripts, so the canonical run at once is correct.
4. Promote again. The head has no legacy job and `main` has the scripts, so the detector exits 0: no waiver.
5. Flip the required check to the guard name only after a green canonical run.

A repo that already runs the canonical workflow starts at the promotion step and needs no scan waiver.

#### Canonical workflow already on staging, scripts missing on main

No waiver. With `staging` as the default branch the canonical workflow runs on every main-targeted PR and its
checkout pins `github.sha`, the `staging` commit it was loaded from, so it runs the scripts as they are on `staging`
whether or not `main` has them yet. (Before that checkout was pinned to the default-branch commit it took the
scripts from `main` and failed with "guard script missing on base"; this section then prescribed one owner waiver of
the guard check. That waiver is obsolete.) The only fact to read is that `staging` carries
`scripts/check-main-source.sh` and `scripts/check-forged-gate-names.py` together with the workflow
(`gh api "repos/<repo>/contents/scripts?ref=staging" --jq '.[].name'`); the workflow's own "guard script missing"
error covers the case where it does not. A repo whose vendored copy predates this checkout re-vendors the guard from
the release that carries it.

#### Waiver-free variant when `main` does not require the context

The detector flags the legacy job whether or not its context is required, so the waiver order above is only for a
repo whose `main` requires the context. When `main` does **not** require it, nothing needs the legacy publisher, so
remove it before any promotion carries it:

1. `staging`: delete the legacy `main-via-staging.yml` alone (no scripts, no canonical workflow yet; with no
   workflow there is nothing to publish and nothing required to be missing).
2. `staging`: scripts and their tests.
3. Scripts promotion. The head has no legacy job, so the detector exits 0: no waiver.
4. ONE `staging` PR that adds the canonical workflow and its test (`main` has the scripts, so its first run is
   correct).
5. Promote again, then flip the required check to the guard name after a green canonical run.

Steps 1 and 2 may be one PR; the canonical workflow should not share a PR with the scripts until a disposable-repository
probe has run that shape end to end, for the reason above.

The waiver is the owner's to grant; a directive or a cop never waives a gate. The merger re-runs the detector after
the comment is posted and merges only when the flagged set is exactly the one legacy run. Waiver text (fill in the
placeholders):

> Owner waiver, one time, this PR only. I waive the main-via-staging forged-gate scan result for `<repo>` `#<pr>`
> at head `<40-hex sha>`. The only flagged run is Actions run `<run id>` (job `<job id>`), the repo's own legacy
> `.github/workflows/main-via-staging.yml` on event `pull_request`. Verified: head repo equals base repo, head ref
> is `staging`, no other flagged run, the promotion adds no other workflow. The next promotion must pass the scan
> with no waiver. - `<owner>`, `<date>`

The flagged legacy job is the repo's own publisher, not an attacker's: its run path is the pinned path and only the
event differs (`pull_request` against the trusted `pull_request_target`). The detector cannot tell the two apart by
name, so the answer is an owner waiver, never a looser detector.

First run (a staging-default repo on the legacy workflow): its scripts promotion merged with no scan run (the PR
body said no scanner runs against that head) and no waiver recorded, so it did not show the one-PR order works: the
detector exits 1 on that head after the fact. The owner ratifies it with the text above, recorded on that PR. Its
swap then followed this order, and the next promotion head passes the scan with exit 0.

Two gotchas seen on the first end-to-end rollout (confirmed on a downstream repo's first green main-targeted run,
check published by app 15368):

- A PR into `main` needs the `review:high` label before `Review Gate` goes green; add it when opening a promotion.
- A head can carry two `Review Gate` runs (the workflow job and a Checks-API run). Rerun the failed one, not only
  the latest; a green latest run does not clear a failed earlier one.

### Drift check (installer and doctor)

Downstream repos copy the guard byte-identically (`scripts/check-vendored-drift.py` `COPY_SET`: the workflow, both
scripts and the detector's test). A Dependabot bump or a hand edit silently forks the copy. The doctor (and any
fleet hub) must flag a repo whose copy differs from the canonical blob, by running
`python3 scripts/check-vendored-drift.py --canonical-repo <owner>/agents-environment-config --ref <released tag>`
(exit 1 names each drifted file; exit 2 fails closed). The one re-sync command, run from the repo root:

```bash
for f in .github/workflows/main-via-staging.yml scripts/check-main-source.sh scripts/check-forged-gate-names.py tests/test_check_forged_gate_names.py; do gh api "repos/<owner>/agents-environment-config/contents/$f?ref=<released tag>" -H "Accept: application/vnd.github.raw" > "$f"; done
```

The doctor wiring is not built yet (plan only); the script itself ships.

### Vendoring source is a released tag, never a branch

Incident: a hub copied its canonical `main-via-staging.yml` from aec `main` (blob `0aea5d69`, `actions/checkout@v4`)
while aec `staging` already had blob `827ffda7` (`@v7`), so every repo that took the hub's copy was downgraded.
A branch is a moving target and `main` lags `staging`.

- The vendoring source for the guard workflow and scripts is a released aec tag (or the installer's output for that
  tag), never a branch.
- The fleet/hub drift check (`scripts/check-vendored-drift.py` and the doctor) compares a repo's copy against the TAGGED blob: pass `--ref <released tag>`. The script's `--ref main` default stays only for backward compatibility
  of existing callers; the doctor must always pass a tag.
- The installer prints the tag it vendored from, so a repo's copy names its source.

Status: plan only. The tag-based doctor check and the installer's tag line are not built.

Input contract of the detector: it fails closed (exit 2) on empty, malformed or check-run-less input, because a head
always has check runs by merge time; an empty set is not "no forgery". Callers should still use `set -o pipefail`.

## Steps

- S1. DONE (2026-12-02): owner chose B. REMAINING (owner): create the App, install it on the guard repos, and per repo
  create the Environment (branches `main` and `staging` only), the App id variable and the private-key secret, per the
  owner runbook. Done when each repo shows the Environment with the variable and secret and the App appears as an
  installed integration; the App's integration id is recorded for S2.
- S2. Blocked on S1 and on the Actions event policy allowing `pull_request_target` in each repo (see the facts above;
  check it first, since a blocked event publishes nothing). Switch the guard to publish through the App token (`pull_request_target`, Environment-bound,
  action pinned by SHA, PR code never checked out) and require the App's check for the guard context, while the
  Actions-published guard job stays required as a liveness context (S2b step 4). Order
  per repo: ship the guard that publishes with the App token first, see the App-published check on a promotion PR,
  then change the ruleset pin, so no merge window has a required check nobody publishes. The ruleset pin is the
  LAST action of S2 and waits on S2b: re-pinning to the App before freshness is enforced lets a stale App success
  satisfy the required context (see S2b).
- S2b. Freshness enforcement, a hard prerequisite of the ruleset re-pin (Codex P1 on aec #219, 2026-12-03). NOT DONE.
  Status (branch `feat/guard-freshness-s2b`): this repo's part is built, not deployed. Delivered here: step 1 (the
  script and its tests, `tests/test_check_guard_freshness.py`), step 2 (the close step reconciles by `external_id`,
  tests in `tests/test_check_main_source.py`), and step 4's in-repo wiring (the workflow keeps the Actions-published
  guard job as the liveness context and says so; no ruleset change). Remaining: step 3 in the claude-skills repo (the
  handoff below), deployment of it to the merge path with the stale-success fixture refused there, probes (a) and
  (b), and the merge-atomic gate with probe (d) or the owner's recorded acceptance of the residual. The ruleset re-pin
  stays blocked. Gap: an earlier attempt at a
  head SHA has an App-published success, a later attempt fails while minting the token or opening its check, and no
  new App check supersedes the old success. Once the ruleset requires only the App's check, that stale success still
  satisfies the context although the latest guard attempt never evaluated the PR. A workflow cannot close this
  itself (it fails exactly where it has no credential). Build and test, in this order:
  1. A script `scripts/check-guard-freshness.py` that takes the target PR number, the head's check runs and the
     workflow runs and exits non-zero unless the latest run attempt of the trusted guard workflow for that PR
     (identified by the pinned workflow path `.github/workflows/main-via-staging.yml`, event `pull_request_target`
     and the PR association, never by workflow name and head SHA alone, because check runs are shared by SHA and a
     rejected promotion from another branch can share its head with an authorized one; failed, cancelled or still
     pending attempts included). "Latest" is the greatest `run_started_at` of any attempt across every run of that
     workflow for the PR, where each attempt is the run's `run_attempt` at its own start time: a rerun of an older
     run is a newer attempt than a distinct later run, so it is read from the attempt's own timestamps and never
     from run id or run creation time. Two attempts with equal or missing timestamps are ambiguous and fail closed.
     Runs are bound to the immutable run `head_sha`, not the PR's nested head, which can move while the run's
     `head_sha` stays fixed. The selected attempt must have an App-published check (app id 6029937) whose `external_id` equals
     `<run_id>-<run_attempt>` and whose status is completed with conclusion success. Missing or malformed
     `external_id` is not fresh. Fails closed on empty or unreadable input. Tests cover: stale success then failed
     mint, stale success then cancelled run, stranded in_progress App check, missing external_id, a check by another
     app, two PRs sharing one head SHA (one rejected, one authorized: the authorized PR's fresh check must not
     satisfy the rejected one), a same-named workflow at another path, run A succeeds then newer run B succeeds then
     A is rerun and fails minting (refused although B's success has the greater run id), equal or missing attempt
     timestamps (refused), a run whose nested PR head moved after its `head_sha` was fixed, the fresh case.
  2. Reconcile the stranded check (Codex P2 on #219): the close step finds its App check by `external_id`, not only
     by the open step's output, so a cancel between the POST and the output write cannot leave an `in_progress`
     check; tests for the cancel and API-failure windows.
  3. Wire the script into the cop's merge-time path (the repo's `pr-merge-flow` guard, owned by the claude-skills
     repo, a separate PR) so a merge into `main` is refused on a non-fresh App check, right before the merge, on the
     exact head.
     Handoff to claude-skills (the exact call). Vendor `scripts/check-guard-freshness.py` byte-identical from a
     released aec tag (see "Vendoring source is a released tag"). Immediately before
     `gh pr merge <n> --merge --match-head-commit <sha>` into `main` (promotions merge by merge commit, never
     `--squash`, so staging's commits stay ancestors of main), with `<sha>` the same 40-hex head SHA, run
     `REPO=<owner>/<repo> python3 scripts/check-guard-freshness.py --pr <n> --head-sha <sha>` (set `CHECKS_APP_ID`
     only when the repo's checks App is not 6029937). It reads the head's check runs and the head's
     `pull_request_target` workflow runs through `gh api --paginate` with the ambient read token. Exit 0: fresh, go
     on to the merge. Exit 1: not fresh, the reason is on stderr; refuse the merge and re-run the guard job. Exit 2:
     could not evaluate (API error, malformed listing, bad arguments); refuse. Any non-zero exit refuses; never
     retry into a merge on a cached result. In the same guard, before that call, refuse when more than one open PR
     has `<sha>` as its head (step 4). Saved listings can be passed instead with `--check-runs <file>
     --workflow-runs <file>` for tests.
  4. Close the race the script cannot (Codex P1 on #220). Steps 1 to 3 are not atomic with the merge: a PR metadata
     edit after the script returns but before the merge request reaches GitHub starts a newer guard run on the same
     head, and while that run is queued or if minting fails no newer App check supersedes the old success. Only a
     check GitHub itself evaluates at merge time closes that. So the ruleset keeps requiring the guard's own
     Actions-published job (integration 15368) as a liveness context IN ADDITION to the App-published check: a
     queued, running or failed newer run shows as a pending or failed 15368 check on the head and blocks the merge
     server-side. The Actions job is no longer the trust anchor (the App check is, and a forged Actions job is still
     named at PR time by `check-forged-gate-names.py`); it only guarantees that a newer attempt cannot be ignored.
     The App-only ruleset waits until a server-side gate that is atomic with the merge exists, as a separate plan.
     Limit (Codex P1 on 66121d16): the liveness context is scoped to the commit, not to the PR, and GitHub reads the
     latest check suite per workflow on that SHA. If two open PRs share one head SHA, the target's newer attempt can
     fail minting and a later successful suite for the other PR can displace it. Distinct context names do not change
     that. The merge path therefore refuses (in the cop script of step 3, before the merge) whenever more than one
     open PR has the target's head SHA, and the S2b script of step 1 keeps binding to the target PR. That refusal
     narrows the window; it does not close it (Codex P1 on da1614a3): a second PR can acquire the SHA after the
     refusal check and before GitHub evaluates the merge, and its later successful suite displaces the target's
     failed attempt. The cop path and a direct human merge therefore both keep this residual until a merge-atomic
     gate exists. No step in this plan claims to close it. It is tracked in
     `2026-12-02-merge-atomic-gate.md`, and S2b's ruleset change stays blocked until that plan's gate is
     deployed and probe (d) shows GitHub's own merge check refusing, or the owner records, in this file, that the
     residual is accepted. Merging the plan document alone unblocks nothing.
     Probes, each run on a probe PR, not argued from documentation: (a) a metadata edit while the first run's App
     success exists, with the second run held queued, is refused by GitHub's own merge check, not by the cop;
     (b) the same-name case: with the App check and the Actions job both required for one context name, failing or
     removing either alone blocks the merge, so both publisher pins are enforced independently; (c) two open PRs
     sharing one head SHA, the cop refuses; (d) the interleaving the refusal cannot see: the second PR is opened
     on the target's head after the cop's refusal check and before the merge request, and its successful suite is
     observed displacing the target's failed attempt. Probe (d) measures the residual and is the acceptance test of
     the merge-atomic gate plan; it is not expected to pass under this plan.
     Recorded 2026-12-11 (EEA, merge-atomic gate candidate 1): on public probe repo `nevar-mq-probe-public`, the
     displacement of probe (d) reproduced. PR #1 was denied on `2a86cfa0`, PR #4 passed on the same SHA, and PR #1
     showed `CLEAN`. A merge queue then refused PR #1 with `failed_checks` (merge_group run 48820151826). So
     GitHub's own check refuses probe (d) where a queue is available. On the Team plan a queue is public-only: the
     private probe repo refused the `merge_queue` rule with HTTP 422. A queue-time gate also runs the workflow from
     the PR's merge commit, which is not base-trusted. And the App check here publishes on the PR head, not on the
     queue SHA, so it needs extending before a queue can require it. Details, and the private-repo path (candidate 2, design due
     2026-12-14): `2026-12-02-merge-atomic-gate.md`. No queue is deployed on this repo yet, so S2b's ruleset change
     stays blocked.
  Done when the script, the reconcile and the guard wiring are merged AND deployed to the path that actually
  merges: the claude-skills change reaches this repo's pinned skills and the merging cop's installed hook, a
  fixture of a stale App success followed by a newer failed attempt is shown to be refused there, AND probes (a)
  and (b) show GitHub's own merge check refusing, AND either the merge-atomic gate of
  `2026-12-02-merge-atomic-gate.md` is deployed with probe (d) refused by GitHub's own merge check, or the owner has
  recorded in this file that the shared-head residual is accepted. A merged PR in another repo does not count. Only then change the
  ruleset pin.
- S3. Probe PR: a branch that adds a same-name job AND a same-name Checks API call is blocked.
- S4. Decision: keep `check-forged-gate-names.py` as defence in depth. With the pin in place it can no longer be the
  only control, but it still names a forged job at PR time, at no cost. Revisit only if it becomes a maintenance
  burden.
- S5. `review-gate.yml` (owned by the claude-skills repo, a separate PR after its in-flight 1.4.0 change lands)
  invokes `scripts/check-forged-gate-names.py` for PRs into every protected branch, so `Review Gate` forgery is
  detected at PR time on `staging` as well, not only by the merge-time step.
- S6. WITHDRAWN (2026-11-16): the `Review Gate` trusted pair in `scripts/check-forged-gate-names.py`
  (`.github/workflows/review-gate.yml`, `pull_request_target`) stays as it is. S6 assumed a stacked PR could make that
  pair vouch for something it did not judge, by either of two routes, and probes disproved both:
  1. The job's result attaches to another PR's head. It does not: a stacked child's `Review Gate` job and its check
     run attach to the child's OWN head sha (probe PRs #158 and #159, closed).
  2. The workflow file comes from the PR's base branch, which for a stacked PR is a contributor-controlled branch.
     It does not: `pull_request_target` runs the file from the repository's default branch, as GitHub documents ("runs
     in the context of the default branch of the base repository"). Probe PR #160 (closed): the outer base branch
     carried a modified `review-gate.yml` with an extra job, and the stacked child's run executed the default branch's
     copy without it.
  So (path, event) does identify a trusted file, and the pair cannot be supplied by a PR head. Designs that were built
  and rejected on the way, so nobody rebuilds them: own-run exclusion, head-sha binding, GitHub's `protected` branch
  flag as a trust test, and a `TRUSTED_BASE_BRANCHES` base-branch allowlist (each guarded a threat route 1 or 2 above
  shows does not exist, and the allowlist added encoding and default-branch edge cases to every caller). The
  claude-skills wrapper keeps its own `{"Review Gate": set()}` scoping, and from claude-skills 3.2.0 the workflow job
  is named `review-gate-runner`, so that scoping flags only a legacy `Review Gate` Actions job on a repo whose main
  still carries the old workflow. Re-vendoring this script into claude-skills therefore needs no S6 change. The
  remaining forgery gap is the one A or B closes: a Checks-API POST under a protected name.
