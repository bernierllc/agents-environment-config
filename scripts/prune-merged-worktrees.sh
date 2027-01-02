#!/bin/bash
# Reclaims disk from linked git worktrees under $PROJECTS_ROOT (default ~/projects), one and two levels deep.
#
# Removes a worktree (and its local branch) when it is clean (on the merged proofs, the untracked installer files that
# installer_only allows do not count), holds no ignored .env* that differs from the primary checkout's, and either:
#   - merged: its branch has a merged PR and HEAD is exactly the commit GitHub merged, or
#   - pushed: HEAD is the exact tip of a branch a remote advertises right now (ls-remote), no open PR uses the branch name, no process has
#     its cwd inside it, and git has not touched it for PRUNE_IDLE_HOURS (default 24). This covers
#     review/detached worktrees, closed PRs and branches that never got a PR, or
#   - declared: its owner declared it done in PRUNE_DECLARED_FILE (below), it has no PR in any state and its content is saved.
# Strips node_modules from any remaining worktree idle for STRIP_IDLE_DAYS (default 3) with no
# process inside it; the next install (or an APFS clone from the primary checkout) restores it.
#
# Below LOW_DISK_GB free (default 30) it switches to aggressive thresholds (2h / 1 day) and posts a
# notification on macOS. With LOW_DISK_CLEANUP=1 it also runs cleanup-hung-processes.sh from this
# directory (kills hung processes and prunes Docker, including anonymous volumes), so that is opt-in.
# Works on macOS and Linux. Needs gh to remove worktrees (without it, only node_modules is stripped)
# and lsof or /proc to see busy worktrees (without either, nothing is touched). Recognising AEC's hook state files
# needs python3; without it such a file keeps its worktree unless the primary checkout holds an identical copy.
# Kept and reported: dirty worktrees, unpushed commits, open-PR branches, busy or recent worktrees.
# Busy = a process whose cwd is inside the tree; the refusal line names it (command and pid). VM daemons
# (limactl, colima, qemu-system-*, and ssh run against a Lima/Colima instance directory) hold a cwd but run no work, so they are ignored.
# A second pass deletes local branches that no worktree holds any more on the merged proof (merged PR, tip == merged head,
# no open PR; never main, master, staging, develop, production or the default branch).
# The merged proof is also met by a detached or differently named branch whose HEAD is the head of a merged PR (not a
# promotion PR), once idle for PRUNE_IDLE_HOURS. A branch name the 1000-row merged list misses is asked for by name.
# A worktree on a branch whose reflog shows no commit of its own (just cut from a merged or pushed tip) is removed for
# any reason only once it is also PRUNE_IDLE_HOURS old; low disk does not shorten that.
# Remote pass: origin's backup/<n>-pre-sync* is deleted when PR #<n> is MERGED and its content is proven to be in the
# PR's base or merged head: its commits are reachable there, or every file version they ever made is in that history
# (work later deleted or reverted counts) and either its tip tree is a tree there or every path they touched is
# identical there. A matching patch-id is not proof. Otherwise it is kept and reported.
# A worktree on main, master, staging, develop, production or the default branch is never removed. A detached worktree
# whose HEAD reflog names a commit no ref contains is kept.
# The open-PR list stops at 1000 and is not completed by branch name: past that, an open PR may go unseen.
# Submodules of a scanned checkout are scanned like any repo (their worktrees live under the submodule, e.g.
# .claude/skills/.worktrees); an uninitialised or unlistable submodule is reported, not skipped silently.
# PRUNE_HOLD_FILE=<file>: one entry per line, either the exact real path of a worktree root (absolute) or the name of a
# local branch or of an origin
# backup/<n>-pre-sync* branch; a blank line or a line starting with `#` is skipped, and there is no inline reason. A held worktree or
# branch is kept and reported `(held: listed in the hold file)`: a hold bypasses worktree removal, branch deletion AND
# node_modules stripping, also under low-disk pressure. The caller builds the file from whatever knows about live
# dependents (scheduled tasks, watches); this script does not guess.
# A PRUNE_HOLD_FILE that is set but missing or unreadable fails closed: nothing is removed or stripped, exit 2.
# So does a file with a NUL byte or a line that is not exactly a supported entry (a relative path, `$VAR`, `~`, a symlink
# or any other spelling than the real path, a trailing blank or CR, an inline reason, an unknown branch): the message
# names the line. A worktree whose path contains a newline cannot be written as an entry; hold it by branch name.
# PRUNE_DECLARED_FILE=<file>: one line per branch whose owner declared it done, `<branch><TAB><https declaration URL><TAB>
# <absolute patch path>` (the patch is `git format-patch --stdout <base>..<branch>`); `#` lines and blanks are skipped. A
# worktree is then removed (reason `declared done (<URL>)`) only when it is clean, not held or busy, idle for
# PRUNE_IDLE_HOURS, its branch has no PR in any state (otherwise only the normal rules apply), the patch file exists, is
# non-empty and is not inside any worktree of a scanned repo, and HEAD's content is saved: HEAD is on the live tip of
# origin's default branch (ls-remote), or base..HEAD has no merge commit and the patch applied to the merge base gives
# exactly HEAD's tree. Anything else keeps it, reported `declared done but ...` (a dirty tree: `uncommitted changes or
# untracked files`). A set but missing, unreadable or malformed file exits 2 and removes nothing.
# DRY_RUN=1 removes nothing (it may still fetch objects the backup check needs). Idempotent; schedule it hourly with launchd or cron.
# One run at a time per user, DRY_RUN included: the lock is the directory ${XDG_STATE_HOME:-~/.local/state}/aec/
# prune-merged-worktrees.lock. A run that finds it held prints one line and exits 0. A lock whose pid is dead, or is no
# longer the process that took it, is taken over. A holder older than 3 hours makes later runs exit 1. Every gh call is
# killed after PRUNE_GH_TIMEOUT seconds (default 120).
# Before the first GraphQL-costing gh call it reads `gh api rate_limit` (free). With graphql.remaining below
# PRUNE_MIN_GRAPHQL (default 1500) no worktree or branch is removed (idle node_modules are still stripped and low disk
# is still handled); exit 0. If rate_limit cannot be read the run does the same and exits 1. A server that answers that rate
# limiting is not enabled (GitHub Enterprise Server) has no quota, and the run proceeds.
set -uo pipefail
# No positional arguments: configuration is by environment variable. Anything else must stop before any cleanup runs
# (a `--help` that fell through used to run a real cleanup).
usage() {
  cat <<'USAGE'
Usage: prune-merged-worktrees.sh [-h|--help]
Takes no other arguments; configure with environment variables:
  PROJECTS_ROOT (default ~/projects)  DRY_RUN=1 (print only)  PRUNE_HOLD_FILE  PRUNE_DECLARED_FILE  PRUNE_IDLE_HOURS  STRIP_IDLE_DAYS
  LOW_DISK_GB  LOW_DISK_CLEANUP  PRUNE_REMOTE_TIMEOUT  PRUNE_MIN_GRAPHQL (default 1500)  PRUNE_GH_TIMEOUT
See the header of this script for what is removed, kept and reported.
USAGE
}
[ "$#" -le 1 ] || { echo "prune-merged-worktrees.sh: too many arguments (nothing was changed)" >&2; usage >&2; exit 2; }
if [ "$#" -eq 1 ]; then
  case "$1" in
    -h|--help) usage; exit 0 ;;
    *) echo "prune-merged-worktrees.sh: unknown argument '$1' (nothing was changed)" >&2; usage >&2; exit 2 ;;
  esac
fi
# repository-local overrides inherited from a calling git hook would redirect every git call below
for v in $(git rev-parse --local-env-vars 2>/dev/null); do unset "$v"; done
unset CDPATH   # a set CDPATH makes `cd` print and resolve differently from git -C
# Single instance: overlapping runs multiply the gh calls. The holder is the pid.<pid>.<start time> file inside the
# lock directory: the start time tells a reused pid from the holder, under whatever file name it was started.
LOCK="${XDG_STATE_HOME:-$HOME/.local/state}/aec/prune-merged-worktrees.lock"
lock_held() { echo "another prune-merged-worktrees run holds the lock ($LOCK): nothing to do"; exit 0; }
started() { local s; s="$(TZ=UTC LC_ALL=C ps -o lstart= -p "$1" 2>/dev/null)" || return 1; echo "${s//[^A-Za-z0-9]/}"; }
me="$LOCK/pid.$$.$(started $$)"
mkdir -p "${LOCK%/*}" || { echo "cannot create ${LOCK%/*}: nothing was scanned" >&2; exit 2; }
if ! mkdir "$LOCK" 2>/dev/null; then
  [ -d "$LOCK" ] || { echo "cannot create the lock $LOCK: nothing was scanned" >&2; exit 2; }
  held=""
  for f in "$LOCK"/pid.*; do [ -e "$f" ] && held="$f"; done
  if [ -n "$held" ]; then
    id="${held##*/pid.}"; owner="${id%%.*}"; since="${id#*.}"
    if kill -0 "$owner" 2>/dev/null; then
      now="$(started "$owner")" || now=""   # ps failed: treat as the holder, so the wedge check still applies
      if [ -z "$since" ] || [ -z "$now" ] || [ "$now" = "$since" ]; then
        [ -z "$(find "$held" -mmin +180 2>/dev/null)" ] || {
          echo "the run holding the lock (pid $owner) started over 3 hours ago and looks wedged: $LOCK" >&2; exit 1; }
        lock_held
      fi
    fi
    # rename is atomic: of several runs taking over the same dead owner, one wins
    mv "$held" "$me" 2>/dev/null || lock_held
  else
    # no owner file: a run is just starting or ending, unless the directory is over a minute old
    [ -n "$(find "$LOCK" -prune -mmin +1 2>/dev/null)" ] || lock_held
    if ! rmdir "$LOCK" 2>/dev/null; then
      # no run owns it and it is not empty: nothing would ever clear it
      for f in "$LOCK"/pid.*; do [ -e "$f" ] && lock_held; done
      [ ! -d "$LOCK" ] || { echo "the lock $LOCK holds unknown files: remove it by hand" >&2; exit 1; }
    fi
    mkdir "$LOCK" 2>/dev/null || lock_held
  fi
fi
trap 'rm -f "$me"; rmdir "$LOCK" 2>/dev/null' EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
: >"$me" || { echo "cannot write the lock $LOCK: nothing was scanned" >&2; exit 2; }
# rmdir then mkdir is not atomic, so two takeovers of an ownerless lock can both get here: the one that sees a
# live run's file backs off. Both write before they look, so they cannot both stay.
for f in "$LOCK"/pid.*; do
  [ "$f" = "$me" ] && continue
  id="${f##*/pid.}"
  kill -0 "${id%%.*}" 2>/dev/null && lock_held
  rm -f "$f"
done
ROOT="${PROJECTS_ROOT:-$HOME/projects}"
# A root that is not a directory would make every glob below match nothing and the run end after the header as a quiet success.
[ -d "$ROOT" ] || { echo "PROJECTS_ROOT '$ROOT' is not a directory: nothing was scanned" >&2; exit 2; }
# one absolute physical path, so git -C and cd agree on every candidate. `--` keeps a root named `-` from meaning
# OLDPWD, and the sentinel keeps a trailing newline in the name; a failed resolve must not leave ROOT empty.
case "$ROOT" in /*) ;; *) ROOT="./$ROOT" ;; esac   # a relative root named `-` must not mean OLDPWD
ROOT_PHYS="$(cd -P -- "$ROOT" 2>/dev/null && pwd -P && printf x)" || { echo "PROJECTS_ROOT '$ROOT' could not be resolved: nothing was scanned" >&2; exit 2; }
ROOT="${ROOT_PHYS%x}"; ROOT="${ROOT%$'\n'}"
DRY_RUN="${DRY_RUN:-0}"
PRUNE_IDLE_HOURS="${PRUNE_IDLE_HOURS:-24}"
STRIP_IDLE_DAYS="${STRIP_IDLE_DAYS:-3}"
# a branch with no commits of its own keeps this age even when low disk shortens PRUNE_IDLE_HOURS
FRESH_IDLE_HOURS="$PRUNE_IDLE_HOURS"
LOW_DISK_GB="${LOW_DISK_GB:-30}"
LOW_DISK_CLEANUP="${LOW_DISK_CLEANUP:-0}"
REMOTE_TIMEOUT="${PRUNE_REMOTE_TIMEOUT:-30}"
GH_TIMEOUT="${PRUNE_GH_TIMEOUT:-120}"
# alarm(0) never fires and "2m" would mean 2 seconds, so only a positive whole number is a timeout
[[ "$GH_TIMEOUT" =~ ^0*[1-9][0-9]*$ ]] || { echo "PRUNE_GH_TIMEOUT '$GH_TIMEOUT' is not a positive whole number of seconds: nothing was scanned" >&2; exit 2; }
# git status must not rewrite the index: its mtime is how idleness is measured
export GIT_OPTIONAL_LOCKS=0
HAVE_GH=1
command -v gh >/dev/null || { HAVE_GH=0; echo "gh not found in PATH=$PATH: no worktree is removed, idle node_modules are still stripped"; }

# run_bounded SECONDS cmd...: runs cmd in its own process group and kills the group after SECONDS (exit 124);
# a remote that accepts a connection and never answers would otherwise block every later repo.
# Same shape as run_with_timeout in cleanup-hung-processes.sh (the two scripts stay standalone). No perl: fails closed.
run_bounded() {
  perl -e 'my $s = shift; my $p = fork; die "fork: $!" unless defined $p;
    if (!$p) { setpgrp(0, 0); exec @ARGV; exit 127 }
    setpgrp($p, $p);
    $SIG{ALRM} = sub { kill "-KILL", $p; waitpid $p, 0; exit 124 };
    # the child has its own group, so a signal sent to this run must be passed on
    $SIG{$_} = sub { kill "-KILL", $p; waitpid $p, 0; exit 1 } for qw(HUP INT TERM);
    alarm $s; waitpid $p, 0; exit(($? & 127) ? 128 + ($? & 127) : $? >> 8);' -- "$@"
}

gh_bounded() { run_bounded "$GH_TIMEOUT" gh "$@" </dev/null; }

# Rate-limit preflight: do not spend what is left of the GraphQL quota other tools share. Without quota the run
# is the same as without gh: no worktree or branch is removed, node_modules are still stripped, low disk still handled.
MIN_GRAPHQL="${PRUNE_MIN_GRAPHQL:-1500}"
# ten or more digits can overflow `[ -lt ]`, which then errors and reads as "not low"
case "$MIN_GRAPHQL" in ''|*[!0-9]*|??????????*) echo "PRUNE_MIN_GRAPHQL '$MIN_GRAPHQL' is not a whole number of at most 9 digits: nothing was scanned" >&2; exit 2 ;; esac
QUOTA_RC=0
if [ "$HAVE_GH" = 1 ]; then
  remaining=""; reset=""
  quota_err="$(mktemp)" || quota_err=/dev/null
  if quota="$(gh_bounded api rate_limit -q '.resources.graphql | "\(.remaining) \(.reset | todate)"' 2>"$quota_err")"; then
    read -r remaining reset <<<"$quota"
  elif grep -qi 'rate limiting is not enabled' "$quota_err"; then
    remaining="$MIN_GRAPHQL"   # GitHub Enterprise Server with rate limiting off answers 404: there is no quota to spare
  fi
  cat "$quota_err" >&2
  [ "$quota_err" = /dev/null ] || rm -f "$quota_err"
  case "$remaining" in
    ''|*[!0-9]*)
      HAVE_GH=0; QUOTA_RC=1
      echo "gh api rate_limit gave no GraphQL quota: no worktree or branch is removed, idle node_modules are still stripped" >&2 ;;
    *)
      if [ "$remaining" -lt "$MIN_GRAPHQL" ]; then
        HAVE_GH=0
        echo "GraphQL quota is low (remaining=$remaining, below PRUNE_MIN_GRAPHQL=$MIN_GRAPHQL, resets $reset): no worktree or branch is removed, idle node_modules are still stripped"
      fi ;;
  esac
fi

# ROOT (where the worktrees are) and $HOME can be different volumes: low on either counts, the lower is reported.
free_gb() { # [path...] -> lowest free GiB among them
  df -Pk "${@:-$ROOT}" | awk 'NR>1 {g=int($4/1048576); if (m=="" || g<m) m=g} END {print m}'
}
FREE_BEFORE="$(free_gb "$ROOT" "$HOME")"
LOW=0
if [ "$FREE_BEFORE" -lt "$LOW_DISK_GB" ]; then
  LOW=1; PRUNE_IDLE_HOURS=2; STRIP_IDLE_DAYS=1
fi
echo "== $(date '+%F %T') prune-merged-worktrees (DRY_RUN=$DRY_RUN, ROOT=$ROOT, free=${FREE_BEFORE}G, low_disk=$LOW, idle=${PRUNE_IDLE_HOURS}h, strip=${STRIP_IDLE_DAYS}d)"

physical() { (cd -P "$1" 2>/dev/null && pwd -P); }

# validate the .git entry itself: `git -C` on a broken .git directory resolves to an enclosing checkout instead, and a
# .git directory with core.worktree can point its checkout outside the scan root
is_repo_root() {
  local wt
  if [ -d "$1/.git" ]; then
    git --git-dir="$1/.git" rev-parse --git-dir >/dev/null 2>&1 || return 1
    wt="$(git --git-dir="$1/.git" config --get core.worktree 2>/dev/null)" || return 0
    # relative core.worktree is relative to the git dir; an unresolvable one is not this candidate's checkout
    [ "$(cd -P "$1/.git" 2>/dev/null && cd -P "$wt" 2>/dev/null && pwd -P)" = "$(cd -P "$1" 2>/dev/null && pwd -P)" ]
  else
    # a .git file (separate git dir): core.worktree can still point outside, and git -C follows it
    git -C "$1" rev-parse --git-dir >/dev/null 2>&1 || return 1
    [ "$(git -C "$1" rev-parse --is-bare-repository 2>/dev/null)" = true ] && return 0
    [ "$(git -C "$1" rev-parse --show-toplevel 2>/dev/null)" = "$(cd -P -- "$1" 2>/dev/null && pwd -P)" ]
  fi
}

# One test for "is this .git entry a repository the scan visits", shared by the scan and the hold check so a hold can
# only validate against a repo the cleanup really visits. Returns 0 when valid; otherwise 1 newline below the root,
# 2 resolves outside the root, 3 unreadable, 4 not a valid repository, 5 a linked checkout (its main checkout is the
# scanned one). The newline test covers only the part below the root: the root itself is resolved once and may hold one.
valid_candidate() { # <path to a .git entry>
  local gitdir="$1" repo cand_phys
  repo="${gitdir%/.git}"
  case "${gitdir#"$ROOT"/}" in *$'\n'*) return 1 ;; esac
  cand_phys="$(cd -P -- "$repo" 2>/dev/null && pwd -P)" || return 3
  case "$cand_phys/" in "$ROOT"/*) ;; *) return 2 ;; esac
  is_repo_root "$repo" || return 4
  [ "$(git -C "$repo" rev-parse --git-dir 2>/dev/null)" = "$(git -C "$repo" rev-parse --git-common-dir 2>/dev/null)" ] || return 5
  return 0
}

# "<flag><TAB><path>" for each submodule of a checkout, from `git submodule status` (flag "-" = not initialised).
# Prints git's own error and returns non-zero when the status call fails. Shared by the scan and the hold check.
submodule_entries() { # <repo>
  local status
  status="$(git -C "$1" submodule status 2>&1)" || { printf '%s\n' "$status"; return 1; }
  awk '{ flag = substr($0, 1, 1); rest = substr($0, 2); sub(/^[0-9a-f]+ /, "", rest); sub(/ \([^)]*\)$/, "", rest)
         if (rest != "") print flag "\t" rest }' <<<"$status"
}

# <fn> on every submodule the scan visits below <repo>: the same walk as scan_submodules (initialised, has a
# checkout, passes is_repo_root, main checkout only), so a hold cannot validate against one the scan rejects.
each_submodule() { # <repo> <fn>
  local repo="$1" flag sm entries
  entries="$(submodule_entries "$repo")" || return 0
  while IFS=$'\t' read -r flag sm; do
    [ -n "$sm" ] && [ "$flag" != "-" ] && [ -e "$repo/$sm/.git" ] || continue
    is_repo_root "$repo/$sm" || continue
    [ "$(git -C "$repo/$sm" rev-parse --git-dir 2>/dev/null)" = "$(git -C "$repo/$sm" rev-parse --git-common-dir 2>/dev/null)" ] || continue
    "$2" "$repo/$sm"
    each_submodule "$repo/$sm" "$2"
  done <<<"$entries"
}

# <fn> on every repo the scan below will visit (checkouts under ROOT and their submodules).
each_repo() { # <fn>
  local gitdir repo
  for gitdir in "$ROOT"/*/.git "$ROOT"/*/*/.git; do
    [ -e "$gitdir" ] || continue
    valid_candidate "$gitdir" || continue
    repo="${gitdir%/.git}"
    "$1" "$repo"
    each_submodule "$repo" "$1"
  done
}

# Local branch names of those repos. A failing git here lists nothing, so a branch entry then fails validation: the
# hold is rejected, never ignored.
local_heads() { git -C "$1" for-each-ref --format='%(refname)' refs/heads 2>/dev/null; }
known_branches() { each_repo local_heads | sed 's|^refs/heads/||'; }

remote_git() { # <repo> git-args...: bounded, never prompts
  local repo="$1"; shift
  GIT_TERMINAL_PROMPT=0 run_bounded "$REMOTE_TIMEOUT" git -C "$repo" "$@" </dev/null
}

# "<sha><TAB>refs/heads/backup/..." for origin's pre-sync backups; empty when there is no origin
presync_heads() { # <repo>
  git -C "$1" config --get remote.origin.url >/dev/null 2>&1 || return 0
  remote_git "$1" ls-remote --heads origin 'refs/heads/backup/*-pre-sync*' 2>/dev/null
}
known_backups() { each_repo presync_heads | sed 's|^.*refs/heads/||'; }

# Holds: one entry per line, validated byte for byte on the raw line. A hold that cannot be matched must not read as
# "not held": the caller meant something to survive, so a hold file that cannot be read, holds a NUL byte (a shell would
# silently drop it and hold a different name) or has a line that is not exactly a supported entry stops the run
# (exit 2) before any removal, branch deletion or node_modules strip. Supported entries, taken literally (no variable,
# tilde or command expansion, no trimming, no inline reason):
#   - an absolute path spelled exactly as the real path (no symlink, `..`, `//` or trailing slash, case as on disk)
#     of the root of a git worktree;
#   - the name of a local branch that exists in a repo the scan visits (a line that does not start with "/").
# A blank line and a line starting with "#" are not entries. Every other line is one.
HOLD_ENTRIES=""
if [ -n "${PRUNE_HOLD_FILE:-}" ]; then
  if ! { [ -f "$PRUNE_HOLD_FILE" ] && [ -r "$PRUNE_HOLD_FILE" ]; }; then
    echo "hold file $PRUNE_HOLD_FILE is missing or unreadable: removing and stripping nothing"
    exit 2
  fi
  # The file is read exactly once: a second open of a descriptor-backed path (/dev/fd/N, a process substitution) would
  # find it already consumed and validate an empty list. `read -d ''` splits at a NUL and succeeds only when it found
  # one, so it detects the byte without an external tool: on success the text is everything before that NUL, which
  # names the physical line; on EOF (status 1, no NUL) it holds the whole file, newlines and all.
  if IFS= read -r -d '' hold_content <"$PRUNE_HOLD_FILE"; then
    hold_nul_nl="${hold_content//[!$'\n']/}"
    echo "hold file $PRUNE_HOLD_FILE line $((${#hold_nul_nl} + 1)): holds a NUL byte, so it cannot be read as one entry per line: removing and stripping nothing" >&2
    exit 2
  fi
  hold_n=0; hold_bad=0
  while IFS= read -r hold_line; do
    hold_n=$((hold_n + 1))
    case "$hold_line" in ''|'#'*) continue ;; esac
    hold_ok=0
    if [ "${hold_line#/}" != "$hold_line" ]; then
      [ "$(physical "$hold_line")" = "$hold_line" ] && [ "$(git -C "$hold_line" rev-parse --show-toplevel 2>/dev/null)" = "$hold_line" ] && hold_ok=1
    else
      [ -n "${hold_known+x}" ] || hold_known="$(known_branches)"
      grep -qxF -- "$hold_line" <<<"$hold_known" && hold_ok=1
      # a pre-sync backup usually exists only on origin
      if [ "$hold_ok" = 0 ] && [[ "$hold_line" == backup/[0-9]*-pre-sync* ]]; then
        [ -n "${hold_backups+x}" ] || hold_backups="$(known_backups)"
        grep -qxF -- "$hold_line" <<<"$hold_backups" && hold_ok=1
      fi
    fi
    if [ "$hold_ok" = 1 ]; then
      HOLD_ENTRIES="$HOLD_ENTRIES$hold_line"$'\n'
    else
      printf 'hold file %s line %s: cannot resolve "%s" to the exact real path of a worktree root or to a local branch: removing and stripping nothing\n' "$PRUNE_HOLD_FILE" "$hold_n" "$hold_line" >&2
      hold_bad=1
    fi
  done <<<"$hold_content" # the here-string ends the last line, so a file without a trailing newline is read whole
  [ "$hold_bad" = 0 ] || exit 2
fi

# Declarations (PRUNE_DECLARED_FILE): a branch whose owner has declared it done, with the superseding merged PR or the
# close linked, may be removed although it has no PR state of its own. One line per branch, three TAB-separated fields:
# the local branch name, the declaration URL (https://...) and the absolute path of the saved patch
# (`git format-patch --stdout <base>..<branch> > <patch>`). A blank line and a line starting with "#" are skipped. Like the
# hold file, a missing or unreadable file, a NUL byte, or a malformed or duplicate line stops the run (exit 2) before any
# removal. The branch is NOT required to exist: the script deletes the branch it removes, so a line outlives its use.
DECL_ENTRIES=""
if [ -n "${PRUNE_DECLARED_FILE:-}" ]; then
  if ! { [ -f "$PRUNE_DECLARED_FILE" ] && [ -r "$PRUNE_DECLARED_FILE" ]; }; then
    echo "declarations file $PRUNE_DECLARED_FILE is missing or unreadable: removing and stripping nothing"
    exit 2
  fi
  if IFS= read -r -d '' decl_content <"$PRUNE_DECLARED_FILE"; then
    decl_nul_nl="${decl_content//[!$'\n']/}"
    echo "declarations file $PRUNE_DECLARED_FILE line $((${#decl_nul_nl} + 1)): holds a NUL byte, so it cannot be read as one entry per line: removing and stripping nothing" >&2
    exit 2
  fi
  decl_n=0; decl_bad=0
  while IFS= read -r decl_line; do
    decl_n=$((decl_n + 1))
    case "$decl_line" in ''|'#'*) continue ;; esac
    IFS=$'\t' read -r d_branch d_url d_patch d_extra <<<"$decl_line"
    if [ -n "$d_branch" ] && [ -n "$d_url" ] && [ -n "$d_patch" ] && [ -z "$d_extra" ] \
        && [ "$(awk -F'\t' '{print NF}' <<<"$decl_line")" = 3 ] \
        && [[ "$d_url" == https://* ]] && [[ "$d_patch" == /* ]] && [[ "$decl_line" != *$'\r'* ]] \
        && git check-ref-format --branch "$d_branch" >/dev/null 2>&1 \
        && ! awk -F'\t' -v b="$d_branch" '$1==b{f=1} END{exit !f}' <<<"$DECL_ENTRIES"; then
      DECL_ENTRIES="$DECL_ENTRIES$decl_line"$'\n'
    else
      printf 'declarations file %s line %s: want "<branch><TAB><https declaration URL><TAB><absolute patch path>" with a branch not listed twice: removing and stripping nothing\n' "$PRUNE_DECLARED_FILE" "$decl_n" >&2
      decl_bad=1
    fi
  done <<<"$decl_content"
  [ "$decl_bad" = 0 ] || exit 2
fi

# declared_proof REPO BRANCH HEAD: 0 when the declarations file lists BRANCH and every proof holds. Always sets DECL_WHY
# to why it is kept (empty when there is no entry or the proof holds) and DECL_URL to the declaration link.
#   - the branch has no PR in any state (`gh pr list --state all --head`); one that has gets the normal rules only;
#   - the patch file exists, is not empty and is not inside any worktree of a scanned repo (every parent directory of
#     the patch, as written and symlink-resolved, is compared with -ef): removing that worktree would delete the only
#     saved copy;
#   - HEAD's content is saved: HEAD is on the live tip of origin's default branch (ls-remote: the local origin/* ref goes
#     stale after a force push), or base..HEAD holds no merge commit and the patch applied to the merge base in a
#     temporary index gives exactly HEAD's tree. A quoted "From <sha>" line proves nothing. The proof is the content, so a
#     plain `git diff <base>..<branch>` is accepted too; it keeps no history (intermediate or reverted commits).
DECL_WHY=""; DECL_URL=""; ALL_WT=(); ALL_WT_DONE=""
# NUL-separated, so a worktree path holding a newline stays one path
all_wt_paths() {
  local f
  git -C "$1" worktree list --porcelain -z 2>/dev/null | while IFS= read -r -d '' f; do
    case "$f" in "worktree "*) printf '%s\0' "${f#worktree }" ;; esac
  done
}
# patch_inside_worktree PATH...: 0 (and sets INSIDE_WT) when any parent directory of any given spelling of the patch path
# is the same directory (-ef: device and inode, so letter case on a case-insensitive volume and firmlink spellings such
# as /System/Volumes/Data/... match) as a worktree root
patch_inside_worktree() {
  local spelling d w
  for spelling in "$@"; do
    d="$spelling"
    while [ "$d" != "/" ] && [ "$d" != "." ] && [ -n "$d" ]; do
      case "$d" in */*) d="${d%/*}" ;; *) break ;; esac  # not dirname: $(...) would strip a trailing newline of the name
      for w in ${ALL_WT[@]+"${ALL_WT[@]}"}; do
        if [ -d "$d" ] && [ "$d" -ef "$w" ]; then INSIDE_WT="$w"; return 0; fi
      done
    done
  done
  return 1
}
declared_proof() {
  local repo="$1" branch="$2" head="$3" line patch real base tip tmp applied w prs INSIDE_WT
  DECL_WHY=""; DECL_URL=""
  [ -n "$DECL_ENTRIES" ] && [ -n "$branch" ] || return 1
  line="$(awk -F'\t' -v b="$branch" '$1==b{print; exit}' <<<"$DECL_ENTRIES")"
  [ -n "$line" ] || return 1
  IFS=$'\t' read -r _ DECL_URL patch <<<"$line"
  if ! prs="$(cd "$repo" && gh_bounded pr list --state all --head "$branch" --limit 1 --json number -q '.[].number' 2>/dev/null)"; then
    DECL_WHY="declared done but GitHub could not say whether the branch has a PR"; return 1
  fi
  if [ -n "$prs" ]; then DECL_WHY="declared done but the branch has PR #$prs (any state): only the normal merged or pushed proof applies"; return 1; fi
  if [ ! -f "$patch" ] || [ ! -r "$patch" ]; then DECL_WHY="declared done but the patch file $patch is missing or unreadable"; return 1; fi
  if [ ! -s "$patch" ]; then DECL_WHY="declared done but the patch file $patch is empty"; return 1; fi
  real="$(perl -MCwd=realpath -e 'print realpath($ARGV[0])' "$patch" 2>/dev/null)"
  if [ -z "$real" ]; then DECL_WHY="declared done but the patch path $patch could not be resolved"; return 1; fi
  if [ -z "$ALL_WT_DONE" ]; then
    while IFS= read -r -d '' w; do ALL_WT+=("$w"); done < <(each_repo all_wt_paths)
    ALL_WT_DONE=1
  fi
  if patch_inside_worktree "$patch" "$real"; then
    DECL_WHY="declared done but the patch file is inside the worktree $INSIDE_WT: removing it would delete the only saved copy"; return 1
  fi
  if [ -n "${default_branch:-}" ]; then
    tip="$(remote_git "$repo" ls-remote --heads origin "refs/heads/$default_branch" 2>/dev/null | awk -v r="refs/heads/$default_branch" '$2==r{print $1}')"
    if [ -n "$tip" ]; then
      git -C "$repo" cat-file -e "$tip^{commit}" 2>/dev/null || remote_git "$repo" fetch -q --no-write-fetch-head origin "$tip" >/dev/null 2>&1
      if git -C "$repo" merge-base --is-ancestor "$head" "$tip" 2>/dev/null; then return 0; fi
    fi
  fi
  DECL_WHY="declared done but HEAD ${head:0:12} is neither on the live tip of origin/${default_branch:-the default branch} nor rebuilt by the saved patch"
  base="$(git -C "$repo" merge-base "$head" "refs/heads/${default_branch:-main}" 2>/dev/null)" || base=""
  if [ -z "$base" ]; then DECL_WHY="$DECL_WHY (no merge base with ${default_branch:-main})"; return 1; fi
  if [ -n "$(git -C "$repo" rev-list --merges "$base..$head" 2>/dev/null)" ]; then
    DECL_WHY="$DECL_WHY (a merge commit: its conflict resolution is not in a format-patch)"; return 1
  fi
  tmp="$(mktemp -d)" || return 1
  applied=""
  if GIT_INDEX_FILE="$tmp/index" git -C "$repo" read-tree "$base" 2>/dev/null \
      && GIT_INDEX_FILE="$tmp/index" git -C "$repo" apply --cached "$patch" >/dev/null 2>&1; then
    applied="$(GIT_INDEX_FILE="$tmp/index" git -C "$repo" write-tree 2>/dev/null)"
  fi
  rm -rf "$tmp"
  if [ -n "$applied" ] && [ "$applied" = "$(git -C "$repo" rev-parse "$head^{tree}" 2>/dev/null)" ]; then DECL_WHY=""; return 0; fi
  DECL_WHY="$DECL_WHY (unpushed commits beyond the patch, or a partial or foreign patch?)"
  return 1
}

# held_reason PATH BRANCH: prints why and returns 0 when the hold file names this worktree path or its branch.
held_reason() {
  [ -n "$HOLD_ENTRIES" ] || return 1
  local path="$1" branch="$2" phys entry
  phys="$(physical "$path")"
  while IFS= read -r entry; do
    [ -n "$entry" ] || continue # the list ends in a newline, so the here-string adds an empty last line, which must never match an empty path
    if { [ -n "$branch" ] && [ "$entry" = "$branch" ]; } || [ "$entry" = "$path" ] || { [ -n "$phys" ] && [ "$entry" = "$phys" ]; }; then
      echo "listed in the hold file"; return 0
    fi
  done <<<"$HOLD_ENTRIES"
  return 1
}


pr_heads() { # repo state -> "branch sha" lines; on failure prints why and returns 1
  local out
  out="$(cd "$1" && gh_bounded pr list --state "$2" --limit 1000 --json headRefName,headRefOid \
        -q '.[] | "\(.headRefName) \(.headRefOid)"' 2>&1)" \
    || { echo "skip $1: gh pr list --state $2 failed: $out"; return 1; }
  printf '%s\n' "$out"
}

# merged_head <repo> <branch> <sha>: 0 when a merged PR with this head branch was merged at exactly <sha>. Reads
# $merged; a list cut off at the 1000-row limit is completed by asking GitHub for the branch by name.
merged_head() {
  grep -qxF -- "$2 $3" <<<"$merged" && return 0
  [ "$(wc -l <<<"$merged")" -ge 1000 ] || return 1
  (cd "$1" && gh_bounded pr list --state merged --head "$2" --limit 1000 --json headRefOid -q '.[].headRefOid' 2>/dev/null) \
    | grep -qxF -- "$3"
}
# $default_branch is scan_repo's local, the repo's default branch on GitHub
long_lived() { case "$1" in main|master|staging|develop|production|"${default_branch:-main}") return 0 ;; esac; return 1; }
# the head of some merged PR under any branch name, promotion PRs excluded (their head is where new work starts from).
# A list cut off at the 1000-row limit is completed by searching GitHub for the commit.
merged_under_any_name() { # <repo> <sha>
  local rows="$merged"
  if [ "$(wc -l <<<"$merged")" -ge 1000 ] && ! grep -q " $2\$" <<<"$merged"; then
    rows="$(cd "$1" && gh_bounded pr list --state merged --search "$2" --limit 100 --json headRefName,headRefOid \
          -q '.[] | "\(.headRefName) \(.headRefOid)"' 2>/dev/null)" || return 1
  fi
  local name sha
  while read -r name sha; do
    [ "$sha" = "$2" ] && ! long_lived "$name" && return 0
  done <<<"$rows"
  return 1
}

# A detached worktree's reflog is the only record of commits made there and then left. 1 when it names a commit that
# neither HEAD nor any ref contains, or when that cannot be read.
detached_history_held() { # <path>
  local shas lost
  shas="$(git -C "$1" log -g --format=%H HEAD -- 2>/dev/null)" || return 1
  lost="$(git -C "$1" rev-list $shas --not --all HEAD -- 2>/dev/null)" || return 1
  [ -z "$lost" ]
}

# The content of <tip> is in <base> or <head> (either may be empty): every commit is reachable from them, or every
# file version the remaining commits made is in their history AND either the tip tree is a tree of that history or
# every path those commits touched is identical in one of them. Patch-id
# equality is deliberately not used: the same patch can sit in a different file state. Any git failure counts as unique.
backup_contained() { # <repo> <tip> <base> <head>
  local repo="$1" tip="$2" refs=() r mine have made tree trees list p paths=()
  for r in "$3" "$4"; do
    [ -n "$r" ] && git -C "$repo" cat-file -e "$r^{commit}" 2>/dev/null && refs+=("$r")
  done
  [ "${#refs[@]}" -gt 0 ] || return 1
  mine="$(git -C "$repo" rev-list "$tip" --not "${refs[@]}" 2>/dev/null)" || return 1
  [ -n "$mine" ] || return 0
  # every file version the backup ever committed must exist in that history: a later delete or revert hides nothing
  have="$(git -C "$repo" rev-list --objects "${refs[@]}" -- 2>/dev/null)" || return 1
  made="$(git -C "$repo" diff-tree --stdin -r -m --root --no-renames --no-commit-id <<<"$mine" 2>/dev/null)" || return 1
  awk 'NR==FNR{have[$1]=1; next} /^:/ && $2!="160000" && $4!~/^0+$/ && !($4 in have){exit 1}' \
    <(printf '%s\n' "$have") <(printf '%s\n' "$made") || return 1
  tree="$(git -C "$repo" rev-parse "$tip^{tree}" 2>/dev/null)" || return 1
  trees="$(git -C "$repo" log --format=%T "${refs[@]}" -- 2>/dev/null)" || return 1
  grep -qxF -- "$tree" <<<"$trees" && return 0
  list="$(mktemp)" || return 1
  git -C "$repo" diff-tree --stdin -r -m --root -z --no-renames --no-commit-id --name-only <<<"$mine" >"$list" 2>/dev/null \
    || { rm -f "$list"; return 1; }
  while IFS= read -r -d '' p; do paths+=("$p"); done <"$list"
  rm -f "$list"
  [ "${#paths[@]}" -gt 0 ] || return 1
  for r in "${refs[@]}"; do
    git -C "$repo" --literal-pathspecs diff-tree -r --quiet --ignore-submodules=none "$tip" "$r" -- "${paths[@]}" >/dev/null 2>&1 \
      && return 0
  done
  return 1
}

prune_presync() { # <repo>
  local repo="$1" heads tip ref branch n info state head base base_tip open sha
  heads="$(presync_heads "$repo")" || { echo "keep    pre-sync backups of $repo: could not read origin"; return 0; }
  [ -n "$heads" ] || return 0
  open="$(pr_heads "$repo" open)" || { echo "$open"; return 0; }
  while IFS=$'\t' read -r tip ref; do
    branch="${ref#refs/heads/}"
    [[ "$branch" =~ ^backup/([0-9]+)-pre-sync ]] || continue
    n="${BASH_REMATCH[1]}"
    if held_reason "" "$branch" >/dev/null; then echo "keep    remote branch $branch  (held: listed in the hold file)"; continue; fi
    if awk -v b="$branch" '$1==b{f=1} END{exit !f}' <<<"$open"; then
      echo "keep    remote branch $branch  (an open PR uses the branch name)"; continue
    fi
    info="$(cd "$repo" && gh_bounded pr view "$n" --json state,headRefOid,baseRefName -q '"\(.state) \(.headRefOid) \(.baseRefName)"' 2>/dev/null)" \
      || { echo "keep    remote branch $branch  (could not read PR #$n)  ($repo)"; continue; }
    read -r state head base <<<"$info"
    [ "$state" = MERGED ] || { echo "keep    remote branch $branch  (PR #$n is $state)  ($repo)"; continue; }
    base_tip="$(remote_git "$repo" ls-remote --heads origin "refs/heads/$base" 2>/dev/null | awk -v r="refs/heads/$base" '$2==r{print $1}')"
    # objects only, one at a time so a missing one does not lose the others
    for sha in "$tip" "$head" "$base_tip"; do
      [ -z "$sha" ] || git -C "$repo" cat-file -e "$sha^{commit}" 2>/dev/null \
        || remote_git "$repo" fetch -q --no-write-fetch-head origin "$sha" >/dev/null 2>&1
    done
    if ! backup_contained "$repo" "$tip" "$base_tip" "$head"; then
      echo "keep    remote branch $branch  (unique work: not all of it is proven to be in $base or PR #$n's head)  ($repo)"; continue
    fi
    if [ "$DRY_RUN" = 1 ]; then echo "would   remote branch $branch  (PR #$n merged, $repo)"; continue; fi
    # the lease makes the delete a compare-and-delete: a branch that moved since it was checked survives
    if remote_git "$repo" push -q --force-with-lease="$ref:$tip" origin ":$ref" >/dev/null 2>&1; then
      echo "removed remote branch $branch  (PR #$n merged, was $tip, $repo)"
    else
      echo "FAILED  remote branch $branch  (delete refused or branch changed, $repo)"
    fi
  done <<<"$heads"
}

# Every process cwd, once per run: a worktree with a shell, agent or dev server inside is in use.
CAN_SEE_BUSY=1
# One record per process cwd: pid<TAB>command<TAB>path. The path is last so a tab inside it survives;
# lsof prints unusual bytes in a path as escapes (\t, \n, \\, \xHH, ^A), which are not decoded here: such a record is
# flagged and, for a worktree whose own name is unusual, treated as "cannot tell" (see is_busy). An unknown command
# is "-", and a process whose cwd cannot be read yields no record. A failed lsof (even with partial output) is a failed listing.
if command -v lsof >/dev/null; then
  BUSY_RAW="$(lsof -a -d cwd -u "$(id -u)" -Fpcn 2>/dev/null)" \
    && BUSY_RAW="$(awk '/^p/{if(pend)bad=1; pend=1; pid=substr($0,2); cmd="-"} /^c/{cmd=substr($0,2); gsub(/\t/,"",cmd); if(cmd=="")cmd="-"} /^n/{pend=0; if($0 ~ / \((readlink|stat): [^)]*\)$/)bad=1; print pid "\t" cmd "\t" substr($0,2)} END{if(pend||bad)print "!"}' <<<"$BUSY_RAW" | sort -u)" \
    || BUSY_RAW=""
  # a process with no cwd path (p without n) means the listing is incomplete: sentinel, same as the /proc branch
  case "$BUSY_RAW" in '!'*) BUSY_RAW="" ;; esac  # "!" sorts first
elif [ -d /proc/self ]; then
  # a function, not an inline $( ): bash 3.2 mis-parses $'\t' inside a command substitution
  proc_cwd_records() {
    local c p d n
    for c in /proc/[0-9]*/cwd; do
      p="${c#/proc/}"; p="${p%/cwd}"
      [ -O "/proc/$p" ] || continue  # same scope as lsof -u: only this user's processes
      # a zombie has no cwd and is no work; any other unreadable-but-alive process: sentinel, listing failed
      d="$(readlink "$c" 2>/dev/null)" || { grep -q '^State:[[:space:]]*Z' "/proc/$p/status" 2>/dev/null || { [ -e "/proc/$p" ] && echo '!'; }; continue; }
      [ -n "$d" ] || continue
      d="${d//$'\t'/\\t}"; d="${d//$'\n'/\\n}"  # spelled like lsof does, so the prefix survives and the record is flagged
      n="$(tr -d '\t\n' <"/proc/$p/comm" 2>/dev/null)"; [ -n "$n" ] || n=-
      printf '%s\t%s\t%s\n' "$p" "$n" "$d"
    done
  }
  BUSY_RAW="$(proc_cwd_records | sort -u)"
  case "$BUSY_RAW" in '!'*) BUSY_RAW="" ;; esac
else
  BUSY_RAW=""
fi
# this script's own process always has a cwd, so an empty list means collection failed
if [ -z "$BUSY_RAW" ]; then
  CAN_SEE_BUSY=0; echo "could not list process cwds (lsof or /proc): cannot tell which worktrees are in use, leaving all of them alone"
fi
# A VM daemon keeps its cwd in whatever tree started it but runs no work there. Only a positively identified
# one is ignored: the exact limactl or colima executable, qemu-system-*, or an ssh whose command line runs
# against a Lima or Colima instance directory. Anything else, however named, keeps the worktree.
BUSY_CWDS=""
BUSY_ESCAPED=0
while IFS=$'\t' read -r bpid bcmd bpath; do
  [ -n "$bpath" ] || continue
  case "$bcmd" in
    limactl|colima|qemu-system-*) continue ;;
    # an ssh is a VM daemon only when its process title is the multiplexing master of a Lima/Colima socket
    # ("ssh: /abs/.colima/.../ssh.sock [mux]"); a path or text elsewhere on its command line is not enough
    ssh) btitle="$(ps -o command= -p "$bpid" 2>/dev/null)" || btitle=""; btitle="${btitle%"${btitle##*[![:space:]]}"}"  # macOS ps pads the title
         case "$btitle" in
           "ssh: /"*/.lima/*ssh.sock" [mux]"|"ssh: /"*/.colima/*ssh.sock" [mux]") continue ;;
         esac ;;
  esac
  case "$bpath" in *\\*|*^*) BUSY_ESCAPED=1 ;; esac
  BUSY_CWDS+="$bpid"$'\t'"$bcmd"$'\t'"$bpath"$'\n'
done <<<"$BUSY_RAW"
# sets BUSY_BY to "cmd pid" of the first process inside $1; "unknown" when the process list could not be read
BUSY_BY=""
is_busy() {
  BUSY_BY=""
  [ "$CAN_SEE_BUSY" = 1 ] || { BUSY_BY="unknown"; return 0; }
  BUSY_BY="$(WT_PATH="$1" awk -F'\t' 'BEGIN{p=ENVIRON["WT_PATH"]} {path=$0; sub(/^[^\t]*\t[^\t]*\t/,"",path)} path==p || index(path, p"/")==1 {print $2 " " $1; exit}' <<<"$BUSY_CWDS")"
  [ -n "$BUSY_BY" ] && return 0
  # an escaped cwd cannot be matched to a worktree whose own name has unusual characters: keep it rather than guess
  case "$1" in *[!A-Za-z0-9\ ._/+@,:=-]*) [ "$BUSY_ESCAPED" = 1 ] && { BUSY_BY="unknown (a process cwd with escaped characters)"; return 0; } ;; esac
  return 1
}

# Hours since git last touched the worktree (checkout, commit, add, status with a refresh).
idle_hours() {
  local gd newest=0 f m
  gd="$(git -C "$1" rev-parse --absolute-git-dir 2>/dev/null)" || { echo 0; return; }
  for f in "$gd/index" "$gd/HEAD" "$gd/logs/HEAD"; do
    [ -e "$f" ] || continue
    # GNU stat first: on Linux `stat -f` means filesystem status and would not fail
    m="$(stat -c %Y "$f" 2>/dev/null || stat -f %m "$f")"
    [ "$m" -gt "$newest" ] && newest="$m"
  done
  echo $(( ($(date +%s) - newest) / 3600 ))
}

# Another worktree, clone or submodule inside this one: `git worktree remove` deletes ignored
# content, which would take that nested checkout and its uncommitted work with it. The one exception is the
# worktree's own submodules when every one is provably safe to drop. A linked worktree's submodule keeps its whole
# repository in this worktree's private git dir (.git/worktrees/<wt>/modules/<name>), so `worktree remove --force`
# deletes its stashes and local branches too, not only the checkout. Safe means: registered and checked out at the
# commit the worktree records (`git submodule status` prefix ' '); its git dir is under this worktree's modules/
# (not a clone or another repo's worktree sitting at that path); no linked worktree of its own (its HEAD and changes
# live outside this checkout); clean including untracked files; no stash; and HEAD plus every ref other than
# refs/remotes/* (branches, tags, notes) reachable from a branch tip its remotes advertise right now (`ls-remote`, the
# same proof as the worktree's own "pushed": local refs/remotes/* go stale when a squash-merged branch is deleted).
# Only a network remote proves a push: every one of its URLs (git reads the first; a remote can hold several) has a
# scheme other than file://, or is scp-style host:path, as written in the config (before insteadOf). A local path can
# name the submodule repo itself in more ways (a gitfile, ~, %-encoding, an outside repo whose .git points back) than
# any check here sees, so a submodule whose only remotes are local paths is kept. shortcut: an insteadOf rule or a
# host (localhost:/path) that leads back to the submodule repo itself is trusted as written; neither is a normal setup.
# The advertised heads are fetched (objects only, no refs written) before the ancestry check, so a remote that moved
# on since the last fetch is not mistaken for one missing the commit.
# Every module repo under modules/ (a dir holding config, HEAD and objects/) must be one of the checked checkouts:
# `submodule deinit` and `git rm` leave the repo (and its local branches) there with no checkout. Commits reachable only from refs/remotes/* or a reflog are
# dropped with it (a remote branch deleted unmerged, a `reset --hard`), the same as for the worktree's own branch.
# Ignored files inside a submodule are dropped with it, the same policy as the worktree itself; .env* data anywhere
# in the tree was already kept by env_data_reason. Keeping every submodule worktree forever kept every worktree of a
# repo with submodules (AEC, nevar.io, nevar-plan).
# Returns 0 with the reason in NESTED_WHY when the worktree is kept, or 1 when it may be removed; NESTED_FORCE is then
# --force when it holds submodules (git refuses to remove a worktree that contains submodules without it).
nested_checkout_reason() { # path
  local p="$1" subs g d rel line gd mods tips remote url out c ok tip m hold_why seen="" found=0
  NESTED_WHY="" NESTED_FORCE=""
  gd="$(git -C "$p" rev-parse --absolute-git-dir 2>/dev/null)"
  # node_modules is searched too: a git dependency or linked checkout there can hold uncommitted work
  [ -n "$(find "$p" -mindepth 2 -name .git -print -quit 2>/dev/null)" ] || [ -d "$gd/modules" ] || return 1
  subs="$(git -C "$p" submodule status --recursive 2>/dev/null)" \
    || { NESTED_WHY="holds a nested checkout and its submodules could not be listed"; return 0; }
  [ -n "$gd" ] || { NESTED_WHY="holds a nested checkout and its git dir could not be read"; return 0; }
  mods="$gd/modules/"
  while IFS= read -r -d '' g; do
    # a find that failed part-way ends the list with an empty record: keep the tree (fails closed, as env_data_reason)
    [ -n "$g" ] || { NESTED_WHY="holds a nested checkout and the tree could not be fully searched"; return 0; }
    found=1; d="${g%/.git}"; rel="${d#"$p"/}"
    # a hold on the submodule checkout (its path or its checked-out branch) keeps the parent, as a hold on the parent does
    if hold_why="$(held_reason "$d" "$(git -C "$d" branch --show-current 2>/dev/null)")"; then
      NESTED_WHY="submodule $rel is held ($hold_why)"; return 0
    fi
    # shortcut: a submodule path with spaces never matches here, so its worktree is kept (fails closed)
    # field 2 of each status line is the path; compared as a string (awk -v would unescape and compare numerically)
    line="$(while IFS= read -r l; do read -r _ sp _ <<<"$l"; [ "$sp" = "$rel" ] && printf '%s\n' "$l"; done <<<"$subs")"
    case "$line" in
      " "*) ;;
      "") NESTED_WHY="holds a nested worktree, clone or submodule ($rel)"; return 0 ;;
      *) NESTED_WHY="submodule $rel is not at the recorded commit, uninitialised or conflicted"; return 0 ;;
    esac
    m="$(git -C "$d" rev-parse --absolute-git-dir 2>/dev/null)"
    case "$m/" in
      "$mods"?*) ;;
      *) NESTED_WHY="$rel is a separate clone or worktree, not this worktree's submodule"; return 0 ;;
    esac
    m="$(physical "$m")" && [ -n "$m" ] || { NESTED_WHY="submodule $rel's git dir could not be resolved"; return 0; }
    seen="$seen$m
"
    [ "$(git -C "$d" worktree list --porcelain 2>/dev/null | grep -c '^worktree ')" = 1 ] \
      || { NESTED_WHY="submodule $rel has other worktrees (or they could not be listed)"; return 0; }
    tree_clean "$d" || { NESTED_WHY="submodule $rel has uncommitted changes or untracked files"; return 0; }
    ! git -C "$d" rev-parse -q --verify refs/stash >/dev/null 2>&1 || { NESTED_WHY="submodule $rel has a stash"; return 0; }
    tips=""
    while IFS= read -r remote; do
      [ -n "$remote" ] || continue
      out="$(git -C "$d" config --get-all "remote.$remote.url" 2>/dev/null)" || continue
      # a local path proves nothing (it may be the submodule repo itself); only a remote whose every URL is network counts
      url=net
      while IFS= read -r c; do
        case "$c" in file://*) url="" ;; *://*) ;; *) case "${c%%/*}" in *:*) ;; *) url="" ;; esac ;; esac
      done <<<"$out"
      [ -n "$url" ] || continue
      out="$(GIT_TERMINAL_PROMPT=0 run_bounded "$REMOTE_TIMEOUT" git -C "$d" ls-remote --heads -- "$remote" </dev/null 2>/dev/null)" \
        || { NESTED_WHY="could not read live refs of submodule $rel's remote $remote"; return 0; }
      out="$(cut -f1 <<<"$out" | tr '\n' ' ')"
      tips="$tips $out"
      # an advertised tip this repo has not fetched yet must still be able to prove ancestry: fetch it by id (objects
      # only, no ref written; a pattern refspec cannot be fetched without a destination ref)
      out="$(for tip in $out; do git -C "$d" cat-file -e "$tip^{commit}" 2>/dev/null || printf '%s ' "$tip"; done)"
      # shellcheck disable=SC2086 # one argument per missing tip id
      [ -z "$out" ] || GIT_TERMINAL_PROMPT=0 run_bounded "$REMOTE_TIMEOUT" git -C "$d" fetch -q --no-write-fetch-head \
        -- "$remote" $out </dev/null >/dev/null 2>&1 \
        || { NESTED_WHY="could not fetch the live branches of submodule $rel's remote $remote"; return 0; }
    done < <(git -C "$d" remote)
    while IFS= read -r c; do
      ok=0
      for tip in $tips; do
        # a tip whose object is not here cannot prove anything; another tip may
        git -C "$d" merge-base --is-ancestor "$c" "$tip" 2>/dev/null && { ok=1; break; }
      done
      [ "$ok" = 1 ] || { NESTED_WHY="submodule $rel has a commit no live remote branch contains (may be unpushed)"; return 0; }
    # a ref that is not a commit (a tag of a tree, a notes commit) is never an ancestor of a tip, so it keeps the tree
    done < <(git -C "$d" rev-parse HEAD; git -C "$d" for-each-ref --format='%(refname) %(objectname)' | grep -v '^refs/remotes/' | cut -d' ' -f2)
  done < <(find "$p" -mindepth 2 -name .git -print0 2>/dev/null || printf '\0')
  if [ -d "$mods" ]; then
    # every module repo (each has its own config file; a linked worktree's admin dir has none) must be a checked one
    while IFS= read -r -d '' m; do
      [ -n "$m" ] || { NESTED_WHY="its submodule repos could not be fully listed"; return 0; }
      # a file named config under refs/ or logs/ (a branch called config) is not a repo
      # -L too: a symlinked HEAD, even a dangling one, still marks a repo (fails closed)
      { [ -e "${m%/config}/HEAD" ] || [ -L "${m%/config}/HEAD" ]; } && [ -d "${m%/config}/objects" ] || continue
      rel="${m#"$mods"}"; rel="${rel%/config}"
      m="$(physical "${m%/config}")"
      if [ -z "$m" ] || ! grep -qxF -- "$m" <<<"$seen"; then
        NESTED_WHY="holds submodule repo $rel with no checked checkout (deinit or removed; its branches would be lost)"; return 0
      fi
    done < <(find "$mods" \( -type f -o -type l \) -name config -print0 2>/dev/null || printf '\0')
    found=1
  fi
  [ "$found" = 1 ] && NESTED_FORCE=--force
  return 1
}

independent_copy() { # worktree primary relpath -> 0 only when the primary holds its own byte-identical regular file
  # cmp follows symlinks, so a primary file (or an ancestor directory of it) that links back into the worktree
  # would compare the file with itself and let removal delete the only copy. Fail closed: the primary file must
  # not be a link and no directory on its path may be one (its real directory must equal the plain path under the
  # primary's real root: a link can lead into this worktree, a sibling worktree this run also removes, or outside
  # the primary). A directory holding a `.git` entry between the primary's root and the file is another checkout
  # (a worktree, a clone, a submodule): its files are not the primary's own and this run may prune it too.
  local path="$1" repo="$2" f="$3" root wt dir rel expect d
  [ -f "$repo/$f" ] && [ ! -L "$repo/$f" ] || return 1
  root="$(cd -P "$repo" 2>/dev/null && pwd -P)" && wt="$(cd -P "$path" 2>/dev/null && pwd -P)" || return 1
  rel="${f%/*}"; expect="$root"; [ "$rel" = "$f" ] || expect="$root/$rel"
  dir="$repo/$f"; dir="$(cd -P "${dir%/*}" 2>/dev/null && pwd -P)" || return 1
  [ "$dir" = "$expect" ] || return 1
  case "$dir/" in "$wt"/*) return 1 ;; esac
  d="$expect"
  while [ "$d" != "$root" ]; do
    [ -n "$d" ] && [ ! -e "$d/.git" ] && [ ! -L "$d/.git" ] || return 1
    d="${d%/*}"
  done
  # Same file reached through any alias (a bind mount, a hard link) is not a second copy: -ef compares device and
  # inode, which a path walk cannot see through a mount.
  [ ! "$path/$f" -ef "$repo/$f" ] || return 1
  cmp -s "$path/$f" "$repo/$f"
}

env_data_reason() { # worktree primary -> returns 0 and prints why when the tree must be kept, 1 when it holds no .env data
  # Fails closed, and decides from the filesystem alone: a complete `find` walk (any unreadable directory fails
  # it), never git's ignored-file inventory, which skips tracked links and exits 0 past unreadable directories.
  # A `.env*` symlink of any kind keeps the tree: resolving where it points (tracked or not, relative, dangling,
  # behind an unsearchable directory, a name ending in a newline) is what kept producing data-loss holes, and a
  # false keep only costs disk. A regular `.env*` file holds no data of its own when its bytes equal the
  # committed blob at HEAD (the merged head) or when it is a byte-identical copy of the primary checkout's.
  # -print0 and `read -d ''` keep any name intact. A failed find appends two NULs: the first can only end a
  # half-written name, the second is an empty record (no real path is empty) that makes the loop keep the tree.
  # Relative to the worktree, so a `.env*` component in the worktree's own path never matches; any component
  # counts, as before, so a file inside a `.env.d/` directory is covered too.
  local path="$1" repo="$2" f want have
  while IFS= read -r -d '' f; do
    [ -n "$f" ] || { echo "could not scan for .env files"; return 0; }
    f="${f#./}"
    [ ! -L "$path/$f" ] || { echo "holds a .env symlink"; return 0; }
    # Compare raw bytes with the committed blob itself: `git status` (tree_clean) trusts the index, and a tracked
    # file flagged skip-worktree or assume-unchanged reads clean while holding unique contents. --no-filters:
    # clean filters, ident and EOL conversion could otherwise make different bytes hash equal. A missing blob, an
    # unreadable file or any difference falls through to the primary-copy comparison, then keeps.
    want="$(git -C "$path" rev-parse --verify -q "HEAD:$f" 2>/dev/null)" \
      && have="$(git -C "$path" hash-object --no-filters -- "$f" 2>/dev/null)" && [ "$want" = "$have" ] && continue
    independent_copy "$path" "$repo" "$f" || { echo "holds ignored .env files"; return 0; }
  done < <(cd "$path" 2>/dev/null && find . -path '*/.env*' ! -type d -print0 2>/dev/null || printf '\0\0')
  return 1
}

tree_clean() { # fails closed: a failing git status (corrupt index, dubious ownership) keeps the tree
  # --untracked-files=all overrides a user's status.showUntrackedFiles=no, which would hide new files
  local out; out="$(git -C "$1" status --porcelain --untracked-files=all 2>/dev/null)" || return 1
  [ -z "$out" ]
}

# 0 only for a file in the shape aec's hook installer writes (aec/lib/hooks/state.py): a name alone proves nothing.
# Anything else, including no python3 or a field this script does not know, is not.
hook_state_file() { # worktree relpath
  python3 -I - "$1/$2" "$2" >/dev/null 2>&1 <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
known = {"schema_version", "item_type", "item_key", "item_version", "hooks_file_hash", "hooks_installed",
         "hooks_skipped", "agents_targeted", "skipped_versions", "allow_custom_check", "hooks_enabled", "source_scope"}
need = {"schema_version", "item_type", "item_key", "hooks_installed"}
def identifier(n):  # state.py's _validate_identifier
    return isinstance(n, str) and n not in ("", ".", "..") and "/" not in n and "\\" not in n
sys.exit(not (need <= set(d) <= known
              and type(d["schema_version"]) is int and d["schema_version"] == 1
              and identifier(d["item_type"]) and identifier(d["item_key"])
              and sys.argv[2] == ".aec/installed-hooks/%s.%s.json" % (d["item_type"], d["item_key"])))
PY
}

# 0 when removing the tree loses nothing: every status entry is an untracked file that is either AEC's own hook install
# state or a file under .aec/ or .gemini/ that the primary checkout holds byte for byte (settings there are also
# written by hand). For the merged proofs only. Fails closed, as env_data_reason: a failing git status ends the list
# with an empty record.
installer_only() { # worktree primary
  local e f
  while IFS= read -r -d '' e; do
    case "$e" in "?? "*) f="${e#"?? "}" ;; *) return 1 ;; esac
    [ ! -L "$1/$f" ] || return 1
    case "$f" in
      .aec/*|.gemini/*) hook_state_file "$1" "$f" || independent_copy "$1" "$2" "$f" || return 1 ;;
      *) return 1 ;;
    esac
  done < <(git -C "$1" status --porcelain -z --untracked-files=all 2>/dev/null || printf '\0\0')
  return 0
}

# show-ref --exists: 0 = present, 2 = missing, 1 = lookup error. Only a missing ref proves the branch is gone.
ref_rc() { git -C "$1" show-ref --exists "$2" >/dev/null 2>&1; echo "$?"; }
# report_branch_delete <repo> <branch>: call after `branch -D` succeeded
report_branch_delete() {
  case "$(ref_rc "$1" "refs/heads/$2")" in
    2) echo "removed branch $2  ($1)" ;;
    0) echo "keep    branch $2  (still exists after branch -D: recreated or not deleted)" ;;
    *) echo "keep    branch $2  (branch -D succeeded but the ref lookup failed, so its state is unverified)" ;;
  esac
}

# True when the branch's reflog records work made on it, not just creation, pulls, resets or checkouts.
own_commits() { # repo branch
  grep -qE '^(commit|cherry-pick|revert|am)' <<<"$(git -C "$1" log -g --format=%gs "refs/heads/$2" -- 2>/dev/null)"
}

# Hours since the worktree was last used or its directory last changed, whichever is newer.
fresh_age_hours() { # path idle
  local m h
  m="$(stat -c %Y "$1" 2>/dev/null || stat -f %m "$1")"
  h=$(( ($(date +%s) - m) / 3600 ))
  if [ "$h" -lt "$2" ]; then echo "$h"; else echo "$2"; fi
}

remove_worktree() { # repo path branch reason [--force: submodules cleared by nested_checkout_reason, or installer files]
  local kb mb; kb="$(du -sk "$2" 2>/dev/null | head -n1 | cut -f1)"; mb=$(( ${kb:-0} / 1024 ))
  if [ "$DRY_RUN" = 1 ]; then echo "would   $2  ($3, $4, ${mb}M)"; return; fi
  # --force also skips git's own dirty check, so re-prove the tree clean at the last moment
  if [ -n "${5:-}" ] && ! tree_clean "$2" && ! { [[ "$4" == merged* ]] && installer_only "$2" "$1"; }; then
    echo "keep    $2  ($3: changed while it was being checked)"; return
  fi
  if git -C "$1" worktree remove ${5:+"$5"} "$2"; then
    echo "removed $2  ($3, $4, ${mb}M)"
    if [ -n "$3" ]; then
      # report the branch only as gone when git says it is: `branch -D` can refuse (another worktree holds it)
      if ! git -C "$1" branch -D "$3" >/dev/null 2>&1; then
        echo "keep    branch $3  (still exists after its worktree was removed: git refused to delete it)"
      else
        report_branch_delete "$1" "$3"
      fi
    fi
  else
    echo "FAILED  $2  ($3)"
  fi
}

# Stripping deletes node_modules, so it keeps one that could hold .env data. Plain find, no git inventory: a
# `.env*` entry of any kind inside it (file, directory, link, tracked or not, any name) keeps it, and so does a
# `.env*` symlink anywhere in the worktree, live or not: it may point into a node_modules, and `test -e` is false
# for a target behind a directory we cannot search, so "dangling" is not provable. A false keep only costs disk;
# a false strip loses data. Any find failure keeps the directory.
strip_node_modules() { # path label
  local nm kb tracked inside links d nested
  links="$(find "$1" -name '.env*' -type l -print -quit 2>/dev/null)" \
    || { echo "keep    node_modules of $1  ($2: could not scan for .env links)"; return 0; }
  [ -z "$links" ] || { echo "keep    node_modules of $1  ($2: a .env link exists)"; return 0; }
  while IFS= read -r -d '' nm; do
    # a node_modules inside another checkout (a nested worktree, clone or submodule) belongs to that checkout: its
    # own pass strips it, and its own hold protects it. Stripping it from here would bypass that hold.
    d="$nm"; nested=0
    while [ "$d" != "${d%/*}" ]; do # a path with no slash left cannot shrink: stop, never spin
      d="${d%/*}"; [ -n "$d" ] && [ "$d" != "$1" ] || break
      if [ -e "$d/.git" ] || [ -L "$d/.git" ]; then nested=1; break; fi
    done
    [ "$nested" = 0 ] || continue
    # only an ignored directory with nothing tracked inside it is regenerable
    git -C "$1" check-ignore -q "$nm" 2>/dev/null || continue
    # a failed probe must not read as "nothing tracked": keep the directory and say why
    tracked="$(git -C "$1" ls-files -- "$nm" 2>/dev/null)" || { echo "keep    $nm  ($2: could not list tracked files)"; continue; }
    [ -z "$tracked" ] || continue
    inside="$(find "$nm" -name '.env*' -print -quit 2>&1)" || { echo "keep    $nm  ($2: could not scan for .env files)"; continue; }
    [ -z "$inside" ] || { echo "keep    $nm  ($2: holds a .env entry)"; continue; }
    # a repo cloned or linked inside (git dependency, local checkout) can hold uncommitted work or its own .env
    if find "$nm" -name .git -print -quit 2>/dev/null | grep -q .; then echo "keep    $nm  ($2: holds a git checkout)"; continue; fi
    kb="$(du -sk "$nm" 2>/dev/null | head -n1 | cut -f1)"
    if [ "$DRY_RUN" = 1 ]; then echo "would strip $nm  ($2, $(( ${kb:-0} / 1024 ))M)"; continue; fi
    rm -rf "$nm" && echo "stripped $nm  ($2, $(( ${kb:-0} / 1024 ))M)"
  done < <(find "$1" -maxdepth 3 -name node_modules -type d -prune -print0 2>/dev/null)
}

SCANNED=""  # physical paths already scanned: a one-level-deep submodule is also found by the glob below
scan_repo() { # main checkout of a repo or submodule
  local repo="$1" can_remove merged open live_heads remote out default_branch checked_out phys
  phys="$(physical "$repo")"
  if [ -n "$phys" ] && grep -qxF -- "$phys" <<<"$SCANNED"; then return 0; fi
  SCANNED="$SCANNED"$'\n'"$phys"
  is_repo_root "$repo" || { echo "skip $repo: .git is not a valid repository"; return 0; }
  # only the main checkout: a linked worktree has its own git-dir but shares the common dir
  [ "$(git -C "$repo" rev-parse --git-dir)" = "$(git -C "$repo" rev-parse --git-common-dir)" ] || return 0
  scan_submodules "$repo"
  [ "$HAVE_GH" = 1 ] && prune_presync "$repo"
  # a repo with one checkout and one branch has nothing to prune; skip it without calling gh
  [ "$(git -C "$repo" worktree list | wc -l)" -gt 1 ] \
    || [ "$(git -C "$repo" for-each-ref --format=x refs/heads | wc -l)" -gt 1 ] || return 0
  # without PR state nothing is removed from this repo, but idle node_modules are still stripped
  can_remove="$HAVE_GH"; merged=""; open=""
  if [ "$HAVE_GH" = 1 ]; then
    merged="$(pr_heads "$repo" merged)" || { echo "$merged"; can_remove=0; }
    open="$(pr_heads "$repo" open)" || { echo "$open"; can_remove=0; }
  fi
  # the default branch comes from GitHub, not from the optional local origin/HEAD (absent or stale in many clones);
  # when it cannot be established nothing is removed from this repo
  default_branch=""
  if [ "$can_remove" = 1 ]; then
    default_branch="$(cd "$repo" && gh_bounded repo view --json defaultBranchRef -q .defaultBranchRef.name 2>/dev/null)"
    [ -n "$default_branch" ] || { echo "skip    branches in $repo: could not determine the default branch"; can_remove=0; }
  fi
  # "pushed" is proven against what each remote advertises right now (`ls-remote`), never against local
  # refs/remotes/*: those go stale when a remote branch is deleted or force-pushed, and no fetch or
  # prune setting (skipFetchAll, a narrowed refspec) can be trusted to have refreshed them. The proof is
  # the exact tip of a live remote branch; an unreachable remote proves nothing (merged proof is unaffected).
  live_heads=""
  if [ "$can_remove" = 1 ]; then
    while IFS= read -r remote; do
      [ -n "$remote" ] || continue
      if out="$(GIT_TERMINAL_PROMPT=0 run_bounded "$REMOTE_TIMEOUT" git -C "$repo" ls-remote --heads -- "$remote" </dev/null 2>/dev/null)"; then
        live_heads="$live_heads"$'\n'"$(cut -f1 <<<"$out")"
      else
        echo "keep    worktrees of $repo that rely on a pushed commit: could not read live refs of remote $remote"
      fi
    done < <(git -C "$repo" remote)
  fi

  # NUL-delimited "branch, path" pairs per linked worktree (the first record, the main checkout, is skipped:
  # its path is the physical one and may not equal $repo when $ROOT is reached through a symlink); branch is empty when HEAD is detached.
  # A path may hold any byte but NUL, newlines and tabs included, so no line-based parse is safe: `-z` records are
  # NUL-terminated fields and an empty field ends a record.
  git -C "$repo" worktree list --porcelain -z \
      | { w=""; b=""; n=0
          while IFS= read -r -d '' f; do
            case "$f" in
              "worktree "*) w="${f#worktree }"; b="" ;;
              "branch "*) b="${f#branch }"; b="${b#refs/heads/}" ;;
              "") if [ -n "$w" ] && [ $((n++)) -gt 0 ]; then printf '%s\0%s\0' "$b" "$w"; fi; w="" ;;
            esac
          done
          if [ -n "$w" ] && [ $((n++)) -gt 0 ]; then printf '%s\0%s\0' "$b" "$w"; fi; } \
    | while IFS= read -r -d '' branch && IFS= read -r -d '' path; do
        [ -d "$path" ] || continue
        label="${branch:-detached}"
        # a hold outranks everything below: no removal, no branch deletion, no node_modules stripping
        if why="$(held_reason "$path" "$branch")"; then echo "keep    $path  (held: $why)"; continue; fi
        if is_busy "$path"; then echo "keep    $path  ($label: a process is running inside it: $BUSY_BY)"; continue; fi
        idle="$(idle_hours "$path")"
        removed=0
        # every path below that leaves the worktree in place says why (keepwhy), so no worktree is skipped silently
        keepwhy=""
        if [ "$can_remove" != 1 ]; then
          keepwhy="no PR state (gh missing, GraphQL quota low or unreadable, or gh could not list PRs or name the default branch)"
        elif ! tree_clean "$path" && ! installer_only "$path" "$repo"; then
          keepwhy="uncommitted changes or untracked files (or git status failed)"
        else
          head="$(git -C "$path" rev-parse HEAD)"
          has_open=0; [ -n "$branch" ] && awk -v b="$branch" '$1==b{f=1} END{exit !f}' <<<"$open" && has_open=1
          reason=""
          if [ "$has_open" = 1 ]; then
            keepwhy="an open PR uses the branch name"
          elif long_lived "$branch"; then
            keepwhy="long-lived branch"
          elif [ -n "$branch" ] && merged_head "$repo" "$branch" "$head"; then
            reason="merged"
          elif [ "$idle" -ge "$PRUNE_IDLE_HOURS" ] && merged_under_any_name "$repo" "$head" \
              && ! awk -v s="$head" '$2==s{f=1} END{exit !f}' <<<"$open"; then
            reason="merged PR head, idle ${idle}h"
          elif [ "$idle" -ge "$PRUNE_IDLE_HOURS" ] && grep -qxF -- "$head" <<<"$live_heads"; then
            reason="pushed, idle ${idle}h"
          elif declared_proof "$repo" "$branch" "$head"; then
            reason="declared done ($DECL_URL)"
            if [ "$idle" -lt "$PRUNE_IDLE_HOURS" ]; then
              keepwhy="declared done but idle only ${idle}h (threshold ${PRUNE_IDLE_HOURS}h)"; reason=""
            fi
          elif [ -n "$DECL_WHY" ]; then
            keepwhy="$DECL_WHY"
          elif [ -n "$branch" ] && awk -v b="$branch" '$1==b{f=1} END{exit !f}' <<<"$merged"; then
            keepwhy="HEAD is not the commit GitHub merged (may hold unpushed commits)"
          elif grep -qxF -- "$head" <<<"$live_heads"; then
            keepwhy="pushed but idle only ${idle}h (threshold ${PRUNE_IDLE_HOURS}h)"
          else
            keepwhy="no merged PR and HEAD is not the tip of a live remote branch"
          fi
          if [ -n "$reason" ] && [ -n "$branch" ] && ! own_commits "$repo" "$branch"; then
            age="$(fresh_age_hours "$path" "$idle")"
            if [ "$age" -lt "$FRESH_IDLE_HOURS" ]; then
              keepwhy="no commits of its own and only ${age}h old (threshold ${FRESH_IDLE_HOURS}h)"; reason=""
            fi
          fi
          if [ -n "$reason" ] && [ -z "$branch" ] && ! detached_history_held "$path"; then
            keepwhy="its HEAD reflog holds a commit that no ref contains (or could not be read)"; reason=""
          fi
          # installer files are disposable only on a merged proof; any other reason needs a fully clean tree
          force=""
          if [ -n "$reason" ] && ! tree_clean "$path"; then # an earlier keepwhy stands
            case "$reason" in
              merged*) force=--force ;; # git refuses to remove a worktree with untracked files without it
              *) keepwhy="uncommitted changes or untracked files (or git status failed)"; reason="" ;;
            esac
          fi
          if [ -n "$reason" ]; then
            if why="$(env_data_reason "$path" "$repo")"; then
              echo "keep    $path  ($label: $why)"
            elif nested_checkout_reason "$path"; then
              echo "keep    $path  ($label: $NESTED_WHY)"
            else
              remove_worktree "$repo" "$path" "$branch" "$reason" "${NESTED_FORCE:-$force}"; removed=1
            fi
          fi
        fi
        [ "$removed" = 1 ] && continue
        [ -z "$keepwhy" ] || echo "keep    $path  ($label: $keepwhy)"
        if [ "$idle" -ge $(( STRIP_IDLE_DAYS * 24 )) ]; then
          strip_node_modules "$path" "$label, idle ${idle}h"
        fi
      done
  [ "$DRY_RUN" = 1 ] || git -C "$repo" worktree prune
  # no PR state, no deletions: the branch pass below needs the merged and open lists
  [ "$can_remove" = 1 ] || return 0

  # worktree-less pass: a branch whose worktree is already gone is deleted on the same proof as above
  # (merged PR, tip == merged head, no open PR with the name). A branch still checked out anywhere is
  # skipped: the loop above kept it for a reason, and git refuses to delete it anyway.
  checked_out="$(git -C "$repo" worktree list --porcelain | sed -n 's|^branch refs/heads/||p')"
  git -C "$repo" for-each-ref --format='%(refname:short) %(objectname)' refs/heads \
    | while read -r branch tip; do
        grep -qxF -- "$branch" <<<"$checked_out" && continue
        # promotion PRs (staging -> main) are merged PRs whose head is a long-lived branch: never delete those
        long_lived "$branch" && continue
        if why="$(held_reason "" "$branch")"; then echo "keep    branch $branch  (held: $why)"; continue; fi
        known=0; merged_head "$repo" "$branch" "$tip" && known=1
        [ "$known" = 1 ] || awk -v b="$branch" '$1==b{f=1} END{exit !f}' <<<"$merged" || continue
        if awk -v b="$branch" '$1==b{f=1} END{exit !f}' <<<"$open"; then
          echo "keep    branch $branch  (name reused by an open PR)"; continue
        fi
        if [ "$known" != 1 ]; then
          echo "keep    branch $branch  (tip is not the merged commit, may hold unpushed commits)"; continue
        fi
        if [ "$DRY_RUN" = 1 ]; then echo "would   branch $branch  ($repo)"; continue; fi
        # re-read the tip: the snapshot above can be stale. `branch -D` stays the deleter because git owns
        # checkout protection there. shortcut: a commit landing in the instant between this check and the
        # delete is not caught (git has no compare-and-delete that also protects checked-out branches).
        if [ "$(git -C "$repo" rev-parse --verify -q "refs/heads/$branch")" != "$tip" ]; then
          echo "keep    branch $branch  (tip changed since it was checked)"; continue
        fi
        if ! git -C "$repo" branch -D "$branch" >/dev/null 2>&1; then
          echo "keep    branch $branch  (git refused to delete it, e.g. a worktree holds it)"
        else
          report_branch_delete "$repo" "$branch"
        fi
      done
}

# Submodules of a scanned checkout are repos too: their linked worktrees (e.g. .claude/skills/.worktrees) get the
# same merged proof, clean-tree and hold checks. Only the main checkout is walked: a linked worktree's own
# submodule checkouts are nested checkouts, which the worktree pass already keeps.
scan_submodules() {
  local repo="$1" flag sm entries
  entries="$(submodule_entries "$repo")" \
    || { echo "skip    submodules of $repo: git submodule status failed: $entries"; return 0; }
  while IFS=$'\t' read -r flag sm; do
    [ -n "$sm" ] || continue
    if [ "$flag" = "-" ]; then
      echo "skip    $repo/$sm: submodule is not initialised, its worktrees cannot be scanned"; continue
    fi
    if [ ! -e "$repo/$sm/.git" ]; then
      echo "skip    $repo/$sm: submodule has no checkout, its worktrees cannot be scanned"; continue
    fi
    scan_repo "$repo/$sm"
  done <<<"$entries"
}

REPOS=0; SEEN=""
for gitdir in "$ROOT"/*/.git "$ROOT"/*/*/.git; do
  [ -e "$gitdir" ] || continue
  repo="${gitdir%/.git}"
  # newlines in a path cannot survive command substitution, so two names could collide; a symlinked child can lead
  # outside the root: scan only what physically lives under it
  rc=0; valid_candidate "$gitdir" || rc=$?
  case "$rc" in
    0) ;;
    1) echo "skip    $gitdir: path contains a newline"; continue ;;
    2) echo "skip    $gitdir: resolves outside $ROOT"; continue ;;
    4) echo "skip $repo: .git is not a valid repository"; continue ;;
    *) continue ;;  # unreadable, or a linked checkout: its main checkout is scanned instead
  esac
  # count each repository once: a symlink alias under the root shares the common dir
  common="$(cd -P -- "$repo" && cd -P -- "$(git rev-parse --git-common-dir 2>/dev/null)" 2>/dev/null && pwd -P)"
  if [ -z "$common" ] || ! printf '%s\n' "$SEEN" | grep -Fxq -- "$common"; then
    REPOS=$((REPOS + 1)); SEEN="$SEEN"$'\n'"$common"
  fi
  scan_repo "$repo"
done
echo "scanned $REPOS repositories under $ROOT"
[ "$REPOS" -gt 0 ] || { echo "no repository found under $ROOT (looked one and two levels deep): nothing was scanned" >&2; exit 2; }

rc="$QUOTA_RC"
if [ "$LOW" = 1 ] && [ "$DRY_RUN" != 1 ]; then
  cleanup="$(dirname "$0")/cleanup-hung-processes.sh"
  # AEC_RECLAIM_ACTIVE stops the mutual recursion: cleanup-hung-processes.sh can run this script again
  # (CLEANUP_PRUNE_ON_LOW_DISK=1), so whichever starts first marks the nested call and each runs once
  if [ "$LOW_DISK_CLEANUP" = 1 ] && [ -z "${AEC_RECLAIM_ACTIVE:-}" ] && [ -x "$cleanup" ]; then
    echo "== low disk: running $cleanup"; AEC_RECLAIM_ACTIVE=1 "$cleanup" || { rc=$?; echo "cleanup failed (exit $rc)"; }
  fi
  msg="Free space was ${FREE_BEFORE}G (< ${LOW_DISK_GB}G); now $(free_gb "$ROOT" "$HOME")G after pruning worktrees"
  command -v osascript >/dev/null && osascript -e "display notification \"$msg\" with title \"Low disk space\"" 2>/dev/null
  echo "$msg"
fi
df -h "$ROOT" "$HOME" | tail -n +2 | sort -u # one line when both are on the same volume
exit "$rc"
