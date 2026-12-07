#!/bin/bash
# Migration script for existing users to the new ~/.agent-tools/ structure
# Safely backs up existing symlinks, preserves user content IN PLACE, and creates new symlinks
#
# IMPORTANT: User content is NOT moved - it stays in agent-specific directories
# where the agents can find it. Only our symlinks are reorganized.

set -e

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Get the repository root
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
# shellcheck source-path=SCRIPTDIR source=_aec-links.sh
source "$SCRIPT_DIR/_aec-links.sh"

# Target directories
AGENT_TOOLS_DIR="$HOME/.agent-tools"
CLAUDE_DIR="$HOME/.claude"
CURSOR_DIR="$HOME/.cursor"

# Timestamp for backups
TIMESTAMP="$(date +%Y%m%d_%H%M%S)_$$"  # the pid keeps two runs in one second from sharing a backup
BACKUP_DIR="$HOME/.agent-tools-backup-$TIMESTAMP"
RECORDED=false  # true once this run writes a link to the backup manifest
# shellcheck disable=SC2034  # read in Step 5 through ${!recorded_var}
RECORDED_agents=""  # the Claude link text Step 3 read and recorded; Step 5 removes only this
# shellcheck disable=SC2034
RECORDED_skills=""

# Flags
DRY_RUN=false
VERBOSE=false

# Parse arguments
while [[ $# -gt 0 ]]; do
    case $1 in
        --dry-run)
            DRY_RUN=true
            shift
            ;;
        --verbose|-v)
            VERBOSE=true
            shift
            ;;
        --help|-h)
            echo "Usage: $0 [--dry-run] [--verbose]"
            echo ""
            echo "Migrates existing agent configurations to the new ~/.agent-tools/ structure."
            echo ""
            echo "Options:"
            echo "  --dry-run   Preview changes without making them"
            echo "  --verbose   Show detailed output"
            echo "  --help      Show this help message"
            echo ""
            echo "IMPORTANT: User content is NOT moved - it stays where agents can find it."
            echo "Only the agents-environment-config symlinks are reorganized."
            echo ""
            exit 0
            ;;
        *)
            echo "Unknown option: $1"
            echo "Use --help for usage information"
            exit 1
            ;;
    esac
done

echo -e "${BLUE}=== Agent Tools Migration ===${NC}\n"

if [ "$DRY_RUN" = true ]; then
    echo -e "${YELLOW}DRY RUN MODE - No changes will be made${NC}\n"
fi

echo -e "Repository: ${GREEN}$REPO_ROOT${NC}"
echo -e "Target: ${GREEN}$AGENT_TOOLS_DIR${NC}\n"

# --- Helper Functions ---

is_our_symlink() {
    # Check if a symlink points to something in agents-environment-config
    local path="$1"
    if [ -L "$path" ]; then
        local target=$(readlink "$path")
        if [[ "$target" == *"agents-environment-config"* ]] || \
           [[ "$target" == *".agent-tools"* ]]; then
            return 0
        fi
    fi
    return 1
}

# backup_symlink <kind> <path> [raw]: writes the link text, byte for byte with no terminator, to
# $BACKUP_DIR/links/<kind> (claude-agents, claude-skills, cursor-rules, cursor-commands). One file per link needs
# no parsing, so any byte a path or target can hold (newline, CR, " -> ") survives. Optional raw: the text the
# caller already read, recorded as is.
backup_symlink() {
    local kind="$1" path="$2"
    shift 2

    if [ $# -lt 1 ] && [ ! -L "$path" ]; then
        return 0
    fi

    if [ "$DRY_RUN" = true ]; then
        echo -e "  ${BLUE}[DRY RUN]${NC} Would record symlink: $path"
        return 0
    fi

    mkdir -p "$BACKUP_DIR/links"
    local target
    if [ $# -ge 1 ]; then
        target="$1"
    else
        # the sentinel keeps trailing newlines that belong to the target; && so a failed read is not an empty record
        target="$(readlink -n "$path" && printf x)" || { echo -e "  ${RED}✗${NC} Could not read the link: $path" >&2; exit 1; }
        target="${target%x}"
    fi
    printf '%s' "$target" > "$BACKUP_DIR/links/$kind"
    RECORDED=true
    echo -e "  ${GREEN}✓${NC} Recorded symlink: $path"
}

remove_symlink() {
    local path="$1"
    local description="$2"
    shift 2  # any further arguments: the only link targets AEC wrote here; other links are left alone

    if [ ! -L "$path" ]; then
        return 0  # nothing to remove, e.g. a rerun now that the Claude links are no longer recreated
    fi

    if [ $# -gt 0 ] && ! is_aec_written_link "$path" "$@"; then
        echo -e "  ${YELLOW}!${NC} Left alone: $description ($path -> $(readlink "$path") is not the link AEC recorded)"
        return 0
    fi

    if [ "$DRY_RUN" = true ]; then
        echo -e "  ${BLUE}[DRY RUN]${NC} Would remove symlink: $path"
        return 0
    fi

    if [ $# -eq 0 ]; then
        rm "$path"  # a slot with no table of AEC's targets yet (plans/2026-12-06-catalog-link-ownership.md, O3)
    else
        rc=0
        remove_aec_link "$path" "$@" || rc=$?
        case $rc in
            0) ;;
            2) printf "  ${YELLOW}!${NC} Left alone: %s; %q changed while it was being removed; it is kept at %q\n" "$description" "$path" "$KEPT"
               return 0 ;;
            3) printf "  ${YELLOW}!${NC} Left alone: %s; %q could not be moved aside to remove it safely\n" "$description" "$path"
               return 0 ;;
            *) printf "  ${YELLOW}!${NC} Left alone: %s; %q changed before it could be removed\n" "$description" "$path"
               return 0 ;;
        esac
    fi
    echo -e "  ${GREEN}✓${NC} Removed: $description ($path)"
}

create_dir() {
    local path="$1"

    if [ "$DRY_RUN" = true ]; then
        echo -e "  ${BLUE}[DRY RUN]${NC} Would create: $path"
        return 0
    fi

    mkdir -p "$path"
}

create_symlink() {
    local source="$1"
    local target="$2"
    local description="$3"

    if [ ! -e "$source" ]; then
        echo -e "  ${YELLOW}⚠${NC} Skipping $description: source not found ($source)"
        return 1
    fi

    if [ "$DRY_RUN" = true ]; then
        echo -e "  ${BLUE}[DRY RUN]${NC} Would symlink: $target → $source"
        return 0
    fi

    if [ -e "$target" ] || [ -L "$target" ]; then
        if [ -L "$target" ]; then
            rm "$target"
        else
            echo -e "  ${YELLOW}⚠${NC} $target exists and is not a symlink - skipping"
            return 1
        fi
    fi

    mkdir -p "$(dirname "$target")"
    ln -s "$source" "$target"
    echo -e "  ${GREEN}✓${NC} $description"
}

detect_user_content() {
    # Find user content (not our symlinks) in agent directories
    local user_content=()

    for dir in "$CLAUDE_DIR/agents" "$CLAUDE_DIR/skills" "$CURSOR_DIR/rules" "$CURSOR_DIR/commands"; do
        if [ -d "$dir" ]; then
            for item in "$dir"/*; do
                if [ -e "$item" ] && ! is_our_symlink "$item"; then
                    user_content+=("$item")
                fi
            done
        fi
    done

    printf '%s\n' "${user_content[@]}"
}

# --- Step 1: Check if migration is already complete ---
echo -e "${BLUE}Step 1: Checking migration status...${NC}\n"

if [ -f "$AGENT_TOOLS_DIR/.aec-managed" ]; then
    echo -e "  ${GREEN}✓${NC} Migration marker found - structure already exists"
    echo ""
    read -p "Re-run migration to update symlinks? (y/N): " -n 1 -r
    echo
    if [[ ! $REPLY =~ ^[Yy]$ ]]; then
        echo -e "\n${YELLOW}Migration skipped${NC}"
        exit 0
    fi
else
    echo -e "  ${YELLOW}!${NC} Migration marker not found - proceeding with migration"
fi

# --- Step 2: Check for user content ---
echo -e "\n${BLUE}Step 2: Checking for user content...${NC}\n"

USER_CONTENT=$(detect_user_content)
if [ -n "$USER_CONTENT" ]; then
    echo -e "  ${GREEN}✓${NC} Found user content (will NOT be moved):"
    echo "$USER_CONTENT" | while read -r item; do
        if [ -n "$item" ]; then
            echo "    • $item"
        fi
    done
    echo ""
    echo -e "  ${BLUE}Note:${NC} Your content stays where agents can find it."
    echo "  Only our agents-environment-config symlinks are reorganized."
else
    echo -e "  ${GREEN}✓${NC} No user content found (only our symlinks)"
fi

# --- Step 3: Backup existing symlinks ---
echo -e "\n${BLUE}Step 3: Recording existing symlinks for backup...${NC}\n"

# backup_symlink creates $BACKUP_DIR only when there is a link to record.
# Record only links Step 5 removes: a Claude link AEC did not write is left in place, so rollback must not touch it.
# Each Claude link is read once: the ownership check, the backup line and Step 5's removal all use this text,
# so a link swapped in later (even another AEC target) is never removed.
for kind in agents skills; do
    slot="$CLAUDE_DIR/$kind/agents-environment-config"
    [ -L "$slot" ] || continue
    # the sentinel keeps trailing newlines that belong to the target; && so a failed read stops before Step 5
    raw="$(readlink -n "$slot" && printf x)" || { echo -e "${RED}Error: could not read the link: $slot${NC}" >&2; exit 1; }
    raw="${raw%x}"
    if [ "$raw" = "$AGENT_TOOLS_DIR/$kind/agents-environment-config" ] || [ "$raw" = "$REPO_ROOT/.claude/$kind" ]; then
        printf -v "RECORDED_$kind" '%s' "$raw"
        backup_symlink "claude-$kind" "$slot" "$raw"
    fi
done
for kind in rules commands; do
    if [ -L "$CURSOR_DIR/$kind/agents-environment-config" ]; then
        backup_symlink "cursor-$kind" "$CURSOR_DIR/$kind/agents-environment-config"
    fi
done

if [ "$RECORDED" = true ]; then
    echo -e "  ${GREEN}✓${NC} Symlink backup saved to: $BACKUP_DIR/links"
fi

# --- Step 4: Create ~/.agent-tools/ structure ---
echo -e "\n${BLUE}Step 4: Creating ~/.agent-tools/ structure...${NC}\n"

create_dir "$AGENT_TOOLS_DIR/rules"
create_dir "$AGENT_TOOLS_DIR/agents"
create_dir "$AGENT_TOOLS_DIR/skills"
create_dir "$AGENT_TOOLS_DIR/commands"

# Create marker file
if [ "$DRY_RUN" = false ]; then
    cat > "$AGENT_TOOLS_DIR/.aec-managed" << EOF
# This directory is managed by agents-environment-config
# Created: $(date -u +"%Y-%m-%dT%H:%M:%SZ")
# Source: $REPO_ROOT
# Migrated from existing setup
#
# STRUCTURE:
# - Our content: ~/.agent-tools/*/agents-environment-config/
# - Your content: stays in ~/.claude/, ~/.cursor/ (where agents find it)
EOF
    echo -e "  ${GREEN}✓${NC} Created .aec-managed marker file"
fi

# --- Step 5: Remove old symlinks ---
echo -e "\n${BLUE}Step 5: Removing old symlinks...${NC}\n"

# Remove old Claude symlinks
# Claude links are not recreated, so only the exact link text Step 3 read and recorded is removed
for kind in agents skills; do
    recorded_var="RECORDED_$kind"
    slot="$CLAUDE_DIR/$kind/agents-environment-config"
    if [ -n "${!recorded_var}" ]; then
        remove_symlink "$slot" "Claude $kind" "${!recorded_var}"
    elif [ -L "$slot" ]; then
        echo -e "  ${YELLOW}!${NC} Left alone: Claude $kind ($slot -> $(readlink "$slot") is not a link AEC wrote)"
    fi
done

# Remove old Cursor symlinks
remove_symlink "$CURSOR_DIR/rules/agents-environment-config" "Cursor rules"
remove_symlink "$CURSOR_DIR/commands/agents-environment-config" "Cursor commands"

# --- Step 6: Create new symlinks ---
echo -e "\n${BLUE}Step 6: Creating new symlinks...${NC}\n"

# Repo symlinks in ~/.agent-tools/
echo "Creating repo symlinks in ~/.agent-tools/..."
create_symlink "$REPO_ROOT/.agent-rules" "$AGENT_TOOLS_DIR/rules/agents-environment-config" "Rules → repo/.agent-rules/"
create_symlink "$REPO_ROOT/.claude/agents" "$AGENT_TOOLS_DIR/agents/agents-environment-config" "Agents → repo/.claude/agents/"
create_symlink "$REPO_ROOT/.claude/skills" "$AGENT_TOOLS_DIR/skills/agents-environment-config" "Skills → repo/.claude/skills/"
create_symlink "$REPO_ROOT/.cursor/commands" "$AGENT_TOOLS_DIR/commands/agents-environment-config" "Commands → repo/.cursor/commands/"

# Agent-specific symlinks
echo ""
echo "Creating agent-specific symlinks..."

# No whole-catalog Claude links (same policy as aec agent-tools setup): agents and
# skills install one at a time with aec install agent|skill <name>.
if [ -d "$CLAUDE_DIR" ] || [ "$DRY_RUN" = true ]; then
    create_dir "$CLAUDE_DIR/agents"
    create_dir "$CLAUDE_DIR/skills"
fi

# Cursor symlinks (rules direct to repo for frontmatter, commands via ~/.agent-tools/)
if [ -d "$CURSOR_DIR" ] || [ "$DRY_RUN" = true ]; then
    create_dir "$CURSOR_DIR/rules"
    create_dir "$CURSOR_DIR/commands"
    create_symlink "$REPO_ROOT/.cursor/rules" "$CURSOR_DIR/rules/agents-environment-config" "~/.cursor/rules/agents-environment-config (with frontmatter)"
    create_symlink "$AGENT_TOOLS_DIR/commands/agents-environment-config" "$CURSOR_DIR/commands/agents-environment-config" "~/.cursor/commands/agents-environment-config"
fi

# --- Step 7: Verify ---
echo -e "\n${BLUE}Step 7: Verification...${NC}\n"

VERIFICATION_ERRORS=0

check_symlink() {
    local path="$1"
    local description="$2"

    if [ "$DRY_RUN" = true ]; then
        return 0
    fi

    if [ ! -L "$path" ]; then
        echo -e "  ${RED}✗${NC} $description: not a symlink"
        VERIFICATION_ERRORS=$((VERIFICATION_ERRORS + 1))
        return 1
    fi

    # Check if symlink target exists
    if [ ! -e "$path" ]; then
        echo -e "  ${YELLOW}⚠${NC} $description: symlink target doesn't exist"
        return 1
    fi

    echo -e "  ${GREEN}✓${NC} $description"
}

if [ "$DRY_RUN" = false ]; then
    check_symlink "$AGENT_TOOLS_DIR/rules/agents-environment-config" "~/.agent-tools/rules/agents-environment-config"
    check_symlink "$AGENT_TOOLS_DIR/agents/agents-environment-config" "~/.agent-tools/agents/agents-environment-config"
    check_symlink "$AGENT_TOOLS_DIR/skills/agents-environment-config" "~/.agent-tools/skills/agents-environment-config"
    check_symlink "$AGENT_TOOLS_DIR/commands/agents-environment-config" "~/.agent-tools/commands/agents-environment-config"
fi

# --- Summary ---
echo -e "\n${BLUE}=== Migration Summary ===${NC}\n"

if [ "$DRY_RUN" = true ]; then
    echo -e "${YELLOW}DRY RUN COMPLETE - No changes were made${NC}"
    echo ""
    echo "Run without --dry-run to apply changes."
else
    if [ $VERIFICATION_ERRORS -eq 0 ]; then
        echo -e "${GREEN}✓ Migration completed successfully${NC}"
    else
        echo -e "${YELLOW}⚠ Migration completed with $VERIFICATION_ERRORS warning(s)${NC}"
    fi

    echo ""
    if [ "$RECORDED" = true ]; then
        echo -e "Symlink backup: ${GREEN}$BACKUP_DIR/links${NC}"
    else
        echo "Symlink backup: none (no old links to record; nothing to roll back)"
    fi
    echo ""
    echo -e "${BLUE}What changed:${NC}"
    echo "  • Created ~/.agent-tools/ with repo symlinks"
    echo "  • Claude: removed only the exact whole-catalog links AEC wrote; linked nothing new under ~/.claude"
    echo "    Install one at a time: 'aec install agent <name> -g' or 'aec install skill <name> -g'"
    if [ -d "$CURSOR_DIR" ]; then
        echo "  • Cursor commands point through ~/.agent-tools/; Cursor rules point directly to repo (keeps frontmatter)"
    fi
    echo ""
    echo -e "${BLUE}Your content:${NC}"
    echo "  • Stayed in place (NOT moved)"
    echo "  • ~/.claude/agents/, ~/.claude/skills/ - your agents/skills"
    echo "  • ~/.cursor/rules/, ~/.cursor/commands/ - your rules/commands"
    echo ""
    if [ "$RECORDED" = true ]; then
        echo -e "${BLUE}To rollback:${NC}"
        echo "  ./scripts/rollback-agent-tools.sh $BACKUP_DIR"
    fi
fi

echo ""
