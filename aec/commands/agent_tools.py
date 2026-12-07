"""Agent tools commands: aec agent-tools {setup|migrate|rollback}"""

import os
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
    symlinks_to_backup = [
        CLAUDE_DIR / "agents" / "agents-environment-config",
        CLAUDE_DIR / "skills" / "agents-environment-config",
        CURSOR_DIR / "rules" / "agents-environment-config",
        CURSOR_DIR / "commands" / "agents-environment-config",
    ]

    # setup no longer relinks the Claude agents slot, so only AEC's exact link leaves it; any other
    # link there (an alias, a private catalog) may carry per-agent links and is left alone, as in the shell script.
    from .install import is_aec_agents_catalog_target

    claude_agents_link = CLAUDE_DIR / "agents" / "agents-environment-config"

    backup_content = []
    recorded = {}  # slot -> raw link text, read once: the ownership check, the backup and the removal all use it
    for symlink in symlinks_to_backup:
        try:
            raw = os.readlink(symlink)
        except OSError:  # nothing there, or not a link: nothing to record
            continue
        if symlink == claude_agents_link and not is_aec_agents_catalog_target(raw, AGENT_TOOLS_DIR):
            Console.notice(f"Left alone: {symlink} -> {raw} is not AEC's catalog link")
            continue
        target = raw[4:] if os.name == "nt" and raw.startswith("\\\\?\\") else raw
        if "\n" in str(symlink) + target:
            # rollback reads one record per line: not recorded, so not removed
            Console.notice(f"Left alone: {symlink!r}: its path or target holds a newline")
            continue
        recorded[symlink] = raw
        backup_content.append(f"{symlink} -> {target}")
        if dry_run:
            Console.info(f"Would record: {symlink}")
        else:
            Console.success(f"Recorded: {symlink}")

    if not dry_run and backup_content:
        (backup_dir / "symlinks.txt").write_text("".join(f"{line}\n" for line in backup_content), encoding="utf-8")
        Console.success(f"Backup saved to: {backup_dir / 'symlinks.txt'}")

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

    symlinks_file = backup_path / "symlinks.txt"
    if not symlinks_file.exists():
        Console.error("No symlinks.txt found in backup directory")
        raise SystemExit(1)

    Console.print(f"Backup source: {Console.path(backup_path)}")

    # Show what will be restored
    Console.subheader("Backed up symlinks:")
    content = symlinks_file.read_text(encoding="utf-8")
    # "<slot> -> <target>" with <slot> one of the four links migrate records, matched whole (as the shell rollback
    # does), so a home or target holding " -> " splits one way only; any other line refuses the backup unchanged
    slots = [str(CLAUDE_DIR / "agents" / "agents-environment-config"), str(CLAUDE_DIR / "skills" / "agents-environment-config"),
             str(CURSOR_DIR / "rules" / "agents-environment-config"), str(CURSOR_DIR / "commands" / "agents-environment-config")]
    records, unreadable = [], []
    for line in content.splitlines():
        if not line:
            continue
        slot = next((s for s in slots if line.startswith(f"{s} -> ")), None)
        if slot is None:
            unreadable.append(line)
        else:
            records.append((slot, line[len(slot) + 4:]))
    for line in unreadable:
        Console.error(f"Not a record of a migrated link: {line!r}")
    if unreadable:
        Console.error("Nothing was changed; restore those links by hand")
        raise SystemExit(1)
    for slot, target in records:
        Console.print(f"  {slot} -> {target}")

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
    recorded = {slot for slot, _ in records}
    for symlink in symlinks_to_remove:
        if symlink.parent.parent == CLAUDE_DIR and str(symlink) not in recorded:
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
    for slot, raw_target in records:
        symlink_path = Path(slot)
        target = Path(raw_target)

        ensure_directory(symlink_path.parent)

        if target.exists():
            if create_symlink(target, symlink_path):
                Console.success(f"Restored: {symlink_path} -> {target}")
            else:
                Console.error(f"Failed to restore: {symlink_path}")
        else:
            Console.warning(f"Target doesn't exist, creating anyway: {symlink_path} -> {target}")
            create_symlink(target, symlink_path)

    Console.header("Rollback Complete")
    Console.success("Restored old symlink structure")
    Console.print(f"\nThe backup has been preserved at: {backup_path}")
    Console.print(f"\nTo re-run migration: {Console.cmd('aec agent-tools migrate')}")
