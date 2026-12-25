# Vendored workflow files: bump action pins upstream, stop consumers' Dependabot editing them

**Status:** not started.
**Priority:** P2. Nothing is broken today. Each Dependabot bump on a vendored workflow turns a consumer's doctor check red and costs a PR round, and the pinned action is two majors behind.
**Owner:** AEC maintainers (`main-via-staging.yml`), the skills repo's maintainers (the `review-gate` templates).

## Root cause

Consumer repos vendor generated workflow files: `.github/workflows/main-via-staging.yml` from this repo, and `review-gate-refresh.yml` and `review-gate-security-refresh.yml` from the `review-gate` templates in claude-skills. All pin `actions/create-github-app-token` by commit sha at v2.1.4. Dependabot treats them as ordinary workflows and proposes the bump in each consumer (v2.1.4 to v3.5.0; one such PR was closed unmerged). A consumer-side bump makes an installed file differ from its template, so `doctor-review-gate.py --strict` fails, and the fix lands in only one repo while the others keep the old pin. The pin belongs upstream, once, and reaches consumers by re-vendoring.

Source: a consumer repo's maintainer reported it as a better-practice finding.

## Fix

1. **Bump upstream, once per owner.** `main-via-staging.yml` here, and the two `review-gate` templates in claude-skills, move to the v3.5.0 commit sha (`acaece7d8da19e4b5d04e168913c70a76932682e`, verified as a commit object on 2026-12-25). v3.0.0 breaks two things only: HTTP proxy use now needs `NODE_USE_ENV_PROXY=1` on the step, and a self-hosted runner needs Actions Runner 2.327.1 or later. Neither applies to GitHub-hosted runners; for a self-hosted runner, confirm its runner version before merging.
2. **Prove it before it reaches `main`, because the guard cannot prove itself.** The step mints the checks-App token that `main-via-staging` fails closed on, so a broken mint blocks every promotion, including the one that would fix it. `main-via-staging.yml` runs on `pull_request_target`, which loads the workflow from the default branch, so a bump on a branch or on `staging` is not exercised by any promotion PR; the old pin keeps running until the bump is on `main`. The refresh workflows (`schedule`, `push` and, for the security one, `workflow_run`; no `workflow_dispatch`) have the same limit. So the proof is a throwaway repo that carries the same workflow, Environment and checks App, with the bump on its default branch and a trivial promotion PR through it. Only a green mint there lets the bump go to `main`. Keep a rollback ready: a revert PR that restores the v2.1.4 sha, noting that if the mint fails on `main` every promotion is blocked until the revert lands. Do not merge the bump while Actions cannot run, since the proof run cannot happen.
3. **Keep the sha-pin tests.** `tests/test_check_main_source.py` and the claude-skills security-lane tests already require a full 40-hex sha; they are the guard against a tag pin and stay.
4. **Stop consumers' Dependabot editing generated files.** First confirm in the Dependabot docs that the `github-actions` ecosystem supports `exclude-paths:`, and record the doc link here. Then ship an `exclude-paths:` entry for the three vendored files in two places: the `github-actions` block of this repo's template `aec/templates/git/github/.github/dependabot.yml` (new installs), and the `review-gate` SKILL.md in the skills repo, which already describes the failure and the entry for its own files and should be extended to `main-via-staging.yml`. No AEC installer ships `main-via-staging.yml` today (consumers copy it), so also decide whether one should; that is a separate plan. An installer that wrote the entry into an existing consumer `dependabot.yml` (rung 1 of the remembering ladder) is better still; it is a second slice, because it edits a file the consumer owns.
5. **Re-vendor.** After the upstream versions ship, consumers pick up the review-gate files through that skill's normal re-vendor path and copy `main-via-staging.yml` again; each consumer's maintainers do it, nothing is hand-edited per repo.

## Affected surfaces

- This repo's own `.github/dependabot.yml` also covers `github-actions` against `staging` and will propose the same bump here. Close that PR with a pointer to this plan until step 2 passes, or add an `ignore` entry for the action, so the bump lands once, deliberately.
- AEC: `.github/workflows/main-via-staging.yml`, the installed `.github/workflows/review-gate-refresh.yml` and `review-gate-security-refresh.yml` (same pin; they are copies of the templates), `tests/test_check_main_source.py`, `aec/templates/git/github/.github/dependabot.yml`.
- claude-skills: `review-gate/templates/review-gate-refresh.yml`, `review-gate/templates/review-gate-security-refresh.yml`, `review-gate/SKILL.md`, its tests and version.
- Every consumer repo's `dependabot.yml`.

## Done when

- All three upstream files pin the same v3.5.0 sha, the throwaway-repo run minted the token before the bump reached `main`, and the first real promotion after it is green.
- A consumer that re-vendors has a green doctor and no Dependabot PR touching a vendored workflow.
