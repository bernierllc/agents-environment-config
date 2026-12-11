# Merge-atomic required checks on a shared head SHA

Status: candidate 1 probed 2026-12-11 (results below): works on public repos, unavailable on private repos under the
org's Team plan. Candidate 2 designed 2026-12-11 for private repos (below): the guard refuses a shared head in its own job; probe pending. Priority: follows S2b of
`2026-11-16-unforgeable-required-checks.md`.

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

## Candidate 1 probe results (2026-12-11)

Two disposable probe repos in a Team-plan org, one public and one private. `trunk` stands in for `main`, `integration` for `staging`. One workflow,
`gate.yml`, has two jobs, `guard` and `Review Gate`, both required by the rulesets. Each resolves the PR number,
reads its labels and fails on a `deny` label. An org owner applied the rulesets.

1. Availability. The public repo accepted both rulesets with a `merge_queue` rule:
   `trunk` (MERGE) and `integration` (SQUASH). The private repo refused both with HTTP 422
   `Invalid rule 'merge_queue'`. **On the Team plan a merge queue is available on public repos only.** AEC is
   public; private repos in a Team-plan org cannot use one.
2. Triggers. A workflow reports to the queue only if it has an explicit `merge_group:` trigger.
   `pull_request_target` never fires for a queue entry, so Review Gate needs `merge_group` added. The payload
   carries no PR number. Recover it from `merge_group.head_ref`, which is
   `refs/heads/gh-readonly-queue/<base>/pr-<N>-<base_sha>`; `head_sha` is the queue's own merge commit.
   Each queue entry got its own run naming its own PR. With `grouping_strategy: ALLGREEN`, every entry has to pass,
   so a gate that reads only the PR in `head_ref` still evaluates every PR in a group.
   A gate that checks one PR per queue run therefore requires ALLGREEN, never HEADGREEN. Two more findings:
   - Since 2026-12-02 GitHub blocks `pull_request_target` by default on affected public repos that have no
     allow policy (changelog 2026-12-02; Actions policy at gh.io/securely-using-pull_request_target). On the
     public probe repo it ended `startup_failure`, so the probe used `pull_request`. The probe does not show
     which policy AEC's `pull_request_target` runs under. Check that before relying on it.
   - Trust, per GitHub's workflow-selection docs and not probed: a `merge_group` run uses the workflow file from
     the queue's merge commit, which includes the PR's own changes. It does not get the base-branch trust of
     `pull_request_target`. A PR that edits the gate workflow would run its edited copy in the queue, so the
     queue-time gate cannot be an Actions job from the repo itself. Nor can the S2b App check be reused as
     written: it publishes against `pull_request.head.sha`, while the queue needs its verdict on
     `merge_group.head_sha`, which is the queue commit, never the PR head. A queue-time gate needs a
     trusted publisher, outside the PR's control, that evaluates the queued PR and reports on the queue SHA. For
     example: the S2b App, extended to handle `merge_group`, or a ruleset-required workflow pinned to a protected
     ref.
3. Merge methods. The method is set per ruleset and both fit. On `trunk` (MERGE) the queued PR merged as a merge
   commit with two parents. On `integration` (SQUASH) two queued PRs merged as single-parent commits, and the second
   entry was built on the first (grouping).
   On the public probe repo, which has auto-merge disabled, `gh pr merge` failed with "Auto merge is not allowed
   for this repository (enablePullRequestAutoMerge)". The workaround used was GraphQL `enqueuePullRequest`, with
   `expectedHeadOid` pinned to the PR head. The gh CLI documents queue support and forwards
   `--match-head-commit`. Before the cop's merge path changes, settle whether to enable auto-merge or call
   `enqueuePullRequest` directly, and verify the chosen path on AEC during rollout. The repo setting is the owner's.
4. Probe (d). PR A (into `trunk`, labelled `deny`) failed both jobs on a shared head. PR B (the same head into
   `integration`, no label) then passed on the same SHA. Under the live ruleset, PR A showed
   `mergeStateStatus: CLEAN`: the displacement this plan describes, reproduced. PR A was queued anyway. Its
   `merge_group` run on the queue commit parsed its PR number, read the `deny` label and failed. GitHub removed PR
   A from the queue with reason `failed_checks`, and it stayed open and unmerged. The PR queued behind it merged on
   a commit built on `trunk`, without PR A. **Probe (d) is refused by GitHub's own queue check.**

Verdict: the probe is complete. On public repos, a merge queue makes GitHub refuse probe (d) with a label-based
gate. The residual is not closed until a trusted queue-time gate is deployed on the real merge path and probe (d)
is refused there. For that, Review Gate needs a `merge_group` trigger and PR resolution from `head_ref`, a
publisher meeting the trust point in 2, and the cop's enqueue path from 3.

Before a queue is enabled on a protected branch, every context the branch's ruleset requires needs a queue-time
publisher matching its pin. On AEC that is ruleset 27339513: Review Gate, the promotion guard and both CI jobs,
all pinned to GitHub Actions. The CI jobs have no `merge_group` trigger, and an App verdict cannot satisfy an
Actions pin. A queue enabled now would leave required checks missing and block every promotion. The rollout
therefore starts with a table of each required context, its queue-time publisher and its pin, plus the ruleset
change that pin needs (that change is the owner's). It then verifies on the real branch that an allowed promotion
merges through the queue and that probe (d) is refused. Private repos cannot use a queue on Team. They need candidate 2,
design due 2026-12-14, or a plan upgrade, which is a spend decision for the owner.

## Candidate 2 design (private repos)

Incumbent: `scripts/check-forged-review-gate.py` already makes Review Gate refuse a run that belongs to another PR
on the same head (`foreign_run`, `run_provenance`, `branch_verdict`), and the S2b App already publishes the
promotion guard from a trusted `pull_request_target` job. Candidate 2 extends that refusal to the guard instead of
adding a new verdict.

A first draft added a separate App-published gate context, re-evaluated on `pull_request_target` and
`workflow_run` events. Review rejected it, and the reasons shape this design:

- An asynchronous evaluator is not atomic with the merge. An evaluation can list only A, then B opens and its
  suites go green, then the evaluation reads those suites and publishes success. Concurrency groups serialize
  writers, not reads against the merge.
- `commits/{sha}/pulls` omits closed-unmerged PRs, so "once shared, failed for good" cannot be read from it.
- Event coverage has gaps: PRs created with `GITHUB_TOKEN` fire no workflows, `workflow_run` uses the default
  branch's file, and an external status can change without a listed workflow completing.

### The rule

Every App-published required context refuses a shared head **inside its own job, before it publishes**. Displacement
needs a newer success from B's run of the same context. If B's run checks for competitors first and finds A, it
publishes failure, so a displacing success cannot exist while A exists. This ordering is sequential within one job
and does not depend on event delivery.

Competitors are enumerated the way `branch_verdict` already does it: list the workflow runs whose `head_sha` is the
target head; for each distinct `head_repository` and `head_branch` among them, list that branch's PRs in every
state; any PR other than the target whose frozen head is this SHA, or that was open when the run was created, is a
competitor. A run that cannot be attributed fails closed (exit 2). Enumerating from runs covers every branch whose
runs could displace a check, without relying on `commits/{sha}/pulls`.

Read order inside the job: the PR listing happens after the job starts. B's run exists only after B was opened, so
B's job always sees A if A is open or has this frozen head. A's later attempts see B the same way.

### What it covers and what it does not

- Covered: the promotion guard (App-published, S2b) and Review Gate (already refuses foreign runs). After this
  change, neither can be displaced by another PR on the same head.
- A PR created with `GITHUB_TOKEN` runs no workflows, so it publishes nothing that could displace a check. A
  competitor that never runs is harmless here.
- Not covered: required contexts pinned to GitHub Actions whose jobs run from the PR's own workflow files (CI on
  `pull_request`). They cannot hold the App credential, because the environment admits only protected refs, and a
  PR controls its own copy of them. B's CI can still displace A's failed CI. That is a correctness residual,
  not a guard bypass: the head is the same, though each base's merge result can differ. Closing it means moving CI verdicts to an App-pinned
  publisher, which is out of scope here.
- Missed freshness (an attempt that fails before minting its token) stays covered by the guard's Actions liveness
  context and `check-guard-freshness.py`. The liveness pin stays required.
- Trust: the competitor check runs in the credential-bearing job from the base branch's file. It reads only API
  listings, never artifacts, caches or checkouts from the PR, and uses actions pinned to full SHAs.

### Rollout

1. Extract `run_provenance` and `branch_verdict` into a shared module that the guard job and Review Gate both load.
   Extend the enumeration from one branch to every `head_branch` with a run on the SHA. Add tests over saved
   listings: a lone PR; a second open PR from the same branch; a closed-unmerged PR with a frozen head; a second PR
   from another branch on the same SHA; a merged PR; an unattributable run.
2. Add the competitor check to the guard job before it publishes its App check; on a competitor, publish failure
   with the remedy text Review Gate already uses (push a new commit, or close or split the other PR).
3. On the private probe repo, rerun probe (d) with the guard pinned to the App: A denied, B opened on A's head. Done
   when B's guard publishes failure, A stays blocked by GitHub, and an allowed lone PR merges.
4. Record in S2b step 4 what remains: CI displacement under Actions pins. The owner accepts that residual or funds
   moving CI to an App-pinned publisher. Ruleset changes stay the owner's.

## Done when

Probe (d) of S2b step 4 (a second PR acquires the target's head after the preflight and before the merge) is shown
to be refused by GitHub's own merge check, on a probe PR, and the finding is recorded in
`2026-11-16-unforgeable-required-checks.md` (done 2026-12-11 for candidate 1, public repos). Also, as S2b
requires: a trusted gate is deployed on the path that actually merges and probe (d) is refused there, or the
owner records in that file that the residual is accepted. A queue rollout also needs every required context mapped to a
queue-time publisher matching its pin, and an allowed promotion shown merging through the queue.

## Until then

The residual is a known limit of the cop path. Re-pinning ruleset 27339513 to the App alone stays blocked, and the
guard's Actions job stays required as a liveness context.
