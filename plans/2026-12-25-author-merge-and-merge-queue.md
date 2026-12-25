# Authors merge their own PRs, through a merge queue where one is installed

**Status:** not started. No repo cuts over until its four gaps are closed, or the maintainer waives named gaps in their own words.
**Priority:** P1. Every PR waits on the repo's traffic cop, and the cop is one serial merger.
**Owner:** the skills repo's maintainers (guard, helpers, `pr-merge-flow` SKILL.md; target 2026-12-29), each repo's platform owner (queue install, ruleset; pilot starts 2026-12-25), AEC maintainers (any shipped rule text, the `merge_mode` setting).

## Decision and root cause

The maintainer's words (2026-12-24): "I want authors to be able to merge to staging and main with the merge skill that we have. That was the point of the skill, the Traffic cops have been using it successfully. What is the difference if the authors use it now? Why would the authors using it be any different than the traffic cops using it?" A second request the same day asks for a merge queue so a machine, not a cop, orders same-file PRs.

Today three texts make the cop the only merger: the global rule "Merging goes through the repo's traffic cop", `pr-merge-flow` SKILL.md step 2, and the cop reference ("its only merger"). They contradict the decision; the decision wins and each text is fixed in its own place (step 4).

The answer to the maintainer's question is four things the cop does that the skill does not carry itself. They are the gaps. None is a reason to refuse the decision; each needs a closure, a test and a done-when before a repo cuts over.

## Setting, not a flip

A per-repo setting in the repo's project instruction file, `merge_mode: cop | author`, default `cop`, one line in a fixed format that step 1 defines. The guard reads it from the **base branch**, never from the PR's own head, and a change to that line needs the repo owner's review (CODEOWNERS or the ruleset's required reviewers), so an author cannot switch the mode in the PR they then merge. A repo moves to `author` only when its four gaps are marked closed or waived in words (links). Rolling back is setting it to `cop`; nothing else has to change. A consumer repo running an older vendored guard keeps working because the default is the old behavior.

## The four gaps

1. **Registry fence.** The merge receipt contract knows two roles, the repo cop and the program cop; an author holds neither. The fence stops two mergers acting at once. Closure: **the fence is dropped for an author merge only in a repo with a merge queue installed**, because the queue serializes everything the fence guarded, **and in `author` mode the guard permits only an enqueue for a non-promotion PR and refuses a direct `gh pr merge` from an author** (a direct merge would bypass the queue's serialization). A direct merge by anyone else (cop, administrator, web UI) is stopped by the ruleset only if the ruleset restricts who may merge; the pilot checks whether it can and records the answer, and until then a direct merge outside the agent guard is a known hole, not a closed one. A repo without a queue keeps cop-run merges (`merge_mode: cop`) until a queue is installed. The queue-less author path (a helper runs a name-only diff against older open PRs into the same base) is a check-then-merge race that the head pin does not close, so it is **not** a cutover path; it ships only if the maintainer accepts that race in words. Promotions and orphaned PRs keep the fence and the cop role.
2. **Clobber check and merge order.** Closure: the queue builds each PR on top of the queue and runs the required checks on that combination, so overlap is a failing run, not a judgment. Pilot test: two PRs editing one file are enqueued; the second is rebuilt on the first and passes or fails on its own checks. No author-written waiver exists: the author never decides their overlap is harmless.
3. **Live recheck of reviews and threads.** Review Gate is an admission check and can be stale at merge time. Closure for a direct `gh pr merge`: a helper the guard calls immediately before the merge re-reads unresolved review threads and the latest review state and refuses on any unresolved thread or any review marked as a blocking finding (P0/P1 as the repo's review gate defines them; the helper reads the same marker the gate reads, and the plan's first task is to name it). Closure for the queue path: the same helper runs when the enqueue comment is issued, and the ruleset's "require conversation resolution" runs again at queue merge. A window between enqueue and merge remains; the pilot measures it and the queue is configured to drop and re-run a PR whose head or review state changed (if the queue cannot, that is recorded as an open gap, not waived).
4. **Promotions into the long-lived branch.** A promotion shares its head with the base's history, depends on guard freshness (`check-guard-freshness.py` exit 0) and has a first-promotion rule. Closure: **the cop runs promotions** for every repo, in either mode, until a repo's project file names a different owner and its guard-freshness script exits 0 in CI. Promotions are not enqueued unless the pilot shows the queue preserves the shared head and `--merge` semantics; until then they stay a cop `gh pr merge --merge`. A cop's direct merge and the queue coexist because the ruleset is the shared gate.

## Merge queue (pilot)

- **Pilot timing and what gates it.** The maintainer decided no waiting period is needed, so the pilot starts 2026-12-25 in two phases. **Phase A (cop-run, starts 2026-12-25):** the pilot repo's cop enqueues PRs with `/trunk merge`. It needs step 1 (pilot repo chosen, the ruleset prerequisite requested with an owner and date, merger identity and who-may-merge recorded) and the queue installed (step 3), but none of step 2's guard changes. The first enqueue waits for the administrator's ruleset edit, not for a calendar date. Until the guard hooks `gh pr comment`, nothing checks an enqueue comment, so the cop checks by hand before each enqueue what the guard will later check: no red required check, no forged check, no unresolved thread, no blocking review. **Phase B (author mode, after step 2, target 2026-12-29):** `merge_mode: author` and the same-file test. The guard changes gate phase B and the cutover, not phase A. Phase A answers the bot-bypass question below; no cutover happens before every gap is closed or waived in words.

- Authors enqueue (`/trunk merge` comment or the queue's UI) instead of `gh pr merge`. The queue merges after a green run on its own temporary branch; the required checks for that run are listed in the queue config (the exact key and branch prefixes come from the queue vendor's docs; verify them, the request named `trunk-merge/**` only).
- **Review Gate is an admission check.** It runs on `pull_request_target`, so it does not run on the queue's temporary branches; it must be green on the PR before enqueue.
- **The ruleset is the gate, with one open question the pilot answers first:** the queue's bot needs push rights and its temporary branches are excluded from branch protection. Either its merge bypasses main's protections or it satisfies them; which one is unknown until the pilot. The pilot records the answer and, if it bypasses, adds a ruleset layer so the bot cannot merge a PR whose admission checks were red. Required checks are pinned to their producing app (integration id), so a forged status cannot satisfy them.
- **Guard gap.** The agent merge guard hooks `gh pr merge`, so an enqueue comment skips the forged-check detector and the all-checks-green rule. Closure: the guard also hooks `gh pr comment` bodies containing the enqueue command and applies the merge checks (forged-check detector, required checks green, head recorded). This covers agent shells only; `gh api`, the web UI and other tools are covered by the ruleset, not the hook, and the plan does not claim otherwise.
- **After an enqueue.** The author's thread watches the PR and settles it when the queue reports merged. If the author's thread is gone while the PR sits queued, the repo's cop settles it as an orphan.
- **Ruleset prerequisite.** Editing an existing ruleset to allow the queue bot is an administrator action: the repo's ruleset-write guard blocks every PUT/PATCH/DELETE on rulesets by design, and its one allowed write is creating a branch ruleset tied to a request issue. So the edit is the administrator's, with an issue naming owner and date; no allow-list entry is needed. If that edit should ever be agent-run, it is a new guard capability (an update path with a payload-hash check against the request), a separate plan.

## Order of work

1. Pilot repo chosen by its platform owner; ruleset prerequisite requested (issue with owner and date); who GitHub records as the merger (one shared token or several) and whether a ruleset restricts who may merge are checked and recorded. The `merge_mode` line format and where the guard reads it (base branch) are fixed here, so step 2's tests and step 3's pilot use one definition.
2. Skills repo: live-recheck helper, `gh pr comment` hook, SKILL.md step 2 reworded ("the author merges a PR they own in a repo set to `author`; the cop merges promotions, orphans and any PR it is handed"), with tests: refuses on an unresolved thread, refuses on a blocking review, refuses an enqueue comment with a red required check, accepts an author enqueue with no registry receipt in `author` mode, refuses an author's direct `gh pr merge` in `author` mode, still requires a receipt in `cop` mode, ignores a `merge_mode` change made in the PR's own head. One PR there; its cop merges.
3. Pilot. Phase A (starts 2026-12-25, needs step 1 only): queue installed with required statuses, cop-run enqueues, the bypass question answered and recorded. Phase B (after step 2): `merge_mode: author` set on its base branch, the two same-file PRs run.
4. Rule text, only after both pilot phases pass: the cop reference and any global merge rule are reworded in their own places (personal global rule files are outside this repo and are updated by their owner); AEC ships the `merge_mode` documentation and any template text.
5. Per-repo cutover when that repo's gaps are closed or waived in words.

## Affected surfaces

- Skills repo: `pr-merge-flow` guard, helpers and SKILL.md step 2 (re-vendored into each consumer), `review-gate` docs, their tests and versions.
- This repo: the `merge_mode` setting and its template text; any template that says the cop is the only merger.
- Every consumer repo: its project instruction file (`merge_mode`, promotion owner), its ruleset, its queue config.
- A platform owner's authority text that says it never merges: one carve-out for its own PRs, waiting on cutover.

## Done when

- Gap 1: an author enqueue in a queue repo is accepted with no registry receipt; an author's direct merge is refused in `author` mode; a receipt is still required in `cop` mode (tests). Whether a ruleset can restrict direct merges is recorded.
- Gap 2: of phase B's two same-file PRs, the second is rebuilt on the first by the queue; it merges only if its required checks pass on that combination, and a conflicting change fails its run (both outcomes observed).
- Gap 3: the helper's refusal tests pass; the queue-path window is measured and written down.
- Gap 4: the guard refuses an author's promotion merge in either mode unless the project file names the promotion owner and the guard-freshness script exits 0 (test); each cut-over repo's project file names its owner.
- The bypass question's answer is recorded, with the added ruleset layer if the queue bot bypasses protections.
- The queue merges one PR as its bot after a green temporary-branch run, and for 24 hours with at least five feature PRs merged, none by a human `gh pr merge` into the feature base (promotions excluded).
- Each gap is marked closed or waived in words, with a link, in the repo's cutover note.
