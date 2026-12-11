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

1. **Unconstrained is one value.** An omitted version, a blank string and `"latest"` (any surrounding whitespace, as the parser in
   `aec/lib/skills_manifest.py` already accepts) all mean no constraint (`apply.py` already turns `None` into
   `"latest"`). Normalize them to one unconstrained value for comparison; two unconstrained installers agree. An unconstrained
   installer conflicts (kind `version`) with an installer that states a range or pin. The participant value shown is a string
   (`unversioned`), never `None`, because `ConflictParticipant.value` is a `str`.
2. **Order is unchanged.** One conflict per item, in stance, then source, then version order.
3. **Decisions are respected.** `honor:<org>` selects that org's whole item policy; the cap check applies to the honored policy
   and never overrides the decision. Specify the outcome for each state: open or deferred (item not applied, reported), skipped
   (nothing applied), honored (apply against the honored policy only). An org apply that only holds items exits 0 as today.
4. **Enforcement carries disposition and source, not only a range.** The shared check receives, per item, the disposition
   (managed, held/open, skipped, honored) and the honored source, because `EffectivePolicy.items` omits held and skipped items
   and a lookup miss cannot tell a skipped item from an unmanaged one. It runs on every direct install and every dependency
   install, so installing a parent never pulls in a skipped dependency, and it selects the candidate from the honored source
   (upgrade otherwise selects from the source recorded in the manifest). The candidate must come from that source and sit inside
   its range. Applies to a single org's cap as well as two orgs in conflict.
   Outcomes: an org apply that rejects a candidate is an apply validation error (`EXIT_VALIDATION`, 13). Standalone
   `aec install` keeps its existing refusal exit (1). `aec upgrade` skips a refused dependency upgrade today and returns 0, so
   it gets a new explicit rule: when any candidate is refused by org policy, upgrade finishes the other items and exits 1.
   13 stays reserved for org apply. Every message names the item, the candidate version and the orgs whose policy set the range.
5. **Vendored copies are reported, never changed.** `aec upgrade` discovers committed vendored copies that are not in the install
   manifest before it resolves anything and reports each one (above the cap, below a parent's minimum, or fine). A discovered
   copy is never written by aec, whatever the resolver says: both dependency write paths in `upgrade.py` (and the install
   path) skip a discovered copy, including when it is below a parent's required minimum or listed in `version_conflicts`;
   that case is reported as a conflict for its owner to fix, not resolved by overwriting.
   The dependency resolver (`aec/lib/skill_dependencies.py`) owns two rules the write guards cannot supply: (1) it resolves the
   graph from the honored source, so a dependency present only in that source is found, not reported missing, and its
   transitive dependencies are read from that source; (2) it records every minimum a discovered or installed copy must meet
   across the whole graph and checks the highest, so a copy that satisfies the first minimum visited is still reported when a
   later parent requires more. A replacement candidate must satisfy both the org range and the graph's highest minimum; when
   none does (minimum `>=2.0`, org cap `<2.0`), nothing is written, the unsatisfiable graph is reported naming the parents and
   the orgs, and upgrade exits 1 before any parent is upgraded.

## Steps

1. **Failing test, in this PR** (`tests/lib/org_config/test_conflicts.py::test_unversioned_installer_conflicts_with_ranged_installer`,
   `xfail(strict=True)`: CI stays green and the test fails loudly the moment the fix lands without removing the marker).
2. Contract sweep before any code: writer `validator.py`; version readers `propagation.py`, `apply.py`; participant and
   resolution-hash readers `effective.py`, `reconcile.py`; display and resolution consumers `org.py`, `doctor.py`.
3. Fix `conflicts.py` per behavior 1 and 2, remove the xfail, add a test that the conflict names both orgs and that the omitted
   version and `"latest"` agree.
4. Wire the shared cap check into apply, install and upgrade (behavior 3 and 4), with tests for a single-org cap, the open
   two-org conflict, an honored decision (wrong source rejected), a skipped dependency of an installed parent (not installed),
   a dependency candidate past the cap, exit 13 for org apply, and the standalone install and upgrade exits.
5. Upgrade discovers uninstalled vendored copies (behavior 5); test that upgrading a parent whose dependency is a vendored copy
   at a version above the cap, and one at a version below the parent's minimum (catalog candidate inside the range), each
   report it and leave its bytes intact; a policy-refused candidate makes upgrade exit 1. Resolver tests (step 4 and 5): a
   dependency that exists only in the honored source is installed from it, and a vendored `1.5` with parents requiring
   `>=1.0` and `>=2.0` is reported unmet whichever parent is visited first; an installed `1.5` with graph minimum `>=2.0`, org
   cap `<2.0` and a `1.8` candidate is not upgraded, and the parent is not upgraded either.

## Out of scope

- Re-pinning or downgrading existing vendored copies. That is a PR in each owning repo, decided by its owner; the owning
  project's tracker holds the rollout and any hold.
