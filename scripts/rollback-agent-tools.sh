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
echo "  Restore each backed-up symlink into its slot when the slot is empty. A slot that holds"
echo "  another link is replaced only if you answer y when shown both targets; anything else is"
echo "  left alone and reported. Nothing else is removed: ~/.agent-tools/ and every other link stay."
echo ""
echo -e "${BLUE}Note:${NC} Your custom content was never moved, so it's still in place."
echo ""
printf "Continue with rollback? (y/N): "  # read -p prints nothing when stdin is not a terminal
read -r REPLY || REPLY=""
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

# Rollback cannot tell who made a link that is in a slot now, so it never decides: the person does.
# symlinks.txt is read on fd 3 so the answers come from stdin.
# shortcut: one "path -> target" per line cannot hold a newline in a path or target; O4's manifest fixes that.
while IFS= read -r line <&3; do
    symlink_path="${line%% -> *}"
    symlink_target="${line#* -> }"
    [ "$symlink_path" != "$line" ] || continue

    if [ -n "$symlink_path" ] && [ -n "$symlink_target" ]; then
        if [ -L "$symlink_path" ]; then
            raw_target "$symlink_path"
            current="$RAW"
            if [ "$current" = "$symlink_target" ]; then
                echo -e "  ${GREEN}✓${NC} Already in place: $symlink_path → $symlink_target"
                continue
            fi
            # %q: escapes and control characters show as typed, so the two targets never look alike
            printf "  ${YELLOW}?${NC} %q now → %q\n" "$symlink_path" "$current"
            printf "      backup → %q\n" "$symlink_target"
            printf "      Replace it with the backed-up link? (y/N): "
            read -r answer || answer=""
            if [[ ! $answer =~ ^[Yy]$ ]]; then
                printf "  ${YELLOW}!${NC} Left alone: %q → %q; not restored\n" "$symlink_path" "$current"
                continue
            fi
            # The slot may have changed while the prompt waited; consent covered only what was shown.
            if [ ! -L "$symlink_path" ] || { raw_target "$symlink_path"; [ "$RAW" != "$current" ]; }; then
                printf "  ${YELLOW}!${NC} Left alone: %q changed while waiting; not restored\n" "$symlink_path"
                continue
            fi
            # Move the entry aside before deleting it, so the entry checked is the entry deleted; one
            # swapped in after the check above is kept and named, never removed.
            aside_dir="$(mktemp -d "$(dirname "$symlink_path")/.aec-rollback.XXXXXX")"
            if ! mv -- "$symlink_path" "$aside_dir/old" 2>/dev/null; then
                rmdir -- "$aside_dir"
                printf "  ${YELLOW}!${NC} Left alone: %q changed while waiting; not restored\n" "$symlink_path"
                continue
            fi
            if [ -L "$aside_dir/old" ] && { raw_target "$aside_dir/old"; [ "$RAW" = "$current" ]; }; then
                rm -- "$aside_dir/old"
                rmdir -- "$aside_dir"
            else
                printf "  ${YELLOW}!${NC} Left alone: %q changed while waiting; it is kept at %q; not restored\n" "$symlink_path" "$aside_dir/old"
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
        # --: a target spelled like an option (-f) is a target. ln -s without -f never replaces what is there.
        # shortcut: a directory created at the slot in the instant since the move gets the link inside it; reported below, not undone.
        if ! ln -s -- "$symlink_target" "$symlink_path" 2>/dev/null || [ ! -L "$symlink_path" ]; then
            printf "  ${YELLOW}!${NC} Not restored: %q was taken again\n" "$symlink_path"
            continue
        fi
        if [ -e "$resolved" ]; then
            echo -e "  ${GREEN}✓${NC} Restored: $symlink_path → $symlink_target"
        else
            echo -e "  ${YELLOW}⚠${NC} Restored, but the target does not exist: $symlink_path → $symlink_target"
        fi
    fi
done 3< "$BACKUP_DIR/symlinks.txt"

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
