"""Agent tools commands: aec agent-tools {setup|migrate|rollback}"""

import os
import re
from datetime import datetime
from pathlib import Path

from ..lib import (
    Console,
    require_repo_root,
    AGENT_TOOLS_DIR,
    CLAUDE_DIR,
    CURSOR_DIR,
    VERSION,
    ensure_directory,
    create_symlink,
    remove_symlink,
    remove_link_if,
    is_symlink,
    is_our_symlink,
    get_symlink_target,
)
from ..lib.prompt_catalog.maintenance_area import (
    AGENT_TOOLS_MIGRATE_RERUN,
    AGENT_TOOLS_ROLLBACK_CONFIRM,
)
from ..lib.prompts import prompt


def _is_claude_installed() -> bool:
    """Check if Claude Code is installed."""
    import shutil
    return shutil.which("claude") is not None or CLAUDE_DIR.exists()


def _is_cursor_installed() -> bool:
    """Check if Cursor is installed."""
    from ..lib.config import IS_MACOS, IS_WINDOWS

    if CURSOR_DIR.exists() and (CURSOR_DIR / "extensions").exists():
        return True

    if IS_MACOS:
        return Path("/Applications/Cursor.app").exists()

    if IS_WINDOWS:
        # Check common Windows install locations
        local_app_data = Path.home() / "AppData" / "Local" / "Programs" / "cursor"
        return local_app_data.exists()

    return False


def _is_stale_managed_link(source: Path, target: Path) -> bool:
    """AEC's own link at target, but pointing somewhere other than source (repo moved or recloned).

    create_symlink() replaces an existing symlink, so the caller just re-creates it.
    """
    return is_our_symlink(target) and target.resolve() != source.resolve()


def setup(dry_run: bool = False) -> None:
    """Create ~/.agent-tools/ structure and symlinks.

    Args:
        dry_run: If True, report what would happen without making changes.
    """
    Console.header("Agent Tools Setup")

    if dry_run:
        Console.warning("DRY RUN MODE - No changes will be made\n")

    repo_root = require_repo_root()

    Console.print(f"Repository: {Console.path(repo_root)}")
    Console.print(f"Target: {Console.path(AGENT_TOOLS_DIR)}")

    if not dry_run:
        # Adopt pre-record links before any are touched, so the legacy
        # heuristic is retired even when nothing below needs creating.
        from ..lib.managed_symlinks import persist_legacy_migration

        try:
            persist_legacy_migration()
        except OSError as exc:
            Console.warning(f"Could not write symlink ownership record: {exc}")

    # Create directory structure
    Console.subheader("Creating ~/.agent-tools/ structure...")

    for subdir in ["rules", "agents", "skills", "commands"]:
        target = AGENT_TOOLS_DIR / subdir
        if dry_run:
            if not target.exists():
                Console.info(f"Would create: {target}")
            else:
                Console.success(f"{target} (already exists)")
        else:
            ensure_directory(target)

    if not dry_run:
        Console.success("Created ~/.agent-tools/ directory structure")

    # Create marker file
    marker = AGENT_TOOLS_DIR / ".aec-managed"
    if dry_run:
        Console.info(f"Would create: {marker}")
    else:
        marker.write_text(
            f"# This directory is managed by agents-environment-config\n"
            f"# Created: {datetime.utcnow().isoformat()}Z\n"
            f"# Source: {repo_root}\n"
            f"# Version: {VERSION}\n"
        )
        Console.success("Created .aec-managed marker file")

    # Create repo symlinks
    Console.subheader("Creating repo symlinks in ~/.agent-tools/...")

    symlinks = [
        (repo_root / ".agent-rules", AGENT_TOOLS_DIR / "rules" / "agents-environment-config", "Rules"),
        (repo_root / ".claude" / "agents", AGENT_TOOLS_DIR / "agents" / "agents-environment-config", "Agents"),
        (repo_root / ".cursor" / "commands", AGENT_TOOLS_DIR / "commands" / "agents-environment-config", "Commands"),
    ]

    for source, target, name in symlinks:
        if not source.exists():
            Console.warning(f"{name}: source not found ({source})")
            continue

        if is_symlink(target) and not _is_stale_managed_link(source, target):
            Console.success(f"{name} (agents-environment-config) (already linked)")
        elif dry_run:
            Console.info(f"Would create symlink: {target} -> {source}")
        else:
            if create_symlink(source, target):
                Console.success(f"{name} (agents-environment-config)")
            else:
                Console.error(f"Failed to create {name} symlink")

    # Configure agent-specific symlinks
    Console.subheader("Configuring agent-specific symlinks...")

    if _is_claude_installed():
        Console.print("Claude Code detected - configuring...")
        if not dry_run:
            ensure_directory(CLAUDE_DIR / "agents")
            ensure_directory(CLAUDE_DIR / "skills")
        else:
            if not (CLAUDE_DIR / "agents").exists():
                Console.info(f"Would create: {CLAUDE_DIR / 'agents'}")
            if not (CLAUDE_DIR / "skills").exists():
                Console.info(f"Would create: {CLAUDE_DIR / 'skills'}")

        # No whole-catalog link into ~/.claude/agents: Claude Code lists every agent found there
        # in every prompt (~300 agents, ~17k tokens per turn). Agents install one at a time with
        # `aec install agent <name> [-g]`, like skills; `aec install` removes the old link.
    else:
        Console.info("Claude Code not detected - skipping Claude symlinks")

    if _is_cursor_installed():
        Console.print("Cursor detected - configuring...")
        if not dry_run:
            ensure_directory(CURSOR_DIR / "rules")
        elif not (CURSOR_DIR / "rules").exists():
            Console.info(f"Would create: {CURSOR_DIR / 'rules'}")

        # Cursor rules point directly to repo (needs frontmatter)
        cursor_rules_src = repo_root / ".cursor" / "rules"
        cursor_rules_dst = CURSOR_DIR / "rules" / "agents-environment-config"

        if is_symlink(cursor_rules_dst) and not _is_stale_managed_link(cursor_rules_src, cursor_rules_dst):
            Console.success("Cursor rules (with frontmatter) (already linked)")
        elif dry_run:
            Console.info(f"Would create symlink: {cursor_rules_dst} -> {cursor_rules_src}")
        else:
            if create_symlink(cursor_rules_src, cursor_rules_dst):
                Console.success("Cursor rules (with frontmatter)")
            else:
                Console.error("Failed to create Cursor rules symlink")

        # NOTE: ~/.cursor/commands/ is documented but NOT WORKING in Cursor
        Console.info("Cursor global commands not supported (known Cursor bug)")
    else:
        Console.info("Cursor not detected - skipping Cursor symlinks")

    # Summary
    if not dry_run:
        Console.header("Setup Complete")
        Console.success("~/.agent-tools/ directory structure created")
        Console.print()
        Console.print("Directory Structure:")
        Console.print("  ~/.agent-tools/")
        Console.print("  ├── .aec-managed              # Marker file")
        Console.print("  ├── rules/")
        Console.print("  │   ├── agents-environment-config/ → repo/.agent-rules/")
        Console.print("  │   └── [your rules here]")
        Console.print("  ├── agents/")
        Console.print("  │   └── agents-environment-config/ → repo/.claude/agents/")
        Console.print("  ├── skills/")
        Console.print("  │   └── [managed by: aec skills]")
        Console.print("  └── commands/")
        Console.print("      └── [for future use - Cursor global commands currently broken]")


def _backup_slots() -> dict:
    """The links migrate records, by the name of their file under <backup>/links/."""
    return {
        "claude-agents": CLAUDE_DIR / "agents" / "agents-environment-config",
        "claude-skills": CLAUDE_DIR / "skills" / "agents-environment-config",
        "cursor-rules": CURSOR_DIR / "rules" / "agents-environment-config",
        "cursor-commands": CURSOR_DIR / "commands" / "agents-environment-config",
    }


def _read_backup(backup_path: Path) -> tuple:
    """(records, unreadable): records are (slot, raw target) for this HOME's slots, unreadable names what refuses
    the backup. links/<kind> holds the exact target bytes; an older backup's symlinks.txt is read as the shell
    rollback reads it: LF-separated lines, one trailing CR dropped, and a line is a record only when the text
    before one of its " -> " is this HOME's own slot path (_same_slot_path), so no suffix search can pick
    another slot. A backup with no record, or a record made under another home, refuses."""
    slots = _backup_slots()
    records, unreadable, seen = [], [], set()

    def add(kind, target, shown):
        if kind in seen:
            unreadable.append(f"a second record for {kind}: {shown!r}")
        elif not target:
            unreadable.append(f"an empty target for {kind}: {shown!r}")
        elif "\0" in target:  # no link can hold a NUL; os.symlink would raise ValueError after the prompt
            unreadable.append(f"a NUL byte in the target for {kind}: {shown!r}")
        else:
            seen.add(kind)
            records.append((slots[kind], target))

    links = backup_path / "links"
    if links.is_dir():
        for entry in sorted(links.iterdir()):
            if entry.name not in slots or entry.is_symlink() or not entry.is_file():
                unreadable.append(f"not a record of a migrated link: {str(entry)!r}")
        for kind in slots:  # the order migrate records them
            entry = links / kind
            if entry.is_file() and not entry.is_symlink():
                add(kind, os.fsdecode(entry.read_bytes()), str(entry))
    else:
        for raw_line in (backup_path / "symlinks.txt").read_bytes().split(b"\n"):
            line = os.fsdecode(raw_line[:-1] if raw_line.endswith(b"\r") else raw_line)
            if not line:
                continue
            # At most one split can match: two prefixes of one line differ by a " -> ", which no spelling removes.
            found = [(kind, line[at + 4:]) for kind, slot in slots.items()
                     for at in _arrow_positions(line) if _same_slot_path(line[:at], str(slot))]
            if not found:
                unreadable.append(f"not a record of a migrated link in this home ({Path.home()}): {line!r}")
                continue
            add(*found[0], line)
    if not records and not unreadable:
        unreadable.append("no record of a migrated link")
    return records, unreadable


def _arrow_positions(line: str) -> list:
    """Every index of " -> " in line."""
    at, found = line.find(" -> "), []
    while at != -1:
        found.append(at)
        at = line.find(" -> ", at + 1)
    return found


def _same_slot_path(recorded: str, slot: str) -> bool:
    """Whether a released migrate's record path names this slot: the shell writer wrote $HOME literally (a trailing
    slash gives example//.claude), the Python writer str(Path) on its platform (backslashes on Windows)."""
    from ..lib.config import IS_WINDOWS

    if IS_WINDOWS:
        import ntpath

        return ntpath.normcase(ntpath.normpath(recorded)) == ntpath.normcase(ntpath.normpath(slot))
    return re.sub("/+", "/", recorded) == re.sub("/+", "/", slot)


def migrate(dry_run: bool = False) -> None:
    """Migrate from old symlink structure to new."""
    Console.header("Agent Tools Migration")

    if dry_run:
        Console.warning("DRY RUN MODE - No changes will be made\n")

    repo_root = require_repo_root()

    # Check if already migrated
    marker = AGENT_TOOLS_DIR / ".aec-managed"
    if marker.exists():
        Console.info("Migration marker found - structure already exists")

        response = prompt(
            AGENT_TOOLS_MIGRATE_RERUN,
            "Re-run migration to update symlinks? [y/N]: ",
            type="yes_no",
            default=False,
        ).strip().lower()

        if response != "y":
            Console.warning("Migration skipped")
            return

    # Create backup
    # the pid keeps two runs in one second from sharing a backup
    timestamp = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{os.getpid()}"
    backup_dir = Path.home() / f".agent-tools-backup-{timestamp}"

    Console.subheader("Recording existing symlinks for backup...")

    if not dry_run:
        ensure_directory(backup_dir)

    # Find and backup existing symlinks
    symlinks_to_backup = _backup_slots()

    # setup no longer relinks the Claude agents slot, so only AEC's exact link leaves it; any other
    # link there (an alias, a private catalog) may carry per-agent links and is left alone, as in the shell script.
    from .install import is_aec_agents_catalog_target

    claude_agents_link = CLAUDE_DIR / "agents" / "agents-environment-config"

    backup_content = {}  # kind -> the target as rollback restores it
    recorded = {}  # slot -> raw link text, read once: the ownership check, the backup and the removal all use it
    for kind, symlink in symlinks_to_backup.items():
        try:
            raw = os.readlink(symlink)
        except OSError:  # nothing there, or not a link: nothing to record
            continue
        if symlink == claude_agents_link and not is_aec_agents_catalog_target(raw, AGENT_TOOLS_DIR):
            Console.notice(f"Left alone: {symlink} -> {raw} is not AEC's catalog link")
            continue
        target = raw[4:] if os.name == "nt" and raw.startswith("\\\\?\\") else raw
        recorded[symlink] = raw
        backup_content[kind] = target
        if dry_run:
            Console.info(f"Would record: {symlink}")
        else:
            Console.success(f"Recorded: {symlink}")

    if not dry_run and backup_content:
        # one file per link, the exact target bytes with no terminator, as scripts/migrate-to-agent-tools.sh writes
        ensure_directory(backup_dir / "links")
        for kind, target in backup_content.items():
            (backup_dir / "links" / kind).write_bytes(os.fsencode(target))
        Console.success(f"Backup saved to: {backup_dir / 'links'}")

    # Remove old symlinks
    Console.subheader("Removing old symlinks...")
    for symlink, raw in recorded.items():
        if dry_run:
            Console.info(f"Would remove: {symlink}")
            continue
        outcome, kept = remove_link_if(symlink, lambda now, raw=raw: now == raw)
        if outcome == "removed":
            Console.success(f"Removed: {symlink}")
        elif outcome == "kept":
            Console.notice(f"Left alone: {symlink} changed after the backup; it is kept at {kept}")
        elif outcome == "absent":
            Console.notice(f"Left alone: {symlink} was removed after the backup")
        elif outcome == "failed":
            Console.warning(f"Left alone: {symlink} could not be removed ({kept})")
        else:
            Console.notice(f"Left alone: {symlink} changed after the backup; not removed")

    # Run setup to create new structure
    if not dry_run:
        setup()

    Console.header("Migration Summary")
    if dry_run:
        Console.warning("DRY RUN COMPLETE - No changes were made")
        Console.print("\nRun without --dry-run to apply changes.")
    else:
        Console.success("Migration completed successfully")
        Console.print(f"\nBackup: {Console.path(backup_dir)}")
        Console.print(f"\nTo rollback: {Console.cmd(f'aec agent-tools rollback {backup_dir}')}")


def rollback(backup_dir: str) -> None:
    """Rollback migration from a backup."""
    Console.header("Agent Tools Rollback")

    backup_path = Path(backup_dir)

    if not backup_path.exists():
        Console.error(f"Backup directory not found: {backup_path}")
        raise SystemExit(1)

    if not (backup_path / "links").is_dir() and not (backup_path / "symlinks.txt").exists():
        Console.error("No links/ or symlinks.txt found in backup directory")
        raise SystemExit(1)

    Console.print(f"Backup source: {Console.path(backup_path)}")

    # Show what will be restored
    Console.subheader("Backed up symlinks:")
    records, unreadable = _read_backup(backup_path)
    for problem in unreadable:
        Console.error(f"Cannot restore exactly: {problem}")
    if unreadable:
        Console.error("Nothing was changed; restore those links by hand")
        raise SystemExit(1)
    for slot, target in records:
        Console.print(f"  {slot} -> {target!r}")

    Console.print()
    Console.warning("This will:")
    Console.print("  1. Remove current ~/.agent-tools/ directory")
    Console.print("  2. Remove current agent symlinks")
    Console.print("  3. Restore the old symlinks from backup")
    Console.print()

    response = prompt(
        AGENT_TOOLS_ROLLBACK_CONFIRM,
        "Continue with rollback? [y/N]: ",
        type="yes_no",
        default=False,
    ).strip().lower()

    if response != "y":
        Console.warning("Rollback cancelled")
        return

    # Remove current symlinks
    Console.subheader("Removing current symlinks...")
    symlinks_to_remove = [
        CLAUDE_DIR / "agents" / "agents-environment-config",
        CLAUDE_DIR / "skills" / "agents-environment-config",
        CURSOR_DIR / "rules" / "agents-environment-config",
        CURSOR_DIR / "commands" / "agents-environment-config",
        AGENT_TOOLS_DIR / "rules" / "agents-environment-config",
        AGENT_TOOLS_DIR / "agents" / "agents-environment-config",
        AGENT_TOOLS_DIR / "skills" / "agents-environment-config",
        AGENT_TOOLS_DIR / "commands" / "agents-environment-config",
    ]

    # migrate removes a Claude slot only when it records it, and never recreates it, so a Claude slot
    # the backup does not list (an alias migrate left alone, or a later link) is not rollback's to remove.
    # A recorded slot keeps its current link until the restore below replaces it.
    recorded = {slot for slot, _ in records}
    for symlink in symlinks_to_remove:
        if symlink in recorded or (symlink.parent.parent == CLAUDE_DIR and symlink not in recorded):
            continue
        if is_symlink(symlink):
            remove_symlink(symlink)
            Console.success(f"Removed: {symlink}")

    # Remove ~/.agent-tools/ if managed by us
    Console.subheader("Removing ~/.agent-tools/...")
    marker = AGENT_TOOLS_DIR / ".aec-managed"
    if marker.exists():
        import shutil
        shutil.rmtree(AGENT_TOOLS_DIR)
        Console.success("Removed ~/.agent-tools/")
    else:
        Console.warning("~/.agent-tools/ doesn't have .aec-managed marker - preserving")

    # Restore old symlinks
    Console.subheader("Restoring old symlinks...")
    from ..lib.config import IS_WINDOWS

    failed = []
    for symlink_path, raw_target in records:
        ensure_directory(symlink_path.parent)
        # The new link is made beside the slot and renamed over it, so a link the filesystem refuses leaves the
        # current one in place.
        staged = symlink_path.with_name(f".{symlink_path.name}.aec-restore-{os.getpid()}")
        try:
            if IS_WINDOWS:  # a junction needs no admin rights; create_symlink makes one
                if not create_symlink(Path(raw_target), staged):
                    raise OSError(f"could not create a junction at {staged}")
                # shortcut: Windows cannot rename a junction over another, so the current one goes first;
                # a failed rename then leaves the slot empty. Upgrade if rollback is used on Windows.
                if is_symlink(symlink_path):
                    remove_symlink(symlink_path)
            else:
                # the raw text, not a Path: Path() would normalize it (a//b, a trailing /)
                os.symlink(raw_target, staged)
            os.replace(staged, symlink_path)
        except OSError as e:
            failed.append(symlink_path)
            Console.error(f"Failed to restore: {symlink_path} -> {raw_target!r}: {e.strerror or e}")
            if os.path.lexists(staged):
                remove_symlink(staged)
            continue
        if os.path.exists(os.path.join(symlink_path.parent, raw_target)):
            Console.success(f"Restored: {symlink_path} -> {raw_target!r}")
        else:
            Console.warning(f"Restored, but the target does not exist: {symlink_path} -> {raw_target!r}")

    if failed:
        Console.error(f"Rollback incomplete: {len(failed)} link(s) not restored; each slot above kept its current link")
        Console.print(f"The backup is preserved at: {backup_path}")
        raise SystemExit(1)

    Console.header("Rollback Complete")
    Console.success("Restored old symlink structure")
    Console.print(f"\nThe backup has been preserved at: {backup_path}")
    Console.print(f"\nTo re-run migration: {Console.cmd('aec agent-tools migrate')}")
