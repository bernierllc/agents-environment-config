# Vendored workflow files: bump action pins upstream, stop consumers' Dependabot editing them

**Status:** not started.
**Priority:** P2. Nothing is broken today. Each Dependabot bump on a vendored workflow turns a consumer's doctor check red and costs a PR round, and the pinned action is two majors behind.
**Owner:** AEC maintainers (`main-via-staging.yml`), the skills repo's maintainers (the `review-gate` templates).

## Root cause

Consumer repos vendor generated workflow files: `.github/workflows/main-via-staging.yml` from this repo, and `review-gate-refresh.yml` and `review-gate-security-refresh.yml` from the `review-gate` templates in claude-skills. All pin `actions/create-github-app-token` by commit sha at v2.1.4. Dependabot treats them as ordinary workflows and proposes the bump in each consumer (nevar-plan#169, v2.1.4 to v3.5.0, closed unmerged). A consumer-side bump makes an installed file differ from its template, so `doctor-review-gate.py --strict` fails, and the fix lands in only one repo while the others keep the old pin. The pin belongs upstream, once, and reaches consumers by re-vendoring.

Source: a consumer repo's maintainer reported it as a better-practice finding.

## Fix

1. **Bump upstream, once per owner.** `main-via-staging.yml` here, and the two `review-gate` templates in claude-skills, move to the v3.5.0 commit sha (`acaece7d8da19e4b5d04e168913c70a76932682e`, verified as a commit object on 2026-12-25). v3.0.0 breaks two things only: HTTP proxy use now needs `NODE_USE_ENV_PROXY=1` on the step, and a self-hosted runner needs Actions Runner 2.327.1 or later. Neither applies to GitHub-hosted runners; for a self-hosted runner, confirm its runner version before merging.
2. **Prove it on a live run before it ships.** The step mints the checks-App token that `main-via-staging` fails closed on, so a broken mint blocks every promotion. Land the AEC bump on a branch, let a real `staging` to `main` guard run exercise it (the guard runs on every promotion PR), and only then bump the claude-skills templates. No bump merges while CI cannot run, because the run that proves it cannot happen.
3. **Keep the sha-pin tests.** `tests/test_check_main_source.py` and the claude-skills security-lane tests already require a full 40-hex sha; they are the guard against a tag pin and stay.
4. **Stop consumers' Dependabot editing generated files.** Document, in the install output and in the `pr-merge-flow` and `review-gate` SKILL.md, an `exclude-paths:` entry for the three vendored files in the consumer's `dependabot.yml`. claude-skills' `review-gate/SKILL.md` already describes the failure and the entry for its own files; extend it to `main-via-staging.yml` and make the installer print the snippet. An installer that wrote the entry itself (rung 1 of the remembering ladder) is better; it is a second slice once the first lands, because it edits a file the consumer owns.
5. **Re-vendor.** After the upstream versions ship, consumers pick the new files up through their normal re-vendor path; each consumer's maintainers do it, nothing is hand-edited per repo.

## Affected surfaces

- AEC: `.github/workflows/main-via-staging.yml`, `tests/test_check_main_source.py`, `pr-merge-flow` SKILL.md.
- claude-skills: `review-gate/templates/review-gate-refresh.yml`, `review-gate/templates/review-gate-security-refresh.yml`, `review-gate/SKILL.md`, its tests and version.
- Every consumer repo's `dependabot.yml`.

## Done when

- All three upstream files pin the same v3.5.0 sha and a live promotion run mints the token.
- A consumer that re-vendors has a green doctor and no Dependabot PR touching a vendored workflow.
