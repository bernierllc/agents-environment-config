"""aec-only: the unforgeable-required-checks plan states the interim's scope and merge-time command.

Not part of the downstream copy set (it reads aec's own plan); the copied
tests/test_check_forged_gate_names.py must not depend on this file or the plan.
"""
from pathlib import Path

PLAN = (Path(__file__).resolve().parent.parent / "plans" / "2026-11-16-unforgeable-required-checks.md").read_text()


def test_plan_documents_merge_time_scan_with_pipefail():
    assert "set -o pipefail; gh api" in PLAN


def test_plan_covers_staging_default_order_and_one_waiver_per_legacy_repo():
    assert "### Rollout order when the default branch is staging" in PLAN
    assert "needs exactly one owner waiver" in PLAN
    assert "Do not combine them until a disposable-repository probe has run that shape end to end." in PLAN
    assert "pending live\nvalidation in a disposable repository" in PLAN
    assert "`main` ruleset requires the context" in PLAN


def test_plan_gives_waiver_free_order_when_context_not_required():
    assert "#### Waiver-free variant when `main` does not require the context" in PLAN
    assert 'follow "Waiver-free variant when `main` does not require the context"' in PLAN
    assert "delete the legacy `main-via-staging.yml` alone" in PLAN


def test_plan_covers_canonical_on_staging_with_scripts_missing_on_main_without_a_waiver():
    assert "#### Canonical workflow already on staging, scripts missing on main" in PLAN
    assert "checkout pins `github.sha`" in PLAN
    assert "That waiver is obsolete." in PLAN
    assert "the owner waives the guard check once" not in PLAN
    assert "guard script missing on base\" on the scripts promotion" not in PLAN


def test_canonical_no_waiver_claims_do_not_depend_on_main_having_the_scripts():
    assert "need no scan waiver, and no guard waiver either when `main` lacks the scripts" in PLAN
    assert "needs no scan waiver, but only when" not in PLAN
    assert "provided `main` already has the guard scripts" not in PLAN
    assert "so the scripts come from `main`" not in PLAN


def test_copied_files_qualify_the_plan_path_as_an_aec_repo_path():
    root = Path(__file__).resolve().parent.parent
    for rel in ("scripts/check-forged-gate-names.py", ".github/workflows/main-via-staging.yml"):
        text = " ".join((root / rel).read_text().replace("#", " ").split())
        assert "`plans/2026-11-16-unforgeable-required-checks.md` in the aec repo" in text, rel


def test_workflow_header_says_default_branch_not_main():
    workflow = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "main-via-staging.yml").read_text()
    assert "DEFAULT branch (main, or staging in a repo whose default is staging)" in workflow


def test_plan_states_interim_scope_and_s5():
    assert "into main only" in PLAN
    assert "- S5." in PLAN


def test_plan_describes_the_job_as_the_required_check_and_the_default_branch_rule():
    assert "### The guard job is the required check" in PLAN
    assert "takes the workflow file and the checkout commit from the repository default branch" in PLAN
    assert "publishes the context through the Checks API" not in PLAN


def test_plan_documents_old_transitional_and_canonical_shapes():
    assert "### Workflow shapes: old, transitional, canonical" in PLAN
    assert "a staging-default repo needs no transitional shape" in PLAN


def test_plan_names_the_drift_check_and_the_one_resync_command():
    assert "### Drift check (installer and doctor)" in PLAN
    assert "python3 scripts/check-vendored-drift.py --canonical-repo" in PLAN


def test_plan_requires_vendoring_from_a_released_tag():
    assert "### Vendoring source is a released tag, never a branch" in PLAN
    assert "compares a repo's copy against the TAGGED blob" in PLAN
    assert "prints the tag it vendored from" in PLAN


def test_main_default_bootstrap_documents_both_owner_waivers():
    assert "This bootstrap needs two owner waivers" in PLAN
    assert "does not inherently need a waiver for the first replacement promotion" in PLAN


def test_transitional_self_flag_claim_cites_the_probe_evidence():
    # The claim that the transitional pull_request run flags itself was a review question
    # (its job check could have attached to the merge commit); it stays pinned to the probe.
    assert "Probe evidence (PR #176" in PLAN
    assert "run 44877949889" in PLAN
    assert "listed under the PR head sha, not the merge commit" in PLAN


def test_s2b_hands_the_exact_merge_time_call_to_claude_skills_and_stays_not_done():
    # The cop guard lives in another repo; this file is its contract (command and exit codes).
    assert "- S2b. Freshness enforcement, a hard prerequisite of the ruleset re-pin" in PLAN
    assert "NOT DONE." in PLAN and "The ruleset re-pin\n  stays blocked." in PLAN
    assert "`REPO=<owner>/<repo> python3 scripts/check-guard-freshness.py --pr <n> --head-sha <sha>`" in PLAN
    assert "Exit 0: fresh" in PLAN and "Exit 1: not fresh" in PLAN and "Exit 2:\n     could not evaluate" in PLAN
    assert "Any non-zero exit refuses" in PLAN
