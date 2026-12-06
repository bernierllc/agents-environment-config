#!/bin/bash
# The one ownership rule for AEC's catalog links, sourced by
# migrate-to-agent-tools.sh and rollback-agent-tools.sh. Python has the same
# rule in aec/commands/install.py (is_aec_catalog_link).
#
# A link is AEC's only when its target, however it is spelled (relative,
# trailing slash, a symlinked parent such as /tmp -> /private/tmp), is one of
# the paths AEC's installers link to. Any other link at the same path is the
# user's and is left alone. Callers set REPO_ROOT and AGENT_TOOLS_DIR first.

# Absolute path with a physical parent directory; the last part is not
# resolved, so a missing target still compares.
_aec_canon() {
    local p="$1" base_dir="$2" dir
    case "$p" in /*) ;; *) p="$base_dir/$p" ;; esac
    while [ "${#p}" -gt 1 ] && [ "${p%/}" != "$p" ]; do p="${p%/}"; done
    if dir="$(cd "$(dirname "$p")" 2>/dev/null && pwd -P)"; then
        printf '%s/%s\n' "${dir%/}" "$(basename "$p")"
    else
        printf '%s\n' "$p"
    fi
}

is_aec_link() {
    local link="$1" target want
    [ -L "$link" ] || return 1
    target="$(_aec_canon "$(readlink "$link")" "$(dirname "$link")")"
    for want in \
        "$AGENT_TOOLS_DIR/rules/agents-environment-config" \
        "$AGENT_TOOLS_DIR/agents/agents-environment-config" \
        "$AGENT_TOOLS_DIR/skills/agents-environment-config" \
        "$AGENT_TOOLS_DIR/commands/agents-environment-config" \
        "$REPO_ROOT/.agent-rules" \
        "$REPO_ROOT/.claude/agents" \
        "$REPO_ROOT/.claude/skills" \
        "$REPO_ROOT/.cursor/rules" \
        "$REPO_ROOT/.cursor/commands"; do
        [ "$target" = "$(_aec_canon "$want" /)" ] && return 0
    done
    return 1
}

# remove_aec_link PATH [DESCRIPTION]: an absent link is done (returns 0, so a
# rerun under set -e goes on), AEC's link is removed, a user's link stays.
remove_aec_link() {
    local link="$1" desc="${2:-$1}"
    [ -L "$link" ] || return 0
    if ! is_aec_link "$link"; then
        echo -e "  ${YELLOW:-}⚠${NC:-} $link -> $(readlink "$link") is not an AEC link - left alone"
        return 0
    fi
    if [ "${DRY_RUN:-false}" = true ]; then
        echo -e "  ${BLUE:-}[DRY RUN]${NC:-} Would remove symlink: $link"
        return 0
    fi
    rm "$link"
    echo -e "  ${GREEN:-}✓${NC:-} Removed: $desc ($link)"
}
