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

# --- begin shared: a copy of scripts/_aec-links.sh, so rollback runs with no sibling files (a test keeps them equal) ---
# is_aec_written_link <path> <expected-target>...
# True when <path> is a symlink whose raw target text equals one of the expected targets
# (same rule as aec install: no resolving, so an alias or a look-alike is never treated as AEC's).
is_aec_written_link() {
    local path="$1" raw expected
    shift
    [ -L "$path" ] || return 1
    # -n: no delimiter on GNU or BSD; the sentinel stops $( ) stripping newlines that belong to the target
    raw="$(readlink -n "$path"; printf x)"
    raw="${raw%x}"
    for expected in "$@"; do
        [ "$raw" = "$expected" ] && return 0
    done
    return 1
}

# move_aec_link_aside <path> <expected-target>...
# Moves <path> into a fresh directory beside the slot (same filesystem) only when is_aec_written_link accepts
# it, and checks the moved entry again there, so one swapped in after the first check is never taken for AEC's.
# Status: 0 moved and still accepted (now at $KEPT); 1 absent or not accepted (left in place);
# 2 changed during the move (kept at $KEPT); 3 still accepted but could not be moved aside (no aside directory,
# or the move failed, for example an immutable link; left in place).
# shellcheck disable=SC2034  # KEPT is read by the callers
move_aec_link_aside() {
    local path="$1" aside_dir
    shift
    KEPT=""
    is_aec_written_link "$path" "$@" || return 1
    aside_dir="$(mktemp -d "$(dirname -- "$path")/.aec-aside.XXXXXX" 2>/dev/null)" || return 3
    if ! mv -- "$path" "$aside_dir/entry" 2>/dev/null; then
        rmdir -- "$aside_dir"
        # A link still there and still AEC's was not moved, which is not the same as one that changed
        is_aec_written_link "$path" "$@" && return 3
        return 1
    fi
    KEPT="$aside_dir/entry"
    is_aec_written_link "$KEPT" "$@" || return 2
    return 0
}

# remove_aec_link <path> <expected-target>...
# Removes <path> only when is_aec_written_link accepts it, checking the entry that is deleted (move_aec_link_aside).
# Status: 0 removed; 1 absent or not accepted (left in place); 2 changed during the move, or could not be
# deleted (kept at $KEPT); 3 could not be moved aside (left in place).
remove_aec_link() {
    local rc=0
    move_aec_link_aside "$@" || rc=$?
    [ "$rc" -eq 0 ] || return "$rc"
    rm -- "$KEPT" || return 2
    rmdir -- "$(dirname -- "$KEPT")"
    KEPT=""
    return 0
}
# --- end shared ---

# Restoring makes each link with symlink(2) through python3 (ln would put it inside a directory). Check python3 runs
# before any slot is changed, so a replacement the person agreed to never leaves the slot empty for want of it.
if ! python3 -c 'import os' >/dev/null 2>&1; then
    echo -e "${RED}Error: python3 is required to restore links; nothing was changed${NC}" >&2
    exit 1
fi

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
            if [ -d "$dir/links" ]; then
                n=0
                for k in claude-agents claude-skills cursor-rules cursor-commands; do
                    if [ -f "$dir/links/$k" ]; then n=$((n + 1)); fi
                done
                echo "  $dir ($n symlinks recorded)"
            elif [ -f "$dir/symlinks.txt" ]; then
                echo "  $dir (older backup, symlinks.txt)"
            else
                echo "  $dir (no links/ or symlinks.txt found)"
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

# links/ (one file per link) or, from older migrations, symlinks.txt
if [ ! -d "$BACKUP_DIR/links" ] && [ ! -f "$BACKUP_DIR/symlinks.txt" ]; then
    echo -e "${RED}Error: No links/ or symlinks.txt found in backup directory${NC}"
    echo "This backup may be corrupted."
    exit 1
fi

echo -e "${BLUE}=== Agent Tools Rollback ===${NC}\n"
echo -e "Backup source: ${GREEN}$BACKUP_DIR${NC}\n"

# Every record is read here, before any change: REC_PATHS[i] is the slot in this HOME, REC_TARGETS[i] its target.
# Each kind is one of the four links migrate records, restored into this HOME's slot for it.
KINDS=(claude-agents claude-skills cursor-rules cursor-commands)
REL_SLOTS=(.claude/agents/agents-environment-config .claude/skills/agents-environment-config
           .cursor/rules/agents-environment-config .cursor/commands/agents-environment-config)
REC_PATHS=()
REC_TARGETS=()
# norm_path <path>: sets NORM to <path> with each run of slashes made one, as a released shell migrate wrote
# $HOME literally (HOME=/x/ gives /x//.claude/...)
norm_path() {
    local two="//"
    NORM="$1"
    # the pattern sits in a variable: bash 3.2 (macOS /bin/bash) keeps the backslash of an escaped "\/" replacement
    while [[ "$NORM" == *//* ]]; do NORM="${NORM//$two//}"; done
}
NORM_SLOTS=()
for rel in "${REL_SLOTS[@]}"; do norm_path "$HOME/$rel"; NORM_SLOTS+=("$NORM"); done
unreadable=0
# add_record <index into KINDS> <target> <shown as>: an empty target or a kind already read refuses the backup
add_record() {
    local i
    for i in "${!REC_PATHS[@]}"; do
        if [ "${REC_PATHS[$i]}" = "$HOME/${REL_SLOTS[$1]}" ]; then
            printf "  ${RED}✗${NC} A second record for %q: %q\n" "${KINDS[$1]}" "$3"
            unreadable=1
            return
        fi
    done
    if [ -z "$2" ]; then
        printf "  ${RED}✗${NC} An empty target for %q: %q\n" "${KINDS[$1]}" "$3"
        unreadable=1
        return
    fi
    REC_PATHS+=("$HOME/${REL_SLOTS[$1]}")
    REC_TARGETS+=("$2")
    printf "  %q -> %q\n" "$HOME/${REL_SLOTS[$1]}" "$2"
}

echo -e "${BLUE}Backed up symlinks:${NC}"
if [ -d "$BACKUP_DIR/links" ]; then
    # Anything in links/ but the four kinds' regular files refuses the backup
    for f in "$BACKUP_DIR/links"/* "$BACKUP_DIR/links"/.*; do
        name="${f##*/}"
        case "$name" in .|..) continue ;; esac
        [ -e "$f" ] || [ -L "$f" ] || continue  # an unmatched glob
        known=0
        for kind in "${KINDS[@]}"; do [ "$kind" = "$name" ] && known=1; done
        if [ "$known" = 0 ] || [ -L "$f" ] || [ ! -f "$f" ]; then
            printf "  ${RED}✗${NC} Not a record of a migrated link: %q\n" "$f"
            unreadable=1
        fi
    done
    # Read in KINDS order, the order migrate records them. links/<kind> holds the raw target with no terminator;
    # the sentinel keeps trailing newlines, && makes a failed read refuse, and the byte count catches a NUL,
    # which bash drops from a variable and no link can hold.
    for i in "${!KINDS[@]}"; do
        f="$BACKUP_DIR/links/${KINDS[$i]}"
        { [ -f "$f" ] && [ ! -L "$f" ]; } || continue
        if ! t="$(cat -- "$f" 2>/dev/null && printf x)"; then
            printf "  ${RED}✗${NC} Could not read %q\n" "$f"
            unreadable=1
            continue
        fi
        t="${t%x}"
        if [ "$(printf '%s' "$t" | wc -c | tr -d ' ')" != "$(wc -c < "$f" | tr -d ' ')" ]; then
            printf "  ${RED}✗${NC} A NUL byte in the target for %q: %q\n" "${KINDS[$i]}" "$f"
            unreadable=1
            continue
        fi
        add_record "$i" "$t" "$f"
    done
else
    # An older migration wrote one "<slot path> -> <target>" line per link. Lines split on LF only, one trailing CR
    # (a CRLF copy) is dropped, and a line is a record only when the text before one of its " -> " is this HOME's
    # slot path (slashes collapsed, as norm_path does). At most one split can match: two prefixes of a line differ
    # by a " -> ". Any other line (a record from another home, a target split by a newline, a path migrate never
    # records) refuses the whole backup.
    while IFS= read -r line || [ -n "$line" ]; do
        line="${line%$'\r'}"
        [ -n "$line" ] || continue
        idx="" best="" pre="" rest="$line"
        while [ -z "$idx" ] && [[ "$rest" == *" -> "* ]]; do
            pre="$pre${rest%%" -> "*}"
            rest="${rest#*" -> "}"
            norm_path "$pre"
            for i in "${!NORM_SLOTS[@]}"; do
                if [ "$NORM" = "${NORM_SLOTS[$i]}" ]; then idx="$i"; best="$rest"; fi
            done
            pre="$pre -> "
        done
        if [ -z "$idx" ]; then
            printf "  ${RED}✗${NC} Not a record of a migrated link in this home (%q): %q\n" "$HOME" "$line"
            unreadable=1
            continue
        fi
        add_record "$idx" "$best" "$line"
    done < "$BACKUP_DIR/symlinks.txt"
fi
if [ "${#REC_PATHS[@]}" = 0 ] && [ "$unreadable" = 0 ]; then
    echo -e "  ${RED}✗${NC} No record of a migrated link"
    unreadable=1
fi
echo ""
if [ "$unreadable" = 1 ]; then
    echo -e "${RED}Error: the backup holds a record above that rollback cannot restore exactly; nothing was changed.${NC}"
    echo "Restore those links by hand."
    exit 1
fi

# Confirm
echo -e "${YELLOW}WARNING: This will:${NC}"
echo "  Restore each backed-up symlink into its slot when the slot is empty. A slot that holds"
echo "  another link is replaced only if you answer y when shown both targets; anything else is"
echo "  left alone and reported. Nothing else is removed: ~/.agent-tools/ and every other link stay."
echo ""
echo -e "${BLUE}Note:${NC} Your custom content was never moved, so it's still in place."
echo ""
printf "Continue with rollback? (y/N): "  # read -p prints nothing when stdin is not a terminal
read -r REPLY || true  # EOF: keeps what was typed before it
if [[ ! $REPLY =~ ^[Yy]$ ]]; then
    echo -e "\n${YELLOW}Rollback cancelled${NC}"
    exit 0
fi

# --- Restore old symlinks ---
echo -e "\n${BLUE}Restoring old symlinks...${NC}\n"

# raw_target <path>: sets RAW to the link text byte for byte. -n: no delimiter on GNU or BSD; the
# sentinel keeps trailing newlines, and RAW is a variable because $(...) around it would strip them again.
# Status 1 when the link cannot be read, so its caller never compares or reports a target it did not read.
raw_target() {
    RAW="$(readlink -n "$1" && printf x)" || return 1
    RAW="${RAW%x}"
}

# Rollback cannot tell who made a link that is in a slot now, so it never decides: the person does.
failed=0
for i in "${!REC_PATHS[@]}"; do
    previous=""  # the link this run moved out of the slot, put back if the backed-up one cannot be made
    aside=""     # where that link waits until the slot is settled, so no failure (python3 not starting included) loses it
    symlink_path="${REC_PATHS[$i]}"
    symlink_target="${REC_TARGETS[$i]}"

    if [ -n "$symlink_path" ] && [ -n "$symlink_target" ]; then
        # Read before anything is moved, so no command between the move-aside and the restore can exit the script.
        parent="$(dirname -- "$symlink_path")"
        if [ -L "$symlink_path" ]; then
            if ! raw_target "$symlink_path"; then
                printf "  ${RED}✗${NC} Could not read %q; left alone, not restored\n" "$symlink_path"
                failed=1
                continue
            fi
            current="$RAW"
            if [ "$current" = "$symlink_target" ]; then
                echo -e "  ${GREEN}✓${NC} Already in place: $symlink_path → $symlink_target"
                continue
            fi
            # %q: escapes and control characters show as typed, so the two targets never look alike
            printf "  ${YELLOW}?${NC} %q now → %q\n" "$symlink_path" "$current"
            printf "      backup → %q\n" "$symlink_target"
            printf "      Replace it with the backed-up link? (y/N): "
            read -r answer || true  # EOF: keeps what was typed before it
            if [[ ! $answer =~ ^[Yy]$ ]]; then
                printf "  ${YELLOW}!${NC} Left alone: %q → %q; not restored\n" "$symlink_path" "$current"
                continue
            fi
            # Consent covered only what was shown, so only that exact link is moved out, and it is kept aside
            # until the backed-up link is made.
            rc=0
            move_aec_link_aside "$symlink_path" "$current" || rc=$?
            case $rc in
                0) previous="$current"; aside="$KEPT" ;;
                2) printf "  ${YELLOW}!${NC} Left alone: %q changed while waiting; it is kept at %q; not restored\n" "$symlink_path" "$KEPT"
                   continue ;;
                # Consent was given and the link could not be replaced, so the rollback did not do what was asked.
                3) printf "  ${YELLOW}!${NC} Not restored: %q: it could not be moved aside to replace it safely; it is left as it was\n" "$symlink_path"
                   failed=1
                   continue ;;
                *) printf "  ${YELLOW}!${NC} Left alone: %q changed while waiting; not restored\n" "$symlink_path"
                   continue ;;
            esac
        elif [ -e "$symlink_path" ]; then
            echo -e "  ${YELLOW}!${NC} Left alone: $symlink_path exists and is not a symlink; not restored"
            continue
        fi
        # A slot that held a link has its directory; only an empty slot may need one, and a failure is that slot's.
        if [ -z "$aside" ] && ! mkdir -p -- "$parent"; then
            printf "  ${YELLOW}!${NC} Not restored: %q: its directory could not be made\n" "$symlink_path"
            failed=1
            continue
        fi

        # A relative target is relative to the link's directory, not to the cwd
        case "$symlink_target" in
            /*) resolved="$symlink_target" ;;
            *) resolved="$parent/$symlink_target" ;;
        esac
        # symlink(2) makes the link at exactly this path or fails if anything is there, even a directory;
        # ln would put it inside a directory. The target is an argument, so one spelled like an option (-f) is literal.
        # A failure prints the OS error (e.g. File exists when the slot was taken again), not a guess, and
        # puts back the link this run removed by hard-linking the saved entry itself (link(2) also refuses a taken
        # slot), so that link comes back as it was, flags such as `chflags -h hidden` included; the aside is
        # released only after that succeeds, and a filesystem that refuses the hard link keeps it and names it.
        rc=0
        err="$(python3 -c 'import os, sys
target, slot, aside = sys.argv[1:4]
try:
    os.symlink(target, slot)
except OSError as e:
    print(e.strerror or e, end="")
    if not aside:
        sys.exit(1)
    try:
        os.link(aside, slot, follow_symlinks=False)
    except OSError as e2:
        print(f"; the link that was there could not be put back ({e2.strerror or e2})", end="")
        sys.exit(2)
    print("; the link that was there is back", end="")
    sys.exit(10)' "$symlink_target" "$symlink_path" "$aside" 2>&1)" || rc=$?
        # Only an explicit result releases the aside: 0, the backed-up link is in the slot; 10, it is not and the
        # link that was there is back. Anything else (1 from an uncaught exception or with nothing to put back,
        # 2, or python3 not starting) leaves that link only aside, so it stays there and is named.
        if [ -n "$aside" ] && { [ "$rc" -eq 0 ] || [ "$rc" -eq 10 ]; }; then
            if ! rm -- "$aside"; then
                printf "  ${YELLOW}!${NC} A copy of the replaced link is left at %q\n" "$aside"
            elif ! rmdir -- "$(dirname -- "$aside")"; then
                printf "  ${YELLOW}!${NC} An empty directory is left at %q\n" "$(dirname -- "$aside")"
            fi
        fi
        if [ "$rc" -ne 0 ]; then
            printf "  ${YELLOW}!${NC} Not restored: %q: %s\n" "$symlink_path" "$err"
            if [ -n "$aside" ] && [ "$rc" -ne 10 ]; then
                printf "      the link that was there is kept at %q → %q\n" "$aside" "$previous"
            fi
            failed=1
            continue
        fi
        if [ -e "$resolved" ]; then
            echo -e "  ${GREEN}✓${NC} Restored: $symlink_path → $symlink_target"
        else
            echo -e "  ${YELLOW}⚠${NC} Restored, but the target does not exist: $symlink_path → $symlink_target"
        fi
    fi
done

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
if [ "$failed" -ne 0 ]; then
    echo -e "${RED}Some links were not restored; see the Not restored lines above${NC}" >&2
    exit 1
fi
