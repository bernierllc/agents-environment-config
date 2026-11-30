# Security Scan lane

Every pull request runs a required `Security Scan` check. It is a local scan: gitleaks, osv-scanner, zizmor and semgrep, driven by `.github/security-scan/scan.py`, run by `.github/workflows/review-gate-security-scan.yml`. No hosted scanning service is involved. The `Review Gate` check reads the scan's notice and fails closed when it is missing, stale or forged.

The scan driver, the scanner configs and the workflow are copies of the pinned skills revision (`.claude/skills/nevar-security-review/templates/security-scan/`). `tests/test_security_scan_lane_install.py` fails when an installed copy drifts from that revision. Update the copies by re-installing from the skill, never by editing them here. `.github/security-scan/exceptions.json` is the one file this repo owns.

The lane reads everything from the default branch, so a change to the scan files or to `exceptions.json` takes effect only once it is merged to the default branch, and a pull request cannot widen its own exceptions.

## Dependency input

osv-scanner reads lockfiles and `requirements*.txt`, not `pyproject.toml`. `scripts/pin-requirements.sh` generates `requirements-ci-py<version>.txt` for each Python version CI tests, and CI installs with those files as constraints, so the audited set is the installed set. Run the script after any change to the dependency ranges in `pyproject.toml`.

## Outcomes and owners

The scan prints a notice with one outcome. Anything other than `passed` or `not-applicable` fails the job.

| Notice outcome | Meaning | Job result | Owner | Recovery |
|---|---|---|---|---|
| `passed` | every applicable scanner ran and reported nothing outside `exceptions.json` | pass | none | none |
| `not-applicable` | the change touched no file any scanner applies to | pass | none | none |
| `findings` | a scanner ran and reported a vulnerability or secret | fail | the PR author | fix it, or add a written exception to `exceptions.json` with an owner and an expiry |
| `scanner-error` | a crash, a timeout, an unreadable input, a dependency file osv-scanner could not read, or a capped file list | fail | the repo's merge owner | re-run the check; if it still fails, post a blocked line on the PR naming the failing tool |
| hosted-service refusal (quota or billing) | possible only if a hosted scanner is ever added; the local scanners cannot produce it | fail | whoever owns spend | a hosted scanner must emit its own distinct outcome and never fold into `scanner-error` or `passed` |

Unavailable scanning is never clean: a missing, stale or forged notice fails `Review Gate`.

## Exceptions

An exception in `.github/security-scan/exceptions.json` has exactly these six non-empty string keys: `scanner`, `rule`, `path`, `owner`, `expires` (`YYYY-MM-DD`) and `reason`. It matches a finding on exact `scanner`, `rule` and `path`, and stops applying on its expiry date. The install test fails when one has expired, so renew it with a fresh reason or remove it and fix the finding.

osv-scanner cannot prove a requirements file fully read, so every changed dependency file also yields a `not-covered` finding, which each pin file excepts until the plan for osv include resolution lands.

## Emergency: the scan blocks every pull request

If the lane breaks scanning globally, the pull request that removes `review-gate-security-scan.yml` also fails the required `Review Gate`, and the rulesets have no bypass actors. A repo admin recovers in this order:

1. Open the repo's Settings, Rules, Rulesets. For each ruleset that requires `Review Gate` on the base branch of the removal pull request, open it and remove `Review Gate` from Require status checks, then save.
2. Merge the pull request that deletes `.github/workflows/review-gate-security-scan.yml` from the default branch. The lane is off from that merge.
3. Restore `Review Gate` in each ruleset you changed, the same day, and save. Confirm with `gh api repos/<owner>/<repo>/rulesets/<id>` that its `required_status_checks` list contains `Review Gate` again.
4. Fix the cause on a branch, then re-add the workflow through a normal pull request.
