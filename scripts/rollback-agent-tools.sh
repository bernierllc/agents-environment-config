#!/bin/bash
# Rollback script for ~/.agent-tools/ migration
# Restores symlinks from a backup created by migrate-to-agent-tools.sh

set -e

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Target directories
AGENT_TOOLS_DIR="$HOME/.agent-tools"
CLAUDE_DIR="$HOME/.claude"
CURSOR_DIR="$HOME/.cursor"

# Check for backup directory argument
BACKUP_DIR="$1"

if [ -z "$BACKUP_DIR" ]; then
    echo -e "${BLUE}=== Agent Tools Rollback ===${NC}\n"
    echo -e "${YELLOW}Usage: $0 <backup-directory>${NC}"
    echo ""
    echo "Available backups:"
    FOUND_BACKUPS=false
    for dir in "$HOME"/.agent-tools-backup-*; do
        if [ -d "$dir" ]; then
            FOUND_BACKUPS=true
            # Show timestamp and what's in the backup
            if [ -f "$dir/symlinks.txt" ]; then
                SYMLINK_COUNT=$(wc -l < "$dir/symlinks.txt" | tr -d ' ')
                echo "  $dir ($SYMLINK_COUNT symlinks recorded)"
            else
                echo "  $dir (no symlinks.txt found)"
            fi
        fi
    done
    if [ "$FOUND_BACKUPS" = false ]; then
        echo "  (no backups found)"
    fi
    echo ""
    echo "Example:"
    echo "  $0 ~/.agent-tools-backup-20250205_143022"
    exit 1
fi

# Verify backup directory exists
if [ ! -d "$BACKUP_DIR" ]; then
    echo -e "${RED}Error: Backup directory not found: $BACKUP_DIR${NC}"
    exit 1
fi

# Check for symlinks.txt
if [ ! -f "$BACKUP_DIR/symlinks.txt" ]; then
    echo -e "${RED}Error: No symlinks.txt found in backup directory${NC}"
    echo "This backup may be from an older version or corrupted."
    exit 1
fi

echo -e "${BLUE}=== Agent Tools Rollback ===${NC}\n"
echo -e "Backup source: ${GREEN}$BACKUP_DIR${NC}\n"

# Show what was backed up
echo -e "${BLUE}Backed up symlinks:${NC}"
cat "$BACKUP_DIR/symlinks.txt" | while read -r line; do
    echo "  $line"
done
echo ""

# Confirm
echo -e "${YELLOW}WARNING: This will:${NC}"
echo "  Restore each backed-up symlink into its slot when the slot is empty, or when it holds"
echo "  the exact link migration put there. Any other entry is left alone and reported."
echo "  Nothing else is removed: ~/.agent-tools/ and every other link stay in place."
echo ""
echo -e "${BLUE}Note:${NC} Your custom content was never moved, so it's still in place."
echo ""
read -p "Continue with rollback? (y/N): " -n 1 -r
echo
if [[ ! $REPLY =~ ^[Yy]$ ]]; then
    echo -e "\n${YELLOW}Rollback cancelled${NC}"
    exit 0
fi

# --- Restore old symlinks ---
echo -e "\n${BLUE}Restoring old symlinks...${NC}\n"

# raw_target <path>: sets RAW to the link text byte for byte. -n: no delimiter on GNU or BSD; the
# sentinel keeps trailing newlines, and RAW is a variable because $(...) around it would strip them again.
raw_target() {
    RAW="$(readlink -n "$1"; printf x)"
    RAW="${RAW%x}"
}

# migration_link_for <slot>: sets MIGRATED to the exact link the migration that made this backup left
# in that slot, or empty when it left the slot empty. This version writes created.txt beside symlinks.txt.
# An older backup has none; older migrations always wrote these links, and the Cursor rules link named
# the checkout, which only the marker records (it may name a later setup's checkout, whose link is AEC's too).
MIGRATED_REPO_ROOT=""
if [ -f "$AGENT_TOOLS_DIR/.aec-managed" ]; then
    MIGRATED_REPO_ROOT="$(sed -n 's/^# Source: //p' "$AGENT_TOOLS_DIR/.aec-managed" | head -1)"
fi
migration_link_for() {
    MIGRATED=""
    if [ -f "$BACKUP_DIR/created.txt" ]; then
        while IFS= read -r entry; do
            case "$entry" in "$1 -> "*) MIGRATED="${entry#"$1 -> "}"; return 0 ;; esac
        done < "$BACKUP_DIR/created.txt"
        return 0
    fi
    case "$1" in
        "$CLAUDE_DIR/agents/agents-environment-config") MIGRATED="$AGENT_TOOLS_DIR/agents/agents-environment-config" ;;
        "$CLAUDE_DIR/skills/agents-environment-config") MIGRATED="$AGENT_TOOLS_DIR/skills/agents-environment-config" ;;
        "$CURSOR_DIR/commands/agents-environment-config") MIGRATED="$AGENT_TOOLS_DIR/commands/agents-environment-config" ;;
        "$CURSOR_DIR/rules/agents-environment-config") [ -n "$MIGRATED_REPO_ROOT" ] && MIGRATED="$MIGRATED_REPO_ROOT/.cursor/rules" ;;
    esac
    return 0
}

while IFS= read -r line; do
    # Parse "path -> target" format
    symlink_path=$(echo "$line" | cut -d' ' -f1)
    symlink_target=$(echo "$line" | cut -d'>' -f2 | sed 's/^ //')

    if [ -n "$symlink_path" ] && [ -n "$symlink_target" ]; then
        if [ -L "$symlink_path" ]; then
            raw_target "$symlink_path"
            current="$RAW"
            migration_link_for "$symlink_path"
            migrated="$MIGRATED"
            if [ "$current" = "$symlink_target" ]; then
                echo -e "  ${GREEN}✓${NC} Already in place: $symlink_path → $symlink_target"
                continue
            elif [ -n "$migrated" ] && [ "$current" = "$migrated" ]; then
                rm "$symlink_path"
            else
                echo -e "  ${YELLOW}!${NC} Left alone: $symlink_path → $current (not the link migration made); not restored"
                continue
            fi
        elif [ -e "$symlink_path" ]; then
            echo -e "  ${YELLOW}!${NC} Left alone: $symlink_path exists and is not a symlink; not restored"
            continue
        fi
        mkdir -p "$(dirname "$symlink_path")"

        # A relative target is relative to the link's directory, not to the cwd
        case "$symlink_target" in
            /*) resolved="$symlink_target" ;;
            *) resolved="$(dirname "$symlink_path")/$symlink_target" ;;
        esac
        ln -s "$symlink_target" "$symlink_path"
        if [ -e "$resolved" ]; then
            echo -e "  ${GREEN}✓${NC} Restored: $symlink_path → $symlink_target"
        else
            echo -e "  ${YELLOW}⚠${NC} Restored, but the target does not exist: $symlink_path → $symlink_target"
        fi
    fi
done < "$BACKUP_DIR/symlinks.txt"

if [ -d "$AGENT_TOOLS_DIR" ]; then
    echo -e "\n  ${BLUE}Note:${NC} ~/.agent-tools/ is kept; links may still resolve through it."
    echo "  Delete it yourself once nothing points into it."
fi

# --- Summary ---
echo -e "\n${BLUE}=== Rollback Complete ===${NC}\n"
echo -e "${GREEN}✓${NC} Restored the backed-up symlinks that could be restored"
echo ""
echo -e "${BLUE}Note:${NC} The backup directory has been preserved at:"
echo "  $BACKUP_DIR"
echo ""
echo "You can delete it manually if no longer needed:"
echo "  rm -rf \"$BACKUP_DIR\""
echo ""
echo -e "${BLUE}To re-run the migration:${NC}"
echo "  ./scripts/migrate-to-agent-tools.sh"
echo ""
