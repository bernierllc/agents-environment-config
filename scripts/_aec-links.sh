#!/bin/bash
# Shared by setup-agent-tools.sh and migrate-to-agent-tools.sh: which Claude catalog links AEC wrote.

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
