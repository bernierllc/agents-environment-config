"""`aec org check`: read-only PASS/FAIL over enrolled orgs and, optionally, one repo.

Runs the real CLI against real files under a temporary HOME: org YAML, state JSON
and a local git worktree. Nothing is mocked.
"""

import dataclasses
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aec.cli import app
from aec.commands.org import EXIT_PENDING
from aec.lib.org_config.discovery import discover_enrolled_orgs
from aec.lib.org_config.paths import OrgPaths
from aec.lib.org_config.state import OrgState
from aec.lib.tracked_repos import add_tracked_repo

runner = CliRunner()
FIXTURE = Path(__file__).parent / "lib" / "org_config" / "fixtures" / "valid-minimal.yaml"
ORG = "minimal"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    return tmp_path


def _enroll(home: Path) -> OrgPaths:
    paths = OrgPaths(home_dir=home)
    paths.orgs_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(FIXTURE, paths.config_for(ORG))
    return paths


def _write_state(paths: OrgPaths, **over) -> Path:
    enrolled = discover_enrolled_orgs(paths)[0]
    state = OrgState(
        org_id=ORG,
        config_version=enrolled.config.config_version,
        config_hash=enrolled.content_hash,
        trust_mode="local",
        pubkey_fingerprint=None,
        pubkey_source=None,
        last_verified_at="2026-01-01T00:00:00Z",
        last_applied_at="2026-01-01T00:00:00Z",
        source_of_record="local",
        unsigned_warning_acknowledged_at=None,
        key_rotation_pending=None,
        last_applied_config_hash=enrolled.content_hash,
    )
    state = dataclasses.replace(state, **over)
    path = paths.state_for(ORG)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dataclasses.asdict(state)), encoding="utf-8")
    return path


def _check(*args):
    return runner.invoke(app, ["org", "check", *args])


def test_pass_prints_one_line_per_org(home):
    _write_state(_enroll(home))
    res = _check()
    assert res.exit_code == 0, res.output
    assert res.stdout.strip().startswith(f"aec-org-check: PASS org={ORG} config_version=")


def test_no_org_enrolled_fails(home):
    res = _check()
    assert res.exit_code == EXIT_PENDING
    assert "no org enrolled" in res.stdout


def test_never_applied_fails(home):
    _write_state(_enroll(home), last_applied_at=None, last_applied_config_hash=None)
    res = _check()
    assert res.exit_code == EXIT_PENDING
    assert "never applied" in res.stdout


def test_pending_fix_is_reported_even_when_never_applied(home):
    pending = {"kind": "trust_change", "summary": "key moved"}
    _write_state(_enroll(home), last_applied_at=None, pending=pending)
    res = _check()
    assert res.exit_code == EXIT_PENDING
    assert "never applied" not in res.stdout
    assert "aec-org-check: FAIL" in res.stdout


def test_reenrolled_config_not_yet_applied_fails(home):
    _write_state(_enroll(home), last_applied_config_hash="sha256:" + "0" * 64)
    res = _check()
    assert res.exit_code == EXIT_PENDING
    assert "not applied" in res.stdout


def test_state_from_older_aec_without_hash_fails(home):
    _write_state(_enroll(home), last_applied_config_hash=None)
    res = _check()
    assert res.exit_code == EXIT_PENDING
    assert "aec org apply" in res.stdout


def test_corrupt_state_is_one_fail_line_not_a_traceback(home):
    _write_state(_enroll(home)).write_text("{", encoding="utf-8")
    res = _check()
    assert res.exit_code == EXIT_PENDING
    assert res.stdout.startswith("aec-org-check: FAIL")
    assert "Traceback" not in res.output
    assert len(res.stdout.strip().splitlines()) == 1


def test_malformed_enrolled_yaml_is_one_fail_line(home):
    paths = _enroll(home)
    paths.config_for(ORG).write_text("org_id: [unclosed\n", encoding="utf-8")
    res = _check()
    assert res.exit_code == EXIT_PENDING
    assert res.stdout.startswith("aec-org-check: FAIL")
    assert len(res.stdout.strip().splitlines()) == 1


def _snapshot(home: Path):
    return sorted(
        (p.relative_to(home).as_posix(), p.stat().st_mtime_ns)
        for p in home.rglob("*")
        if p.is_file()
    )


def test_check_writes_nothing_and_leaves_interrupted_snapshots(home):
    state = _write_state(_enroll(home))
    # real-format interrupted snapshot (pid + sequence) from a dead pid: recovery would act on it
    snap = state.with_name(state.name + ".aec-prev.999999.1")
    snap.write_text(state.read_text(encoding="utf-8"), encoding="utf-8")
    before = _snapshot(home)
    for args in (["org", "check"], ["--defaults", "org", "check"], ["org", "--help", "check"]):
        runner.invoke(app, args)
        assert _snapshot(home) == before, args


def test_directory_at_state_path_is_one_fail_line(home):
    state = _write_state(_enroll(home))
    state.unlink()
    state.mkdir()
    res = _check()
    assert res.exit_code == EXIT_PENDING
    assert "Traceback" not in res.output
    assert len(res.stdout.strip().splitlines()) == 1


def test_non_object_pending_is_one_fail_line(home):
    _write_state(_enroll(home), pending="oops")
    res = _check()
    assert res.exit_code == EXIT_PENDING
    assert "Traceback" not in res.output
    assert len(res.stdout.strip().splitlines()) == 1


def test_multiline_pending_reason_stays_one_line(home):
    _write_state(_enroll(home), pending={"kind": "trust_change", "summary": "a\nb\nc"})
    res = _check()
    assert res.exit_code == EXIT_PENDING
    assert len(res.stdout.strip().splitlines()) == 1


def test_nonexistent_repo_path_fails(home):
    _write_state(_enroll(home))
    res = _check("--repo", str(home / "nope"))
    assert res.exit_code == EXIT_PENDING
    assert "not tracked" in res.stdout


def test_nested_untracked_checkout_fails(home):
    _write_state(_enroll(home))
    outer = _git_repo(home / "outer")
    add_tracked_repo(outer.resolve(), "0.0.0")
    inner = outer / "vendor"
    inner.mkdir()
    subprocess.run(["git", "init", "-q", str(inner)], check=True)
    res = _check("--repo", str(inner))
    assert res.exit_code == EXIT_PENDING
    assert "not tracked" in res.stdout


def _git_repo(path: Path) -> Path:
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    (path / ".aec.json").write_text("{}", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@example.com",
         "commit", "-qm", "init"],
        check=True,
    )
    return path


def test_untracked_repo_fails(home, tmp_path_factory):
    _write_state(_enroll(home))
    res = _check("--repo", str(tmp_path_factory.mktemp("plain")))
    assert res.exit_code == EXIT_PENDING
    assert "not tracked" in res.stdout


def test_repo_and_linked_worktree_pass(home):
    _write_state(_enroll(home))
    repo = _git_repo(home / "repo")
    add_tracked_repo(repo.resolve(), "0.0.0")
    wt = home / "wt"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", str(wt), "-b", "topic"], check=True)
    for target in (repo, wt):
        res = _check("--repo", str(target))
        assert res.exit_code == 0, res.output
        assert "tracked=yes" in res.stdout


def test_non_string_applied_timestamp_is_a_fail(home):
    _write_state(_enroll(home), last_applied_at=True)
    res = _check()
    assert res.exit_code == EXIT_PENDING
    assert "PASS" not in res.stdout
    assert len(res.stdout.strip().splitlines()) == 1


def test_config_version_with_newline_stays_one_line(home):
    paths = _enroll(home)
    cfg = paths.config_for(ORG)
    cfg.write_text(cfg.read_text(encoding="utf-8").replace('"1.0.0"', '"1.0.0\\nrelease"', 1), encoding="utf-8")
    _write_state(paths)
    res = _check()
    assert len(res.stdout.strip().splitlines()) == 1, res.output


def test_corrupt_tracked_repos_registry_is_one_fail_line(home):
    _write_state(_enroll(home))
    registry = home / ".agents-environment-config" / "tracked-repos.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text('{"repos": null}', encoding="utf-8")
    target = home / "somewhere"
    target.mkdir()
    res = _check("--repo", str(target))
    assert res.exit_code == EXIT_PENDING
    assert "Traceback" not in res.output
    assert len(res.stdout.strip().splitlines()) == 1


def test_list_shaped_tracked_repos_registry_does_not_track(home):
    _write_state(_enroll(home))
    target = home / "somewhere"
    target.mkdir()
    registry = home / ".agents-environment-config" / "tracked-repos.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(json.dumps({"repos": [str(target.resolve())]}), encoding="utf-8")
    res = _check("--repo", str(target))
    assert res.exit_code == EXIT_PENDING
    assert "tracked=yes" not in res.output
    assert len(res.stdout.strip().splitlines()) == 1


def test_oversized_integer_in_state_is_a_fail_and_writes_no_log(home):
    paths = _enroll(home)
    path = _write_state(paths)
    path.write_text('{"last_applied_at": ' + "9" * 5000 + "}", encoding="utf-8")
    res = _check()
    assert res.exit_code == EXIT_PENDING
    assert len(res.stdout.strip().splitlines()) == 1
    assert not list(home.rglob("aec-debug.log"))


def test_settle_pending_only_replaces_the_marker_it_stamped(home):
    from aec.lib.org_config.state import read_state_readonly, settle_pending

    paths = _enroll(home)
    marker = {"kind": "apply_failed", "reason": "r", "items": [], "apply_id": "second"}
    _write_state(paths, pending=marker)
    assert settle_pending(paths, ORG, "first", None) is False
    assert read_state_readonly(paths, ORG).pending == marker
    assert settle_pending(paths, ORG, "second", None) is True
    assert read_state_readonly(paths, ORG).pending is None


def test_lone_surrogate_in_pending_reason_is_one_fail_line(home):
    path = _write_state(_enroll(home), pending={"kind": "verify_failed", "reason": "bad"})
    path.write_text(path.read_text(encoding="utf-8").replace('"bad"', '"bad\\udc80"'), encoding="utf-8")
    res = _check()
    assert res.exit_code == EXIT_PENDING, res.output
    assert len(res.stdout.strip().splitlines()) == 1


@pytest.mark.parametrize("over", [
    {"pending": {}},
    {"last_applied_at": "   "},
    {"last_applied_config_hash": " "},
    {"org_id": "someone-else"},
])
def test_corrupt_state_values_are_a_fail_not_a_pass(home, over):
    _write_state(_enroll(home), **over)
    res = _check()
    assert res.exit_code == EXIT_PENDING, res.output
    assert "PASS" not in res.stdout


def test_stamp_clears_the_hash_and_only_the_owning_settle_restores_it(home):
    from aec.lib.org_config.apply import _stamp_applied
    from aec.lib.org_config.state import read_state, settle_pending

    paths = _enroll(home)
    enrolled = discover_enrolled_orgs(paths)[0]
    h = enrolled.content_hash
    _write_state(paths)  # previously applied: hash matches
    _stamp_applied(paths, None, (), {ORG: h}, "id1")
    assert read_state(paths, ORG).last_applied_config_hash is None
    assert _check().exit_code == EXIT_PENDING  # in progress is never a PASS
    # a failed apply records no hash
    assert settle_pending(paths, ORG, "id1", {"kind": "apply_failed", "reason": "r", "items": []}, applied_hash=h)
    assert read_state(paths, ORG).last_applied_config_hash is None
    _stamp_applied(paths, None, (), {ORG: h}, "id2")
    assert settle_pending(paths, ORG, "id2", None, applied_hash=h) is True
    assert read_state(paths, ORG).last_applied_config_hash == h and _check().exit_code == 0


def test_blank_hash_is_repaired_by_the_next_apply_settle(home):
    from aec.lib.org_config.apply import _stamp_applied
    from aec.lib.org_config.state import read_state, settle_pending

    paths = _enroll(home)
    h = discover_enrolled_orgs(paths)[0].content_hash
    _write_state(paths, last_applied_config_hash=" ")
    _stamp_applied(paths, None, (), {ORG: h}, "id1")
    assert settle_pending(paths, ORG, "id1", None, applied_hash=h) is True
    assert read_state(paths, ORG).last_applied_config_hash == h


def test_malformed_applied_timestamp_is_a_fail(home):
    _write_state(_enroll(home), last_applied_at="not-a-date")
    res = _check()
    assert res.exit_code == EXIT_PENDING, res.output
    assert "PASS" not in res.stdout


def test_refresh_write_back_does_not_restore_a_hash_an_apply_cleared(home):
    from aec.commands.org import _set_pending
    from aec.lib.org_config.apply import _stamp_applied
    from aec.lib.org_config.state import read_state

    paths = _enroll(home)
    h = discover_enrolled_orgs(paths)[0].content_hash
    _write_state(paths)
    stale = read_state(paths, ORG)  # a refresh read this before its fetch
    _stamp_applied(paths, None, (), {ORG: h}, "id1")  # an apply then cleared the hash
    _set_pending(paths, stale, {"kind": "verify_failed", "reason": "r", "items": []})
    assert read_state(paths, ORG).last_applied_config_hash is None
    assert _check().exit_code == EXIT_PENDING


def test_update_pending_decides_from_disk_and_keeps_apply_fields(home):
    from aec.lib.org_config.apply import _stamp_applied
    from aec.lib.org_config.state import read_state, update_pending

    paths = _enroll(home)
    h = discover_enrolled_orgs(paths)[0].content_hash
    _write_state(paths, pending={"kind": "verify_failed", "reason": "r", "items": []})
    stale = read_state(paths, ORG)  # a refresh read this before its fetch
    _stamp_applied(paths, None, (), {ORG: h}, "id1")  # apply clears the hash, keeps the foreign marker
    # the refresh's "back to applied content" clear, decided from disk: must not restore the hash
    update_pending(paths, ORG, lambda cur: (bool(cur) and cur.get("kind") != "apply_failed", None))
    after = read_state(paths, ORG)
    assert stale.last_applied_config_hash == h and after.last_applied_config_hash is None
    assert _check().exit_code == EXIT_PENDING
    # an unchanged decision writes nothing
    assert update_pending(paths, ORG, lambda cur: (False, None)) == after


def test_refresh_clear_leaves_a_newer_marker(home):
    from aec.lib.org_config.state import read_state, update_pending

    paths = _enroll(home)
    old = {"kind": "verify_failed", "reason": "r", "items": []}
    _write_state(paths, pending={"kind": "trust_change", "from": "a", "to": "b"})
    # this refresh read ``old``; a newer refresh has since recorded a trust_change
    update_pending(paths, ORG, lambda cur: (bool(cur) and cur == old and cur.get("kind") != "apply_failed", None))
    assert read_state(paths, ORG).pending["kind"] == "trust_change"
    assert _check().exit_code == EXIT_PENDING


def test_superseded_apply_failure_is_recorded_and_clears_the_hash(home):
    from aec.lib.org_config.apply import _stamp_applied
    from aec.lib.org_config.state import read_state, settle_pending

    paths = _enroll(home)
    h = discover_enrolled_orgs(paths)[0].content_hash
    _write_state(paths)
    _stamp_applied(paths, None, (), {ORG: h}, "idA")
    _stamp_applied(paths, None, (), {ORG: h}, "idB")
    assert settle_pending(paths, ORG, "idB", None, applied_hash=h) is True  # B succeeds, hash restored
    assert _check().exit_code == 0
    failure = {"kind": "apply_failed", "reason": "installer died", "items": []}
    assert settle_pending(paths, ORG, "idA", failure, applied_hash=h) is False  # A lost the marker, then failed
    st = read_state(paths, ORG)
    assert st.last_applied_config_hash is None and st.pending["kind"] == "apply_failed"
    assert _check().exit_code == EXIT_PENDING


def test_dns_refresh_does_not_restore_a_cleared_hash(home):
    from aec.lib.org_config.apply import _stamp_applied
    from aec.lib.org_config.state import read_state, update_state
    import dataclasses

    paths = _enroll(home)
    h = discover_enrolled_orgs(paths)[0].content_hash
    _write_state(paths)
    stale = read_state(paths, ORG)
    _stamp_applied(paths, None, (), {ORG: h}, "id1")
    update_state(paths, ORG, lambda cur: dataclasses.replace(cur, last_verified_at="2026-01-01T00:00:00Z"))
    after = read_state(paths, ORG)
    assert stale.last_applied_config_hash == h and after.last_applied_config_hash is None


def test_success_after_a_foreign_marker_records_the_hash_and_keeps_the_marker(home):
    from aec.lib.org_config.apply import _stamp_applied
    from aec.lib.org_config.state import read_state, settle_pending

    paths = _enroll(home)
    h = discover_enrolled_orgs(paths)[0].content_hash
    _write_state(paths, pending={"kind": "verify_failed", "reason": "fetch failed: offline"})
    _stamp_applied(paths, None, (), {ORG: h}, "id1")
    assert read_state(paths, ORG).pending["kind"] == "verify_failed"  # foreign marker kept
    settle_pending(paths, ORG, "id1", None, applied_hash=h)
    st = read_state(paths, ORG)
    assert st.last_applied_config_hash == h and st.pending["kind"] == "verify_failed"
    # once the marker is cleared (the next successful refresh), the check passes
    from aec.lib.org_config.state import update_pending

    update_pending(paths, ORG, lambda cur: (True, None))
    assert _check().exit_code == 0


def test_org_operation_is_exclusive_across_processes_and_reentrant_within_one(home):
    import fcntl

    from aec.lib.org_config.state import OrgBusyError, org_operation

    paths = _enroll(home)
    op = paths.orgs_dir / ".org-operation.lock"
    with org_operation(paths):
        with org_operation(paths):  # re-entrant: a refresh inside an apply
            pass
        # still held after the inner exit: another open file description cannot take it
        with open(op, "w") as other:
            with pytest.raises(BlockingIOError):
                fcntl.flock(other.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    with open(op, "w") as other:  # released
        fcntl.flock(other.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(OrgBusyError):
            with org_operation(paths):  # a second holder is refused, not blocked
                pass


def test_check_refresh_and_trust_rotate_refuse_while_another_process_holds_the_org(home):
    import fcntl

    from aec.commands.org import refresh_remote_orgs

    paths = _enroll(home)
    _write_state(paths)
    with open(paths.orgs_dir / ".org-operation.lock", "w") as other:
        fcntl.flock(other.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        # check never guesses mid-operation: FAIL, not PASS
        res = runner.invoke(app, ["org", "check"])
        assert res.exit_code == EXIT_PENDING and "FAIL" in res.output and "PASS" not in res.output
        (_, status), = refresh_remote_orgs(paths)
        assert status.startswith("skipped: another aec process")
        # apply --enroll holds the lock across enroll and apply, so it refuses before enrolling
        res = runner.invoke(app, ["org", "apply", "--enroll", str(paths.config_for(ORG)), "--allow-unsigned", "--yes"])
        assert res.exit_code != 0 and "another aec process" in res.output
        res = runner.invoke(app, ["org", "trust-rotate", ORG, "--yes"])
        assert res.exit_code != 0 and "another aec process" in res.output
        # remove takes the same lock: it must not delete an org a rotation or apply is working on
        res = runner.invoke(app, ["org", "remove", ORG, "--yes"])
        assert res.exit_code != 0 and "another aec process" in res.output
        assert paths.config_for(ORG).exists() and paths.state_for(ORG).exists()
    assert runner.invoke(app, ["org", "check"]).exit_code == 0


def test_update_exits_nonzero_when_an_org_refresh_was_skipped(home, monkeypatch):
    from aec.commands import org as org_cmd
    from aec.commands import update as update_cmd

    paths = _enroll(home)
    monkeypatch.setattr(org_cmd, "refresh_remote_orgs", lambda p: [(ORG, "skipped: another aec process is working on this org")])
    monkeypatch.setattr(org_cmd, "pending_orgs", lambda p: [])
    assert update_cmd._refresh_org_configs() is True
    monkeypatch.setattr(org_cmd, "refresh_remote_orgs", lambda p: [(ORG, "unchanged")])
    assert update_cmd._refresh_org_configs() is False


def test_refresh_reports_a_rotation_blocked_apply_as_skipped(home, monkeypatch):
    from types import SimpleNamespace

    from aec.commands import org as org_cmd
    from aec.commands import update as update_cmd
    from aec.lib.org_config.apply import ApplyOutcome

    paths = _enroll(home)
    monkeypatch.setattr(org_cmd, "read_state", lambda p, o: SimpleNamespace(source_of_record="url"))
    monkeypatch.setattr(org_cmd, "migrate_state", lambda p, o: SimpleNamespace(source_of_record="url"))
    monkeypatch.setattr(org_cmd, "_refresh_one", lambda p, st: ("updated", True))
    monkeypatch.setattr(
        org_cmd, "apply_org_policy", lambda p, mode_override=None: ApplyOutcome(0, 0, (), [], skipped_reason="locked")
    )
    ((_, status),) = org_cmd._refresh_remote_orgs_locked(paths, [ORG])
    assert status.startswith("skipped: apply blocked by a key rotation")
    monkeypatch.setattr(org_cmd, "refresh_remote_orgs", lambda p: [(ORG, status)])
    monkeypatch.setattr(org_cmd, "pending_orgs", lambda p: [])
    assert update_cmd._refresh_org_configs() is True


def test_check_creates_no_lock_file_and_works_on_a_read_only_org_dir(home):
    paths = _enroll(home)
    _write_state(paths)
    op = paths.orgs_dir / ".org-operation.lock"
    op.unlink(missing_ok=True)
    before = _snapshot(home)
    paths.orgs_dir.chmod(0o500)  # read-only: a writer could not create the lock file
    try:
        res = runner.invoke(app, ["org", "check"])
    finally:
        paths.orgs_dir.chmod(0o700)
    assert "FAIL" not in res.output and not op.exists()
    assert _snapshot(home) == before


def test_shared_read_without_a_lock_file_fails_if_an_operation_starts_during_it(home):
    from aec.lib.org_config.state import OrgBusyError, org_operation, org_operation_shared

    paths = OrgPaths.default()
    paths.orgs_dir.mkdir(parents=True, exist_ok=True)
    lock = paths.orgs_dir / ".org-operation.lock"
    lock.unlink(missing_ok=True)
    with pytest.raises(OrgBusyError):
        with org_operation_shared(paths):
            with org_operation(paths):  # an apply starts mid-read and creates the lock file
                pass
    lock.unlink()
    with org_operation_shared(paths):  # no operation ran: a clean read, and no file is created
        pass
    assert not lock.exists()


def test_expired_key_rotation_grace_period_fails_and_names_trust_rotate(home):
    _write_state(_enroll(home), key_rotation_pending={"detected_at": "2020-01-01T00:00:00Z"})
    res = _check()
    assert res.exit_code == EXIT_PENDING
    assert "aec org trust-rotate" in res.stdout


@pytest.mark.parametrize("bad", [{}, [], False, {"x": 1}, {"detected_at": "not-a-date"}])
def test_malformed_rotation_record_is_one_fail_line_not_a_traceback(home, bad):
    _write_state(_enroll(home), key_rotation_pending=bad)
    res = _check()
    assert res.exit_code == EXIT_PENDING
    assert "Traceback" not in res.output
    assert len(res.stdout.strip().splitlines()) == 1


def test_expired_rotation_outranks_an_apply_failed_marker(home):
    _write_state(
        _enroll(home),
        pending={"kind": "apply_failed", "reason": "x"},
        key_rotation_pending={"detected_at": "2020-01-01T00:00:00Z"},
    )
    res = _check()
    assert res.exit_code == EXIT_PENDING
    assert "aec org trust-rotate" in res.stdout


def test_trust_change_outranks_an_expired_rotation(home):
    _write_state(
        _enroll(home),
        pending={"kind": "trust_change"},
        key_rotation_pending={"detected_at": "2020-01-01T00:00:00Z"},
    )
    res = _check()
    assert res.exit_code == EXIT_PENDING
    assert "enroll --replace" in res.stdout
    assert "trust-rotate" not in res.stdout
