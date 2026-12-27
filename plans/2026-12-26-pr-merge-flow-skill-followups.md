# pr-merge-flow skill: findings from the 1.11.6 skill review, and the deferred title edit

**Status:** not started.
**Priority:** P2. None of these blocks a merge today; each makes the skill clearer or safer for a consumer who installs it alone.
**Owner:** AEC maintainers (the skill source lives in claude-skills).
**Due:** a dated plan step per item below by 2026-12-28 12:00Z.

## Why

A skill review of `pr-merge-flow/` at claude-skills commit `183626bc0b9558c6accdbd1483f3f4abcb321277` (the head of the PR that renames the merging thread title in rule 2) returned five findings. All five predate that PR, so it does not fix them; this plan is where they are tracked. One earlier deferral is recorded here too.

## Findings

1. **Billing waiver and admin exception scopes conflict in the text** (SKILL.md around lines 285 and 315, `hooks.json` description). The admin rules say `into staging`; the main waiver section says every other rule is unchanged. State the two scopes once, point the description and examples at it, check both against the tests.
2. **The merge recipe assumes Review Gate is installed separately** (SKILL.md around line 32). Declare it with the catalog's existing `dependencies.skills` entry for `review-gate`, with the minimum supported version set to 3.2.2: 3.2.0 first shipped the detector, but the recipe relies on the `PR_NUMBER` handling for legacy-workflow promotions that arrived in 3.2.2 (re-check against review-gate's `SKILL.md` when the PR is written). AEC only warns when an installed dependency is below the minimum and still completes the install, so verify two cases: a clean standalone install resolves the detector, and an install over an older review-gate surfaces the warning and the documented recovery. Say how to find the installed detector, give a recovery step when it is missing, and verify that a standalone `pr-merge-flow` install resolves the detector.
3. **A failed fork lookup leaves the PR destination unverified** (`scripts/pr-guard.py` around lines 685 and 1811). Treat an unknown destination differently from a verified one and require an explicit `-R` when discovery fails. Add a lookup-failure case to the fork tests.
4. **No merger when neither manager thread title exists** (SKILL.md rule 2). Define how an author establishes a merge owner when the search finds none. The rewrite of rule 2 for author merges is step 2 under "Order of work" in `2026-12-25-author-merge-and-merge-queue.md`; this item adds only the vacant-role case to that rewrite. In a repo set to `author`, an author enqueues only an eligible PR they own (not a promotion, not an orphan), so no manager lookup is needed for that PR. Whenever a manager still owns the merge (a repo set to `cop`, or in `author` mode a promotion, an orphaned PR or a PR handed to the manager) and the author finds no manager thread, the author reports the PR to the program manager, who names a merger or starts one. The author does not merge around the vacancy, and the PR waits with that report as its recorded blocker.
5. **The self-check command assumes the source repo working directory** (SKILL.md around lines 54 and 177). State the working directory and give the command relative to the installed skill root.

## Deferred earlier

6. **`adversarial-review/SKILL.md` line 80 still names only the old thread title.** The edit needs `adversarial-review/tests/rules-2.9.0.tsv` (which pins the old sentence) to change with it. The 8,704-byte cap stays as it is. Do it as its own change: tighten the wording so the file stays under the cap, update the pinned fixture with it, and refresh `adversarial-review` in consumer repos too (`aec install skill adversarial-review`), not only `pr-merge-flow`.
7. **The merge method.** The skill says `--squash`; a repo that allows only merge commits on promotions needs a different method. The repository-level `gh repo view --json squashMergeAllowed,mergeCommitAllowed` cannot tell the branches apart (both can read true while rulesets require squash on the integration branch and merge commits on the long-lived one). Resolve the method from the base branch's own policy (its ruleset or branch protection), keep the skill's existing promotion rule, and test a repo where the two branches differ.

## First steps

- 2026-12-27 12:00Z: write one claude-skills PR per item (items 1, 4 and 5 may share one), each with its test named in the PR body. Verify: the skill's own test scripts pass and a fresh skill review returns clean or findings tracked.
- 2026-12-28 12:00Z: the dated step for each remaining item, with a decision recorded for any item not changed.

## Done when

Each item has a claude-skills PR (or a recorded decision not to change it), reviewed by a fresh skill review, and the consumer repos re-vendor every skill an item changed: `aec install skill pr-merge-flow` for items 1 to 5 and 7, and `aec install skill adversarial-review` for item 6.
