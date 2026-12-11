# Org precedence: an unversioned `required` entry must conflict with another org's version range

Status: planned, not started. Owner: Traffic Cop (agents-environment-config). Priority: follows the S2b org pins (aec-catalog#6, nevar-aec-catalog#35).

Raised by Program Cop RULING work:matt-208-checks-forgery S2b (nevar-platform-ops#296). Both orgs now pin `pr-merge-flow` to
`>=1.6.5, <1.7.0` on stance `required`. The pin only protects a user if a second org cannot silently widen it.

## Root cause

`aec/lib/org_config/conflicts.py`, the version step of `_item_conflicts`, builds `versions` from installers whose
`p.version is not None`. An installer with no version is dropped, so:

- org A: `required`, `version: None` (any version)
- org B: `required`, `version: ">=1.6.5, <1.7.0"`

leaves one entry in `versions`, `len(set(versions.values())) > 1` is false, and no conflict is raised. The unversioned org
means "any version", which contradicts B's cap, and the user gets whichever org is honored with no warning.

## Required behavior

1. An installer with no version conflicts with an installer that has one (kind `version`). Two unversioned installers still agree.
2. `aec upgrade` and `aec install` never resolve a bundle past the highest cap any honored org states. When no version satisfies
   every installing org, exit 13 (the existing org-conflict code) and name the orgs. Floor and range semantics follow the
   existing `version` comparison: equal strings agree, anything else conflicts.
3. A committed vendored copy above the cap (for example `pr-merge-flow` 1.8.0 in a repo's `.claude/skills`) is reported by
   `aec upgrade` as a conflict (exit 13) and is never downgraded by aec on its own. A downgrade is a PR in that repo, through
   that repo's cop, and only on a Program Cop direction; the S2b hold forbids re-vendoring until the Program Cop posts a lift.

## Steps

1. **Failing test, in this PR** (`tests/lib/org_config/test_conflicts.py::test_unversioned_installer_conflicts_with_ranged_installer`,
   `xfail(strict=True)`: CI stays green and the test fails loudly the moment the fix lands without removing the marker).
2. Fix `conflicts.py` (drop the `is not None` filter, compare `None` as its own value) and remove the xfail.
3. Test `aec upgrade` and `aec install` against a two-org fixture: bundle past the cap is never picked; no satisfying version
   gives exit 13; a vendored copy above the cap is reported, not changed.
4. Check every writer of `ItemPolicy.version` and every reader of `Conflict(kind="version")` (contract change coverage) before step 2.

## Open questions

- Should an unversioned `required` from the same org that also pins elsewhere be a schema warning? Out of scope here.

## Probes (S2b a and b)

Run on a probe PR and posted on nevar-platform-ops#296 with the plan; they do not change this plan's scope.
