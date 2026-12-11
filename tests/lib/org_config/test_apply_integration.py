"""End-to-end: an org that requires a skill installs it from a real catalog."""

import json
from pathlib import Path
from types import SimpleNamespace

import aec.commands.org as org_cmd
from aec.lib.manifest_v2 import load_manifest
from aec.lib.org_config.apply import apply_org_policy
from aec.lib.org_config.paths import OrgPaths

CONFIG = """---
schema_version: "1.0"
org_id: "acme"
org_name: "acme"
config_version: "1.0.0"
trust:
  mode: "unsigned"
---

sources:
  default: { skills: keep, rules: keep, agents: keep, mcps: keep }
  custom: []

install:
  mode: "managed"

items:
  skills:
    "my-skill":
      source: "aec.default.skills"
      stance: required
  rules: {}
  agents: {}
  mcps: {}
"""

AVAIL = {"skills": {"my-skill": {"version": "1.0.0", "path": "my-skill"}}}


def _empty_manifest():
    return {
        "manifestVersion": 2,
        "installedAt": "x",
        "updatedAt": "x",
        "lastUpdateCheck": None,
        "global": {"skills": {}, "rules": {}, "agents": {}, "mcps": {}},
        "repos": {},
    }


def test_required_item_is_installed_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    # Seed a real catalog with one installable skill.
    aec_home = tmp_path / ".agents-environment-config"
    aec_home.mkdir()
    (aec_home / "installed-manifest.json").write_text(json.dumps(_empty_manifest()))
    repo_skills = tmp_path / "aec-repo" / ".claude" / "skills"
    skill = repo_skills / "my-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: my-skill\nversion: 1.0.0\ndescription: d\n---\n# s", encoding="utf-8"
    )
    (tmp_path / ".claude" / "skills").mkdir(parents=True)

    # Point the applier's catalog lookup at the seeded source dir.
    monkeypatch.setattr(
        "aec.lib.sources.get_source_dirs", lambda: {"skills": repo_skills}
    )
    monkeypatch.setattr(
        "aec.lib.sources.discover_available", lambda d, plural: AVAIL.get(plural, {})
    )

    # Enroll the org that requires my-skill.
    src = tmp_path / "acme.yaml"
    src.write_text(CONFIG, encoding="utf-8")
    org_cmd.perform_enroll(str(src), allow_unsigned=True)

    outcome = apply_org_policy(OrgPaths(home_dir=tmp_path), now="2026-05-24T00:00:00Z")

    assert outcome.skipped_reason is None
    assert outcome.applied_items == 1
    # Physically installed on disk...
    assert (tmp_path / ".claude" / "skills" / "my-skill" / "SKILL.md").exists()
    # ...and recorded in the manifest.
    m = load_manifest(aec_home / "installed-manifest.json")
    assert "my-skill" in m["global"]["skills"]


def _seed_hook_skill(tmp_path, monkeypatch, **extra_hook):
    """Enroll an org requiring my-skill, which ships one hook; return the repo path."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    aec_home = tmp_path / ".agents-environment-config"
    aec_home.mkdir()
    (aec_home / "installed-manifest.json").write_text(json.dumps(_empty_manifest()))
    repo_skills = tmp_path / "aec-repo" / ".claude" / "skills"
    skill = repo_skills / "my-skill"
    (skill / "scripts").mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: my-skill\nversion: 1.0.0\ndescription: d\n---\n# s", encoding="utf-8"
    )
    (skill / "scripts" / "guard.py").write_text("print('ok')\n")
    (skill / "hooks.json").write_text(json.dumps({
        "version": "1.0.0",
        "hooks": [{
            "id": "my-guard", "event": "pre_tool_use",
            "command": "aec run-script skill:my-skill guard.py",
            "description": "test guard", "blocking": True, "timeout_ms": 1000,
            **extra_hook,
        }],
    }))
    (tmp_path / ".claude" / "skills").mkdir(parents=True)
    repo = tmp_path / "proj"
    (repo / ".claude").mkdir(parents=True)
    monkeypatch.setattr("aec.lib.sources.get_source_dirs", lambda: {"skills": repo_skills})
    monkeypatch.setattr("aec.lib.sources.discover_available", lambda d, plural: AVAIL.get(plural, {}))
    src = tmp_path / "acme.yaml"
    src.write_text(CONFIG, encoding="utf-8")
    org_cmd.perform_enroll(str(src), allow_unsigned=True)

    return repo


def test_hook_bearing_item_is_vendored_into_repo_and_wired(tmp_path, monkeypatch):
    """A global copy leaves hooks dormant, so with a repo the hook-bearing item is
    also installed there and its hooks land in the repo's .claude/settings.json."""
    repo = _seed_hook_skill(tmp_path, monkeypatch)
    aec_home = tmp_path / ".agents-environment-config"

    outcome = apply_org_policy(OrgPaths(home_dir=tmp_path), now="2026-05-24T00:00:00Z", repo_path=repo)

    assert outcome.skipped_reason is None and not outcome.item_errors
    assert outcome.applied_items == 2  # global copy + repo copy
    assert (repo / ".claude" / "skills" / "my-skill" / "hooks.json").exists()
    assert "my-skill" in (repo / ".claude" / "settings.json").read_text()
    m = load_manifest(aec_home / "installed-manifest.json")
    assert "my-skill" in m["repos"][str(repo.resolve())]["skills"]


def test_org_apply_refuses_custom_check_shell_without_consent(tmp_path, monkeypatch):
    """An apply shows no hook contents, so a when.custom_check (arbitrary shell) must
    fail the repo item instead of running and wiring it."""
    marker = tmp_path / "custom-check-ran"
    repo = _seed_hook_skill(tmp_path, monkeypatch, when={"custom_check": f"touch {marker}"})

    outcome = apply_org_policy(OrgPaths(home_dir=tmp_path), now="2026-05-24T00:00:00Z", repo_path=repo)

    assert not marker.exists()
    assert any("custom_check" in msg for _, msg in outcome.item_errors)
    settings = repo / ".claude" / "settings.json"
    assert not settings.exists() or "my-skill" not in settings.read_text()


def test_repo_symlinked_item_is_left_to_the_repo(tmp_path, monkeypatch):
    """A repo that links a skill into a submodule manages it; org apply must not
    replace the link with a copy (it would break that repo's own wiring)."""
    repo = _seed_hook_skill(tmp_path, monkeypatch)
    linked = tmp_path / "submodule-skill"
    linked.mkdir()
    (repo / ".claude" / "skills").mkdir(parents=True)
    (repo / ".claude" / "skills" / "my-skill").symlink_to(linked)

    outcome = apply_org_policy(OrgPaths(home_dir=tmp_path), now="2026-05-24T00:00:00Z", repo_path=repo)

    assert outcome.skipped_reason is None and not outcome.item_errors
    assert outcome.applied_items == 1  # global copy only
    assert (repo / ".claude" / "skills" / "my-skill").is_symlink()


def _apply(tmp_path, repo):
    return apply_org_policy(OrgPaths(home_dir=tmp_path), now="2026-05-24T00:00:00Z", repo_path=repo)


def test_second_apply_is_a_no_op(tmp_path, monkeypatch):
    repo = _seed_hook_skill(tmp_path, monkeypatch)
    _apply(tmp_path, repo)
    settings = (repo / ".claude" / "settings.json").read_bytes()

    outcome = _apply(tmp_path, repo)

    assert outcome.applied_items == 0 and not outcome.item_errors
    assert (repo / ".claude" / "settings.json").read_bytes() == settings


def test_without_repo_the_item_stays_global_only(tmp_path, monkeypatch):
    repo = _seed_hook_skill(tmp_path, monkeypatch)

    outcome = _apply(tmp_path, None)

    assert outcome.applied_items == 1 and not outcome.item_errors
    assert not (repo / ".claude" / "skills" / "my-skill").exists()
    m = load_manifest(tmp_path / ".agents-environment-config" / "installed-manifest.json")
    assert not m["repos"]


def test_item_without_valid_hooks_is_not_vendored(tmp_path, monkeypatch):
    """A malformed hooks.json declares no hooks, so there is nothing to wire in the repo."""
    repo = _seed_hook_skill(tmp_path, monkeypatch)
    (tmp_path / "aec-repo" / ".claude" / "skills" / "my-skill" / "hooks.json").write_text("not json")

    outcome = _apply(tmp_path, repo)

    assert outcome.applied_items == 1 and not outcome.item_errors
    assert not (repo / ".claude" / "skills" / "my-skill").exists()


def test_the_items_source_repo_is_left_alone_even_with_a_record(tmp_path, monkeypatch):
    """The repo the item comes from holds the source itself: vendoring the published
    copy over it would delete in-progress edits, whatever the manifest says."""
    repo = _seed_hook_skill(tmp_path, monkeypatch)
    _apply(tmp_path, repo)  # recorded there before the repo was recognised as the source
    own = repo / ".claude" / "skills" / "my-skill"
    (own / "SKILL.md").write_text("---\nname: my-skill\nversion: 1.0.0\n---\nlocal edit", encoding="utf-8")
    monkeypatch.setattr("aec.lib.scope.is_catalog_repo", lambda p: p.resolve() == repo.resolve())
    (tmp_path / "aec-repo" / ".claude" / "skills" / "my-skill" / "scripts" / "guard.py").write_text("print('v2')\n")

    outcome = _apply(tmp_path, repo)

    assert not outcome.item_errors
    assert "local edit" in (own / "SKILL.md").read_text(encoding="utf-8")


def test_unrecorded_repo_copy_is_adopted_and_updated(tmp_path, monkeypatch):
    """A fresh clone (or second checkout) of a repo that commits the vendored skill, or a
    crash after the copy, leaves files with no install record: apply adopts and updates them."""
    repo = _seed_hook_skill(tmp_path, monkeypatch)
    stale = repo / ".claude" / "skills" / "my-skill"
    (stale / "scripts").mkdir(parents=True)
    (stale / "SKILL.md").write_text("---\nname: my-skill\nversion: 0.9.0\n---\nold", encoding="utf-8")
    (stale / "scripts" / "guard.py").write_text("print('old')\n")

    outcome = _apply(tmp_path, repo)

    assert not outcome.item_errors
    assert (stale / "scripts" / "guard.py").read_text() == "print('ok')\n"
    assert "my-skill" in (repo / ".claude" / "settings.json").read_text()
    m = load_manifest(tmp_path / ".agents-environment-config" / "installed-manifest.json")
    assert "my-skill" in m["repos"][str(repo.resolve())]["skills"]


def test_custom_source_checkout_is_recognised_by_remote_url(tmp_path):
    import subprocess

    from aec.lib.apply_core import DesiredItem
    from aec.lib.org_config.apply import _normalize_git_url, _repo_is_item_source
    from aec.lib.org_config.schema import CustomSource

    assert _normalize_git_url("git@github.com:Acme/Cat.git") == _normalize_git_url("https://github.com/acme/cat/")
    repo = tmp_path / "cat"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "git@github.com:acme/cat.git"], check=True)
    item = DesiredItem("skill", "my-skill", "global", source_id="acme/cat")

    def policy(url):
        return SimpleNamespace(custom_sources=[CustomSource("cat", url, None, ("skills",))])

    assert _repo_is_item_source(repo, item, policy("https://github.com/acme/cat.git"))
    assert not _repo_is_item_source(repo, item, policy("https://github.com/acme/other.git"))


def test_blocking_an_item_later_removes_its_repo_copy_and_hooks(tmp_path, monkeypatch):
    """The block reaches every repo the item was vendored into, also from an apply that
    runs in no repo (the unattended `aec update` refresh)."""
    repo = _seed_hook_skill(tmp_path, monkeypatch)
    _apply(tmp_path, repo)
    src = tmp_path / "acme.yaml"
    src.write_text(
        CONFIG.replace('config_version: "1.0.0"', 'config_version: "1.1.0"').replace("stance: required", "stance: blocked"),
        encoding="utf-8",
    )
    org_cmd.perform_enroll(str(src), allow_unsigned=True)

    outcome = _apply(tmp_path, None)

    assert not outcome.item_errors
    assert outcome.removed_items == 1  # one item, gone from global and the repo
    assert not (tmp_path / ".claude" / "skills" / "my-skill").exists()
    assert not (repo / ".claude" / "skills" / "my-skill").exists()
    assert "my-skill" not in (repo / ".claude" / "settings.json").read_text()
    m = load_manifest(tmp_path / ".agents-environment-config" / "installed-manifest.json")
    assert "my-skill" not in m["repos"].get(str(repo.resolve()), {}).get("skills", {})


def test_blocking_keeps_an_edited_repo_copy_but_unwires_it(tmp_path, monkeypatch):
    """A repo copy that no longer hashes to what aec installed holds someone's edits:
    the block removes its hooks and reports it, but does not delete the files."""
    repo = _seed_hook_skill(tmp_path, monkeypatch)
    _apply(tmp_path, repo)
    edited = repo / ".claude" / "skills" / "my-skill" / "SKILL.md"
    edited.write_text(edited.read_text(encoding="utf-8") + "\nlocal note", encoding="utf-8")
    src = tmp_path / "acme.yaml"
    src.write_text(
        CONFIG.replace('config_version: "1.0.0"', 'config_version: "1.1.0"').replace("stance: required", "stance: blocked"),
        encoding="utf-8",
    )
    org_cmd.perform_enroll(str(src), allow_unsigned=True)

    outcome = _apply(tmp_path, None)

    assert edited.read_text(encoding="utf-8").endswith("local note")
    assert "my-skill" not in (repo / ".claude" / "settings.json").read_text()
    assert any("files kept" in str(e) for e in outcome.item_errors)


def test_apply_target_repo_never_targets_the_catalog(tmp_path, monkeypatch):
    monkeypatch.setattr("aec.lib.scope.find_tracked_repo", lambda: tmp_path)
    monkeypatch.setattr("aec.lib.scope.is_catalog_repo", lambda p: True)
    assert org_cmd.apply_target_repo() is None
    monkeypatch.setattr("aec.lib.scope.is_catalog_repo", lambda p: False)
    assert org_cmd.apply_target_repo() == tmp_path
