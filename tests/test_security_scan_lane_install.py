"""The installed Security Scan lane is the one the pinned skills revision ships.

The lane files are copies: the review-gate skill's doctor already checks the Review Gate workflow, the
security refresh workflow and the vendored scripts against its templates, and this test runs that check
(the incumbent) rather than reimplementing it. The scan workflow and the scanner config tree
(.github/security-scan) are not covered by that doctor, so they are compared with the nevar-security-review
template here. exceptions.json is the one repo-owned file: it must load under scan.py's own validator and
carry no expired entry, so an exception that outlived its expiry fails CI instead of failing every PR.
"""
import datetime as dt
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / ".claude" / "skills"
SCAN_TEMPLATE = SKILLS / "nevar-security-review" / "templates"
DOCTOR = SKILLS / "review-gate" / "scripts" / "doctor-review-gate.py"
INSTALLED_TREE = ROOT / ".github" / "security-scan"
SCAN_WORKFLOW = "review-gate-security-scan.yml"

pytestmark = pytest.mark.skipif(not DOCTOR.is_file(), reason="skills submodule not checked out")


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    keep, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # no __pycache__ inside the audited tree
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = keep
    return module


def test_review_gate_workflows_and_vendored_scripts_match_the_skill(capsys):
    doctor = _load(DOCTOR, "doctor_review_gate")
    warnings, failures = doctor.local_checks(ROOT)
    assert (warnings, failures) == (0, 0), capsys.readouterr().out


def test_scan_workflow_matches_the_pinned_template():
    installed = ROOT / ".github" / "workflows" / SCAN_WORKFLOW
    assert installed.read_bytes() == (SCAN_TEMPLATE / SCAN_WORKFLOW).read_bytes(), (
        f"{installed.relative_to(ROOT)} differs from the pinned skills revision; re-install it from "
        "nevar-security-review/templates, do not edit it here"
    )


def test_scanner_config_tree_matches_the_pinned_template():
    template = SCAN_TEMPLATE / "security-scan"
    # exceptions.json is the repo's own file; everything else is the skill's, byte for byte
    shipped = sorted(p.name for p in template.iterdir() if p.is_file() and p.name != "exceptions.json")
    installed = sorted(p.name for p in INSTALLED_TREE.iterdir() if p.is_file() and p.name != "exceptions.json")
    assert installed == shipped, "the installed config tree has files the skill does not ship, or lacks some"
    for name in shipped:
        assert (INSTALLED_TREE / name).read_bytes() == (template / name).read_bytes(), (
            f".github/security-scan/{name} differs from the pinned skills revision; re-install it, "
            "do not edit it here"
        )
    assert not [p for p in INSTALLED_TREE.iterdir() if p.is_dir()], "the lane's config tree has no subdirectories"


def test_exceptions_are_valid_and_none_has_expired():
    scan = _load(INSTALLED_TREE / "scan.py", "installed_scan")
    active, expired = scan.load_exceptions(INSTALLED_TREE / "exceptions.json", dt.date.today())
    assert not expired, (
        "expired exceptions in .github/security-scan/exceptions.json (renew with a fresh reason, or remove "
        f"and fix the finding): {[(e['scanner'], e['rule'], e['path'], e['expires']) for e in expired]}"
    )
    keys = [(e["scanner"], e["rule"], e["path"]) for e in active]
    assert len(keys) == len(set(keys)), "duplicate exception entries"
