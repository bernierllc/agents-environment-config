"""`aec org check`: read-only PASS/FAIL over enrolled orgs and, optionally, one repo."""

from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from aec.commands import org as org_cmd

runner = CliRunner()


def _enrolled(org_id="my-org", version="1.0.0"):
    return SimpleNamespace(config=SimpleNamespace(org_id=org_id, config_version=version))


def _state(applied="2026-01-01T00:00:00Z", pending=None, org_id="my-org"):
    return SimpleNamespace(
        org_id=org_id, last_applied_at=applied, pending=pending
    )


@pytest.fixture
def wire(monkeypatch):
    def _wire(orgs, states, tracked=()):
        monkeypatch.setattr(org_cmd, "_paths", lambda: object())
        monkeypatch.setattr(org_cmd, "discover_enrolled_orgs", lambda p: orgs)
        monkeypatch.setattr(org_cmd, "read_state", lambda p, oid: states.get(oid))
        monkeypatch.setattr("aec.lib.scope._load_tracked_paths", lambda: set(tracked))

    return _wire


def test_pass_prints_one_line_per_org(wire):
    wire([_enrolled()], {"my-org": _state()})
    res = runner.invoke(org_cmd.app, ["check"])
    assert res.exit_code == 0
    assert res.stdout.strip() == (
        "aec-org-check: PASS org=my-org config_version=1.0.0 applied=2026-01-01T00:00:00Z"
    )


def test_pending_change_fails_and_names_the_fix(wire):
    pending = {"kind": "review", "summary": "1.0.0->1.1.0", "commit": "abcdef1234567890"}
    wire([_enrolled()], {"my-org": _state(pending=pending)})
    res = runner.invoke(org_cmd.app, ["check"])
    assert res.exit_code == org_cmd.EXIT_PENDING
    assert "aec-org-check: FAIL" in res.stdout
    assert "aec org apply" in res.stdout


def test_never_applied_fails(wire):
    wire([_enrolled()], {"my-org": _state(applied=None)})
    res = runner.invoke(org_cmd.app, ["check"])
    assert res.exit_code == org_cmd.EXIT_PENDING
    assert "never applied" in res.stdout


def test_no_org_enrolled_fails(wire):
    wire([], {})
    res = runner.invoke(org_cmd.app, ["check"])
    assert res.exit_code == org_cmd.EXIT_PENDING
    assert "no org enrolled" in res.stdout


def test_repo_must_be_tracked(wire, tmp_path):
    wire([_enrolled()], {"my-org": _state()}, tracked=())
    res = runner.invoke(org_cmd.app, ["check", "--repo", str(tmp_path)])
    assert res.exit_code == org_cmd.EXIT_PENDING
    assert "not tracked" in res.stdout


def test_tracked_repo_passes_with_repo_in_line(wire, tmp_path):
    wire([_enrolled()], {"my-org": _state()}, tracked=[tmp_path.resolve()])
    res = runner.invoke(org_cmd.app, ["check", "--repo", str(tmp_path)])
    assert res.exit_code == 0
    assert "tracked=yes" in res.stdout
