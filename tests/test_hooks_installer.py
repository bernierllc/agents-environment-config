"""Tests for aec.lib.hooks.installer end-to-end install/remove."""

import json
import os
from pathlib import Path

import pytest


def _write_item(item_dir: Path, *, hooks: list) -> None:
    item_dir.mkdir(parents=True, exist_ok=True)
    (item_dir / "hooks.json").write_text(json.dumps({
        "$schema": "x", "version": "1.0.0", "hooks": hooks,
    }))


class TestInstallItemHooksClaude:
    def test_installs_generic_claude_hook_end_to_end(self, tmp_path):
        from aec.lib.hooks.installer import install_item_hooks
        item_dir = tmp_path / "item"
        _write_item(item_dir, hooks=[{
            "id": "lint", "event": "on_file_edit",
            "command": "echo hi", "description": "lint",
        }])
        repo_root = tmp_path / "repo"
        repo_root.mkdir()

        install_item_hooks(
            item_type="skill", item_key="demo", item_version="1.0.0",
            item_dir=item_dir, repo_root=repo_root, agents=["claude"],
        )

        settings = json.loads((repo_root / ".claude/settings.json").read_text())
        assert settings["hooks"]["PostToolUse"][0]["matcher"] == "Edit|Write|MultiEdit"
        assert settings["hooks"]["PostToolUse"][0]["hooks"][0]["command"] == "echo hi # aec:skill.demo"

        state_path = repo_root / ".aec/installed-hooks/skill.demo.json"
        state = json.loads(state_path.read_text())
        assert state["item_version"] == "1.0.0"
        assert state["agents_targeted"] == ["claude"]
        assert len(state["hooks_installed"]) == 1
        assert state["hooks_installed"][0]["hook_id"] == "lint"
        assert state["hooks_installed"][0]["agent"] == "claude"


class TestInstallSkipsBlockedAgentDir:
    def test_stray_cursor_file_skips_cursor_but_installs_others(self, tmp_path):
        # Regression: a hand-written `.cursor` *file* (not the dir Cursor uses)
        # must not crash the whole hooks install or get clobbered; cursor is
        # skipped, claude still wired.
        from aec.lib.hooks.installer import install_item_hooks
        item_dir = tmp_path / "item"
        _write_item(item_dir, hooks=[{
            "id": "lint", "event": "on_file_edit",
            "command": "echo hi", "description": "lint",
        }])
        repo_root = tmp_path / "repo"
        repo_root.mkdir()
        (repo_root / ".cursor").write_text('{"formatOnSave": true}')

        install_item_hooks(
            item_type="skill", item_key="demo", item_version="1.0.0",
            item_dir=item_dir, repo_root=repo_root, agents=["claude", "cursor"],
        )

        # user's stray file is untouched, claude hooks landed
        assert (repo_root / ".cursor").read_text() == '{"formatOnSave": true}'
        assert (repo_root / ".claude/settings.json").exists()
        state = json.loads(
            (repo_root / ".aec/installed-hooks/skill.demo.json").read_text()
        )
        assert [s["agent"] for s in state["hooks_skipped"]] == ["cursor"]
        assert {h["agent"] for h in state["hooks_installed"]} == {"claude"}


class TestInstallIdempotent:
    def test_install_twice_no_duplicates(self, tmp_path):
        from aec.lib.hooks.installer import install_item_hooks
        item_dir = tmp_path / "item"
        _write_item(item_dir, hooks=[{
            "id": "h1", "event": "on_file_edit",
            "command": "echo hi", "description": "d",
        }])
        repo_root = tmp_path / "repo"
        repo_root.mkdir()
        kwargs = dict(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root, agents=["claude"],
        )
        install_item_hooks(**kwargs)
        install_item_hooks(**kwargs)
        settings = json.loads((repo_root / ".claude/settings.json").read_text())
        assert len(settings["hooks"]["PostToolUse"]) == 1


class TestRemoveItemHooks:
    def test_remove_cleans_settings_and_state(self, tmp_path):
        from aec.lib.hooks.installer import install_item_hooks, remove_item_hooks
        item_dir = tmp_path / "item"
        _write_item(item_dir, hooks=[{
            "id": "h1", "event": "on_file_edit",
            "command": "echo hi", "description": "d",
        }])
        repo_root = tmp_path / "repo"
        repo_root.mkdir()
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root, agents=["claude"],
        )
        remove_item_hooks(item_type="skill", item_key="demo", repo_root=repo_root)
        settings = json.loads((repo_root / ".claude/settings.json").read_text())
        assert settings.get("hooks", {}).get("PostToolUse", []) == []
        assert not (repo_root / ".aec/installed-hooks/skill.demo.json").exists()


class TestWhenPartitioning:
    def test_when_miss_records_skip_not_install(self, tmp_path):
        from aec.lib.hooks.installer import install_item_hooks
        item_dir = tmp_path / "item"
        _write_item(item_dir, hooks=[{
            "id": "lint", "event": "on_file_edit",
            "command": "echo hi", "description": "d",
            "when": {"repo_has_any": ["pyproject.toml"]},
        }])
        repo_root = tmp_path / "repo"
        repo_root.mkdir()
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root, agents=["claude"],
        )
        settings_path = repo_root / ".claude/settings.json"
        if settings_path.exists():
            settings = json.loads(settings_path.read_text())
            assert not settings.get("hooks", {}).get("PostToolUse")
        state = json.loads(
            (repo_root / ".aec/installed-hooks/skill.demo.json").read_text()
        )
        assert state["hooks_installed"] == []
        assert len(state["hooks_skipped"]) == 1
        assert state["hooks_skipped"][0]["hook_id"] == "lint"
        assert "pyproject.toml" in state["hooks_skipped"][0]["reason"]

    def test_custom_check_without_consent_raises(self, tmp_path):
        import pytest
        from aec.lib.hooks.installer import install_item_hooks
        item_dir = tmp_path / "item"
        _write_item(item_dir, hooks=[{
            "id": "lint", "event": "on_file_edit",
            "command": "echo hi", "description": "d",
            "when": {"custom_check": "true"},
        }])
        repo_root = tmp_path / "repo"
        repo_root.mkdir()
        with pytest.raises(PermissionError):
            install_item_hooks(
                item_dir=item_dir, item_type="skill", item_key="demo",
                item_version="1.0.0", repo_root=repo_root, agents=["claude"],
                allow_custom_check=False,
            )

    def test_custom_check_with_consent_succeeds(self, tmp_path):
        from aec.lib.hooks.installer import install_item_hooks
        item_dir = tmp_path / "item"
        _write_item(item_dir, hooks=[{
            "id": "lint", "event": "on_file_edit",
            "command": "echo hi", "description": "d",
            "when": {"custom_check": "true"},
        }])
        repo_root = tmp_path / "repo"
        repo_root.mkdir()
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root, agents=["claude"],
            allow_custom_check=True,
        )
        state = json.loads(
            (repo_root / ".aec/installed-hooks/skill.demo.json").read_text()
        )
        assert state["allow_custom_check"] is True
        assert len(state["hooks_installed"]) == 1


class TestResolveScriptCommands:
    def test_script_exists_resolves_to_absolute_path(self, tmp_path):
        from aec.lib.hooks.installer import install_item_hooks
        item_dir = tmp_path / "item"
        (item_dir / "scripts").mkdir(parents=True)
        script = item_dir / "scripts" / "check.sh"
        script.write_text("#!/bin/sh\necho ok\n")
        script.chmod(0o755)
        (item_dir / "hooks.json").write_text(json.dumps({
            "$schema": "x", "version": "1.0.0", "hooks": [{
                "id": "lint", "event": "on_file_edit",
                "command": "aec run-script skill:demo check.sh --flag",
                "description": "d",
            }],
        }))
        repo_root = tmp_path / "repo"
        repo_root.mkdir()
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root, agents=["claude"],
        )
        settings = json.loads((repo_root / ".claude/settings.json").read_text())
        cmd = settings["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
        assert str(script) in cmd
        assert cmd.endswith("--flag # aec:skill.demo")
        assert "aec run-script" not in cmd

    def test_non_executable_script_runs_through_its_interpreter(self, tmp_path):
        """A 0644 script must run in every checkout, not just this one.

        Git tracks +x itself, so a chmod at install time is an unstaged mode
        change a clone never sees. The rendered command names the shebang's
        interpreter instead, and install leaves the mode alone.
        """
        import subprocess
        from aec.lib.hooks.installer import install_item_hooks
        item_dir = tmp_path / "item"
        (item_dir / "scripts").mkdir(parents=True)
        script = item_dir / "scripts" / "check.sh"
        script.write_text("#!/bin/sh\necho ok\n")
        script.chmod(0o644)
        (item_dir / "hooks.json").write_text(json.dumps({
            "$schema": "x", "version": "1.0.0", "hooks": [{
                "id": "lint", "event": "on_file_edit",
                "command": "aec run-script skill:demo check.sh",
                "description": "d",
            }],
        }))
        repo_root = tmp_path / "repo"
        repo_root.mkdir()
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root, agents=["claude"],
        )
        assert not os.access(script, os.X_OK), "install must not chmod"
        settings = json.loads((repo_root / ".claude/settings.json").read_text())
        cmd = settings["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
        assert cmd.startswith("/bin/sh ")
        out = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True)
        assert (out.returncode, out.stdout) == (0, "ok\n")

    def test_interpreter_comes_from_shebang_or_defaults_to_sh(self, tmp_path):
        from aec.lib.hooks.installer import interpreter_for
        cases = {
            "#!/usr/bin/env python3\n": ["/usr/bin/env", "python3"],
            "#!/bin/bash -e\n": ["/bin/bash", "-e"],
            "#!/usr/bin/env -S FOO=\"a b\" sh\r\n":
                ["/usr/bin/env", '-S FOO="a b" sh'],
            "echo no shebang\n": ["sh"],
            "": ["sh"],
        }
        for body, expected in cases.items():
            script = tmp_path / "s"
            script.write_text(body)
            assert interpreter_for(script) == expected, body

    def test_git_hook_runs_a_non_executable_script(self, tmp_path):
        """The #67 repro: a 0644 script behind a git hook must still run."""
        import subprocess
        from aec.lib.hooks.installer import install_item_hooks
        repo_root = tmp_path / "repo"
        subprocess.run(["git", "init", "-q", str(repo_root)], check=True)
        item_dir = repo_root / ".claude" / "skills" / "demo"
        (item_dir / "scripts").mkdir(parents=True)
        script = item_dir / "scripts" / "check.py"
        script.write_text("#!/usr/bin/env python3\nprint('ran')\n")
        script.chmod(0o644)
        (item_dir / "hooks.json").write_text(json.dumps({
            "$schema": "x", "version": "1.0.0", "hooks": [{
                "id": "lint", "event": "pre_commit",
                "command": "aec run-script skill:demo check.py",
                "description": "d",
            }],
        }))
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root, agents=["git"],
        )
        out = subprocess.run(
            [str(repo_root / ".git/hooks/pre-commit")],
            cwd=repo_root, capture_output=True, text=True,
        )
        assert (out.returncode, out.stdout) == (0, "ran\n"), out.stderr

    def test_missing_script_raises(self, tmp_path):
        import pytest
        from aec.lib.hooks.installer import install_item_hooks
        item_dir = tmp_path / "item"
        item_dir.mkdir()
        (item_dir / "hooks.json").write_text(json.dumps({
            "$schema": "x", "version": "1.0.0", "hooks": [{
                "id": "lint", "event": "on_file_edit",
                "command": "aec run-script skill:demo missing.sh",
                "description": "d",
            }],
        }))
        repo_root = tmp_path / "repo"
        repo_root.mkdir()
        with pytest.raises(FileNotFoundError):
            install_item_hooks(
                item_dir=item_dir, item_type="skill", item_key="demo",
                item_version="1.0.0", repo_root=repo_root, agents=["claude"],
            )


class TestInstallGitTarget:
    def test_install_pre_commit_writes_delimited_block(self, tmp_path):
        from aec.lib.hooks.installer import install_item_hooks
        repo_root = tmp_path / "repo"
        (repo_root / ".git/hooks").mkdir(parents=True)
        item_dir = tmp_path / "item"
        _write_item(item_dir, hooks=[{
            "id": "lint", "event": "pre_commit",
            "command": "echo linting", "description": "d",
        }])
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root, agents=["git"],
        )
        content = (repo_root / ".git/hooks/pre-commit").read_text()
        assert "# >>> AEC:BEGIN item=skill:demo hook_id=lint" in content
        assert "# <<< AEC:END" in content
        assert "echo linting" in content
        state_path = repo_root / ".aec/installed-hooks/skill.demo.json"
        state = json.loads(state_path.read_text())
        assert state["hooks_installed"][0]["agent"] == "git"
        assert state["hooks_installed"][0]["hook_id"] == "lint"

    def test_reinstall_produces_byte_identical_file(self, tmp_path):
        from aec.lib.hooks.installer import install_item_hooks
        repo_root = tmp_path / "repo"
        (repo_root / ".git/hooks").mkdir(parents=True)
        item_dir = tmp_path / "item"
        _write_item(item_dir, hooks=[{
            "id": "lint", "event": "pre_commit",
            "command": "echo linting", "description": "d",
        }])
        kwargs = dict(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root, agents=["git"],
        )
        install_item_hooks(**kwargs)
        first = (repo_root / ".git/hooks/pre-commit").read_text()
        install_item_hooks(**kwargs)
        assert (repo_root / ".git/hooks/pre-commit").read_text() == first

    def test_remove_git_strips_block(self, tmp_path):
        from aec.lib.hooks.installer import install_item_hooks, remove_item_hooks
        repo_root = tmp_path / "repo"
        (repo_root / ".git/hooks").mkdir(parents=True)
        item_dir = tmp_path / "item"
        _write_item(item_dir, hooks=[{
            "id": "lint", "event": "pre_commit",
            "command": "echo linting", "description": "d",
        }])
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root, agents=["git"],
        )
        remove_item_hooks(item_type="skill", item_key="demo", repo_root=repo_root)
        content = (repo_root / ".git/hooks/pre-commit").read_text()
        assert "AEC:BEGIN" not in content
        assert "echo linting" not in content


class TestInstallGeminiAndCursor:
    def test_install_all_three_targets(self, tmp_path):
        from aec.lib.hooks.installer import install_item_hooks
        repo_root = tmp_path / "repo"
        repo_root.mkdir()
        item_dir = tmp_path / "item"
        _write_item(item_dir, hooks=[{
            "id": "h1", "event": "on_file_edit",
            "command": "echo hi", "description": "d",
        }])
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root,
            agents=["claude", "gemini", "cursor"],
        )
        assert (repo_root / ".claude/settings.json").exists()
        assert (repo_root / ".gemini/settings.json").exists()
        assert (repo_root / ".cursor/hooks.json").exists()
        gemini = json.loads((repo_root / ".gemini/settings.json").read_text())
        assert "hooks" in gemini
        cursor = json.loads((repo_root / ".cursor/hooks.json").read_text())
        assert cursor["hooks"]["afterFileEdit"][0]["command"] == "echo hi # aec:skill.demo"


class TestInstallGitHusky:
    def _init_repo(self, repo_root: Path):
        import subprocess
        repo_root.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", str(repo_root)], check=True)

    def test_install_targets_husky_dir_with_v8_bootstrap(self, tmp_path):
        import subprocess
        from aec.lib.hooks.installer import install_item_hooks
        repo_root = tmp_path / "repo"
        self._init_repo(repo_root)
        (repo_root / ".husky" / "_").mkdir(parents=True)
        (repo_root / ".husky" / "_" / "husky.sh").write_text("#!/bin/sh\n")
        subprocess.run(["git", "-C", str(repo_root), "config",
                        "core.hooksPath", ".husky"], check=True)
        item_dir = tmp_path / "item"
        _write_item(item_dir, hooks=[{
            "id": "lint", "event": "pre_commit",
            "command": "echo linting", "description": "d",
        }])
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root, agents=["git"],
        )
        assert not (repo_root / ".git/hooks/pre-commit").exists()
        content = (repo_root / ".husky" / "pre-commit").read_text()
        assert '. "$(dirname -- "$0")/_/husky.sh"' in content
        assert "# >>> AEC:BEGIN item=skill:demo hook_id=lint" in content
        assert "echo linting" in content

    def test_install_targets_husky_dir_v9_no_bootstrap(self, tmp_path):
        import subprocess
        from aec.lib.hooks.installer import install_item_hooks
        repo_root = tmp_path / "repo"
        self._init_repo(repo_root)
        (repo_root / ".husky" / "_").mkdir(parents=True)
        (repo_root / ".husky" / "_" / "pre-commit").write_text("#!/usr/bin/env sh\n")
        subprocess.run(["git", "-C", str(repo_root), "config",
                        "core.hooksPath", ".husky/_"], check=True)
        item_dir = tmp_path / "item"
        _write_item(item_dir, hooks=[{
            "id": "lint", "event": "pre_commit",
            "command": "echo linting", "description": "d",
        }])
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root, agents=["git"],
        )
        content = (repo_root / ".husky" / "pre-commit").read_text()
        assert "husky.sh" not in content
        assert "echo linting" in content

    def test_remove_husky_strips_block_in_correct_dir(self, tmp_path):
        import subprocess
        from aec.lib.hooks.installer import install_item_hooks, remove_item_hooks
        repo_root = tmp_path / "repo"
        self._init_repo(repo_root)
        (repo_root / ".husky" / "_").mkdir(parents=True)
        (repo_root / ".husky" / "_" / "husky.sh").write_text("#!/bin/sh\n")
        subprocess.run(["git", "-C", str(repo_root), "config",
                        "core.hooksPath", ".husky"], check=True)
        item_dir = tmp_path / "item"
        _write_item(item_dir, hooks=[{
            "id": "lint", "event": "pre_commit",
            "command": "echo linting", "description": "d",
        }])
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root, agents=["git"],
        )
        remove_item_hooks(item_type="skill", item_key="demo", repo_root=repo_root)
        content = (repo_root / ".husky" / "pre-commit").read_text()
        assert "AEC:BEGIN" not in content
        assert "echo linting" not in content


class TestReinstallReplacesChangedHooks:
    """A changed hook command must replace its predecessor, not stack on it.

    The merge functions dedupe on an exact content fingerprint, so before
    install started retracting the previously-recorded payloads, every bump
    that altered a command (a version string in an argument, for instance)
    left the stale entry in settings.json still firing alongside the new one.
    """

    def _write_item(self, item_dir, version, arg):
        item_dir.mkdir(parents=True, exist_ok=True)
        (item_dir / "hooks.json").write_text(json.dumps({
            "$schema": "x", "version": version, "hooks": [{
                "id": "scan", "event": "on_file_edit",
                "command": f"echo {arg}",
                "description": "d",
                "match": "**/*.md",
            }],
        }))

    def test_second_install_replaces_first(self, tmp_path):
        from aec.lib.hooks.installer import install_item_hooks
        item_dir = tmp_path / "item"
        repo_root = tmp_path / "repo"
        repo_root.mkdir()

        self._write_item(item_dir, "1.0.0", "v1")
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root, agents=["claude"],
        )
        self._write_item(item_dir, "1.1.0", "v2")
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.1.0", repo_root=repo_root, agents=["claude"],
        )

        settings = json.loads((repo_root / ".claude/settings.json").read_text())
        commands = [
            hook["command"]
            for entry in settings["hooks"]["PostToolUse"]
            for hook in entry["hooks"]
        ]
        assert commands == ["echo v2 # aec:skill.demo"]


class TestRepoLocalScriptRendering:
    """A repo-local script must not be pinned to this machine's absolute path.

    Claude Code exports $CLAUDE_PROJECT_DIR, so settings.json can address the
    script portably — the same file then works in a clone, a worktree, or on a
    teammate's checkout. Git hooks run with cwd at the repo root, so a plain
    relative path is enough there. Gemini documents $GEMINI_PROJECT_DIR and
    Cursor runs project hooks from the project root, so both render portably too.
    """

    @staticmethod
    def _install(repo_root, agents):
        from aec.lib.hooks.installer import install_item_hooks
        item_dir = repo_root / ".claude" / "skills" / "demo"
        (item_dir / "scripts").mkdir(parents=True)
        script = item_dir / "scripts" / "check.sh"
        script.write_text("#!/bin/sh\necho ok\n")
        script.chmod(0o755)
        (item_dir / "hooks.json").write_text(json.dumps({
            "$schema": "x", "version": "1.0.0", "hooks": [{
                "id": "lint", "event": "on_file_edit",
                "command": "aec run-script skill:demo check.sh --flag",
                "description": "d",
            }],
        }))
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root, agents=agents,
        )
        return script

    def test_claude_uses_project_dir_variable(self, tmp_path):
        repo_root = tmp_path / "repo"
        repo_root.mkdir()
        script = self._install(repo_root, ["claude"])
        settings = json.loads((repo_root / ".claude/settings.json").read_text())
        cmd = settings["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
        target = '"$CLAUDE_PROJECT_DIR"/.claude/skills/demo/scripts/check.sh'
        # Guarded so a clone that never committed the skill stays quiet.
        assert cmd.startswith(f"if [ -f {target} ]; then /bin/sh {target} --flag; else ")
        # ...and, from a linked worktree without the skill, falls back to the main checkout.
        assert '"$r"/.claude/skills/demo/scripts/check.sh' in cmd
        assert str(repo_root) not in cmd
        assert script.exists()

    def test_blocking_hook_is_loud_when_script_missing(self, tmp_path):
        """A clone without the skill must say its guard is off, not skip silently."""
        import subprocess
        from aec.lib.hooks.installer import install_item_hooks
        repo_root = tmp_path / "repo"
        item_dir = repo_root / ".claude" / "skills" / "demo"
        (item_dir / "scripts").mkdir(parents=True)
        script = item_dir / "scripts" / "guard.sh"
        script.write_text("#!/bin/sh\necho ran\n")
        (item_dir / "hooks.json").write_text(json.dumps({
            "$schema": "x", "version": "1.0.0", "hooks": [{
                "id": "g", "event": "pre_tool_use", "blocking": True,
                "command": "aec run-script skill:wrong guard.sh", "description": "d",
            }],
        }))
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root, agents=["claude"],
        )
        settings = json.loads((repo_root / ".claude/settings.json").read_text())
        cmd = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        env = {"CLAUDE_PROJECT_DIR": str(repo_root), "PATH": "/usr/bin:/bin"}

        def run():
            return subprocess.run(["sh", "-c", cmd], env=env, capture_output=True, text=True)

        present = run()
        assert present.returncode == 0 and present.stdout == "ran\n"
        script.unlink()
        missing = run()
        assert missing.returncode == 0
        msg = json.loads(missing.stdout)["systemMessage"]
        assert "aec install skill demo" in msg and "OFF" in msg

    def test_blocking_hook_runs_from_worktree_with_gitignored_skill(self, tmp_path):
        """Installed skills are gitignored, so a linked worktree has no copy: the
        hook must still run the main checkout's script, not report itself OFF."""
        import subprocess
        from aec.lib.hooks.installer import install_item_hooks
        repo_root = tmp_path / "repo"
        git = lambda *a, cwd=repo_root: subprocess.run(  # noqa: E731
            ["git", *a], cwd=cwd, check=True, capture_output=True)
        repo_root.mkdir()
        git("init", "-q", "-b", "main")
        git("config", "user.email", "t@t")
        git("config", "user.name", "t")
        (repo_root / ".gitignore").write_text(".claude/skills/*\n")
        item_dir = repo_root / ".claude" / "skills" / "demo"
        (item_dir / "scripts").mkdir(parents=True)
        (item_dir / "scripts" / "guard.sh").write_text("#!/bin/sh\necho blocked >&2\nexit 2\n")
        (item_dir / "hooks.json").write_text(json.dumps({
            "$schema": "x", "version": "1.0.0", "hooks": [{
                "id": "g", "event": "pre_tool_use", "blocking": True,
                "command": "aec run-script skill:demo guard.sh", "description": "d",
            }],
        }))
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root, agents=["claude"],
        )
        git("add", "-A")
        git("commit", "-q", "-m", "init")
        worktree = tmp_path / "wt"
        git("worktree", "add", "-q", str(worktree), "-b", "topic")
        assert not (worktree / ".claude/skills/demo").exists()
        cmd = json.loads((worktree / ".claude/settings.json").read_text())[
            "hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        env = {"CLAUDE_PROJECT_DIR": str(worktree), "PATH": "/usr/bin:/bin"}
        result = subprocess.run(["sh", "-c", cmd], env=env, capture_output=True, text=True)
        assert result.returncode == 2 and "blocked" in result.stderr, result

    @staticmethod
    def _commands(node):
        """Every `command` string in a gemini/cursor hooks config."""
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "command" and isinstance(v, str):
                    yield v
                else:
                    yield from TestRepoLocalScriptRendering._commands(v)
        elif isinstance(node, list):
            for v in node:
                yield from TestRepoLocalScriptRendering._commands(v)

    @staticmethod
    def _run_as_gemini(cmd, project_dir, cwd):
        """Run `cmd` the way Gemini CLI does: `bash -c`, with `$GEMINI_PROJECT_DIR`
        first replaced textually by the shell-quoted project path (hookRunner.ts
        `expandCommand`; shell-quote backslash-escapes spaces and other specials).
        """
        import re
        import subprocess
        quoted = re.sub(r"([^A-Za-z0-9_\-.,:/@])", r"\\\1", str(project_dir))
        expanded = cmd.replace("$GEMINI_PROJECT_DIR", quoted)
        env = {"GEMINI_PROJECT_DIR": str(project_dir), "PATH": "/usr/bin:/bin"}
        return subprocess.run(["bash", "-c", expanded], env=env, cwd=cwd,
                              capture_output=True, text=True)

    @pytest.mark.parametrize("name,args", [
        ("check-$GEMINI_PROJECT_DIR.sh", ""),
        ("check-$CLAUDE_PROJECT_DIR.sh", ""),
        ("check.sh", " --root=$GEMINI_PROJECT_DIR"),
    ])
    def test_gemini_rejects_names_gemini_would_substitute(self, tmp_path, name, args):
        """Gemini rewrites the variable textually even inside single quotes, so a
        script name or argument carrying it would run a different command."""
        from aec.lib.hooks.installer import install_item_hooks
        item_dir = tmp_path / "repo" / ".claude" / "skills" / "demo"
        (item_dir / "scripts").mkdir(parents=True)
        (item_dir / "scripts" / name).write_text("#!/bin/sh\nexit 0\n")
        (item_dir / "hooks.json").write_text(json.dumps({
            "$schema": "x", "version": "1.0.0", "hooks": [{
                "id": "lint", "event": "on_file_edit", "description": "d",
                "command": f"aec run-script skill:demo '{name}'{args}",
            }],
        }))
        with pytest.raises(ValueError, match="Gemini CLI substitutes"):
            install_item_hooks(
                item_dir=item_dir, item_type="skill", item_key="demo",
                item_version="1.0.0", repo_root=tmp_path / "repo", agents=["gemini"],
            )

    @staticmethod
    def _install_gemini(tmp_path, item_key="demo", shebang="#!/bin/sh", args=""):
        from aec.lib.hooks.installer import install_item_hooks
        item_dir = tmp_path / "repo" / ".claude" / "skills" / item_key
        (item_dir / "scripts").mkdir(parents=True)
        (item_dir / "scripts" / "check.sh").write_text(f"{shebang}\nexit 0\n")
        (item_dir / "hooks.json").write_text(json.dumps({
            "$schema": "x", "version": "1.0.0", "hooks": [{
                "id": "lint", "event": "on_file_edit", "description": "d",
                "command": f"aec run-script skill:{item_key} check.sh{args}",
            }],
        }))
        return install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key=item_key,
            item_version="1.0.0", repo_root=tmp_path / "repo", agents=["gemini"],
        )

    @pytest.mark.parametrize("kwargs", [
        {"item_key": "demo-$GEMINI_PROJECT_DIR"},  # item-directory path component
        {"item_key": "demo-$CLAUDE_PROJECT_DIR"},
        {"shebang": "#!/opt/$GEMINI_PROJECT_DIR/sh"},  # interpreter token
        {"item_key": "demo-$GEMINI_CWD"},  # the other names expandCommand rewrites
        {"item_key": "demo-$GEMINI_PLANS_DIR"},
        {"item_key": "demo-$GEMINI_SESSION_ID"},
    ])
    def test_gemini_rejects_every_generated_literal_it_would_substitute(self, tmp_path, kwargs):
        with pytest.raises(ValueError, match="Gemini CLI substitutes"):
            self._install_gemini(tmp_path, **kwargs)

    @pytest.mark.parametrize("item_key", [
        "demo-${CLAUDE_PROJECT_DIR}", "demo-${GEMINI_CWD}", "demo-${GEMINI_PLANS_DIR}",
    ])
    def test_gemini_allows_braced_names_it_does_not_rewrite(self, tmp_path, item_key):
        """expandCommand matches only `$NAME`; `${NAME}` reaches bash untouched."""
        self._install_gemini(tmp_path, item_key=item_key)

    def test_gemini_allows_the_bare_variable_name_as_an_argument(self, tmp_path):
        """Only `$NAME` is rewritten; the bare name is an ordinary string."""
        self._install_gemini(tmp_path, args=" --check-env GEMINI_PROJECT_DIR")
        settings = json.loads((tmp_path / "repo" / ".gemini/settings.json").read_text())
        (cmd,) = list(self._commands(settings))
        assert "--check-env GEMINI_PROJECT_DIR" in cmd

    def test_gemini_uses_unquoted_project_dir_variable(self, tmp_path):
        repo_root = tmp_path / "repo"
        repo_root.mkdir()
        script = self._install(repo_root, ["gemini"])
        settings = json.loads((repo_root / ".gemini/settings.json").read_text())
        (cmd,) = list(self._commands(settings))
        target = "$GEMINI_PROJECT_DIR/.claude/skills/demo/scripts/check.sh"
        # Unquoted: Gemini inserts a shell-quoted path itself. Guarded like claude.
        assert cmd.startswith(f"if [ -f {target} ]; then /bin/sh {target} --flag; else ")
        assert '"$r"/.claude/skills/demo/scripts/check.sh' in cmd
        assert str(repo_root) not in cmd and "CLAUDE_PROJECT_DIR" not in cmd
        # Gemini may start the hook anywhere: it must run.
        out = self._run_as_gemini(cmd, repo_root, cwd=tmp_path)
        assert out.returncode == 0 and out.stdout == "ok\n", out
        assert script.exists()

    def test_gemini_hook_runs_when_project_path_has_a_space(self, tmp_path):
        """A double-quoted variable would receive `/a\\ b` and fail; unquoted works."""
        repo_root = tmp_path / "my project" / "repo"
        repo_root.mkdir(parents=True)
        self._install(repo_root, ["gemini"])
        (cmd,) = list(self._commands(json.loads(
            (repo_root / ".gemini/settings.json").read_text())))
        out = self._run_as_gemini(cmd, repo_root, cwd=tmp_path)
        assert out.returncode == 0 and out.stdout == "ok\n", out

    def test_gemini_blocking_hook_runs_from_worktree_with_gitignored_skill(self, tmp_path):
        """Same worktree case as claude: the installed skill is gitignored, so the
        worktree has none and the hook must fall back to the main checkout."""
        import subprocess
        from aec.lib.hooks.installer import install_item_hooks
        repo_root = tmp_path / "my repo"
        git = lambda *a, cwd=repo_root: subprocess.run(  # noqa: E731
            ["git", *a], cwd=cwd, check=True, capture_output=True)
        repo_root.mkdir()
        git("init", "-q", "-b", "main")
        git("config", "user.email", "t@t")
        git("config", "user.name", "t")
        (repo_root / ".gitignore").write_text(".claude/skills/*\n")
        item_dir = repo_root / ".claude" / "skills" / "demo"
        (item_dir / "scripts").mkdir(parents=True)
        (item_dir / "scripts" / "guard.sh").write_text("#!/bin/sh\necho blocked >&2\nexit 2\n")
        (item_dir / "hooks.json").write_text(json.dumps({
            "$schema": "x", "version": "1.0.0", "hooks": [{
                "id": "g", "event": "pre_tool_use", "blocking": True,
                "command": "aec run-script skill:demo guard.sh", "description": "d",
            }],
        }))
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root, agents=["gemini"],
        )
        git("add", "-A")
        git("commit", "-q", "-m", "init")
        worktree = tmp_path / "wt dir"
        git("worktree", "add", "-q", str(worktree), "-b", "topic")
        assert not (worktree / ".claude/skills/demo").exists()
        (cmd,) = list(self._commands(json.loads(
            (worktree / ".gemini/settings.json").read_text())))
        result = self._run_as_gemini(cmd, worktree, cwd=worktree)
        assert result.returncode == 2 and "blocked" in result.stderr, result
        # Neither checkout has the skill: loud notice, not a failed hook.
        (repo_root / ".claude/skills/demo/scripts/guard.sh").unlink()
        gone = self._run_as_gemini(cmd, worktree, cwd=worktree)
        assert gone.returncode == 0 and "OFF" in gone.stderr, gone

    def test_cursor_uses_project_root_relative_path(self, tmp_path):
        import subprocess
        repo_root = tmp_path / "repo"
        repo_root.mkdir()
        self._install(repo_root, ["cursor"])
        cfg = json.loads((repo_root / ".cursor/hooks.json").read_text())
        (cmd,) = list(self._commands(cfg))
        assert cmd == "/bin/sh .claude/skills/demo/scripts/check.sh --flag # aec:skill.demo"
        assert str(repo_root) not in cmd
        # Cursor runs project hooks from the project root.
        out = subprocess.run(["sh", "-c", cmd], cwd=repo_root,
                             capture_output=True, text=True)
        assert out.returncode == 0 and out.stdout == "ok\n", out

    def test_gemini_cursor_render_is_independent_of_checkout_location(self, tmp_path):
        """The same install from a main checkout and a worktree must write the
        same bytes, or every worktree install churns the committed config."""
        rendered = []
        for name in ("main-checkout", "deep/nested/worktree"):
            repo_root = tmp_path / name
            repo_root.mkdir(parents=True)
            self._install(repo_root, ["gemini", "cursor"])
            rendered.append((
                (repo_root / ".gemini/settings.json").read_text(),
                (repo_root / ".cursor/hooks.json").read_text(),
            ))
        assert rendered[0] == rendered[1]

    def test_verify_repo_ok_after_gemini_cursor_install(self, tmp_path):
        from aec.lib.hooks.drift import Drift, verify_repo
        repo_root = tmp_path / "repo"
        repo_root.mkdir()
        self._install(repo_root, ["gemini", "cursor"])
        statuses = verify_repo(repo_root)
        assert statuses and all(s.status is Drift.OK for s in statuses), statuses

    def test_global_item_dir_stays_absolute(self, tmp_path):
        """An item installed from outside the repo has no relative rendering."""
        from aec.lib.hooks.installer import install_item_hooks
        item_dir = tmp_path / "global-item"
        (item_dir / "scripts").mkdir(parents=True)
        script = item_dir / "scripts" / "check.sh"
        script.write_text("#!/bin/sh\n")
        script.chmod(0o755)
        (item_dir / "hooks.json").write_text(json.dumps({
            "$schema": "x", "version": "1.0.0", "hooks": [{
                "id": "lint", "event": "on_file_edit",
                "command": "aec run-script skill:demo check.sh",
                "description": "d",
            }],
        }))
        repo_root = tmp_path / "repo"
        repo_root.mkdir()
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version="1.0.0", repo_root=repo_root, agents=["claude"],
        )
        settings = json.loads((repo_root / ".claude/settings.json").read_text())
        cmd = settings["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
        assert cmd == f"/bin/sh {script} # aec:skill.demo"


class TestReinstallKeepsSettingsOrder:
    """A reinstall must not move event keys or entries, so it shows no diff."""

    @staticmethod
    def _item(item_dir: Path, version: str, command: str) -> None:
        _write_item(item_dir, hooks=[{
            "id": "h", "event": "pre_tool_use", "command": command, "description": "d",
        }])
        data = json.loads((item_dir / "hooks.json").read_text())
        data["version"] = version
        (item_dir / "hooks.json").write_text(json.dumps(data))

    def _install(self, repo_root, item_dir, version):
        from aec.lib.hooks.installer import install_item_hooks
        install_item_hooks(
            item_dir=item_dir, item_type="skill", item_key="demo",
            item_version=version, repo_root=repo_root, agents=["claude"],
        )

    def test_reinstall_unchanged_is_byte_identical(self, tmp_path):
        repo_root = tmp_path / "repo"
        item_dir = repo_root / ".claude" / "skills" / "demo"
        self._item(item_dir, "1.0.0", "echo one")
        self._install(repo_root, item_dir, "1.0.0")
        path = repo_root / ".claude/settings.json"
        # Other keys after `hooks`, as in a real shared settings file.
        data = json.loads(path.read_text())
        data["permissions"] = {"allow": []}
        path.write_text(json.dumps(data, indent=2) + "\n")
        self._install(repo_root, item_dir, "1.0.0")
        again = json.loads(path.read_text())
        assert list(again) == ["hooks", "permissions"]

    def test_changed_sole_hook_keeps_event_key_position(self, tmp_path):
        repo_root = tmp_path / "repo"
        item_dir = repo_root / ".claude" / "skills" / "demo"
        self._item(item_dir, "1.0.0", "echo one")
        self._install(repo_root, item_dir, "1.0.0")
        path = repo_root / ".claude/settings.json"
        data = json.loads(path.read_text())
        data["hooks"]["PostToolUse"] = [{"matcher": "x", "hooks": [{"type": "command", "command": "y"}]}]
        path.write_text(json.dumps(data))
        self._item(item_dir, "1.0.1", "echo two")
        self._install(repo_root, item_dir, "1.0.1")
        hooks = json.loads(path.read_text())["hooks"]
        assert list(hooks) == ["PreToolUse", "PostToolUse"]
        assert "echo two" in json.dumps(hooks["PreToolUse"])
        assert "echo one" not in json.dumps(hooks)

    def test_event_dropped_by_new_version_is_pruned(self, tmp_path):
        repo_root = tmp_path / "repo"
        item_dir = repo_root / ".claude" / "skills" / "demo"
        self._item(item_dir, "1.0.0", "echo one")
        self._install(repo_root, item_dir, "1.0.0")
        _write_item(item_dir, hooks=[{
            "id": "h", "event": "on_file_edit", "command": "echo two", "description": "d"}])
        self._install(repo_root, item_dir, "1.0.0")
        hooks = json.loads((repo_root / ".claude/settings.json").read_text())["hooks"]
        assert list(hooks) == ["PostToolUse"]
