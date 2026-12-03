# Security Scan lane

Every pull request runs a `Security Scan` check, which the required `Review Gate` check enforces (the rulesets require `Review Gate`, not `Security Scan` itself). It is a local scan: gitleaks, osv-scanner, zizmor and semgrep, driven by `.github/security-scan/scan.py`, run by `.github/workflows/review-gate-security-scan.yml`. No hosted scanning service is involved. The `Review Gate` check reads the scan's notice and fails closed when it is missing, stale or forged.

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
| `findings` | a scanner ran and reported a vulnerability, a secret, or a changed dependency file it could not prove read (`no-packages`, `not-covered`) | fail | the PR author | fix it, or add a written exception to `exceptions.json` with an owner and an expiry |
| `scanner-error` | a crash, a timeout, an unreadable input, or a capped file list | fail | the repo's merge owner | re-run the check; if it still fails, post a blocked line on the PR naming the failing tool |
| hosted-service refusal (quota or billing) | possible only if a hosted scanner is ever added; the local scanners cannot produce it | fail | whoever owns spend | a hosted scanner must emit its own distinct outcome and never fold into `scanner-error` or `passed` |

Unavailable scanning is never clean: a missing, stale or forged notice fails `Review Gate`.

## Exceptions

An exception in `.github/security-scan/exceptions.json` has exactly these six non-empty string keys: `scanner`, `rule`, `path`, `owner`, `expires` (`YYYY-MM-DD`) and `reason`. It matches a finding on exact `scanner`, `rule` and `path`, and applies through its expiry date; it stops applying the next day. The install test fails once one has expired, so renew it with a fresh reason or remove it and fix the finding.

osv-scanner cannot prove a requirements file fully read, so every changed dependency file also yields a `not-covered` finding, which each pin file excepts until the plan for osv include resolution lands.

Exceptions cover only the findings present when the lane was installed. A workflow file with none listed, such as `.github/workflows/version-bump.yml` (zizmor reports `artipacked` and `unpinned-uses` there today), fails the scan on the first pull request that changes it. That author has two ways out:

- Fix the findings in the same pull request: pin the actions by commit SHA, and set `persist-credentials: false` on checkout. In `version-bump.yml` the tag push relies on checkout's persisted credentials, so the same change must give that push explicit authentication.
- Or add dated exceptions with an owner. Exceptions are read from the default branch (see above), so they do not unblock the pull request that adds them: land them on the default branch first, in their own pull request promoted through staging, then re-run the blocked pull request's scan.

## Emergency: the scan blocks every pull request

If the lane breaks scanning globally, the pull request that removes `review-gate-security-scan.yml` also fails the required `Review Gate`, and the rulesets have no bypass actors. A repo admin recovers in this order:

1. Open the repo's Settings, Rules, Rulesets. In every ruleset that requires `Review Gate` for a branch the recovery touches, open it and remove `Review Gate` from Require status checks, then save. The removal pull request and the promotion that carries it to the default branch are judged by different rulesets, so relax both (for example staging and main) before starting.
2. Merge the pull request that deletes `.github/workflows/review-gate-security-scan.yml` from the default branch. That pull request must also drop the scan-workflow assertion in `tests/test_security_scan_lane_install.py`, which reads the installed workflow unconditionally and would otherwise fail CI, and it reaches the default branch through the usual promotion path. The lane is off from that merge.
3. Restore `Review Gate` in every ruleset you changed, the same day, and save. Confirm with `gh api repos/<owner>/<repo>/rulesets/<id>` that its `required_status_checks` list contains `Review Gate` again.
4. Fix the cause on a branch, then re-add the workflow through a normal pull request.
