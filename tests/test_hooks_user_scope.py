"""User-scope hooks: a skill whose hooks.json says `scope: user` is wired into the
user's agent settings by a global install, verified, repaired and removed."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from aec.commands.install_cmd import _dormant_hook_guard, _install_single_item
from aec.commands.uninstall import run_uninstall
from aec.lib.apply_core import DesiredItem, execute_apply, plan_apply
from aec.lib.hooks import state as hook_state
from aec.lib.hooks.installer import install_item_hooks, remove_item_hooks
from aec.lib.hooks.drift import Drift, repair_repo, verify_repo
from aec.lib.hooks.schema import HooksSchemaError, load_hooks_file
from aec.lib.hooks.state import load_state
from aec.lib.hooks.validator import validate_hooks_file

NAME = "my-skill"


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    h = tmp_path / "home"
    (h / ".claude").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    return h


def _make_skill(root: Path, scope: str = "user", extra: dict | None = None) -> Path:
    src = root / NAME
    (src / "scripts").mkdir(parents=True)
    (src / "SKILL.md").write_text(f"---\nname: {NAME}\nversion: 1.0.0\n---\nbody\n")
    (src / "scripts" / "trim.py").write_text("#!/usr/bin/env python3\nprint('ok')\n")
    hooks = {
        "version": "1.0.0",
        "hooks": [{"id": "trim", "event": "session_start",
                   "command": f"aec run-script {NAME} trim.py", "description": "d"}],
    }
    if scope != "repo":
        hooks["scope"] = scope
    hooks.update(extra or {})
    (src / "hooks.json").write_text(json.dumps(hooks))
    return src


def _install(src: Path, home: Path, scope_key: str = "global") -> Path:
    dst = home / ".claude" / "skills" / NAME
    _install_single_item(
        item_type="skill", plural="skills", name=NAME, src=src, dst=dst,
        target_dir=dst.parent, scope_key=scope_key,
        manifest_file=home / "manifest.json", item_info={"version": "1.0.0"}, yes=True,
    )
    return dst


def _settings(home: Path) -> dict:
    return json.loads((home / ".claude" / "settings.json").read_text())


def _commands(home: Path) -> list:
    return [h["command"] for e in _settings(home).get("hooks", {}).get("SessionStart", [])
            for h in e["hooks"]]


def test_global_install_wires_user_scope_hook_with_absolute_guarded_path(home, tmp_path):
    dst = _install(_make_skill(tmp_path / "src"), home)
    (cmd,) = _commands(home)
    script = dst / "scripts" / "trim.py"
    assert cmd.startswith(f"if [ -f {script} ]; then ")
    assert "CLAUDE_PROJECT_DIR" not in cmd
    st = load_state(home, "skill", NAME)
    assert st.source_scope == "user" and st.agents_targeted == ["claude"]
    # No other agent's directory is created in the home, and no git hooks.
    assert not (home / ".gemini").exists() and not (home / ".cursor").exists()


def test_other_agents_wired_only_when_their_directory_exists(home, tmp_path):
    (home / ".gemini").mkdir()
    _install(_make_skill(tmp_path / "src"), home)
    assert (home / ".gemini" / "settings.json").is_file()
    assert not (home / ".cursor").exists()


def test_merge_never_clobbers_existing_settings(home, tmp_path):
    existing = {"theme": "dark", "hooks": {"SessionStart": [
        {"hooks": [{"type": "command", "command": "echo mine"}]}]}}
    (home / ".claude" / "settings.json").write_text(json.dumps(existing))
    _install(_make_skill(tmp_path / "src"), home)
    cmds = _commands(home)
    assert cmds[0] == "echo mine" and len(cmds) == 2
    assert _settings(home)["theme"] == "dark"


def test_reinstall_is_idempotent(home, tmp_path):
    src = _make_skill(tmp_path / "src")
    _install(src, home)
    first = (home / ".claude" / "settings.json").read_text()
    _install(src, home)
    assert (home / ".claude" / "settings.json").read_text() == first


def test_verify_detects_drift_and_repair_restores(home, tmp_path):
    _install(_make_skill(tmp_path / "src"), home)
    assert all(s.status is Drift.OK for s in verify_repo(home))
    (home / ".claude" / "settings.json").write_text("{}")
    assert [s.status for s in verify_repo(home)] == [Drift.MISSING]
    (result,) = repair_repo(home)
    assert result.repaired, result.detail
    assert all(s.status is Drift.OK for s in verify_repo(home)) and len(_commands(home)) == 1


def test_global_uninstall_removes_only_this_hook(home, tmp_path):
    (home / ".claude" / "settings.json").write_text(json.dumps(
        {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}))
    _install(_make_skill(tmp_path / "src"), home)
    run_uninstall("skill", NAME, global_flag=True, yes=True)
    assert _commands(home) == ["echo mine"]
    assert not (home / ".aec" / "installed-hooks" / f"skill.{NAME}.json").exists()
    assert not (home / ".claude" / "skills" / NAME).exists()


def test_repo_install_of_user_scope_skill_wires_nothing(home, tmp_path):
    repo = tmp_path / "repo"
    (repo / ".claude").mkdir(parents=True)
    dst = repo / ".claude" / "skills" / NAME
    _install_single_item(
        item_type="skill", plural="skills", name=NAME, src=_make_skill(tmp_path / "src"),
        dst=dst, target_dir=dst.parent, scope_key=str(repo),
        manifest_file=home / "manifest.json", item_info={"version": "1.0.0"}, yes=True,
    )
    assert not (repo / ".claude" / "settings.json").exists()
    assert not (home / ".claude" / "settings.json").exists()


def test_repo_scope_hooks_still_wire_into_the_repo_only(home, tmp_path):
    repo = tmp_path / "repo"
    (repo / ".claude").mkdir(parents=True)
    dst = repo / ".claude" / "skills" / NAME
    _install_single_item(
        item_type="skill", plural="skills", name=NAME,
        src=_make_skill(tmp_path / "src", scope="repo"),
        dst=dst, target_dir=dst.parent, scope_key=str(repo),
        manifest_file=home / "manifest.json", item_info={"version": "1.0.0"}, yes=True,
    )
    assert (repo / ".claude" / "settings.json").is_file()
    assert not (home / ".claude" / "settings.json").exists()


def test_global_install_of_repo_scope_hooks_wires_nothing(home, tmp_path):
    _install(_make_skill(tmp_path / "src", scope="repo"), home)
    assert not (home / ".claude" / "settings.json").exists()


def test_dormant_guard_applies_to_repo_scope_only(tmp_path):
    user = _make_skill(tmp_path / "u", scope="user")
    repo = _make_skill(tmp_path / "r", scope="repo")
    assert _dormant_hook_guard(NAME, user, True, True, False) is True
    assert _dormant_hook_guard(NAME, repo, True, True, False) is False


def test_org_apply_installs_user_scope_hook_on_clean_home(home, tmp_path):
    src_root = tmp_path / "catalog"
    _make_skill(src_root)
    avail = {"skills": {NAME: {"version": "1.0.0", "path": NAME}}}
    manifest = home / "manifest.json"
    from aec.lib.manifest_v2 import load_manifest
    plan = plan_apply([DesiredItem("skill", NAME, "global")],
                      manifest=load_manifest(manifest), available_by_type=avail)
    result = execute_apply(plan, source_dirs={"skills": src_root}, available_by_type=avail,
                           manifest_path=manifest)
    assert not result.errors, result.errors
    assert len(_commands(home)) == 1


def test_global_upgrade_refreshes_user_scope_hooks(home, tmp_path):
    from aec.commands.upgrade import _refresh_upgrade_hooks
    dst = _install(_make_skill(tmp_path / "v1"), home)
    assert len(_commands(home)) == 1
    hooks = json.loads((dst / "hooks.json").read_text())
    (dst / "scripts" / "other.py").write_text("print('other')\n")
    hooks["hooks"].append({"id": "second", "event": "session_start",
                           "command": f"aec run-script {NAME} other.py", "description": "d"})
    (dst / "hooks.json").write_text(json.dumps(hooks))
    _refresh_upgrade_hooks("global", "skills", NAME, "1.0.0", dst, True)
    assert len(_commands(home)) == 2
    (dst / "hooks.json").unlink()
    _refresh_upgrade_hooks("global", "skills", NAME, "1.0.0", dst, True)
    assert _commands(home) == []


def test_repo_skill_that_becomes_user_scope_loses_its_repo_hooks(home, tmp_path):
    repo = tmp_path / "repo"
    (repo / ".claude").mkdir(parents=True)
    dst = repo / ".claude" / "skills" / NAME

    def install(src):
        _install_single_item(
            item_type="skill", plural="skills", name=NAME, src=src, dst=dst,
            target_dir=dst.parent, scope_key=str(repo),
            manifest_file=home / "manifest.json", item_info={"version": "1.0.0"}, yes=True,
        )

    install(_make_skill(tmp_path / "r", scope="repo"))
    assert (repo / ".aec" / "installed-hooks" / f"skill.{NAME}.json").is_file()
    install(_make_skill(tmp_path / "u", scope="user"))
    assert not (repo / ".aec" / "installed-hooks" / f"skill.{NAME}.json").exists()
    settings = json.loads((repo / ".claude" / "settings.json").read_text())
    assert not settings.get("hooks", {}).get("SessionStart")


def test_install_writes_through_a_symlinked_settings_file(home, tmp_path):
    real = tmp_path / "dotfiles" / "settings.json"
    real.parent.mkdir()
    real.write_text("{}")
    (home / ".claude" / "settings.json").symlink_to(real)
    _install(_make_skill(tmp_path / "src"), home)
    assert (home / ".claude" / "settings.json").is_symlink()
    assert json.loads(real.read_text())["hooks"]["SessionStart"]


def test_repair_refuses_when_the_manifest_scope_changed(home, tmp_path):
    dst = _install(_make_skill(tmp_path / "src"), home)
    data = json.loads((dst / "hooks.json").read_text())
    data["scope"] = "repo"
    (dst / "hooks.json").write_text(json.dumps(data))
    (home / ".claude" / "settings.json").write_text("{}")
    (result,) = repair_repo(home)
    assert not result.repaired and "scope" in result.detail
    assert _settings(home) == {}


def test_global_install_with_an_unknown_scope_fails_loudly(home, tmp_path):
    with pytest.raises(HooksSchemaError):
        _install(_make_skill(tmp_path / "src", scope="users"), home)


def test_uninstall_removes_hooks_after_the_skill_files_are_gone(home, tmp_path):
    import shutil

    dst = _install(_make_skill(tmp_path / "src"), home)
    shutil.rmtree(dst)
    run_uninstall("skill", NAME, global_flag=True, yes=True)
    assert _commands(home) == []
    assert not (home / ".aec" / "installed-hooks" / f"skill.{NAME}.json").exists()


def test_uninstall_after_files_are_gone_also_drops_the_install_record(home, tmp_path):
    import shutil

    from aec.commands.uninstall import _manifest_path
    from aec.lib.manifest_v2 import get_installed, load_manifest, record_install, save_manifest

    dst = _install(_make_skill(tmp_path / "src"), home)
    mp = _manifest_path()
    manifest = load_manifest(mp)
    record_install(manifest, "global", "skills", NAME, "1.0.0", "h")
    save_manifest(manifest, mp)
    shutil.rmtree(dst)
    run_uninstall("skill", NAME, global_flag=True, yes=True)
    assert NAME not in get_installed(load_manifest(mp), "global", "skills")


def test_migrating_a_skill_to_global_wires_its_user_scope_hooks(home, tmp_path):
    from aec.lib.global_install_prompt import migrate_item_to_global
    from aec.lib.manifest_v2 import load_manifest

    src = _make_skill(tmp_path / "src")
    mp = home / "manifest.json"
    migrate_item_to_global(
        item_type="skill", plural="skills", name=NAME, item_info={"version": "1.0.0"},
        src=src, manifest=load_manifest(mp), manifest_path=mp,
    )
    assert len(_commands(home)) == 1
    assert load_state(home, "skill", NAME).source_scope == "user"


def test_migrating_to_global_retracts_the_repos_recorded_hooks(home, tmp_path):
    from aec.lib.global_install_prompt import migrate_item_to_global
    from aec.lib.manifest_v2 import load_manifest, record_install, save_manifest

    repo = tmp_path / "repo"
    (repo / ".claude" / "skills").mkdir(parents=True)
    dst = repo / ".claude" / "skills" / NAME
    repo_src = _make_skill(tmp_path / "r", scope="repo")
    _install_single_item(
        item_type="skill", plural="skills", name=NAME, src=repo_src, dst=dst,
        target_dir=dst.parent, scope_key=str(repo),
        manifest_file=home / "manifest.json", item_info={"version": "1.0.0"}, yes=True,
    )
    mp = home / "manifest.json"
    manifest = load_manifest(mp)
    record_install(manifest, str(repo), "skills", NAME, "1.0.0", "h")
    save_manifest(manifest, mp)
    migrate_item_to_global(
        item_type="skill", plural="skills", name=NAME, item_info={"version": "1.0.0"},
        src=_make_skill(tmp_path / "u", scope="repo"), manifest=load_manifest(mp), manifest_path=mp,
    )
    assert not (repo / ".aec" / "installed-hooks" / f"skill.{NAME}.json").exists()
    settings = json.loads((repo / ".claude" / "settings.json").read_text())
    assert not settings.get("hooks", {}).get("SessionStart")


def test_uninstall_keeps_files_and_record_when_hooks_cannot_be_removed(home, tmp_path, monkeypatch):
    from aec.commands.uninstall import _manifest_path
    from aec.lib.manifest_v2 import get_installed, load_manifest, record_install, save_manifest

    dst = _install(_make_skill(tmp_path / "src"), home)
    mp = _manifest_path()
    manifest = load_manifest(mp)
    record_install(manifest, "global", "skills", NAME, "1.0.0", "h")
    save_manifest(manifest, mp)

    def boom(**_):
        raise OSError("settings.json is read-only")

    monkeypatch.setattr("aec.lib.hooks.lifecycle.remove_hooks_for_item", boom)
    with pytest.raises(SystemExit) as exc:
        run_uninstall("skill", NAME, global_flag=True, yes=True)
    assert exc.value.code == 1
    assert dst.exists() and len(_commands(home)) == 1
    assert NAME in get_installed(load_manifest(mp), "global", "skills")


def test_reinstall_leaves_unrelated_empty_event_lists_alone(home, tmp_path):
    (home / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"Stop": []}}))
    src = _make_skill(tmp_path / "src")
    _install(src, home)
    _install(src, home)
    assert _settings(home)["hooks"]["Stop"] == []


def test_failed_agent_write_leaves_state_covering_the_live_hooks(home, tmp_path):
    """Claude's settings (a dangling link) get written, then Gemini's write fails:
    no rollback, the state still records the live hook, and a re-run converges."""
    target = tmp_path / "dotfiles" / "settings.json"  # does not exist yet
    target.parent.mkdir()
    link = home / ".claude" / "settings.json"
    link.symlink_to(target)
    gemini = home / ".gemini"
    gemini.mkdir()
    (gemini / "settings.json").write_text("{}")
    gemini.chmod(0o555)  # the atomic replace cannot create its tmp file
    src = _make_skill(tmp_path / "src")
    try:
        with pytest.raises(OSError):
            _install(src, home)
    finally:
        gemini.chmod(0o755)
    assert link.is_symlink()
    assert "SessionStart" in json.loads(target.read_text())["hooks"]
    recorded = load_state(home, "skill", NAME).hooks_installed
    assert any(h["agent"] == "claude" for h in recorded)

    _install(src, home)  # the same command finishes the job
    assert len(_commands(home)) == 1
    assert "SessionStart" in json.loads((gemini / "settings.json").read_text())["hooks"]


def test_uninstall_after_a_failed_write_removes_the_live_hook(home, tmp_path):
    target = tmp_path / "dotfiles" / "settings.json"
    target.parent.mkdir()
    link = home / ".claude" / "settings.json"
    link.symlink_to(target)
    gemini = home / ".gemini"
    gemini.mkdir()
    gemini.chmod(0o555)
    try:
        with pytest.raises(OSError):
            _install(_make_skill(tmp_path / "src"), home)
    finally:
        gemini.chmod(0o755)
    run_uninstall("skill", NAME, global_flag=True, yes=True)
    assert link.is_symlink()
    assert "hooks" not in json.loads(target.read_text())
    assert not (home / ".aec" / "installed-hooks" / f"skill.{NAME}.json").exists()


def test_uninstall_prunes_only_the_event_list_it_created(home, tmp_path):
    src = _make_skill(tmp_path / "src")
    _install(src, home)
    run_uninstall("skill", NAME, global_flag=True, yes=True)
    assert "hooks" not in _settings(home)  # this item created SessionStart

    (home / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"SessionStart": []}}))
    _install(src, home)
    run_uninstall("skill", NAME, global_flag=True, yes=True)
    assert _settings(home)["hooks"]["SessionStart"] == []  # the user's own empty list


def test_migration_keeps_repo_copies_when_the_global_hook_cannot_be_wired(home, tmp_path, monkeypatch):
    from aec.lib.global_install_prompt import migrate_item_to_global
    from aec.lib.manifest_v2 import get_installed, load_manifest, record_install, save_manifest

    repo = tmp_path / "repo"
    (repo / ".claude" / "skills").mkdir(parents=True)
    dst = repo / ".claude" / "skills" / NAME
    _install_single_item(
        item_type="skill", plural="skills", name=NAME, src=_make_skill(tmp_path / "r", scope="repo"),
        dst=dst, target_dir=dst.parent, scope_key=str(repo),
        manifest_file=home / "manifest.json", item_info={"version": "1.0.0"}, yes=True,
    )
    mp = home / "manifest.json"
    manifest = load_manifest(mp)
    record_install(manifest, str(repo), "skills", NAME, "1.0.0", "h")
    save_manifest(manifest, mp)

    def boom(**_):
        raise OSError("settings.json is read-only")

    monkeypatch.setattr("aec.lib.global_install_prompt.sync_item_hooks", boom)
    with pytest.raises(OSError):
        migrate_item_to_global(
            item_type="skill", plural="skills", name=NAME, item_info={"version": "1.0.0"},
            src=_make_skill(tmp_path / "u"), manifest=load_manifest(mp), manifest_path=mp,
        )
    after = load_manifest(mp)
    assert NAME in get_installed(after, str(repo), "skills")
    assert NAME not in get_installed(after, "global", "skills")
    assert dst.exists()
    assert load_state(repo, "skill", NAME).hooks_installed


def test_rerun_of_global_uninstall_with_repos_all_resumes_after_a_partial_failure(home, tmp_path):
    import shutil

    from aec.commands.uninstall import _manifest_path
    from aec.lib.manifest_v2 import get_installed, load_manifest, record_install, save_manifest

    gdst = _install(_make_skill(tmp_path / "src"), home)
    repo = tmp_path / "repo"
    (repo / ".claude" / "skills").mkdir(parents=True)
    rdst = repo / ".claude" / "skills" / NAME
    _install_single_item(
        item_type="skill", plural="skills", name=NAME, src=_make_skill(tmp_path / "r", scope="repo"),
        dst=rdst, target_dir=rdst.parent, scope_key=str(repo),
        manifest_file=home / "manifest.json", item_info={"version": "1.0.0"}, yes=True,
    )
    mp = _manifest_path()
    manifest = load_manifest(mp)
    record_install(manifest, "global", "skills", NAME, "1.0.0", "h")
    record_install(manifest, str(repo), "skills", NAME, "1.0.0", "h")
    save_manifest(manifest, mp)

    shutil.rmtree(gdst)  # the first run got as far as the global files, then stopped
    run_uninstall("skill", NAME, global_flag=True, yes=True, repos="all")

    assert not rdst.exists()
    assert not (repo / ".aec" / "installed-hooks" / f"skill.{NAME}.json").exists()
    assert get_installed(load_manifest(mp), str(repo), "skills") == {}


def _repo_install(repo: Path, home: Path, tmp_path: Path) -> None:
    dst = repo / ".claude" / "skills" / NAME
    _install_single_item(
        item_type="skill", plural="skills", name=NAME, src=_make_skill(tmp_path / "r", scope="repo"),
        dst=dst, target_dir=dst.parent, scope_key=str(repo),
        manifest_file=home / "manifest.json", item_info={"version": "1.0.0"}, yes=True,
    )


def test_a_repo_install_never_writes_through_a_settings_symlink_to_user_settings(home, tmp_path):
    user_settings = home / ".claude" / "settings.json"
    user_settings.write_text(json.dumps({"theme": "dark"}))
    before = user_settings.read_text()
    repo = tmp_path / "repo"
    (repo / ".claude" / "skills").mkdir(parents=True)
    (repo / ".claude" / "settings.json").symlink_to(user_settings)
    with pytest.raises(ValueError, match="symlink"):
        _repo_install(repo, home, tmp_path)
    assert user_settings.read_text() == before
    assert (repo / ".claude" / "settings.json").is_symlink()  # refused, left as it was
    assert not list((repo / ".aec").glob("installed-hooks/*.json"))


def test_a_repo_install_never_writes_through_a_symlinked_agent_directory(home, tmp_path):
    user_gemini = home / ".gemini"
    user_gemini.mkdir()
    (user_gemini / "settings.json").write_text(json.dumps({"theme": "dark"}))
    before = (user_gemini / "settings.json").read_text()
    repo = tmp_path / "repo"
    (repo / ".claude" / "skills").mkdir(parents=True)
    (repo / ".gemini").symlink_to(user_gemini, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        _repo_install(repo, home, tmp_path)
    assert (user_gemini / "settings.json").read_text() == before
    assert not (repo / ".claude" / "settings.json").exists()  # checked before any write


def _fail_gemini_install(src: Path, home: Path) -> Path:
    gemini = home / ".gemini"
    gemini.mkdir()
    (gemini / "settings.json").write_text("{}")
    gemini.chmod(0o555)  # the atomic replace cannot create its tmp file
    try:
        with pytest.raises(OSError):
            _install(src, home)
    finally:
        gemini.chmod(0o755)
    return gemini


def test_state_records_only_what_was_written(home, tmp_path):
    gemini = _fail_gemini_install(_make_skill(tmp_path / "src"), home)
    assert {h["agent"] for h in load_state(home, "skill", NAME).hooks_installed} == {"claude"}
    # The user later creates what AEC never wrote: uninstall leaves it alone.
    (gemini / "settings.json").write_text(json.dumps({"hooks": {"SessionStart": []}}))
    run_uninstall("skill", NAME, global_flag=True, yes=True)
    assert json.loads((gemini / "settings.json").read_text()) == {"hooks": {"SessionStart": []}}
    assert _commands(home) == []


def test_verify_does_not_flag_a_retired_hook_after_a_partial_upgrade(home, tmp_path):
    (home / ".gemini").mkdir()
    dst = _install(_make_skill(tmp_path / "src"), home)
    hooks = json.loads((dst / "hooks.json").read_text())
    hooks["hooks"][0]["command"] += " --changed"
    (dst / "hooks.json").write_text(json.dumps(hooks))
    (home / ".gemini").chmod(0o555)
    try:
        (result,) = repair_repo(home)
        assert not result.repaired  # Gemini could not be written
        statuses = verify_repo(home)
    finally:
        (home / ".gemini").chmod(0o755)
    assert Drift.MISSING not in {s.status for s in statuses}
    assert {s.agent for s in statuses if s.status is Drift.OK} == {"claude"}
    (result,) = repair_repo(home)
    assert result.repaired, result.detail
    assert all(s.status is Drift.OK for s in verify_repo(home))


def test_user_scope_refuses_two_agents_settings_that_resolve_to_one_file(home, tmp_path):
    shared = tmp_path / "dotfiles" / "settings.json"
    shared.parent.mkdir()
    shared.write_text("{}")
    (home / ".claude" / "settings.json").symlink_to(shared)
    (home / ".gemini").mkdir()
    (home / ".gemini" / "settings.json").symlink_to(shared)
    with pytest.raises(ValueError, match="same file"):
        _wire(_make_skill(tmp_path / "src"), home)
    assert shared.read_text() == "{}"
    assert not list((home / ".aec").glob("installed-hooks/*.json"))


def _marked(cmds, key=NAME) -> bool:
    return all(c.endswith(f" # aec:skill.{key}") for c in cmds)


def _all_commands(cfg) -> list:
    out = []

    def walk(n):
        if isinstance(n, dict):
            for k, v in n.items():
                if k == "command" and isinstance(v, str):
                    out.append(v)
                else:
                    walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)
    walk(cfg)
    return out


def _as_legacy(home: Path, key: str = NAME) -> None:
    """Rewrite an install into what a released version wrote: no marker, and the
    recorded fingerprints of the unmarked entries."""
    from aec.lib.hooks.fingerprint import fingerprint_hook

    suffix = f" # aec:skill.{key}"
    for rel in (".claude/settings.json", ".gemini/settings.json", ".cursor/hooks.json"):
        f = home / rel
        if not f.exists():
            continue
        f.write_text(f.read_text().replace(suffix, ""))
    st = load_state(home, "skill", key)
    for h in st.hooks_installed:
        cfg = json.loads((home / {"claude": ".claude/settings.json", "gemini": ".gemini/settings.json",
                                  "cursor": ".cursor/hooks.json"}[h["agent"]]).read_text())
        event = h["target_json_pointer"].split("/")[2]
        entry = cfg["hooks"][event][int(h["target_json_pointer"].split("/")[3])]
        h["content_fingerprint"] = fingerprint_hook(entry)
    hook_state.save_state(home, st)


def test_every_entry_written_carries_the_item_marker_in_all_three_agents(home, tmp_path):
    (home / ".gemini").mkdir()
    (home / ".cursor").mkdir()
    src = _make_skill(tmp_path / "src")
    hooks = json.loads((src / "hooks.json").read_text())
    hooks["hooks"][0]["event"] = "on_file_edit"  # cursor has no session_start
    (src / "hooks.json").write_text(json.dumps(hooks))
    _install(src, home)
    for rel in (".claude/settings.json", ".gemini/settings.json", ".cursor/hooks.json"):
        cmds = _all_commands(json.loads((home / rel).read_text()))
        assert cmds and _marked(cmds), (rel, cmds)


def test_repo_scope_entries_carry_the_item_marker(home, tmp_path):
    repo = tmp_path / "repo"
    (repo / ".claude" / "skills").mkdir(parents=True)
    _repo_install(repo, home, tmp_path)
    cmds = _all_commands(json.loads((repo / ".claude" / "settings.json").read_text()))
    assert cmds and _marked(cmds)


def test_two_items_with_an_identical_hook_each_get_an_entry_and_both_run(home, tmp_path):
    """Pinned behaviour: the marker makes each item's entry its own, so an
    identical hook declared by two items runs twice. Dedup is a plan step."""
    src = _make_skill(tmp_path / "src")
    _wire(src, home, "item-a", agents=["claude"])
    _wire(src, home, "item-b", agents=["claude"])
    cmds = _commands(home)
    assert len(cmds) == 2
    assert cmds[0].endswith("# aec:skill.item-a") and cmds[1].endswith("# aec:skill.item-b")
    remove_item_hooks(item_type="skill", item_key="item-b", repo_root=home)
    (left,) = _commands(home)
    assert left.endswith("# aec:skill.item-a")
    assert all(s.status is Drift.OK for s in verify_repo(home))


def test_uninstall_leaves_an_identical_hook_another_item_owns(home, tmp_path):
    src = _make_skill(tmp_path / "src")
    _wire(src, home, "item-a", agents=["claude"])
    with patch.object(hook_state, "save_state", side_effect=_fail_save_number(2)):
        with pytest.raises(OSError):
            _wire(src, home, "item-b", agents=["claude"])  # b's entry landed, its record did not
    remove_item_hooks(item_type="skill", item_key="item-a", repo_root=home)
    (left,) = _commands(home)
    assert left.endswith("# aec:skill.item-b")  # a's removal never touches b's entry


def test_uninstall_is_driven_by_the_marker_when_state_lists_no_hooks(home, tmp_path):
    from aec.lib.hooks.lifecycle import remove_hooks_for_item

    src = _make_skill(tmp_path / "src")
    with patch.object(hook_state, "save_state", side_effect=_fail_save_number(2)):
        with pytest.raises(OSError):
            _wire(src, home, agents=["claude"])  # the write landed; the save after it failed
    assert len(_commands(home)) == 1 and not load_state(home, "skill", NAME).hooks_installed
    assert remove_hooks_for_item(item_type="skill", item_key=NAME, repo_root=home)
    assert _commands(home) == []
    assert not (home / ".aec" / "installed-hooks" / f"skill.{NAME}.json").exists()


def test_cli_uninstall_removes_a_live_hook_whose_record_was_never_saved(home, tmp_path):
    src = _make_skill(tmp_path / "src")
    with patch.object(hook_state, "save_state", side_effect=_fail_save_number(2)):
        with pytest.raises(OSError):
            _install(src, home)
    assert len(_commands(home)) == 1
    run_uninstall("skill", NAME, global_flag=True, yes=True)
    assert _commands(home) == []


def test_repair_finishes_an_install_whose_state_save_failed_without_a_second_entry(home, tmp_path):
    src = _make_skill(tmp_path / "src")
    with patch.object(hook_state, "save_state", side_effect=_fail_save_number(2)):
        with pytest.raises(OSError):
            _install(src, home)
    assert any(s.status is Drift.STALE for s in verify_repo(home))  # unfinished, not "OK"
    (result,) = repair_repo(home)
    assert result.repaired, result.detail
    assert all(s.status is Drift.OK for s in verify_repo(home))
    assert len(_commands(home)) == 1  # the entry the failed run wrote is reused, not doubled


def test_a_failed_final_checkpoint_reads_as_incomplete_until_repaired(home, tmp_path):
    src = _make_skill(tmp_path / "src")
    with patch.object(hook_state, "save_state", side_effect=_fail_save_number(3)):
        with pytest.raises(OSError):
            _install(src, home)
    assert load_state(home, "skill", NAME).item_version == ""
    assert any(s.status is Drift.STALE for s in verify_repo(home))
    (result,) = repair_repo(home)
    assert result.repaired, result.detail
    assert load_state(home, "skill", NAME).item_version == "1.0.0"
    assert all(s.status is Drift.OK for s in verify_repo(home))


def test_created_event_lists_name_the_agent_and_the_file(home, tmp_path):
    _install(_make_skill(tmp_path / "src"), home)
    assert load_state(home, "skill", NAME).created_event_lists == [
        "claude::.claude/settings.json::SessionStart"]


def test_repo_state_survives_moving_the_repo(home, tmp_path):
    repo = tmp_path / "repo"
    (repo / ".claude" / "skills").mkdir(parents=True)
    _repo_install(repo, home, tmp_path)
    st = load_state(repo, "skill", NAME)
    assert str(tmp_path) not in json.dumps(st.hooks_installed + st.created_event_lists)
    moved = tmp_path / "moved"
    shutil.move(str(repo), str(moved))
    remove_item_hooks(item_type="skill", item_key=NAME, repo_root=moved)
    assert "hooks" not in json.loads((moved / ".claude" / "settings.json").read_text())


def test_legacy_unmarked_entries_are_removed_by_their_recorded_fingerprint(home, tmp_path):
    _install(_make_skill(tmp_path / "src"), home)
    _as_legacy(home)
    (cmd,) = _commands(home)
    assert "# aec:" not in cmd
    hand = {"hooks": [{"type": "command", "command": "echo mine"}]}
    cfg = _settings(home)
    cfg["hooks"]["SessionStart"].insert(0, hand)
    (home / ".claude" / "settings.json").write_text(json.dumps(cfg))
    remove_item_hooks(item_type="skill", item_key=NAME, repo_root=home)
    assert _commands(home) == ["echo mine"]


def test_upgrading_a_legacy_install_replaces_the_unmarked_entry(home, tmp_path):
    src = _make_skill(tmp_path / "src")
    _install(src, home)
    _as_legacy(home)
    _install(src, home)
    (cmd,) = _commands(home)
    assert cmd.endswith(f"# aec:skill.{NAME}")
    assert all(s.status is Drift.OK for s in verify_repo(home))


def test_a_legacy_entry_two_items_both_recorded_is_kept_until_the_last_uninstall(home, tmp_path):
    src = _make_skill(tmp_path / "src")
    _wire(src, home, "item-a", agents=["claude"])
    _as_legacy(home, "item-a")
    # a released version deduped item-b onto the same entry and recorded it too
    st = load_state(home, "skill", "item-a")
    st.item_key = "item-b"
    hook_state.save_state(home, st)
    remove_item_hooks(item_type="skill", item_key="item-a", repo_root=home)
    assert len(_commands(home)) == 1  # item-b still records it
    remove_item_hooks(item_type="skill", item_key="item-b", repo_root=home)
    assert _commands(home) == []


def test_user_scope_refuses_two_agents_settings_that_resolve_to_one_file(home, tmp_path):
    shared = tmp_path / "dotfiles" / "settings.json"
    shared.parent.mkdir()
    shared.write_text("{}")
    (home / ".claude" / "settings.json").symlink_to(shared)
    (home / ".gemini").mkdir()
    (home / ".gemini" / "settings.json").symlink_to(shared)
    with pytest.raises(ValueError, match="same file"):
        _wire(_make_skill(tmp_path / "src"), home)
    assert shared.read_text() == "{}"
    assert not list((home / ".aec").glob("installed-hooks/*.json"))


def test_user_scope_refuses_a_link_whose_directory_was_removed(home, tmp_path):
    (home / ".gemini").mkdir()
    (home / ".gemini" / "settings.json").write_text("{}")
    (home / ".claude" / "settings.json").symlink_to(home / ".gemini" / "settings.json")
    shutil.rmtree(home / ".gemini")
    with pytest.raises(ValueError, match="does not exist"):
        _wire(_make_skill(tmp_path / "src"), home, agents=["claude"])
    assert not (home / ".gemini").exists()


def test_repair_retires_a_deleted_agent_even_when_another_item_wrote_the_same_hook(home, tmp_path):
    (home / ".gemini").mkdir()
    src = _make_skill(tmp_path / "src")
    _wire(src, home, "item-a")
    _wire(src, home, "item-b")
    shutil.rmtree(home / ".gemini")
    for key in ("item-a", "item-b"):  # what repair does: reinstall for the recorded agents
        _wire(src, home, key)
        assert {h["agent"] for h in load_state(home, "skill", key).hooks_installed} == {"claude"}
    assert not (home / ".gemini").exists()


def _retargeted(home, tmp_path):
    original = tmp_path / "d1" / "settings.json"
    original.parent.mkdir()
    original.write_text("{}")
    link = home / ".claude" / "settings.json"
    link.symlink_to(original)
    src = _make_skill(tmp_path / "src")
    _wire(src, home, agents=["claude"])
    other = tmp_path / "d2" / "settings.json"
    other.parent.mkdir()
    other.write_text(json.dumps({"hooks": {"SessionStart": []}}))
    link.unlink()
    link.symlink_to(other)
    return src, original, other


def test_install_uninstall_and_verify_refuse_a_retargeted_settings_link(home, tmp_path):
    src, original, other = _retargeted(home, tmp_path)
    before = (original.read_text(), other.read_text())
    for call in (lambda: _wire(src, home, agents=["claude"]),
                 lambda: remove_item_hooks(item_type="skill", item_key=NAME, repo_root=home),
                 lambda: verify_repo(home)):
        with pytest.raises(ValueError, match="link moved") as e:
            call()
        assert str(original.resolve()) in str(e.value) or "d1" in str(e.value)
        assert "d2" in str(e.value)
    assert (original.read_text(), other.read_text()) == before  # nothing written through either file
    assert load_state(home, "skill", NAME).hooks_installed  # state kept so it can be finished


def _wire(src: Path, home: Path, key: str = NAME, agents=("claude", "gemini", "cursor")) -> None:
    install_item_hooks(item_type="skill", item_key=key, item_version="1.0.0",
                       item_dir=src, repo_root=home, agents=list(agents))


def _fail_save_number(n: int):
    real, calls = hook_state.save_state, {"n": 0}

    def save(root, st):
        calls["n"] += 1
        if calls["n"] == n:
            raise OSError("read-only")
        real(root, st)
    return save


def test_legacy_setup_write_never_goes_through_a_settings_symlink(tmp_path):
    from aec.lib.hooks import write_hook_config

    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    proj = tmp_path / "proj"
    (proj / ".claude").mkdir(parents=True)
    (proj / ".claude" / "settings.json").symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        write_hook_config(proj, "claude", ["ruff check ."], mode="merge")
    assert outside.read_text() == "{}"


def test_repair_never_recreates_an_agent_directory_the_user_removed(home, tmp_path):
    import shutil
    (home / ".gemini").mkdir()
    _install(_make_skill(tmp_path / "src"), home)
    assert {h["agent"] for h in load_state(home, "skill", NAME).hooks_installed} == {"claude", "gemini"}
    shutil.rmtree(home / ".gemini")
    (result,) = repair_repo(home)
    assert result.repaired, result.detail
    assert not (home / ".gemini").exists()
    assert {h["agent"] for h in load_state(home, "skill", NAME).hooks_installed} == {"claude"}
    assert all(s.status is Drift.OK for s in verify_repo(home))


def test_verify_flags_hooks_whose_manifest_scope_changed(home, tmp_path):
    dst = _install(_make_skill(tmp_path / "src"), home)
    data = json.loads((dst / "hooks.json").read_text())
    data["scope"] = "repo"
    (dst / "hooks.json").write_text(json.dumps(data))
    assert [s.status for s in verify_repo(home)] == [Drift.STALE]


class TestManifest:
    def _load(self, tmp_path, scope):
        return load_hooks_file(_make_skill(tmp_path, scope=scope) / "hooks.json")

    def test_scope_defaults_to_repo(self, tmp_path):
        assert self._load(tmp_path, "repo").scope == "repo"

    def test_unknown_scope_rejected(self, tmp_path):
        with pytest.raises(HooksSchemaError):
            self._load(tmp_path, "machine")

    @pytest.mark.parametrize("extra", [
        {"directories": {"docs": "docs"}},
        {"git": [{"id": "g", "hook_name": "pre-commit", "command": "true"}]},
    ])
    def test_user_scope_rejects_repo_relative_features(self, tmp_path, extra):
        hf = load_hooks_file(_make_skill(tmp_path, extra=extra) / "hooks.json")
        errors, _ = validate_hooks_file(hf, expected_version="1.0.0")
        assert any("user" in e.message for e in errors)

    def test_user_scope_rejects_when_and_git_events(self, tmp_path):
        src = _make_skill(tmp_path)
        data = json.loads((src / "hooks.json").read_text())
        data["hooks"][0]["when"] = {"repo_has": ["x"]}
        data["hooks"].append({"id": "p", "event": "pre_commit", "command": "true", "description": "d"})
        (src / "hooks.json").write_text(json.dumps(data))
        errors, _ = validate_hooks_file(load_hooks_file(src / "hooks.json"), expected_version="1.0.0")
        assert len([e for e in errors if "user" in e.message]) == 2


def _override_skill(root: Path, claude: list, scope: str = "user") -> Path:
    src = root / NAME
    src.mkdir(parents=True)
    (src / "SKILL.md").write_text(f"---\nname: {NAME}\nversion: 1.0.0\n---\nbody\n")
    data = {"$schema": "x", "version": "1.0.0", "hooks": [], "claude": claude}
    if scope != "repo":
        data["scope"] = scope
    (src / "hooks.json").write_text(json.dumps(data))
    return src


def _pre_tool_groups(home: Path) -> list:
    return _settings(home).get("hooks", {}).get("PreToolUse", [])


def test_uninstall_keeps_a_command_a_user_added_beside_ours_in_a_group(home, tmp_path):
    src = _override_skill(tmp_path / "s", [{"event": "PreToolUse", "matcher": "Edit",
                                            "hooks": [{"type": "command", "command": "echo ours"}]}])
    _wire(src, home, agents=["claude"])
    cfg = _settings(home)
    cfg["hooks"]["PreToolUse"][0]["hooks"].append({"type": "command", "command": "echo mine"})
    (home / ".claude" / "settings.json").write_text(json.dumps(cfg))
    remove_item_hooks(item_type="skill", item_key=NAME, repo_root=home)
    (group,) = _pre_tool_groups(home)
    assert [h["command"] for h in group["hooks"]] == ["echo mine"]


_REFUSED = {
    "exec-form": ({"type": "command", "command": "/usr/bin/true", "args": []}, "exec form"),
    "prompt": ({"type": "prompt", "prompt": "check it"}, "no `command`"),
}


@pytest.mark.parametrize("form", sorted(_REFUSED))
@pytest.mark.parametrize("scope", ["user", "repo"])
def test_a_hook_that_cannot_carry_the_marker_is_refused_loudly(home, tmp_path, form, scope):
    leaf, reason = _REFUSED[form]
    src = _override_skill(tmp_path / "s", [{"id": "h1", "event": "PreToolUse", "matcher": "Edit",
                                            "hooks": [leaf]}], scope=scope)
    root = home if scope == "user" else tmp_path / "repo"
    root.mkdir(exist_ok=True)
    with pytest.raises(ValueError) as e:
        install_item_hooks(item_type="skill", item_key=NAME, item_version="1.0.0",
                           item_dir=src, repo_root=root, agents=["claude"])
    assert NAME in str(e.value) and "h1" in str(e.value) and reason in str(e.value)
    assert not (root / ".claude" / "settings.json").exists() or not _pre_tool_groups(root)


def test_every_shipped_hooks_json_still_validates():
    files = sorted((Path(__file__).resolve().parent.parent / ".claude" / "skills").glob("*/hooks.json"))
    if not files:
        pytest.skip("no hooks.json shipped in this checkout")
    for f in files:
        hf = load_hooks_file(f)
        errors, _ = validate_hooks_file(hf, expected_version=hf.version)
        assert not errors, f"{f}: {[e.message for e in errors]}"


def test_a_git_block_is_removed_when_the_state_save_after_its_write_failed(tmp_path):
    import subprocess
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    src = tmp_path / "s" / NAME
    src.mkdir(parents=True)
    (src / "hooks.json").write_text(json.dumps({
        "$schema": "x", "version": "1.0.0", "hooks": [],
        "git": [{"id": "g", "hook_name": "pre-commit", "command": "exit 1"}]}))
    hook_file = repo / ".git" / "hooks" / "pre-commit"
    with patch.object(hook_state, "save_state", side_effect=_fail_save_number(3)):
        with pytest.raises(OSError):
            install_item_hooks(item_type="skill", item_key=NAME, item_version="1.0.0",
                               item_dir=src, repo_root=repo, agents=["git"])
    assert "exit 1" in hook_file.read_text()
    remove_item_hooks(item_type="skill", item_key=NAME, repo_root=repo)
    assert not hook_file.exists() or "exit 1" not in hook_file.read_text()


def _run_sh(command: str) -> str:
    import subprocess
    return subprocess.run(["sh", "-c", command], capture_output=True, text=True, check=True).stdout


def test_marking_keeps_what_an_ordinary_command_prints_and_refuses_one_ending_in_a_backslash(home, tmp_path):
    ordinary = "printf '%s\\n' foo"
    src = _override_skill(tmp_path / "ok", [{"event": "PreToolUse", "matcher": "Edit",
                                             "hooks": [{"type": "command", "command": ordinary}]}])
    _wire(src, home, agents=["claude"])
    (group,) = _pre_tool_groups(home)
    marked = group["hooks"][0]["command"]
    assert marked.endswith(f"# aec:skill.{NAME}")
    assert _run_sh(marked) == _run_sh(ordinary) == "foo\n"

    # Appended to this, the marker would print `foo #` and `aec:...` on another line.
    assert _run_sh("printf '%s\\n' foo\\ # aec:x") != "foo\n"
    for scope in ("user", "repo"):
        bad = _override_skill(tmp_path / f"bad-{scope}", [{"id": "tail", "event": "PreToolUse",
                              "matcher": "Edit", "hooks": [{"type": "command",
                              "command": "printf '%s\\n' foo\\"}]}], scope=scope)
        root = home if scope == "user" else tmp_path / "repo"
        root.mkdir(exist_ok=True)
        with pytest.raises(ValueError) as e:
            install_item_hooks(item_type="skill", item_key=NAME, item_version="1.0.0",
                               item_dir=bad, repo_root=root, agents=["claude"])
        assert NAME in str(e.value) and "tail" in str(e.value) and "backslash" in str(e.value)


def test_a_generic_hook_ending_in_a_backslash_is_refused(home, tmp_path):
    src = _make_skill(tmp_path / "g", extra={"hooks": [
        {"id": "gen", "event": "session_start", "command": "echo hi \\", "description": "d"}]})
    with pytest.raises(ValueError, match="backslash"):
        _wire(src, home, agents=["claude"])


@pytest.mark.parametrize("claude, reason", [
    ([{"id": "empty", "event": "PreToolUse", "matcher": "Edit", "hooks": []}], "list is empty"),
    ([{"id": "leaf", "event": "PreToolUse", "matcher": "Edit", "hooks": ["echo hi"]}], "not an object"),
])
def test_an_empty_group_and_a_non_object_leaf_are_refused_naming_the_skill(home, tmp_path, claude, reason):
    src = _override_skill(tmp_path / "s", claude)
    with pytest.raises(ValueError) as e:
        _wire(src, home, agents=["claude"])
    assert NAME in str(e.value) and reason in str(e.value)
    assert not (home / ".claude" / "settings.json").exists()  # nothing written


def test_verify_reports_an_interrupted_upgrade_as_stale_and_repair_finishes_it(home, tmp_path):
    dst = _install(_make_skill(tmp_path / "src"), home)
    assert all(s.status is Drift.OK for s in verify_repo(home))
    data = json.loads((dst / "hooks.json").read_text())
    data["version"] = "2.0.0"  # same rendered hooks, new version and manifest hash
    (dst / "hooks.json").write_text(json.dumps(data))
    with patch.object(hook_state, "save_state", side_effect=_fail_save_number(3)):
        with pytest.raises(OSError):
            install_item_hooks(item_type="skill", item_key=NAME, item_version="2.0.0",
                               item_dir=dst, repo_root=home, agents=["claude"])
    assert any(s.status is Drift.STALE for s in verify_repo(home))  # never "OK"
    assert any(r.repaired for r in repair_repo(home))
    assert all(s.status is Drift.OK for s in verify_repo(home))


def _interrupted_upgrade(home, tmp_path):
    dst = _install(_make_skill(tmp_path / "src"), home)
    data = json.loads((dst / "hooks.json").read_text())
    data["version"] = "2.0.0"
    (dst / "hooks.json").write_text(json.dumps(data))
    with patch.object(hook_state, "save_state", side_effect=_fail_save_number(3)):
        with pytest.raises(OSError):
            install_item_hooks(item_type="skill", item_key=NAME, item_version="2.0.0",
                               item_dir=dst, repo_root=home, agents=["claude"])
    return dst


def test_recovery_contract_rerun_install_and_verify_never_says_ok_until_then(home, tmp_path):
    dst = _interrupted_upgrade(home, tmp_path)
    assert not any(s.status is Drift.OK and s.hook_id == "" for s in verify_repo(home))
    assert any(s.status is Drift.STALE for s in verify_repo(home))
    install_item_hooks(item_type="skill", item_key=NAME, item_version="2.0.0",
                       item_dir=dst, repo_root=home, agents=["claude"])  # the recovery: re-run
    assert all(s.status is Drift.OK for s in verify_repo(home))


def test_an_outdated_record_is_stale_even_when_a_hook_also_reads_missing(home, tmp_path):
    _interrupted_upgrade(home, tmp_path)
    settings = home / ".claude" / "settings.json"
    settings.write_text("{}")  # the hook entry is gone: MISSING
    statuses = verify_repo(home)
    assert any(s.status is Drift.MISSING for s in statuses)
    assert any(s.status is Drift.STALE and s.hook_id == "" for s in statuses)


def test_a_marker_after_an_escaped_space_is_not_ownership_and_uninstall_keeps_the_hook(home, tmp_path):
    from aec.lib.hooks.installer import _owned
    marker = f"# aec:skill.{NAME}"
    escaped = f"printf '%s\\n' foo\\ {marker}"
    assert _run_sh(escaped) != "foo\n"  # sh reads the marker as an argument, not a comment
    assert not _owned({"command": escaped}, marker)
    assert not _owned({"command": f"printf %s foo\\\\\\ {marker}"}, marker)  # three backslashes: odd
    assert _owned({"command": f"printf %s foo\\\\ {marker}"}, marker)  # two: the space is real
    assert _owned({"command": f"echo hi {marker}"}, marker)

    settings = home / ".claude" / "settings.json"
    src = _make_skill(tmp_path / "src")
    _wire(src, home, agents=["claude"])
    data = json.loads(settings.read_text())
    data["hooks"].setdefault("PreToolUse", []).append(
        {"matcher": "Edit", "hooks": [{"type": "command", "command": escaped}]})
    settings.write_text(json.dumps(data))
    remove_item_hooks(item_type="skill", item_key=NAME, repo_root=home)
    kept = [h["command"] for g in json.loads(settings.read_text())["hooks"]["PreToolUse"]
            for h in g["hooks"]]
    assert kept == [escaped]


def test_a_link_with_no_recorded_target_is_refused_by_install_uninstall_and_verify(home, tmp_path):
    original = tmp_path / "d1" / "settings.json"
    original.parent.mkdir()
    original.write_text("{}")
    link = home / ".claude" / "settings.json"
    link.symlink_to(original)
    src = _make_skill(tmp_path / "src")
    with patch.object(hook_state, "save_state", side_effect=_fail_save_number(2)):
        with pytest.raises(OSError):
            _wire(src, home, agents=["claude"])  # wrote through the link, record never saved
    other = tmp_path / "d2" / "settings.json"
    other.parent.mkdir()
    other.write_text("{}")
    link.unlink()
    link.symlink_to(other)
    before = (original.read_text(), other.read_text())
    for call in (lambda: _wire(src, home, agents=["claude"]),
                 lambda: remove_item_hooks(item_type="skill", item_key=NAME, repo_root=home),
                 lambda: verify_repo(home)):
        with pytest.raises(ValueError, match="did not record where"):
            call()
    assert (original.read_text(), other.read_text()) == before
