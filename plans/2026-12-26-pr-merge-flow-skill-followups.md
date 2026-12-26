# pr-merge-flow skill: findings from the 1.11.6 skill review, and the deferred title edit

**Status:** not started.
**Priority:** P2. None of these blocks a merge today; each makes the skill clearer or safer for a consumer who installs it alone.
**Owner:** AEC maintainers (the skill source lives in claude-skills).
**Due:** a dated plan step per item below by 2026-12-28 12:00Z.

## Why

A skill review of `pr-merge-flow/` at claude-skills commit `183626bc0b9558c6accdbd1483f3f4abcb321277` (the head of the PR that renames the merging thread title in rule 2) returned five findings. All five predate that PR, so it does not fix them; this plan is where they are tracked. One earlier deferral is recorded here too.

## Findings

1. **Billing waiver and admin exception scopes conflict in the text** (SKILL.md around lines 285 and 315, `hooks.json` description). The admin rules say `into staging`; the main waiver section says every other rule is unchanged. State the two scopes once, point the description and examples at it, check both against the tests.
2. **The merge recipe assumes Review Gate is installed separately** (SKILL.md around line 32). Declare the dependency up front, say how to find the installed detector, and give a recovery step when it is missing.
3. **A failed fork lookup leaves the PR destination unverified** (`scripts/pr-guard.py` around lines 685 and 1811). Treat an unknown destination differently from a verified one and require an explicit `-R` when discovery fails. Add a lookup-failure case to the fork tests.
4. **No merger when neither manager thread title exists** (SKILL.md rule 2). Define how an author establishes a merge owner when the search finds none.
5. **The self-check command assumes the source repo working directory** (SKILL.md around lines 54 and 177). State the working directory and give the command relative to the installed skill root.

## Deferred earlier

6. **`adversarial-review/SKILL.md` line 80 still names only the old thread title.** The edit needs `adversarial-review/tests/rules-2.9.0.tsv` (which pins the old sentence) and the skill's 8,704-byte cap to change with it. Do it as its own change.
7. **The merge method.** The skill says `--squash`; a repo that allows only merge commits on promotions needs the method read from `gh repo view --json squashMergeAllowed,mergeCommitAllowed`.

## Done when

Each item has a claude-skills PR (or a recorded decision not to change it), reviewed by a fresh skill review, and the consumer repos re-vendor with `aec install skill pr-merge-flow`.
