#!/bin/bash
# Shared by setup-agent-tools.sh, migrate-to-agent-tools.sh and rollback-agent-tools.sh: which links AEC wrote,
# and the one way they remove one.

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
