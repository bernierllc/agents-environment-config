---
status: approved
owner: agents-environment-config maintainers
---

# Org precedence: an unversioned `required` entry must conflict with another org's version range

Raised by a downstream deployment where two orgs both pin one skill to a range such as `>=1.6.5, <1.7.0` on stance `required`.
A pin only protects a user if a second org cannot silently widen it.

## Root cause

`aec/lib/org_config/conflicts.py`, the version step of `_item_conflicts`, builds `versions` from installers whose
`p.version is not None`. An installer with no version is dropped, so:

- org A: `required`, `version: None` (any version)
- org B: `required`, `version: ">=1.6.5, <1.7.0"`

leaves one entry in `versions`, `len(set(versions.values())) > 1` is false, and no conflict is raised. On the current code `_pick`
selects org A by org id, so its unversioned policy wins silently and org B's cap is lost.

## Required behavior

1. **Unconstrained is one value.** An omitted version and `"latest"` both mean no constraint (`apply.py` already turns `None` into
   `"latest"`). Normalize both to one unconstrained value for comparison; two unconstrained installers agree. An unconstrained
   installer conflicts (kind `version`) with an installer that states a range or pin. The participant value shown is a string
   (`unversioned`), never `None`, because `ConflictParticipant.value` is a `str`.
2. **Order is unchanged.** One conflict per item, in stance, then source, then version order.
3. **Decisions are respected.** `honor:<org>` selects that org's whole item policy; the cap check applies to the honored policy
   and never overrides the decision. Specify the outcome for each state: open or deferred (item not applied, reported), skipped
   (nothing applied), honored (apply against the honored policy only). An org apply that only holds items exits 0 as today.
4. **Enforcement.** Apply, `aec install` and `aec upgrade` check the selected source's single candidate against the honored or
   sole policy's range, including candidates installed as dependencies. A candidate outside the range fails as an apply
   validation error (`EXIT_VALIDATION`, 13) that names the item, the candidate version and the orgs whose policy set the range.
   Applies to a single org's cap as well as two orgs in conflict.
5. **Vendored copies are reported, never changed.** `aec upgrade` discovers committed vendored copies that are not in the install
   manifest before reporting a scope up to date, and reports a copy above the cap. aec never downgrades it on its own.

## Steps

1. **Failing test, in this PR** (`tests/lib/org_config/test_conflicts.py::test_unversioned_installer_conflicts_with_ranged_installer`,
   `xfail(strict=True)`: CI stays green and the test fails loudly the moment the fix lands without removing the marker).
2. Contract sweep before any code: writer `validator.py`; version readers `propagation.py`, `apply.py`; participant and
   resolution-hash readers `effective.py`, `reconcile.py`; display and resolution consumers `org.py`, `doctor.py`.
3. Fix `conflicts.py` per behavior 1 and 2, remove the xfail, add a test that the conflict names both orgs and that the omitted
   version and `"latest"` agree.
4. Wire the shared cap check into apply, install and upgrade (behavior 3 and 4), with tests for a single-org cap, the open
   two-org conflict, an honored decision, a dependency candidate past the cap, and exit 13.
5. Upgrade discovers uninstalled vendored copies (behavior 5); test that an above-cap copy is reported and left untouched.

## Out of scope

- Re-pinning or downgrading existing vendored copies. That is a PR in each owning repo, decided by its owner; the owning
  project's tracker holds the rollout and any hold.
