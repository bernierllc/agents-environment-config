"""scripts/migrate-to-agent-tools.sh: only the exact Claude links AEC wrote are removed, and reruns succeed."""

import glob
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "migrate-to-agent-tools.sh"
REPO = SCRIPT.parent.parent

pytestmark = pytest.mark.skipif(os.name == "nt", reason="bash script")


def _run(home: Path, answer: str = "y\n") -> subprocess.CompletedProcess:
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    return subprocess.run(["bash", str(SCRIPT)], input=answer, env=env, capture_output=True, encoding="utf-8")


def _aside_entries(slot: Path) -> list:
    """Entries moved aside beside the slot. glob.glob, not Path.glob: before Python 3.13 Path.glob drops a dangling
    symlink (it tests exists(), not lexists()), and a kept link usually points at a target that is gone."""
    return [Path(p) for p in glob.glob(glob.escape(str(slot.parent)) + "/.aec-aside.*/entry")]


def _bash_q(path: Path, env: dict) -> str:
    """A path as the scripts print it (printf %q), so a temp dir with glob or shell characters still matches. Run with
    the script's own env: %q's escaping depends on the locale."""
    return subprocess.run(["bash", "-c", 'printf %q "$1"', "_", str(path)], env=env, capture_output=True, encoding="utf-8",
                          check=True).stdout


def _kept_entry(rolled, slot: Path, env: dict, line) -> Path:
    """The one entry rollback kept aside beside the slot. `line(kept)` builds the stdout line rollback must print for
    it, given the aside path as `printf %q` prints it under the script's env. It must be a whole line of stdout, so a
    path that only starts with the expected one (now.bak for now) fails, and so does a message joined onto the line
    before it."""
    kept = _aside_entries(slot)
    assert len(kept) == 1, (kept, rolled.stdout)
    expected = line(_bash_q(kept[0], env))
    assert expected in rolled.stdout.splitlines(), (expected, rolled.stdout)
    return kept[0]


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / ".claude" / "agents").mkdir(parents=True)
    (home / ".claude" / "skills").mkdir(parents=True)
    return home


def test_removes_exact_links_and_keeps_alias_across_reruns(tmp_path: Path):
    home = _home(tmp_path)
    exact = home / ".claude" / "skills" / "agents-environment-config"
    exact.symlink_to(REPO / ".claude" / "skills")
    private = tmp_path / "my-agents"
    private.mkdir()
    alias = home / ".claude" / "agents" / "agents-environment-config"
    alias.symlink_to(private)

    first = _run(home)
    assert first.returncode == 0, first.stdout + first.stderr
    assert not os.path.lexists(exact)
    assert os.readlink(alias) == str(private)
    assert "Left alone: Claude agents" in first.stdout

    second = _run(home)  # marker now exists; the Claude skills link is absent
    assert second.returncode == 0, second.stdout + second.stderr
    assert os.readlink(alias) == str(private)


@pytest.mark.parametrize("kind", ["agents", "skills"])
def test_target_with_trailing_newline_is_not_aecs(tmp_path: Path, kind: str):
    """$(readlink) would strip the newline and match AEC's target; the link must stay."""
    home = _home(tmp_path)
    link = home / ".claude" / kind / "agents-environment-config"
    target = str(REPO / ".claude" / kind) + "\n"
    link.symlink_to(target)

    result = _run(home)
    assert result.returncode == 0, result.stdout + result.stderr
    assert os.readlink(link) == target


def test_rerun_with_nothing_to_record_advertises_no_rollback(tmp_path: Path):
    home = _home(tmp_path)
    (home / ".claude" / "skills" / "agents-environment-config").symlink_to(REPO / ".claude" / "skills")

    first = _run(home)
    assert first.returncode == 0, first.stdout + first.stderr
    assert "rollback-agent-tools.sh" in first.stdout
    second = _run(home)  # may land in the same second, so the same backup directory name
    assert second.returncode == 0, second.stdout + second.stderr
    assert "rollback-agent-tools.sh" not in second.stdout
    assert "nothing to roll back" in second.stdout
    assert str(home / ".agent-tools-backup-") not in second.stdout  # no banner naming a backup that is never made


@pytest.mark.parametrize("script", ["setup.sh", "setup-agent-tools.sh"])
def test_claude_summary_line_prints_literally(script):
    """The summary line runs as shell: backticks in it would execute, not print."""
    line = next(l.strip() for l in (REPO / "scripts" / script).read_text(encoding="utf-8").splitlines()
                if "~/.claude/agents/, ~/.claude/skills/:" in l and l.strip().startswith("echo"))
    out = subprocess.run(["bash", "-c", line], capture_output=True, encoding="utf-8")
    assert out.returncode == 0 and out.stderr == ""
    assert "aec install agent <name> -g or aec install skill <name> -g" in out.stdout


SETUP = SCRIPT.parent / "setup-agent-tools.sh"


def test_setup_removes_exact_catalog_links_and_keeps_foreign_across_reruns(tmp_path: Path):
    """setup.sh hands an existing install to setup-agent-tools.sh, so it must clean the legacy links too."""
    home = _home(tmp_path)
    tools = home / ".agent-tools"
    agents = home / ".claude" / "agents" / "agents-environment-config"
    agents.symlink_to(tools / "agents" / "agents-environment-config")  # the ~/.agent-tools spelling
    skills = home / ".claude" / "skills" / "agents-environment-config"
    skills.symlink_to(REPO / ".claude" / "skills")  # the direct-to-repo spelling
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}

    for _ in range(2):
        result = subprocess.run(["bash", str(SETUP)], input="", env=env, capture_output=True, encoding="utf-8")
        assert result.returncode == 0, result.stdout + result.stderr
        assert not os.path.lexists(agents) and not os.path.lexists(skills)

    private = tmp_path / "my-agents"
    private.mkdir()
    agents.symlink_to(private)
    result = subprocess.run(["bash", str(SETUP)], input="", env=env, capture_output=True, encoding="utf-8")
    assert result.returncode == 0, result.stdout + result.stderr
    assert os.readlink(agents) == str(private)
    assert "Left alone" in result.stdout


ROLLBACK = SCRIPT.parent / "rollback-agent-tools.sh"


def test_rollback_restores_only_what_migration_changed(tmp_path: Path):
    """A private Claude link migration left alone survives rollback with its raw target; the exact link comes back."""
    home = _home(tmp_path)
    private_target = str(tmp_path / "my-agents") + "\n"  # a name ending in a newline does not survive a manifest line
    os.mkdir(private_target)
    private = home / ".claude" / "agents" / "agents-environment-config"
    private.symlink_to(private_target)
    exact = home / ".claude" / "skills" / "agents-environment-config"
    exact.symlink_to(REPO / ".claude" / "skills")

    migrated = _run(home)
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    backups = list(home.glob(".agent-tools-backup-*"))
    assert len(backups) == 1
    assert not (backups[0] / "links" / "claude-agents").exists()

    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    rolled = subprocess.run(["bash", str(ROLLBACK), str(backups[0])], input="y\n", env=env, capture_output=True, encoding="utf-8")
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    assert os.readlink(private) == private_target
    assert os.readlink(exact) == str(REPO / ".claude" / "skills")


def _migrate_then_rollback(home: Path, answers: str = "y\n") -> subprocess.CompletedProcess:
    backups = list(home.glob(".agent-tools-backup-*"))
    assert len(backups) == 1
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    return subprocess.run(["bash", str(ROLLBACK), str(backups[0])], input=answers, env=env, capture_output=True, encoding="utf-8")


def test_rollback_keeps_a_claude_link_made_after_migration(tmp_path: Path):
    """A link made in the vacated slot after migration, even with an older migration's exact target, survives rollback."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(REPO / ".claude" / "agents")
    migrated = _run(home)
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    assert not os.path.lexists(slot)
    new_target = str(home / ".agent-tools" / "agents" / "agents-environment-config")
    slot.symlink_to(new_target)

    rolled = _migrate_then_rollback(home)
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    assert os.readlink(slot) == new_target
    assert os.path.exists(slot)


def test_rollback_keeps_agent_tools_for_a_preserved_link(tmp_path: Path):
    """A relative Claude link through ~/.agent-tools that migration left in place still resolves after rollback."""
    home = _home(tmp_path)
    agents = home / ".claude" / "agents" / "agents-environment-config"
    agents.symlink_to("../../.agent-tools/agents/agents-environment-config")
    (home / ".claude" / "skills" / "agents-environment-config").symlink_to(REPO / ".claude" / "skills")
    migrated = _run(home)
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    assert os.path.exists(agents)

    rolled = _migrate_then_rollback(home)
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    assert os.readlink(agents) == "../../.agent-tools/agents/agents-environment-config"
    assert os.path.exists(agents), "preserved link must still resolve"


def test_migration_summary_describes_claude_removal(tmp_path: Path):
    """With no Cursor directory the summary names the Claude removal and per-item installs, not the retired layout."""
    home = _home(tmp_path)
    (home / ".claude" / "agents" / "agents-environment-config").symlink_to(REPO / ".claude" / "agents")
    migrated = _run(home)
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    assert "Updated agent-specific symlinks" not in migrated.stdout
    assert "aec install agent <name> -g" in migrated.stdout


def test_rollback_restores_an_agent_tools_spelling_that_resolves(tmp_path: Path):
    """Codex r14: a backed-up exact `~/.agent-tools` Claude link comes back working, since rollback keeps ~/.agent-tools."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    spelled = str(home / ".agent-tools" / "agents" / "agents-environment-config")
    slot.symlink_to(spelled)
    assert _run(home).returncode == 0
    assert not os.path.lexists(slot)

    rolled = _migrate_then_rollback(home)
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    assert os.readlink(slot) == spelled
    assert os.path.exists(slot), "restored link must resolve"


def test_rollback_keeps_per_item_links_into_agent_tools_working(tmp_path: Path):
    """Codex r14: a user's per-item link into ~/.agent-tools still resolves after rollback."""
    home = _home(tmp_path)
    (home / ".claude" / "skills" / "agents-environment-config").symlink_to(REPO / ".claude" / "skills")
    assert _run(home).returncode == 0
    agent = next((home / ".agent-tools" / "agents" / "agents-environment-config").glob("*.md"))
    mine = home / ".claude" / "agents" / "my-agent.md"
    mine.symlink_to(agent)

    rolled = _migrate_then_rollback(home)
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    assert mine.exists(), "per-item link must still resolve"


def test_rollback_restores_cursor_links_migration_replaced_and_keeps_later_ones(tmp_path: Path):
    """Rollback replaces an occupied Cursor slot only when the person says y; a declined one stays."""
    home = _home(tmp_path)
    old_rules, old_commands = tmp_path / "old-rules", tmp_path / "old-commands"
    old_rules.mkdir()
    old_commands.mkdir()
    rules = home / ".cursor" / "rules" / "agents-environment-config"
    commands = home / ".cursor" / "commands" / "agents-environment-config"
    rules.parent.mkdir(parents=True)
    commands.parent.mkdir(parents=True)
    rules.symlink_to(old_rules)
    commands.symlink_to(old_commands)
    assert _run(home).returncode == 0
    assert os.readlink(commands) == str(home / ".agent-tools" / "commands" / "agents-environment-config")
    commands.unlink()
    commands.symlink_to(tmp_path)  # the user's own link, made after migration

    rolled = _migrate_then_rollback(home, "y\ny\nn\n")  # continue; replace rules; keep commands
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    assert os.readlink(rules) == str(old_rules)
    assert os.readlink(commands) == str(tmp_path)
    assert "Left alone" in rolled.stdout


def test_rollback_runs_through_a_symlink_in_another_directory(tmp_path: Path):
    """Codex r14: rollback needs no sibling files, so a symlinked copy still prints its usage."""
    link = tmp_path / "bin" / "rollback"
    link.parent.mkdir()
    link.symlink_to(ROLLBACK)
    env = {"HOME": str(_home(tmp_path)), "PATH": os.environ["PATH"]}
    result = subprocess.run(["bash", str(link)], input="", env=env, capture_output=True, encoding="utf-8")
    assert result.returncode == 1
    assert "Usage:" in result.stdout, result.stdout + result.stderr


def _cursor_home(tmp_path: Path, home_name: str = "home") -> tuple:
    home = tmp_path / home_name
    (home / ".claude" / "agents").mkdir(parents=True)
    old_rules = tmp_path / "old -> rules"
    old_rules.mkdir()
    rules = home / ".cursor" / "rules" / "agents-environment-config"
    rules.parent.mkdir(parents=True)
    (home / ".cursor" / "commands").mkdir(parents=True)
    rules.symlink_to(old_rules)
    return home, rules, old_rules


def test_rollback_leaves_an_occupied_slot_unless_confirmed(tmp_path: Path):
    """Codex r16 reset: rollback never guesses who made a link; with no answer the slot keeps its link, raw text intact."""
    home, rules, _ = _cursor_home(tmp_path)
    assert _run(home).returncode == 0
    target = str(REPO / ".cursor" / "rules") + "\n"
    rules.unlink()
    rules.symlink_to(target)

    rolled = _migrate_then_rollback(home)
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    assert os.readlink(rules) == target
    assert "Replace it with the backed-up link?" in rolled.stdout
    assert "Left alone" in rolled.stdout


def test_rollback_restores_when_confirmed_with_spaces_and_arrows_in_paths(tmp_path: Path):
    """Codex r16: a space in HOME and ' -> ' inside the backed-up target both round-trip."""
    home, rules, old_rules = _cursor_home(tmp_path, "my home")
    assert _run(home).returncode == 0

    rolled = _migrate_then_rollback(home, "y\ny\n")
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    assert os.readlink(rules) == str(old_rules)


def test_two_migrations_keep_separate_backups(tmp_path: Path):
    """Codex r16: two runs in one second must not share a backup."""
    home, rules, old_rules = _cursor_home(tmp_path)
    assert _run(home).returncode == 0
    assert _run(home).returncode == 0
    backups = sorted(home.glob(".agent-tools-backup-*"))
    assert len(backups) == 2
    texts = ["".join(f.read_text(encoding="utf-8") for f in (b / "links").iterdir()) for b in backups]
    assert sum(str(old_rules) in t for t in texts) == 1


def _backup_for(home: Path, slot: Path, target: Path) -> Path:
    backup = home / ".agent-tools-backup-20250101_000000"
    backup.mkdir()
    (backup / "symlinks.txt").write_text(f"{slot} -> {target}\n", encoding="utf-8")
    return backup


def test_rollback_leaves_a_slot_that_changed_while_the_prompt_waited(tmp_path: Path):
    """Codex r17: a file put in the slot during the prompt survives a y meant for the link that was shown."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(tmp_path / "now")
    backup = _backup_for(home, slot, tmp_path / "original")
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    proc = subprocess.Popen(["bash", str(ROLLBACK), str(backup)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, env=env, encoding="utf-8")
    proc.stdin.write("y\n")
    proc.stdin.flush()
    seen = ""
    while "Replace it with the backed-up link?" not in seen:
        ch = proc.stdout.read(1)
        assert ch, seen
        seen += ch
    slot.unlink()
    slot.write_text("mine", encoding="utf-8")
    out, _ = proc.communicate("y\n")
    assert proc.returncode == 0, seen + out
    assert not slot.is_symlink() and slot.read_text(encoding="utf-8") == "mine"
    assert "changed while waiting" in out


def test_rollback_prompt_shows_targets_exactly(tmp_path: Path):
    """Codex r17: a target spelled with a backslash escape must not print the same as the backed-up one."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    current = str(tmp_path / "old\\x2dname")
    slot.symlink_to(current)
    backup = _backup_for(home, slot, tmp_path / "old-name")
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input="y\nn\n", env=env, capture_output=True, encoding="utf-8")
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    lines = rolled.stdout.splitlines()
    assert f"  \x1b[1;33m?\x1b[0m {_bash_q(slot, env)} now → {_bash_q(Path(current), env)}" in lines, rolled.stdout
    assert f"      backup → {_bash_q(tmp_path / 'old-name', env)}" in lines, rolled.stdout
    assert "old\\\\x2dname" in rolled.stdout, rolled.stdout
    assert os.readlink(slot) == current


def test_rollback_restores_the_right_slot_when_home_holds_an_arrow(tmp_path: Path):
    """Codex r35: with HOME ending in "left -> right", the record splits at the slot, not at the first " -> "."""
    home = tmp_path / "left -> right"
    (home / ".claude" / "agents").mkdir(parents=True)
    (home / ".claude" / "skills").mkdir(parents=True)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(REPO / ".claude" / "agents")
    assert _run(home).returncode == 0
    assert not os.path.lexists(slot)
    rolled = _migrate_then_rollback(home)
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    assert os.readlink(slot) == str(REPO / ".claude" / "agents")
    assert not (tmp_path / "left").exists()


@pytest.mark.parametrize("manifest", ["{slot} -> {tmp}/a\nb -> c\n", "{tmp}/elsewhere -> {tmp}/a\n"])
def test_rollback_refuses_a_line_that_is_not_a_slot_record(tmp_path: Path, manifest: str):
    """Codex r35: a target split by a newline, or a path migrate never records, changes nothing and is named."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(tmp_path / "now")
    backup = home / ".agent-tools-backup-20250101_000000"
    backup.mkdir()
    (backup / "symlinks.txt").write_text(manifest.format(slot=slot, tmp=tmp_path), encoding="utf-8")
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input="y\ny\ny\n", env=env, capture_output=True, encoding="utf-8")
    assert rolled.returncode == 1 and "nothing was changed" in rolled.stdout, rolled.stdout + rolled.stderr
    assert os.readlink(slot) == str(tmp_path / "now")
    assert not _aside_entries(slot) and not (tmp_path / "elsewhere").exists() and not Path("b").exists()


@pytest.mark.parametrize("good", [True, False])
def test_aec_rollback_reads_records_by_slot(tmp_path: Path, monkeypatch, good: bool):
    """Codex r35: aec agent-tools rollback splits at the slot, reads a last record with no newline, and refuses
    any other line before it asks."""
    from aec.commands import agent_tools

    claude, cursor = tmp_path / "a -> b" / ".claude", tmp_path / "a -> b" / ".cursor"
    monkeypatch.setattr(agent_tools, "CLAUDE_DIR", claude)
    monkeypatch.setattr(agent_tools, "CURSOR_DIR", cursor)
    asked = []
    monkeypatch.setattr(agent_tools, "prompt", lambda *a, **k: asked.append(a) or "n")
    backup = tmp_path / "backup"
    backup.mkdir()
    slot = claude / "agents" / "agents-environment-config"
    (backup / "symlinks.txt").write_text(f"{slot} -> /x -> y" if good else f"{tmp_path}/z -> /x", encoding="utf-8")
    if good:
        agent_tools.rollback(str(backup))
        assert asked
    else:
        with pytest.raises(SystemExit):
            agent_tools.rollback(str(backup))
        assert not asked


def test_a_home_holding_a_newline_round_trips(tmp_path: Path):
    """Codex r36: one file per link needs no line splitting, so migrate removes the link and rollback restores it."""
    home = tmp_path / "a\nb"
    (home / ".claude" / "agents").mkdir(parents=True)
    (home / ".claude" / "skills").mkdir(parents=True)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(REPO / ".claude" / "agents")
    migrated = _run(home)
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    assert not os.path.lexists(slot)
    rolled = _migrate_then_rollback(home)
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    assert os.readlink(slot) == str(REPO / ".claude" / "agents")


def test_a_cursor_link_with_newlines_round_trips(tmp_path: Path):
    """Codex r36: migrate replaces the Cursor link, so its backup must keep newlines inside and at the end."""
    home = _home(tmp_path)
    old = str(tmp_path / "old\nrules") + "\n"
    os.mkdir(old)
    rules = home / ".cursor" / "rules" / "agents-environment-config"
    rules.parent.mkdir(parents=True)
    (home / ".cursor" / "commands").mkdir()
    rules.symlink_to(old)
    migrated = _run(home)
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    assert os.readlink(rules) != old
    rolled = _migrate_then_rollback(home, "y\ny\n")
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    assert os.readlink(rules) == old


def _backup_cases(home: Path, tmp: Path) -> dict:
    """name -> (backup files {relative path: bytes}, the slot, the target bytes restored there or None: refused)."""
    agents = home / ".claude" / "agents" / "agents-environment-config"
    rules = home / ".cursor" / "rules" / "agents-environment-config"
    t, a = os.fsencode(str(tmp)), os.fsencode(str(agents))
    doubled = os.fsencode(str(home.parent) + "//home" + "/.claude/agents/agents-environment-config")
    return {
        "links-newlines": ({"links/cursor-rules": t + b"/a\nb\n"}, rules, t + b"/a\nb\n"),
        "links-u2028-cr": ({"links/claude-agents": t + "/x\u2028y\r".encode()}, agents, t + "/x\u2028y\r".encode()),
        "links-latin1": ({"links/claude-agents": t + b"/caf\xe9"}, agents, t + b"/caf\xe9"),
        "links-empty": ({"links/claude-agents": b""}, agents, None),
        "links-unknown": ({"links/claude-agents": t + b"/t", "links/other": b"/x"}, agents, None),
        "legacy-doubled-slash": ({"symlinks.txt": doubled + b" -> " + t + b"/t\n"}, agents, t + b"/t"),
        "legacy-latin1": ({"symlinks.txt": a + b" -> " + t + b"/caf\xe9\n"}, agents, t + b"/caf\xe9"),
        "legacy-u2028": ({"symlinks.txt": a + b" -> " + t + "/a\u2028b\n".encode()}, agents, t + "/a\u2028b".encode()),
        "legacy-slot-in-target": ({"symlinks.txt": a + b" -> " + t + b"/.cursor/rules/agents-environment-config -> x\n"},
                                  agents, t + b"/.cursor/rules/agents-environment-config -> x"),
        "legacy-crlf":({"symlinks.txt": a + b" -> " + t + b"/t\r\n"}, agents, t + b"/t"),
        "legacy-empty": ({"symlinks.txt": a + b" -> \n"}, agents, None),
        "legacy-twice": ({"symlinks.txt": a + b" -> " + t + b"/t\n" + a + b" -> " + t + b"/u\n"}, agents, None),
        "links-nul": ({"links/claude-agents": t + b"/a\0b"}, agents, None),
        "legacy-other-home": ({"symlinks.txt": t + b"/elsewhere/.claude/agents/agents-environment-config -> " + t + b"/t\n"},
                              agents, None),
    }


@pytest.mark.parametrize("rollback", ["script", "aec"])
@pytest.mark.parametrize("case", list(_backup_cases(Path("/h/home"), Path("/t"))))
def test_rollback_restores_the_exact_target_or_refuses(tmp_path: Path, monkeypatch, rollback: str, case: str):
    """Codex r36: both rollbacks restore the recorded bytes (newlines, CR, U+2028, ISO-8859-1, a home spelled with
    //) into this home's slot, and refuse an empty target, an unknown file or a second record, changing nothing."""
    home = _home(tmp_path)
    (home / ".cursor" / "rules").mkdir(parents=True)
    files, slot, expected = _backup_cases(home, tmp_path)[case]
    backup = home / ".agent-tools-backup-20250101_000000"
    for rel, data in files.items():
        (backup / rel).parent.mkdir(parents=True, exist_ok=True)
        (backup / rel).write_bytes(data)
    if rollback == "script":
        env = {"HOME": str(home), "PATH": os.environ["PATH"], "LC_ALL": "en_US.UTF-8"}
        rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input=b"y\n", env=env, capture_output=True)
        ok = rolled.returncode == 0
        assert rolled.returncode in (0, 1), rolled
    else:
        from aec.commands import agent_tools

        monkeypatch.setattr(agent_tools, "CLAUDE_DIR", home / ".claude")
        monkeypatch.setattr(agent_tools, "CURSOR_DIR", home / ".cursor")
        monkeypatch.setattr(agent_tools, "AGENT_TOOLS_DIR", home / ".agent-tools")
        monkeypatch.setattr(agent_tools, "prompt", lambda *a, **k: "y")
        try:
            agent_tools.rollback(str(backup))
            ok = True
        except SystemExit:
            ok = False
    if expected is None:
        assert not ok and not os.path.lexists(slot)
    else:
        assert ok and os.fsencode(os.readlink(slot)) == expected


def test_rollback_reads_a_last_record_with_no_newline(tmp_path: Path):
    """Codex r35: aec agent-tools migrate wrote the last record with no newline; it is restored too."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    backup = home / ".agent-tools-backup-20250101_000000"
    backup.mkdir()
    (backup / "symlinks.txt").write_text(f"{slot} -> {tmp_path / 'original'}", encoding="utf-8")
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input="y\n", env=env, capture_output=True, encoding="utf-8")
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    assert os.readlink(slot) == str(tmp_path / "original")


def test_rollback_takes_a_y_with_no_newline_at_both_prompts(tmp_path: Path):
    """Codex r35: `printf y |` is a yes; the replace prompt then reads EOF, which is a no."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(tmp_path / "now")
    backup = _backup_for(home, slot, tmp_path / "original")
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input="y", env=env, capture_output=True, encoding="utf-8")
    assert rolled.returncode == 0 and "Rollback cancelled" not in rolled.stdout, rolled.stdout + rolled.stderr
    assert os.readlink(slot) == str(tmp_path / "now")
    rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input="y\ny", env=env, capture_output=True, encoding="utf-8")
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    assert os.readlink(slot) == str(tmp_path / "original")


def test_rollback_keeps_an_entry_swapped_in_after_the_last_check(tmp_path: Path):
    """Codex r18: a file put in the slot between the recheck and the removal is kept and named."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(tmp_path / "now")
    backup = _backup_for(home, slot, tmp_path / "original")
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "mv").write_text('#!/bin/bash\nif [ "$2" = "$T_SLOT" ]; then rm "$2"; echo mine > "$2"; fi\nexec /bin/mv "$@"\n')
    (shim / "mv").chmod(0o755)
    env = {"HOME": str(home), "PATH": f"{shim}:{os.environ['PATH']}", "T_SLOT": str(slot)}
    rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input="y\ny\n", env=env, capture_output=True, encoding="utf-8")
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    kept = _kept_entry(rolled, slot, env, lambda k: (  # the y/N prompt ends without a newline when stdin is not a tty
        "      Replace it with the backed-up link? (y/N): "
        f"  \x1b[1;33m!\x1b[0m Left alone: {_bash_q(slot, env)} changed while waiting; it is kept at {k}; not restored"))
    assert kept.read_text(encoding="utf-8") == "mine\n"


@pytest.mark.parametrize("taken_by", ["directory", "link to a directory"])
def test_rollback_never_restores_into_something_that_took_the_slot(tmp_path: Path, taken_by: str):
    """Codex r19: a directory, or a link to one, that takes the slot after the removal is reported, and nothing lands inside it."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(tmp_path / "now")
    backup = _backup_for(home, slot, tmp_path / "original")
    other = tmp_path / "other"
    other.mkdir()
    take = 'mkdir "$T_SLOT"' if taken_by == "directory" else 'ln -s "$T_OTHER" "$T_SLOT"'
    shim = tmp_path / "shim"
    shim.mkdir()
    # the slot is taken right after the old link is moved aside (Codex r22: it stays aside until the restore)
    (shim / "mv").write_text(f'#!/bin/bash\n/bin/mv "$@" || exit $?\ncase "$3" in */.aec-aside.*/entry) {take} ;; esac\n')
    (shim / "mv").chmod(0o755)
    env = {"HOME": str(home), "PATH": f"{shim}:{os.environ['PATH']}", "T_SLOT": str(slot), "T_OTHER": str(other)}
    rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input="y\ny\n", env=env, capture_output=True, encoding="utf-8")
    assert rolled.returncode == 1  # Codex r21: a link not restored fails the run, rolled.stdout + rolled.stderr
    assert "Not restored" in rolled.stdout and "✓ Restored" not in rolled.stdout, rolled.stdout
    assert not any(other.iterdir())
    if taken_by == "directory":
        assert not any(slot.iterdir())


def test_rollback_without_python3_changes_nothing(tmp_path: Path):
    """Codex r20: with no working python3, rollback stops before removing the link the person agreed to replace."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(tmp_path / "now")
    backup = _backup_for(home, slot, tmp_path / "original")
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "python3").write_text("#!/bin/bash\nexit 127\n", encoding="utf-8")
    (shim / "python3").chmod(0o755)
    env = {"HOME": str(home), "PATH": f"{shim}:{os.environ['PATH']}"}
    rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input="y\ny\n", env=env, capture_output=True, encoding="utf-8")
    assert rolled.returncode != 0 and "python3 is required" in rolled.stderr, rolled.stdout + rolled.stderr
    assert os.readlink(slot) == str(tmp_path / "now")


def test_rollback_names_the_error_when_a_link_cannot_be_made(tmp_path: Path):
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(tmp_path / "now")
    backup = _backup_for(home, slot, tmp_path / "original")
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "mv").write_text('#!/bin/bash\n/bin/mv "$@" || exit $?\ncase "$3" in */.aec-aside.*/entry) echo mine > "$T_SLOT" ;; esac\n')
    (shim / "mv").chmod(0o755)
    env = {"HOME": str(home), "PATH": f"{shim}:{os.environ['PATH']}", "T_SLOT": str(slot)}
    rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input="y\ny\n", env=env, capture_output=True, encoding="utf-8")
    assert rolled.returncode == 1, rolled.stdout + rolled.stderr
    assert "Not restored" in rolled.stdout and "File exists" in rolled.stdout, rolled.stdout
    assert "could not be put back" in rolled.stdout, rolled.stdout
    kept = _kept_entry(rolled, slot, env,
                       lambda k: f"      the link that was there is kept at {k} → {_bash_q(tmp_path / 'now', env)}")
    assert os.readlink(kept) == str(tmp_path / "now")
    assert slot.read_text(encoding="utf-8") == "mine\n"


def test_rollback_puts_the_link_back_when_the_backup_cannot_be_made(tmp_path: Path):
    """Codex r21: a backed-up target the OS refuses (too long) leaves the replaced link in place and exits 1."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(tmp_path / "now")
    backup = _backup_for(home, slot, "/" + "a" * 8192)
    rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input="y\ny\n", env={"HOME": str(home), "PATH": os.environ["PATH"]},
                            capture_output=True, encoding="utf-8")
    assert rolled.returncode == 1, rolled.stdout + rolled.stderr
    assert "Not restored" in rolled.stdout and "the link that was there is back" in rolled.stdout, rolled.stdout
    assert os.readlink(slot) == str(tmp_path / "now") and not list(slot.parent.glob(".aec-aside.*"))


@pytest.mark.skipif(sys.platform != "darwin", reason="chflags -h hidden (a flag on the symlink itself) is macOS")
def test_rollback_puts_the_link_back_with_its_flags(tmp_path: Path):
    """Codex r27: the put-back is the saved entry itself, not a new link to the same target, so its flags survive."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(tmp_path / "now")
    subprocess.run(["chflags", "-h", "hidden", str(slot)], check=True)
    backup = _backup_for(home, slot, "/" + "a" * 8192)
    rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input="y\ny\n", env={"HOME": str(home), "PATH": os.environ["PATH"]},
                            capture_output=True, encoding="utf-8")
    assert rolled.returncode == 1, rolled.stdout + rolled.stderr
    assert "the link that was there is back" in rolled.stdout, rolled.stdout
    assert os.readlink(slot) == str(tmp_path / "now") and not list(slot.parent.glob(".aec-aside.*"))
    assert os.lstat(slot).st_flags & stat.UF_HIDDEN, "the put-back link lost its hidden flag"


def test_rollback_names_an_empty_aside_dir_left_after_restoring(tmp_path: Path):
    """Codex r23: rmdir failing after the old link is deleted reports the empty directory, not a copy of the link."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(tmp_path / "now")
    backup = _backup_for(home, slot, tmp_path / "original")
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "rmdir").write_text('#!/bin/bash\ncase "$2" in */.aec-aside.*) exit 1 ;; esac\nexec /bin/rmdir "$@"\n')
    (shim / "rmdir").chmod(0o755)
    rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input="y\ny\n",
                            env={"HOME": str(home), "PATH": f"{shim}:{os.environ['PATH']}"}, capture_output=True, encoding="utf-8")
    assert os.readlink(slot) == str(tmp_path / "original"), rolled.stdout + rolled.stderr
    assert "An empty directory is left at" in rolled.stdout and "A copy of the replaced link" not in rolled.stdout, rolled.stdout
    assert not _aside_entries(slot)


def test_rollback_fails_when_a_confirmed_replacement_cannot_be_made(tmp_path: Path):
    """Codex r25: a read-only parent leaves the link as it was, names it, and exits 1, and later slots still run."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(tmp_path / "now")
    other = home / ".claude" / "skills" / "agents-environment-config"  # a slot rollback reads (Codex r35)
    backup = _backup_for(home, slot, tmp_path / "original")
    with (backup / "symlinks.txt").open("a", encoding="utf-8") as f:
        f.write(f"{other} -> {tmp_path / 'other'}\n")
    slot.parent.chmod(0o555)
    try:
        rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input="y\ny\n",
                                env={"HOME": str(home), "PATH": os.environ["PATH"]}, capture_output=True, encoding="utf-8")
    finally:
        slot.parent.chmod(0o755)
    assert rolled.returncode == 1, rolled.stdout + rolled.stderr
    assert "Not restored" in rolled.stdout and "could not be moved aside" in rolled.stdout, rolled.stdout
    assert os.readlink(slot) == str(tmp_path / "now")
    assert os.readlink(other) == str(tmp_path / "other"), rolled.stdout


@pytest.mark.skipif(sys.platform != "darwin", reason="chflags -h uchg (an immutable symlink) is macOS")
def test_rollback_fails_when_a_confirmed_link_cannot_be_moved(tmp_path: Path):
    """Codex r26: an unchanged link that cannot be renamed is not a link that changed: Not restored, exit 1."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(tmp_path / "now")
    backup = _backup_for(home, slot, tmp_path / "original")
    subprocess.run(["chflags", "-h", "uchg", str(slot)], check=True)
    try:
        rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input="y\ny\n",
                                env={"HOME": str(home), "PATH": os.environ["PATH"]}, capture_output=True, encoding="utf-8")
    finally:
        subprocess.run(["chflags", "-h", "nouchg", str(slot)], check=True)
    assert rolled.returncode == 1, rolled.stdout + rolled.stderr
    assert "Not restored" in rolled.stdout and "changed while waiting" not in rolled.stdout, rolled.stdout
    assert os.readlink(slot) == str(tmp_path / "now")
    assert not list(slot.parent.glob(".aec-aside.*"))


def _failing_mkdir_p(tmp_path: Path) -> Path:
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "mkdir").write_text('#!/bin/bash\n[ "$1" = "-p" ] && exit 1\nexec /bin/mkdir "$@"\n')
    (shim / "mkdir").chmod(0o755)
    return shim


def test_rollback_runs_no_mkdir_after_moving_a_link_aside(tmp_path: Path):
    """Codex r24: a slot that held a link has its directory, so a failing `mkdir -p` cannot strand the moved link."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(tmp_path / "now")
    backup = _backup_for(home, slot, tmp_path / "original")
    shim = _failing_mkdir_p(tmp_path)
    rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input="y\ny\n",
                            env={"HOME": str(home), "PATH": f"{shim}:{os.environ['PATH']}"}, capture_output=True, encoding="utf-8")
    assert os.readlink(slot) == str(tmp_path / "original"), rolled.stdout + rolled.stderr
    assert not list(slot.parent.glob(".aec-aside.*"))


def test_rollback_names_an_empty_slot_whose_directory_cannot_be_made(tmp_path: Path):
    """Codex r24: an empty slot's parent failing to be made is reported for that slot, not an abort."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(tmp_path / "now")
    backup = _backup_for(home, slot, tmp_path / "original")
    slot.unlink()
    slot.parent.rmdir()
    shim = _failing_mkdir_p(tmp_path)
    rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input="y\ny\n",
                            env={"HOME": str(home), "PATH": f"{shim}:{os.environ['PATH']}"}, capture_output=True, encoding="utf-8")
    assert rolled.returncode == 1, rolled.stdout + rolled.stderr
    assert "its directory could not be made" in rolled.stdout, rolled.stdout


@pytest.mark.parametrize("code", [126, 1])
def test_rollback_keeps_the_replaced_link_when_python_cannot_start(tmp_path: Path, code: int):
    """Codex r22/r23: python3 failing to start (E2BIG, 126) or exiting 1 unexpectedly (an uncaught exception) after
    the old link is moved out leaves that link aside, named; only an explicit result releases it."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(tmp_path / "now")
    backup = _backup_for(home, slot, tmp_path / "original")
    fake = tmp_path / "bin"
    fake.mkdir()
    real = shutil.which("python3")
    (fake / "python3").write_text(
        f'#!/bin/bash\n[ "$2" = "import os" ] && exec "$T_REAL" "$@"\necho "Argument list too long" >&2\nexit {code}\n')
    (fake / "python3").chmod(0o755)
    env = {"HOME": str(home), "PATH": f"{fake}:{os.environ['PATH']}", "T_REAL": real}
    rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input="y\ny\n", env=env, capture_output=True, encoding="utf-8")
    assert rolled.returncode == 1, rolled.stdout + rolled.stderr
    assert "Not restored" in rolled.stdout, rolled.stdout
    kept = _kept_entry(rolled, slot, env,
                       lambda k: f"      the link that was there is kept at {k} → {_bash_q(tmp_path / 'now', env)}")
    assert os.readlink(kept) == str(tmp_path / "now")
    assert not os.path.lexists(slot)


def test_migrate_removes_only_the_link_text_it_recorded(tmp_path: Path):
    """Codex r20: a slot switched to another AEC target after the backup is left alone, not removed unrecorded."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    slot.symlink_to(REPO / ".claude" / "agents")
    other = home / ".agent-tools" / "agents" / "agents-environment-config"
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "mkdir").write_text(
        '#!/bin/bash\ncase "$2" in */.agent-tools/rules) /bin/rm "$T_SLOT"; /bin/ln -s "$T_OTHER" "$T_SLOT" ;; esac\nexec /bin/mkdir "$@"\n')
    (shim / "mkdir").chmod(0o755)
    env = {"HOME": str(home), "PATH": f"{shim}:{os.environ['PATH']}", "T_SLOT": str(slot), "T_OTHER": str(other)}
    migrated = subprocess.run(["bash", str(SCRIPT)], input="y\n", env=env, capture_output=True, encoding="utf-8")
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    assert os.readlink(slot) == str(other), migrated.stdout
    assert "Left alone: Claude agents" in migrated.stdout
    (backup,) = home.glob(".agent-tools-backup-*")
    assert (backup / "links" / "claude-agents").read_bytes() == os.fsencode(str(REPO / ".claude" / "agents"))


@pytest.mark.parametrize("swap", [None, "file", "user link"])
def test_remove_aec_link_checks_the_entry_it_deletes(tmp_path: Path, swap):
    """Codex r19: the shared shell helper removes AEC's link, and keeps (status 2, $KEPT) an entry swapped in during the move."""
    slot = tmp_path / "slot"
    slot.symlink_to("/aec/target")
    put = {None: "", "file": f'/bin/rm "$2"; echo mine > "$2"', "user link": f'/bin/rm "$2"; ln -s /mine "$2"'}[swap]
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "mv").write_text(f'#!/bin/bash\n{put}\nexec /bin/mv "$@"\n')
    (shim / "mv").chmod(0o755)
    helper = SCRIPT.parent / "_aec-links.sh"
    run = subprocess.run(
        ["bash", "-c", 'source "$1"; rc=0; remove_aec_link "$2" /aec/target || rc=$?; printf "%s|%s" "$rc" "$KEPT"', "_",
         str(helper), str(slot)],
        env={"PATH": f"{shim}:{os.environ['PATH']}"}, capture_output=True, encoding="utf-8")
    rc, kept = run.stdout.split("|")
    assert not os.path.lexists(slot)
    if swap is None:
        assert (rc, kept) == ("0", "") and not list(tmp_path.glob(".aec-aside.*"))
    else:
        assert rc == "2" and Path(kept).parent.parent == tmp_path and os.path.lexists(kept)


def test_rollback_carries_the_shared_link_helpers_unchanged():
    """Rollback keeps its own copy of _aec-links.sh (it runs with no sibling files); the copy must not drift."""
    names = "is_aec_written_link move_aec_link_aside remove_aec_link"
    lib = subprocess.run(["bash", "-c", f'source "$1"; declare -f {names}', "_", str(SCRIPT.parent / "_aec-links.sh")],
                         capture_output=True, encoding="utf-8")
    copy = subprocess.run(["bash", "-c", f'eval "$(sed -n "/^# --- begin shared/,/^# --- end shared/p" "$1")"; declare -f {names}', "_",
                           str(ROLLBACK)], capture_output=True, encoding="utf-8")
    assert lib.stdout and lib.stdout == copy.stdout, copy.stderr


def test_remove_aec_link_leaves_a_user_link(tmp_path: Path):
    slot = tmp_path / "slot"
    slot.symlink_to("/mine")
    helper = SCRIPT.parent / "_aec-links.sh"
    run = subprocess.run(["bash", "-c", 'source "$1"; remove_aec_link "$2" /aec/target; echo $?', "_", str(helper), str(slot)],
                         capture_output=True, encoding="utf-8")
    assert run.stdout.strip() == "1" and os.readlink(slot) == "/mine"


def test_rollback_restores_a_target_spelled_like_an_option(tmp_path: Path):
    """Codex r18: a backed-up target of -f is restored literally and never touches the working directory."""
    home = _home(tmp_path)
    slot = home / ".claude" / "agents" / "agents-environment-config"
    backup = _backup_for(home, slot, Path("-f"))
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / slot.name).write_text("keep", encoding="utf-8")
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input="y\n", env=env, capture_output=True, encoding="utf-8", cwd=cwd)
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    assert (cwd / slot.name).read_text(encoding="utf-8") == "keep"
    assert os.readlink(slot) == "-f"


@pytest.mark.parametrize("kind", ["agents", "skills"])
def test_rollback_of_an_older_backup_replaces_the_claude_link_when_confirmed(tmp_path: Path, kind: str):
    """Codex r15: older migrations relinked the Claude slots through ~/.agent-tools; the person confirms the replacement."""
    home = _home(tmp_path)
    original = tmp_path / "original"
    original.mkdir()
    slot = home / ".claude" / kind / "agents-environment-config"
    slot.symlink_to(home / ".agent-tools" / kind / "agents-environment-config")
    backup = home / ".agent-tools-backup-20250101_000000"
    backup.mkdir()
    (backup / "symlinks.txt").write_text(f"{slot} -> {original}\n", encoding="utf-8")

    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input="y\ny\n", env=env, capture_output=True, encoding="utf-8")
    assert rolled.returncode == 0, rolled.stdout + rolled.stderr
    assert os.readlink(slot) == str(original)


def _rollback_either(rollback: str, home: Path, backup: Path, monkeypatch, path_prefix: str = "") -> bool:
    """Run the script (answering y) or aec agent-tools rollback (prompt y) against home; True when it succeeded."""
    if rollback == "script":
        env = {"HOME": str(home), "PATH": path_prefix + os.environ["PATH"]}
        rolled = subprocess.run(["bash", str(ROLLBACK), str(backup)], input=b"y\ny\n", env=env, capture_output=True)
        assert rolled.returncode in (0, 1), rolled
        return rolled.returncode == 0
    from aec.commands import agent_tools

    monkeypatch.setattr(agent_tools, "CLAUDE_DIR", home / ".claude")
    monkeypatch.setattr(agent_tools, "CURSOR_DIR", home / ".cursor")
    monkeypatch.setattr(agent_tools, "AGENT_TOOLS_DIR", home / ".agent-tools")
    monkeypatch.setattr(agent_tools, "prompt", lambda *a, **k: "y")
    try:
        agent_tools.rollback(str(backup))
        return True
    except SystemExit:
        return False


@pytest.mark.parametrize("rollback", ["script", "aec"])
def test_rollback_matches_this_homes_whole_slot_path(tmp_path: Path, monkeypatch, rollback: str):
    """Codex r37: with HOME holding another slot's "/<slot> -> " text, a Claude record is not read as Cursor rules."""
    home = tmp_path / ".cursor" / "rules" / "agents-environment-config -> sandbox"
    for d in (".claude/agents", ".claude/skills", ".cursor/rules"):
        (home / d).mkdir(parents=True)
    agents = home / ".claude" / "agents" / "agents-environment-config"
    backup = home / ".agent-tools-backup-20250101_000000"
    backup.mkdir()
    (backup / "symlinks.txt").write_text(f"{agents} -> {tmp_path}/target\n", encoding="utf-8")
    assert _rollback_either(rollback, home, backup, monkeypatch)
    assert os.readlink(agents) == f"{tmp_path}/target"
    assert not os.path.lexists(home / ".cursor" / "rules" / "agents-environment-config")


def test_aec_rollback_reads_a_windows_record(tmp_path: Path, monkeypatch):
    """Codex r37: the old Python writer on Windows wrote str(Path) with backslashes and CRLF; it is this home's slot."""
    from pathlib import PureWindowsPath

    from aec.commands import agent_tools
    from aec.lib import config

    slot = PureWindowsPath(r"C:\Users\u\.claude\agents\agents-environment-config")
    monkeypatch.setattr(config, "IS_WINDOWS", True)
    monkeypatch.setattr(agent_tools, "_backup_slots", lambda: {"claude-agents": slot})
    (tmp_path / "symlinks.txt").write_bytes(b"c:\\users\\u\\.claude\\agents\\agents-environment-config -> C:\\old\\agents\r\n")
    assert agent_tools._read_backup(tmp_path) == ([(slot, "C:\\old\\agents")], [])
    (tmp_path / "symlinks.txt").write_bytes(b"D:\\other\\.claude\\agents\\agents-environment-config -> C:\\old\r\n")
    records, unreadable = agent_tools._read_backup(tmp_path)
    assert not records and unreadable


@pytest.mark.parametrize("rollback", ["script", "aec"])
def test_rollback_refuses_a_backup_with_no_record(tmp_path: Path, monkeypatch, rollback: str):
    """Codex r37: an empty links/ is refused before anything changes; ~/.agent-tools and the links stay."""
    home = _home(tmp_path)
    (home / ".agent-tools").mkdir()
    (home / ".agent-tools" / ".aec-managed").write_text("x", encoding="utf-8")
    (home / ".agent-tools" / "mine").write_text("keep", encoding="utf-8")
    rules = home / ".cursor" / "rules" / "agents-environment-config"
    rules.parent.mkdir(parents=True)
    rules.symlink_to(tmp_path / "now")
    backup = home / ".agent-tools-backup-20250101_000000"
    (backup / "links").mkdir(parents=True)
    assert not _rollback_either(rollback, home, backup, monkeypatch)
    assert (home / ".agent-tools" / "mine").read_text(encoding="utf-8") == "keep"
    assert os.readlink(rules) == str(tmp_path / "now")


def test_aec_rollback_keeps_the_current_link_when_the_backup_cannot_be_made(tmp_path: Path, monkeypatch):
    """Codex r37: a target the OS refuses (too long) leaves the current Cursor link and exits nonzero."""
    home = _home(tmp_path)
    rules = home / ".cursor" / "rules" / "agents-environment-config"
    rules.parent.mkdir(parents=True)
    rules.symlink_to(tmp_path / "now")
    backup = home / ".agent-tools-backup-20250101_000000"
    (backup / "links").mkdir(parents=True)
    (backup / "links" / "cursor-rules").write_text("/" + "a" * 8192, encoding="utf-8")
    assert not _rollback_either("aec", home, backup, monkeypatch)
    assert os.readlink(rules) == str(tmp_path / "now")
    assert [e.name for e in rules.parent.iterdir()] == [rules.name]


def _failing(tmp_path: Path, tool: str) -> str:
    """A PATH prefix whose <tool> fails, so a read through it must stop the script, not yield an empty record."""
    shim = tmp_path / "shim"
    shim.mkdir(exist_ok=True)
    (shim / tool).write_text("#!/bin/bash\nprintf /partial\nexit 1\n", encoding="utf-8")  # a partial read, then failure
    (shim / tool).chmod(0o755)
    return f"{shim}:"


@pytest.mark.parametrize("slot_kind", ["claude", "cursor"])
def test_migrate_stops_when_a_link_cannot_be_read(tmp_path: Path, slot_kind: str):
    """Codex r37: a failed readlink stops migrate before Step 5, so no link is removed with an empty record."""
    home = _home(tmp_path)
    if slot_kind == "claude":
        slot = home / ".claude" / "skills" / "agents-environment-config"
        target = str(REPO / ".claude" / "skills")
    else:
        slot = home / ".cursor" / "rules" / "agents-environment-config"
        slot.parent.mkdir(parents=True)
        target = str(tmp_path / "old")
    slot.symlink_to(target)
    env = {"HOME": str(home), "PATH": _failing(tmp_path, "readlink") + os.environ["PATH"]}
    migrated = subprocess.run(["bash", str(SCRIPT)], input="y\n", env=env, capture_output=True, encoding="utf-8")
    assert migrated.returncode != 0, migrated.stdout + migrated.stderr
    assert os.readlink(slot) == target
    assert not [f for f in home.glob(".agent-tools-backup-*/links/*") if f.read_bytes() == b""]


def test_rollback_refuses_a_record_it_cannot_read(tmp_path: Path, monkeypatch):
    """Codex r37: a failed cat refuses the backup instead of restoring a truncated target."""
    home = _home(tmp_path)
    agents = home / ".claude" / "agents" / "agents-environment-config"
    backup = home / ".agent-tools-backup-20250101_000000"
    (backup / "links").mkdir(parents=True)
    (backup / "links" / "claude-agents").write_text(f"{tmp_path}/t", encoding="utf-8")
    assert not _rollback_either("script", home, backup, monkeypatch, _failing(tmp_path, "cat"))
    assert not os.path.lexists(agents)


def test_rollback_counts_records_when_home_holds_a_newline(tmp_path: Path):
    """Codex r37: the backup listing counts record files, not lines of find output."""
    home = tmp_path / "a\nb"
    backup = home / ".agent-tools-backup-20250101_000000"
    (backup / "links").mkdir(parents=True)
    (backup / "links" / "claude-agents").write_text("/t", encoding="utf-8")
    listed = subprocess.run(["bash", str(ROLLBACK)], env={"HOME": str(home), "PATH": os.environ["PATH"]},
                            capture_output=True, encoding="utf-8")
    assert "(1 symlinks recorded)" in listed.stdout, listed.stdout
