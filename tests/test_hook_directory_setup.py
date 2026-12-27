"""Exercise shared setup and installed hook commands against real repositories."""
import json
from pathlib import Path
import subprocess

import pytest

from aec.lib.hooks.lifecycle import install_hooks_for_item
from aec.lib.hooks.state import load_state
from aec.lib.hooks.setup import configure_directories, validate_directory
from aec.lib.prompts import set_answers, clear_answers, set_mode, reset_mode, PromptUnanswered


@pytest.fixture(autouse=True)
def answers():
    clear_answers()
    set_mode(non_interactive=True, use_defaults=False)
    yield
    clear_answers()
    reset_mode()


def install(repo, item, name="example", **kwargs):
    return install_hooks_for_item(
        item_type="skill", item_key=name, item_version=json.loads((item / "hooks.json").read_text())["version"],
        item_dir=item, repo_root=repo, agents=["claude"], **kwargs,
    )


def item_at(root):
    root.mkdir()
    (root / "hooks.json").write_text(json.dumps({
        "version": "1.0.0", "directories": {"reports": "docs/reports"},
        "hooks": [{"id": "report", "event": "on_file_edit", "command": "test -d {directory:reports}",
                   "description": "Check reports", "when": {"repo_has": ["docs/reports"]}}],
    }))
    return root


def test_fresh_install_creates_directory_and_working_hook(tmp_path):
    item = item_at(tmp_path / "item")
    install(tmp_path, item, assume_yes=True)
    assert (tmp_path / "docs/reports").is_dir()
    state = load_state(tmp_path, "skill", "example")
    assert state.hooks_enabled is True and state.hooks_installed and not state.hooks_skipped
    settings = json.loads((tmp_path / ".claude/settings.json").read_text())
    command = settings["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
    subprocess.run(["sh", "-c", command], cwd=tmp_path, check=True)


def test_when_paths_are_rechecked_at_run_time(tmp_path):
    """settings.json is tracked: a clone without the (empty, untracked) directory the
    install created must skip the hook, not run a script that fails on every edit."""
    repo = tmp_path / "repo"
    item = repo / ".claude" / "skills" / "example"
    (item / "scripts").mkdir(parents=True)
    (item / "scripts" / "check.sh").write_text("test -d docs/reports || exit 1\ntouch ran\n")
    (item / "hooks.json").write_text(json.dumps({
        "version": "1.0.0", "directories": {"reports": "docs/reports"},
        "hooks": [{"id": "report", "event": "on_file_edit",
                   "command": "aec run-script skill:example check.sh",
                   "description": "Check reports", "when": {"repo_has": ["docs/reports"]}}],
    }))
    install(repo, item, assume_yes=True)
    command = json.loads((repo / ".claude/settings.json").read_text())["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
    env = {"PATH": "/usr/bin:/bin", "CLAUDE_PROJECT_DIR": str(repo)}

    subprocess.run(["sh", "-c", command], cwd=repo, env=env, check=True)
    assert (repo / "ran").exists()

    (repo / "ran").unlink()
    (repo / "docs/reports").rmdir()  # what a fresh clone looks like
    subprocess.run(["sh", "-c", command], cwd=repo, env=env, check=True)
    assert not (repo / "ran").exists()


def test_explicit_answers_override_yes_and_survive_reinstall(tmp_path):
    item = item_at(tmp_path / "item")
    set_answers({"install.directory.reports": "quality reports", "install.hooks.enable.skill.example": False})
    install(tmp_path, item, assume_yes=True)
    clear_answers()
    install(tmp_path, item)
    assert (tmp_path / "quality reports").is_dir()
    assert not (tmp_path / "docs/reports").exists()
    state = load_state(tmp_path, "skill", "example")
    assert state.hooks_enabled is False and not state.hooks_installed
    set_answers({"install.hooks.enable.skill.example": True})
    install(tmp_path, item)
    state = load_state(tmp_path, "skill", "example")
    assert state.hooks_installed


def test_missing_answer_fails_loudly(tmp_path):
    with pytest.raises(PromptUnanswered, match="install.directory.reports"):
        install(tmp_path, item_at(tmp_path / "item"))
    assert not (tmp_path / "docs/reports").exists()


@pytest.mark.parametrize("path", ["../outside", "/outside", ".", "x/../../outside", "a\\b", "x\ny"])
def test_unsafe_directory_rejected(tmp_path, path):
    with pytest.raises(ValueError):
        validate_directory(path, tmp_path)


def test_files_and_symlink_escape_rejected(tmp_path):
    (tmp_path / "file").write_text("keep")
    (tmp_path / "escape").symlink_to(tmp_path.parent, target_is_directory=True)
    for path in ["file", "escape/outside"]:
        with pytest.raises(ValueError):
            validate_directory(path, tmp_path)


def test_shared_directory_selection_is_reused(tmp_path):
    set_answers({"install.directory.reports": "quality/reports"})
    configure_directories({"reports": "docs/reports"}, tmp_path)
    clear_answers()
    assert configure_directories({"reports": "docs/reports"}, tmp_path) == {"reports": "quality/reports"}


def test_real_verification_writer_uses_custom_directory(tmp_path):
    source = Path(__file__).resolve().parents[1] / ".claude/skills/verification-writer"
    selected = "quality docs/checks"
    set_answers({"install.directory.verification": selected, "install.hooks.enable.skill.verification-writer": True})
    install(tmp_path, source, "verification-writer")
    settings = json.loads((tmp_path / ".claude/settings.json").read_text())
    command = settings["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
    subprocess.run(["sh", "-c", command], cwd=tmp_path, check=True)
    assert (tmp_path / selected / ".scan-cache.json").is_file()
    assert f"{selected}/.scan-cache.json" in (tmp_path / ".gitignore").read_text()
    assert not (tmp_path / "docs/verification").exists()


def test_real_playwright_custom_precommit_path_is_rendered(tmp_path):
    source = Path(__file__).resolve().parents[1] / ".claude/skills/playwright-test-generator"
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    set_answers({"install.directory.verification": "quality docs/checks", "install.hooks.enable.skill.playwright-test-generator": True})
    install_hooks_for_item(item_type="skill", item_key="playwright-test-generator",
        item_version=json.loads((source / "hooks.json").read_text())["version"],
        item_dir=source, repo_root=tmp_path, agents=["git"])
    hook = tmp_path / ".git/hooks/pre-commit"
    text = hook.read_text()
    assert "{directory:" not in text and "quality docs/checks" in text
    subprocess.run(["sh", str(hook)], cwd=tmp_path, check=True)


def test_custom_directory_has_no_drift_and_repair_preserves_choice(tmp_path):
    from aec.lib.hooks.drift import verify_repo, repair_repo, Drift
    item = tmp_path / ".claude/skills/example"
    item.parent.mkdir(parents=True)
    item_at(item)
    set_answers({"install.directory.reports": "quality/reports", "install.hooks.enable.skill.example": True})
    install(tmp_path, item)
    clear_answers()
    assert all(status.status is Drift.OK for status in verify_repo(tmp_path))
    (tmp_path / ".claude/settings.json").write_text("{}")
    assert repair_repo(tmp_path)[0].repaired
    assert all(status.status is Drift.OK for status in verify_repo(tmp_path))


def test_disabled_hooks_are_not_reported_as_missing(tmp_path):
    from aec.lib.hooks.drift import verify_repo
    item = tmp_path / ".claude/skills/example"
    item.parent.mkdir(parents=True)
    item_at(item)
    set_answers({"install.directory.reports": "docs/reports", "install.hooks.enable.skill.example": False})
    install(tmp_path, item)
    assert verify_repo(tmp_path) == []


def test_undeclared_directory_token_fails_before_install(tmp_path):
    item = item_at(tmp_path / "item")
    hooks = json.loads((item / "hooks.json").read_text())
    hooks["hooks"][0]["command"] = "test -d {directory:typo}"
    (item / "hooks.json").write_text(json.dumps(hooks))
    with pytest.raises(ValueError, match="undeclared directory: typo"):
        install(tmp_path, item, assume_yes=True)
    assert not (tmp_path / "docs/reports").exists()


@pytest.mark.parametrize("same_tree", [False, True])
def test_upgrade_setup_failure_stays_retryable(tmp_path, same_tree):
    import shutil
    from aec.commands.upgrade import _upgrade_scope
    from aec.lib.manifest_v2 import load_manifest, record_install, get_installed
    source = tmp_path / "catalog"
    source.mkdir()
    item = item_at(source / "example")
    (item / "SKILL.md").write_text("---\nname: example\nversion: 1.0.0\ndescription: example\n---\n")
    repo = tmp_path / "project"
    destination = repo / ".claude/skills/example"
    destination.parent.mkdir(parents=True)
    shutil.copytree(item, destination)
    if not same_tree:
        (destination / "SKILL.md").write_text("---\nname: example\nversion: 0.9.0\ndescription: example\n---\n")
    from aec.lib.skills_manifest import hash_skill_directory
    manifest = load_manifest(tmp_path / "manifest.json")
    record_install(manifest, str(repo), "skills", "example", "0.9.0", hash_skill_directory(destination))
    # Identical installed/source trees exercise adoption as well as failed-setup retry.
    with pytest.raises(PromptUnanswered):
        _upgrade_scope(manifest, str(repo), {"skills": source}, yes=False, dry_run=False)
    assert get_installed(manifest, str(repo), "skills")["example"]["version"] == "0.9.0"
    set_answers({"install.directory.reports": "quality/reports", "install.hooks.enable.skill.example": True})
    assert _upgrade_scope(manifest, str(repo), {"skills": source}, yes=False, dry_run=False)
    assert get_installed(manifest, str(repo), "skills")["example"]["version"] == "1.0.0"
    assert (repo / "quality/reports").is_dir()
    assert load_state(repo, "skill", "example").hooks_installed


def test_real_fresh_playwright_pipeline_copies_only_hook_scripts(tmp_path):
    import shutil
    from aec.commands.install_cmd import _post_install_playwright_pipeline
    from aec.lib.scope import Scope
    repo = tmp_path / "project"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    scope = Scope(is_global=False, repo_path=repo)
    source = Path(__file__).resolve().parents[1] / ".claude/skills/playwright-test-generator"
    shutil.copytree(source, scope.skills_dir / source.name,
                    ignore=shutil.ignore_patterns("node_modules", ".git"))
    _post_install_playwright_pipeline(source.name, scope, yes=True)
    assert (repo / "docs/verification").is_dir()
    assert (repo / "scripts/verification-playwright/hooks/pre-commit.sh").is_file()
    assert not (repo / "scripts/verification-playwright/hooks/__tests__").exists()


@pytest.mark.parametrize("enabled", [False, True])
def test_declarative_apply_honors_hook_opt_out(tmp_path, enabled):
    from aec.lib.apply_core import DesiredItem, plan_apply, execute_apply
    from aec.lib.manifest_v2 import load_manifest
    source = tmp_path / "catalog"
    source.mkdir()
    item_at(source / "example")
    repo = tmp_path / "project"
    manifest_path = tmp_path / "manifest.json"
    available = {"skills": {"example": {"version": "1.0.0", "path": "example"}}}
    plan = plan_apply([DesiredItem("skill", "example", str(repo))],
                      manifest=load_manifest(manifest_path), available_by_type=available)
    result = execute_apply(plan, source_dirs={"skills": source}, available_by_type=available,
                           manifest_path=manifest_path, install_hooks=enabled)
    assert not result.errors and len(result.applied) == 1
    assert bool(load_state(repo, "skill", "example").hooks_installed) is enabled


def test_declarative_apply_reports_failure_and_continues(tmp_path):
    from aec.lib.apply_core import DesiredItem, plan_apply, execute_apply
    from aec.lib.manifest_v2 import load_manifest, get_installed
    source = tmp_path / "catalog"
    source.mkdir()
    broken = item_at(source / "broken")
    (broken / "hooks.json").write_text('{"version":"1.0.0","hooks":[{}]}')
    item_at(source / "healthy")
    repo = tmp_path / "project"
    manifest_path = tmp_path / "manifest.json"
    available = {"skills": {name: {"version": "1.0.0", "path": name} for name in ("broken", "healthy")}}
    plan = plan_apply([DesiredItem("skill", name, str(repo)) for name in ("broken", "healthy")],
                      manifest=load_manifest(manifest_path), available_by_type=available)
    result = execute_apply(plan, source_dirs={"skills": source}, available_by_type=available,
                           manifest_path=manifest_path)
    assert len(result.errors) == 1 and result.errors[0][0].item.name == "broken"
    assert [entry.item.name for entry in result.applied] == ["healthy"]
    assert "broken" not in get_installed(load_manifest(manifest_path), str(repo), "skills")


def test_custom_directory_browser_and_api_readers(tmp_path):
    import sys
    skills = Path(__file__).resolve().parents[1] / ".claude/skills"
    custom = tmp_path / "quality docs/checks"
    (custom / "pages").mkdir(parents=True)
    (custom / "pages/home.md").write_text("# Home")
    (tmp_path / ".aec").mkdir()
    (tmp_path / ".aec/directories.json").write_text(json.dumps({"verification": "quality docs/checks"}))
    for reader in ("browser-verification", "playwright-test-runner"):
        subprocess.run(["bash", str(skills / reader / "scripts/preflight.sh"), "--root", str(tmp_path)], check=True)
    (custom / "access-manifest.json").write_text(json.dumps({"entries": [{"surface": "rest", "id": "GET /health", "visibility": "public"}]}))
    (custom / "principals.json").write_text(json.dumps({"principals": {"anonymous": {}}}))
    result = subprocess.run([sys.executable, str(skills / "api-verification/scripts/matrix.py"), "plan"], cwd=tmp_path, check=True, capture_output=True, text=True)
    assert json.loads(result.stdout)[0]["id"] == "GET /health"


@pytest.mark.parametrize("existing_dependency", [False, True])
@pytest.mark.parametrize("broken_hooks", [False, True])
def test_parent_upgrade_configures_dependency_before_recording(tmp_path, existing_dependency, broken_hooks):
    import shutil
    from aec.commands.upgrade import _upgrade_scope
    from aec.lib.manifest_v2 import load_manifest, record_install, get_installed
    from aec.lib.skills_manifest import hash_skill_directory

    source = tmp_path / "catalog"
    source.mkdir()
    dependency = item_at(source / "example")
    (dependency / "SKILL.md").write_text("---\nname: example\nversion: 1.0.0\ndescription: example\n---\n")
    valid_hooks = (dependency / "hooks.json").read_text()
    parent = source / "parent"
    parent.mkdir()
    (parent / "SKILL.md").write_text(
        '---\nname: parent\nversion: 2.0.0\ndescription: parent\n'
        'dependencies:\n  skills:\n    - name: example\n      min_version: "1.0.0"\n      reason: "Reports"\n---\n')
    repo = tmp_path / "project"
    installed = repo / ".claude/skills"
    old_parent = installed / "parent"
    old_parent.mkdir(parents=True)
    (old_parent / "SKILL.md").write_text("---\nname: parent\nversion: 1.0.0\ndescription: parent\n---\n")
    manifest = load_manifest(tmp_path / "manifest.json")
    record_install(manifest, str(repo), "skills", "parent", "1.0.0", hash_skill_directory(old_parent))
    if existing_dependency:
        old_dep = installed / "example"
        shutil.copytree(dependency, old_dep)
        (old_dep / "SKILL.md").write_text("---\nname: example\nversion: 0.9.0\ndescription: example\n---\n")
        (old_dep / "hooks.json").write_text(json.dumps({"version": "0.9.0", "hooks": [
            {"id": "report", "event": "on_file_edit", "command": "echo old-hook", "description": "old"}]}))
        install(repo, old_dep, assume_yes=True)
        record_install(manifest, str(repo), "skills", "example", "0.9.0", hash_skill_directory(old_dep))
    if broken_hooks:
        (dependency / "hooks.json").write_text('{"version":"1.0.0","hooks":[{}]}')
        with pytest.raises(ValueError):
            _upgrade_scope(manifest, str(repo), {"skills": source}, yes=True, dry_run=False)
        recorded = get_installed(manifest, str(repo), "skills")
        assert recorded["parent"]["version"] == "1.0.0"
        assert recorded.get("example", {}).get("version") == ("0.9.0" if existing_dependency else None)
        (dependency / "hooks.json").write_text(valid_hooks)
    assert _upgrade_scope(manifest, str(repo), {"skills": source}, yes=True, dry_run=False)
    assert get_installed(manifest, str(repo), "skills")["example"]["version"] == "1.0.0"
    state = load_state(repo, "skill", "example")
    assert state.item_version == "1.0.0" and state.hooks_installed
    assert (repo / "docs/reports").is_dir()
    settings = (repo / ".claude/settings.json").read_text()
    assert "old-hook" not in settings
    command = json.loads(settings)["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
    subprocess.run(["sh", "-c", command], cwd=repo, check=True)


@pytest.mark.parametrize("reader", ["browser-verification", "playwright-test-runner"])
def test_preflight_reports_missing_python(tmp_path, reader):
    import os
    import shutil
    script = Path(__file__).resolve().parents[1] / ".claude/skills" / reader / "scripts/preflight.sh"
    empty_path = tmp_path / "bin"
    empty_path.mkdir()
    result = subprocess.run([shutil.which("bash"), str(script), "--root", str(tmp_path)],
                            env={**os.environ, "PATH": str(empty_path)}, capture_output=True, text=True)
    assert result.returncode == 1
    assert "requires Python 3" in result.stderr and "python3 on PATH" in result.stderr
    assert "command not found" not in result.stderr


def test_upgrade_persists_earlier_success_when_later_setup_is_unanswered(tmp_path):
    """Run real command code in an isolated catalog/home, without patching owners."""
    import os
    import shutil
    import sys
    from datetime import datetime, timezone
    from aec.lib.manifest_v2 import load_manifest, record_install, save_manifest, get_installed
    from aec.lib.skills_manifest import hash_skill_directory

    catalog = tmp_path / "catalog"
    catalog.mkdir()
    source_root = Path(__file__).resolve().parents[1]
    shutil.copytree(source_root / "aec", catalog / "aec", ignore=shutil.ignore_patterns("__pycache__"))
    (catalog / ".agent-rules").mkdir()
    sources = catalog / ".claude/skills"
    sources.mkdir(parents=True)
    repo = tmp_path / "project"
    home = tmp_path / "home"
    config = home / ".agents-environment-config"
    config.mkdir(parents=True)
    manifest_path = config / "installed-manifest.json"
    manifest = load_manifest(manifest_path)
    for name in ("alpha", "beta"):
        source = item_at(sources / name)
        data = json.loads((source / "hooks.json").read_text())
        data["directories"] = {name: f"docs/{name}"}
        data["hooks"][0]["command"] = "test -d {directory:" + name + "}"
        data["hooks"][0]["when"] = {"repo_has": [f"docs/{name}"]}
        (source / "hooks.json").write_text(json.dumps(data))
        (source / "SKILL.md").write_text(f"---\nname: {name}\nversion: 1.0.0\ndescription: test\n---\n")
        installed = repo / ".claude/skills" / name
        installed.mkdir(parents=True)
        (installed / "SKILL.md").write_text(f"---\nname: {name}\nversion: 0.9.0\ndescription: test\n---\n")
        record_install(manifest, str(repo), "skills", name, "0.9.0", hash_skill_directory(installed))
    manifest["lastUpdateCheck"] = datetime.now(timezone.utc).isoformat()
    save_manifest(manifest, manifest_path)
    (config / "setup-repo-locations.txt").write_text("2026-01-01|1.0.0|" + str(repo) + "\n")
    script = '''from aec.lib.prompts import set_answers
from aec.commands.upgrade import run_upgrade
set_answers({"install.directory.alpha":"docs/alpha", "install.hooks.enable.skill.alpha":True})
run_upgrade()
'''
    result = subprocess.run([sys.executable, "-c", script], cwd=repo,
                            env={**os.environ, "HOME": str(home), "USERPROFILE": str(home),
                                 "PYTHONPATH": str(catalog), "AEC_NONINTERACTIVE": "1"},
                            capture_output=True, text=True)
    assert result.returncode != 0 and "install.directory.beta" in result.stderr
    recorded = get_installed(load_manifest(manifest_path), str(repo), "skills")
    assert recorded["alpha"]["version"] == "1.0.0"
    assert recorded["beta"]["version"] == "0.9.0"
    assert load_state(repo, "skill", "alpha").item_version == "1.0.0"
    assert (repo / "docs/alpha").is_dir()
    assert not (repo / "docs/beta").exists()

    # Retry supplies only the unfinished item's answers. The completed item
    # must retain its recorded installation while beta finishes setup.
    alpha_record = recorded["alpha"].copy()
    retry_script = script.replace(
        '"install.directory.alpha":"docs/alpha", "install.hooks.enable.skill.alpha":True',
        '"install.directory.beta":"docs/beta", "install.hooks.enable.skill.beta":True',
    )
    retry = subprocess.run([sys.executable, "-c", retry_script], cwd=repo,
                           env={**os.environ, "HOME": str(home), "USERPROFILE": str(home),
                                "PYTHONPATH": str(catalog), "AEC_NONINTERACTIVE": "1"},
                           capture_output=True, text=True)
    assert retry.returncode == 0, retry.stdout + retry.stderr
    recorded = get_installed(load_manifest(manifest_path), str(repo), "skills")
    assert recorded["alpha"] == alpha_record
    assert recorded["beta"]["version"] == "1.0.0"
    assert load_state(repo, "skill", "beta").item_version == "1.0.0"
    assert (repo / "docs/beta").is_dir()


@pytest.mark.parametrize("second_name", ["first", "second"])
def test_shared_directory_change_rejected_without_mutating_existing_hooks(tmp_path, second_name):
    from aec.lib.hooks.drift import verify_repo, Drift
    sources = tmp_path / ".claude/skills"
    sources.mkdir(parents=True)
    first = item_at(sources / "first")
    second = first if second_name == "first" else item_at(sources / second_name)
    install(tmp_path, first, name="first", assume_yes=True)
    config = tmp_path / ".aec/directories.json"
    settings = tmp_path / ".claude/settings.json"
    before = (config.read_bytes(), settings.read_bytes(), load_state(tmp_path, "skill", "first"))
    set_answers({"install.directory.reports": "new/reports"})
    with pytest.raises(ValueError, match="Reuse 'docs/reports' or omit"):
        install(tmp_path, second, name=second_name, assume_yes=True)
    assert (config.read_bytes(), settings.read_bytes(), load_state(tmp_path, "skill", "first")) == before
    assert not (tmp_path / "new/reports").exists()
    assert all(result.status is Drift.OK for result in verify_repo(tmp_path))
    # Retrying with the saved choice installs both consumers consistently.
    clear_answers()
    install(tmp_path, second, name=second_name, assume_yes=True)
    hooks = json.loads(settings.read_text())["hooks"]["PostToolUse"]
    for entry in hooks:
        for hook in entry["hooks"]:
            subprocess.run(["sh", "-c", hook["command"]], cwd=tmp_path, check=True)
    assert json.loads(config.read_text())["reports"] == "docs/reports"
    results = verify_repo(tmp_path)
    assert len(results) == (1 if second_name == "first" else 2)
    assert all(result.status is Drift.OK for result in results)


def test_catalog_refresh_accepts_new_directory_defaults_with_yes(tmp_path):
    from aec.lib import catalog_hooks
    from aec.lib.hooks.state import save_state
    source = tmp_path / ".claude/skills/example"
    source.parent.mkdir(parents=True)
    item_at(source)
    (source / "SKILL.md").write_text("---\nname: example\nversion: 1.0.0\n---\n")
    state = load_state(tmp_path, "skill", "example")
    state.item_version = "0.9.0"
    state.hooks_enabled = True
    save_state(tmp_path, state)
    assert catalog_hooks.refresh(tmp_path, assume_yes=True) == ["example: 0.9.0 -> 1.0.0"]
    assert (tmp_path / "docs/reports").is_dir()
    assert load_state(tmp_path, "skill", "example").hooks_installed


@pytest.mark.parametrize("framework", ["raw", "custom", "husky"])
def test_pipeline_opt_out_removes_legacy_blocks_before_copy_prompt(tmp_path, framework):
    from aec.commands.install_cmd import _post_install_playwright_pipeline
    from aec.lib.hooks.git_hooks_path import resolve_hooks_dir
    from aec.lib.scope import Scope
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    if framework == "custom":
        subprocess.run(["git", "-C", str(tmp_path), "config", "core.hooksPath", ".custom-hooks"], check=True)
    directory = tmp_path / ".husky" if framework == "husky" else resolve_hooks_dir(tmp_path).hooks_dir
    directory.mkdir(parents=True, exist_ok=True)
    for name in ("pre-commit", "pre-push"):
        (directory / name).write_text("#!/usr/bin/env bash\necho user-hook\n")
    scope = Scope(False, tmp_path)
    scope.skills_dir.mkdir(parents=True)
    source = item_at(scope.skills_dir / "playwright-test-generator")
    (source / "scripts").mkdir()
    templates = source / "templates/hooks"
    templates.mkdir(parents=True)
    for name in ("pre-commit", "pre-push"):
        (templates / (name + ".sh")).write_text("echo pipeline-hook\n")
    install(tmp_path, source, name="playwright-test-generator", assume_yes=True)
    _post_install_playwright_pipeline("playwright-test-generator", scope, yes=True)
    for name in ("pre-commit", "pre-push"):
        result = subprocess.run(["bash", str(directory / name)], cwd=tmp_path, capture_output=True, text=True)
        assert result.returncode == 0
        assert result.stdout.splitlines() == ["user-hook", "pipeline-hook"]
    set_answers({"install.hooks.enable.skill.playwright-test-generator": False})
    install(tmp_path, source, name="playwright-test-generator", assume_yes=True)
    for name in ("pre-commit", "pre-push"):
        assert "verification-playwright" not in (directory / name).read_text()
    # Opt-out must be applied even if pipeline copying is declined afterwards.
    set_answers({"install.directory.verification": "docs/verification",
                 "install.verification_pipeline.copy_scripts.playwright-test-generator": False})
    _post_install_playwright_pipeline("playwright-test-generator", Scope(False, tmp_path))
    for name in ("pre-commit", "pre-push"):
        text = (directory / name).read_text()
        assert "verification-playwright" not in text
        assert "echo user-hook" in text
        result = subprocess.run(["bash", str(directory / name)], cwd=tmp_path, capture_output=True, text=True)
        assert result.returncode == 0 and result.stdout.strip() == "user-hook"
