# Authors merge their own PRs, through a merge queue where one is installed

**Status:** not started. No cutover until the four gaps below are closed, or the maintainer waives them in their own words.
**Priority:** P1. Every PR waits on the repo's traffic cop today, and the cop is a single serial merger.
**Owner:** AEC maintainers (rule text, `traffic-cop.md`), the skills repo's maintainers (`pr-merge-flow` guard and SKILL.md), each repo's platform owner (rulesets, queue config).

## Root cause

Two instructions say who merges, and they disagree with the maintainer's direction:

- The global rule "Merging goes through the repo's traffic cop", `pr-merge-flow` SKILL.md step 2 ("Hand the merge to the traffic cop") and `traffic-cop.md` ("its only merger") make the cop the one merger.
- The maintainer's decision (2026-12-24): authors merge to staging and main with the merge skill, because that skill is what cops already use; the cop being the caller adds no safety the skill does not already carry.

The cop is not doing anything the skill cannot do for an author, except four things the skill does not carry itself. Those are the gaps. A second request the same day asks for a merge queue (Trunk) so same-file PRs are serialized by a machine instead of a cop. The two requests are one design: the queue closes gap 2, and part of gap 3 and gap 1 with it.

## What the cop does that the skill does not (the four gaps)

1. **Registry fence.** The merge flow's receipt contract knows two roles, `traffic_cop` and `program_cop`. An author holds neither, so an author merge cannot present a fence. The head pin (`--match-head-commit`) and the ruleset already stop a stale or unreviewed head; the fence stops two mergers acting at once. With one author per PR and a queue (or the diff check below) serializing overlap, the fence guards nothing an author merge needs. Decision: **drop the fence for an author merging their own PR into the base they work against**; keep it, and the cop role, for promotions, orphaned PRs and anything not the author's.
2. **Clobber check and merge order.** The cop compares `gh pr diff --name-only` across queued PRs and orders them. Options, in order of preference:
   - a merge queue builds each PR on top of the queue and runs required checks on that combination (Trunk is the pilot; GitHub's native queue is refused on private repos, 422), so overlap is a CI failure, not a judgment call;
   - where no queue is installed, a helper the skill calls runs the same name-only diff against every older open, ready PR into the same base and blocks on any shared file until that PR merges or the author notes the overlap is disjoint.
3. **Live recheck of reviews and threads at merge time.** Review Gate is the admission check; reviews can change between its last run and the merge. A helper the guard calls re-reads, immediately before the merge, unresolved threads, the latest review state and any open P0/P1, and refuses on any. The ruleset also requires conversation resolution. This lives in the guard, not in a prose step, so it cannot be forgotten.
4. **Promotions into the long-lived branch.** A promotion PR shares its head with the base branch's history, depends on guard freshness (`check-guard-freshness.py` exit 0) and has a first-promotion rule in `traffic-cop.md`. Each repo states, in its project instruction file, whether its author or its cop runs promotions. Default: **the cop runs promotions** until that repo's gap 4 is checked, so main stays gated by one party; feature PRs into staging are the author's from cutover.

## Merge queue (Trunk pilot)

- Authors enqueue (`/trunk merge` comment or the Trunk UI) instead of `gh pr merge`. The queue merges after a green run on its own temporary branch; `merge.required_statuses` in the queue config lists the checks that run there.
- **Review Gate stays an admission check.** It runs on `pull_request_target`, so it does not run on the queue's temporary branches; it must be green on the PR before enqueue.
- **Guard gap.** The merge guard hooks `gh pr merge`; a `/trunk merge` comment never reaches it, so the forged-check detector and the all-checks-green rule are skipped. Decision: the repo's ruleset (required checks plus Review Gate, conversation resolution) is the whole gate for an enqueue, stated in the skill. The guard additionally hooks `gh pr comment` bodies containing `/trunk merge` and applies the same checks as a merge (forged-check detector, all required checks green, head recorded), so an agent gets the same refusal it gets today. This is a guard change in the skills repo.
- **Lease fence and `MERGED PR` ping for an enqueue.** An author merge takes no registry fence (gap 1). The author's thread watches the PR; when the queue reports merged, the author's own thread settles it (cleanup, Tracker row Done). A cop is told only for promotions and for PRs it is asked to settle. Where a cop still merges, nothing changes.
- **Ruleset prerequisite.** The queue needs the queue bot allowed to push and `trunk-temp/**`, `trunk-merge/**` excluded from branch protection. Editing an existing ruleset is blocked by design in the ruleset-write guard: its only allowed write is creating a branch ruleset tied to an `ask` issue. So the edit is the repo administrator's, not an agent's, and needs no new allow-list entry. If that edit should ever be agent-run, it is a new guard capability (an update path with a payload-hash check against the ask), a separate plan.

## Fix

1. Maintainer decision recorded (the words above). Platform owners confirm: who GitHub records as merger (one shared token or several) and whether any ruleset restricts who may merge.
2. Build the guard helpers in the skills repo: live recheck (gap 3), name-only diff against older PRs (gap 2 fallback), `/trunk merge` comment hook; `pr-merge-flow` SKILL.md step 2 reworded so the author merges and the cop merges what is not theirs. Own PR, skills repo, its cop merges.
3. Rule text here: `traffic-cop.md` ("its only merger" becomes "merges promotions, orphans and any PR a thread hands it"), and the global rule line "Merging goes through the repo's traffic cop". The global files are edited in place (not in git); the project text goes in a PR here.
4. Pilot repo: queue installed, required statuses configured, ruleset prerequisite done by its administrator. Two same-file PRs enqueued; one PR merged by the queue bot after a green temporary-branch run.
5. Cutover per repo only when gaps 1 to 4 are closed for it, or the maintainer waives named gaps in words: the repo's project file says who runs promotions, and the registry fence is dropped for author merges.

## Affected surfaces

- Skills repo: `pr-merge-flow` guard and SKILL.md step 2 (the copy in each consumer repo is re-vendored), `review-gate` docs, their tests and versions.
- This repo: `traffic-cop.md` source text if shipped here, rule files, any template that names the cop as the only merger.
- Every consumer repo's project instruction file (who runs promotions) and ruleset.
- Platform-owner authority text that says it never merges: one carve-out for its own PRs, which waits on this cutover.

## Done when

- A PR is merged by its author with the skill and no cop involvement into staging, and an enqueue-merged PR landed through the queue after a green temporary-branch run.
- Two same-file PRs queued; the second is rebuilt on the first and passes or fails on its own checks.
- No human `gh pr merge` for 24 hours on the pilot repo.
- The four gaps are each marked closed or waived in words, with links.
