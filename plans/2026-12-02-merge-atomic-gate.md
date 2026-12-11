# Merge-atomic required checks on a shared head SHA

Status: candidate 1 probed 2026-12-11 (results below): works on public repos, unavailable on private repos under the
org's Team plan. Candidate 2 designed 2026-12-11 for private repos (below): a reduction, not a fix; S2b stays blocked there
until the owner accepts the residual or buys private-repo merge queues. Priority: follows S2b of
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
2. If a queue is unavailable: a server-side check bound to the PR number rather than the SHA. Superseded: review
   showed no Actions or App-check design on a shared head is enforced per PR. See "Candidate 2 design" for the
   reduction that replaced it and its pending probes.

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
merges through the queue and that probe (d) is refused. Private repos cannot use a queue on Team. For them see
"Candidate 2 design": a reduction plus owner acceptance, or a plan upgrade, which is a spend decision for the owner.

## Candidate 2 design (private repos)

**Verdict (two review rounds, 2026-12-11): candidate 2 reduces the shared-head race; it does not close it.** No
design built from Actions jobs and App check runs on the shared head is enforced by GitHub per pull request. A job
reads the PR listing and later publishes. A PR that arrives in between, or a publish path that the job does not
cover, leaves a reusable verdict on the SHA. S2b step 4 therefore stays blocked on private repos until one of these:

1. The owner records in `2026-11-16-unforgeable-required-checks.md` that the residual below is accepted, with
   candidate 2 deployed as the reduction.
2. A plan that offers merge queues on private repos is bought, and candidate 1 is rolled out there. That is a spend
   decision for the owner.

### Rejected first draft

A separate App-published gate context, re-evaluated on `pull_request_target` and `workflow_run`, was rejected:

- An asynchronous evaluator can list only A, then read B's newer green suites, and publish success.
- `commits/{sha}/pulls` omits closed-unmerged PRs.
- PRs created by a workflow token, external statuses and the default-branch-only `workflow_run` file all leave event
  gaps.

### The reduction

The promotion guard refuses a shared head inside its own job, before it publishes its App check. This shares one
provenance helper with Review Gate, whose detector (`foreign_run`, `run_provenance`, `branch_verdict` in
`scripts/check-forged-review-gate.py`) already rejects foreign Actions jobs it sees.

Competitor discovery, failing closed on anything incomplete:

- List the base repository's open PRs, paginated, and compare each exact `head.sha` with the target head. This
  catches a competitor from any branch or fork that has no run on the SHA yet.
- For closed history, take the distinct `head_repository` and `head_branch` of the guard's own runs on the SHA,
  and list each branch's PRs in every state. A closed PR whose frozen head is this SHA is a competitor. Validate
  the target PR separately: a foreign branch's listing will not contain it, and `branch_verdict` as written would
  reject a lone PR there.
- Fail closed when a listing is truncated, for example at the 1,000-result cap of a filtered run search, or when
  repository identity is incomplete.
- The guard's read token needs `pull-requests: read`.

### Residual (what the owner accepts under option 1)

- **Arrival after the read.** B lists while alone on head H. A opens or moves onto H. B publishes green. A's own
  guard run then publishes failure, but if A's attempt fails before minting its App check, B's green still
  satisfies an App pin. The Actions liveness pin and `check-guard-freshness.py` narrow this; they do not close it.
- **Review Gate is Actions-pinned**, not App-published. Its detector only rejects jobs that appear in its scan, so
  a green result that the scan does not reach can survive on the shared SHA.
- **Reruns.** A run created before cutover can rerun on its original workflow revision and publish through the old
  path. A failed-mint rerun of an older suite publishes no App check and leaves a newer green standing.
- **CI.** CI runs on `pull_request`, from the PR's merge commit, which tests the synthetic merge with its base,
  and on `push` to the protected branches, from the pushed revision. Neither job holds the App credential. One head
  can pass against one base and fail against another. B's CI can displace A's failed CI on H, and that is a merge-integrity gap. Bot-created PRs can run
  workflows once approved, so a workflow-token PR is not inert.

### Rollout of the reduction

1. Extract the provenance helpers into a shared module loaded by the guard job and Review Gate. Add tests over
   saved listings for: a lone PR; a second open PR from the same branch; a second open PR from another branch or
   fork with no run; a closed-unmerged PR with a frozen head; a merged PR; a lone PR whose branch has other push
   runs; and a truncated listing.
2. Add the competitor check to the guard job before it publishes. On a competitor it publishes failure with
   the remedy text Review Gate already uses: push a new commit, or close or split the other PR.
3. At cutover, retire the old publishing path. Every holder of the App credential must use the guarded job. Pin
   each action the guard uses, including `actions/checkout`, to a full commit SHA, and keep the checkout of the
   trusted revision at `github.sha`. Under `pull_request_target` the job runs from the base repository's default
   branch file. Competitor discovery reads only API listings, never artifacts, caches or checkouts from the PR.
4. On the private probe repo, with both the App pin and the Actions liveness pin set, probe:
   - A first then B;
   - B first then A, with B paused between its last read and its publish;
   - a failed-mint rerun of an older suite.

   Record which of these GitHub refuses. The results go to the owner as the evidence for option 1 or 2. Ruleset
   changes stay the owner's.

## Done when

Public repos (candidate 1): probe (d) refused by GitHub's queue check on a probe PR, recorded in
`2026-11-16-unforgeable-required-checks.md` (done 2026-12-11). Then a trusted queue-time gate is deployed on the
path that actually merges, every required context is mapped to a queue-time publisher matching its pin, an
allowed promotion merges through the queue, and probe (d) is refused there. Only then may a ruleset drop the guard's
Actions liveness context.

Private repos, option 1 (owner acceptance): the candidate 2 reduction is merged and deployed, its probes are
recorded, and the owner records in `2026-11-16-unforgeable-required-checks.md` that the listed residual is accepted.
That clears the shared-head blocker for the dual-pin rollout only: the App pin is added alongside the guard's
Actions liveness pin, which stays required. App-only enforcement stays blocked.

Private repos, option 2 (plan upgrade): the public-repo criteria above, met on the private repo.

## Until then

The residual is a known limit of the cop path. On every repo, re-pinning a ruleset to the App alone needs a
deployed merge-atomic gate with probe (d) refused there (public repos, or option 2). Owner acceptance under option
1 never lifts that block: the guard's Actions job stays required as a liveness context.
