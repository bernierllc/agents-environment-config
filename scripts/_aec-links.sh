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

# remove_aec_link <path> <expected-target>...
# Removes <path> only when is_aec_written_link accepts it, checking the entry that is deleted: the entry is
# moved into a fresh directory beside the slot (same filesystem) and checked again there, so one swapped in
# after the first check is kept at $KEPT, never deleted.
# Status: 0 removed; 1 absent or not accepted (left in place); 2 changed during the move (kept at $KEPT);
# 3 no aside directory could be made (left in place).
# shellcheck disable=SC2034  # KEPT is read by the callers
remove_aec_link() {
    local path="$1" aside_dir
    shift
    KEPT=""
    is_aec_written_link "$path" "$@" || return 1
    aside_dir="$(mktemp -d "$(dirname -- "$path")/.aec-aside.XXXXXX" 2>/dev/null)" || return 3
    if ! mv -- "$path" "$aside_dir/entry" 2>/dev/null; then
        rmdir -- "$aside_dir"
        return 1
    fi
    if is_aec_written_link "$aside_dir/entry" "$@" && rm -- "$aside_dir/entry"; then
        rmdir -- "$aside_dir"
        return 0
    fi
    KEPT="$aside_dir/entry"
    return 2
}
