#!/bin/bash
# Reclaims disk from linked git worktrees under $PROJECTS_ROOT (default ~/projects), one and two levels deep.
#
# Removes a worktree (and its local branch) when it is clean, holds no ignored .env* that differs
# from the primary checkout's, and either:
#   - merged: its branch has a merged PR and HEAD is exactly the commit GitHub merged, or
#   - pushed: HEAD is the exact tip of a branch a remote advertises right now (ls-remote), no open PR uses the branch name, no process has
#     its cwd inside it, and git has not touched it for PRUNE_IDLE_HOURS (default 24). This covers
#     review/detached worktrees, closed PRs and branches that never got a PR.
# A worktree that holds submodule repos (checked out, or a deinited one's leftover under its private git dir) is MOVED, not
# deleted: mv of the worktree and its git dir into PRUNE_QUARANTINE_DIR (default ~/.aec-prune-quarantine/<date>/<name>-<time>-<pid>/,
# same volume, with a RESTORE.txt). Nothing in it is deleted by this script. Different volume or a failed move keeps the tree.
# Strips node_modules from any remaining worktree idle for STRIP_IDLE_DAYS (default 3) with no
# process inside it; the next install (or an APFS clone from the primary checkout) restores it.
#
# Below LOW_DISK_GB free (default 30) it switches to aggressive thresholds (2h / 1 day) and posts a
# notification on macOS. With LOW_DISK_CLEANUP=1 it also runs cleanup-hung-processes.sh from this
# directory (kills hung processes and prunes Docker, including anonymous volumes), so that is opt-in.
# Works on macOS and Linux. Needs gh to remove worktrees (without it, only node_modules is stripped)
# and lsof or /proc to see busy worktrees (without either, nothing is touched).
# Kept and reported: dirty worktrees, unpushed commits, open-PR branches, busy or recent worktrees.
# A second pass deletes local branches that no worktree holds any more on the merged proof (merged PR, tip == merged head,
# no open PR; never main, master, staging, develop or the default branch).
# Submodules of a scanned checkout are scanned like any repo (their worktrees live under the submodule, e.g.
# .claude/skills/.worktrees); an uninitialised or unlistable submodule is reported, not skipped silently.
# PRUNE_HOLD_FILE=<file>: one entry per line, either the exact real path of a worktree root (absolute) or the name of a
# local branch; a blank line or a line starting with `#` is skipped, and there is no inline reason. A held worktree or
# branch is kept and reported `(held: listed in the hold file)`: a hold bypasses worktree removal, branch deletion AND
# node_modules stripping, also under low-disk pressure. The caller builds the file from whatever knows about live
# dependents (scheduled tasks, watches); this script does not guess.
# A PRUNE_HOLD_FILE that is set but missing or unreadable fails closed: nothing is removed or stripped, exit 2.
# So does a file with a NUL byte or a line that is not exactly a supported entry (a relative path, `$VAR`, `~`, a symlink
# or any other spelling than the real path, a trailing blank or CR, an inline reason, an unknown branch): the message
# names the line. A worktree whose path contains a newline cannot be written as an entry; hold it by branch name.
# DRY_RUN=1 only prints. Idempotent; schedule it hourly with launchd or cron.
set -uo pipefail
# No positional arguments: configuration is by environment variable. Anything else must stop before any cleanup runs
# (a `--help` that fell through used to run a real cleanup).
usage() {
  cat <<'USAGE'
Usage: prune-merged-worktrees.sh [-h|--help]
Takes no other arguments; configure with environment variables:
  PROJECTS_ROOT (default ~/projects)  DRY_RUN=1 (print only)  PRUNE_HOLD_FILE  PRUNE_IDLE_HOURS  STRIP_IDLE_DAYS
  LOW_DISK_GB  LOW_DISK_CLEANUP  PRUNE_REMOTE_TIMEOUT  PRUNE_QUARANTINE_DIR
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
LOW_DISK_GB="${LOW_DISK_GB:-30}"
LOW_DISK_CLEANUP="${LOW_DISK_CLEANUP:-0}"
REMOTE_TIMEOUT="${PRUNE_REMOTE_TIMEOUT:-30}"
# trees holding submodule repos are moved here (same volume), never deleted
QUARANTINE_ROOT="${PRUNE_QUARANTINE_DIR:-$HOME/.aec-prune-quarantine}"
# git status must not rewrite the index: its mtime is how idleness is measured
export GIT_OPTIONAL_LOCKS=0
HAVE_GH=1
command -v gh >/dev/null || { HAVE_GH=0; echo "gh not found in PATH=$PATH: no worktree is removed, idle node_modules are still stripped"; }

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

# Branches of the submodules the scan visits below <repo>: the same walk as scan_submodules (initialised, has a
# checkout, passes is_repo_root, main checkout only), so a hold cannot validate against one the scan rejects.
known_submodule_branches() { # <repo>
  local repo="$1" flag sm entries
  entries="$(submodule_entries "$repo")" || return 0
  while IFS=$'\t' read -r flag sm; do
    [ -n "$sm" ] && [ "$flag" != "-" ] && [ -e "$repo/$sm/.git" ] || continue
    is_repo_root "$repo/$sm" || continue
    [ "$(git -C "$repo/$sm" rev-parse --git-dir 2>/dev/null)" = "$(git -C "$repo/$sm" rev-parse --git-common-dir 2>/dev/null)" ] || continue
    git -C "$repo/$sm" for-each-ref --format='%(refname)' refs/heads 2>/dev/null
    known_submodule_branches "$repo/$sm"
  done <<<"$entries"
}

# Local branch names of every repo the scan below will visit (checkouts under ROOT and their submodules). A failing
# git here lists nothing, so a branch entry then fails validation: the hold is rejected, never ignored.
known_branches() {
  local gitdir repo
  for gitdir in "$ROOT"/*/.git "$ROOT"/*/*/.git; do
    [ -e "$gitdir" ] || continue
    valid_candidate "$gitdir" || continue
    repo="${gitdir%/.git}"
    git -C "$repo" for-each-ref --format='%(refname)' refs/heads 2>/dev/null
    known_submodule_branches "$repo"
  done | sed 's|^refs/heads/||'
}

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


# run_bounded SECONDS cmd...: runs cmd in its own process group and kills the group after SECONDS (exit 124);
# a remote that accepts a connection and never answers would otherwise block every later repo.
# Same shape as run_with_timeout in cleanup-hung-processes.sh (the two scripts stay standalone). No perl: fails closed.
run_bounded() {
  perl -e 'my $s = shift; my $p = fork; die "fork: $!" unless defined $p;
    if (!$p) { setpgrp(0, 0); exec @ARGV; exit 127 }
    setpgrp($p, $p);
    $SIG{ALRM} = sub { kill "-KILL", $p; waitpid $p, 0; exit 124 };
    alarm $s; waitpid $p, 0; exit(($? & 127) ? 128 + ($? & 127) : $? >> 8);' -- "$@"
}

pr_heads() { # repo state -> "branch sha" lines; on failure prints why and returns 1
  local out
  out="$(cd "$1" && gh pr list --state "$2" --limit 1000 --json headRefName,headRefOid \
        -q '.[] | "\(.headRefName) \(.headRefOid)"' 2>&1)" \
    || { echo "skip $1: gh pr list --state $2 failed: $out"; return 1; }
  printf '%s\n' "$out"
}

# Every process cwd, once per run: a worktree with a shell, agent or dev server inside is in use.
CAN_SEE_BUSY=1
if command -v lsof >/dev/null; then
  BUSY_CWDS="$(lsof -a -d cwd -u "$(id -u)" -Fn 2>/dev/null | sed -n 's/^n//p' | sort -u)"
elif [ -d /proc/self ]; then
  BUSY_CWDS="$(for c in /proc/[0-9]*/cwd; do readlink "$c"; done 2>/dev/null | sort -u)"
else
  BUSY_CWDS=""
fi
# this script's own process always has a cwd, so an empty list means collection failed
if [ -z "$BUSY_CWDS" ]; then
  CAN_SEE_BUSY=0; echo "could not list process cwds (lsof or /proc): cannot tell which worktrees are in use, leaving all of them alone"
fi
is_busy() { [ "$CAN_SEE_BUSY" = 1 ] || return 0; awk -v p="$1" '$0==p || index($0, p"/")==1 {f=1; exit} END{exit !f}' <<<"$BUSY_CWDS"; }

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

module_repo_reason() { # gitdir label -> returns 0 with NESTED_WHY set when the module repo may hold work no live remote branch has
  # The proof shared by a checked-out submodule and a leftover one: every ref the repo has must be an ancestor of a
  # branch tip a network remote advertises right now, with nothing else in the repo that removal would delete.
  # Fails closed: refs that cannot be enumerated, no network remote, an unreadable remote or an unfetchable tip all
  # keep the worktree. These checks only decide whether the tree is worth moving at all: the repo can still change
  # while the remote answers, which is why a tree with module repos is moved to quarantine, never deleted.
  # Ancestry is proved on the real graph. info/grafts (honored by git, even with replace objects off) can make an
  # unpushed commit look like an ancestor of a published tip, so a repo that has one is kept. Replace refs need no
  # check of their own: each is a ref whose object no live branch contains.
  local m="$1" label="$2" tips="" remote url out c ok tip refs line errf
  [ ! -e "$m/info/grafts" ] && [ ! -L "$m/info/grafts" ] \
    || { NESTED_WHY="$label has info/grafts, which can fake ancestry"; return 0; }
  while IFS= read -r remote; do
    [ -n "$remote" ] || continue
    out="$(git --git-dir="$m" config --get-all "remote.$remote.url" 2>/dev/null)" || continue
    # a local path proves nothing (it may be the submodule repo itself); only a remote whose every URL is network counts
    url=net
    while IFS= read -r c; do
      case "$c" in file://*) url="" ;; *://*) ;; *) case "${c%%/*}" in *:*) ;; *) url="" ;; esac ;; esac
    done <<<"$out"
    [ -n "$url" ] || continue
    out="$(GIT_TERMINAL_PROMPT=0 run_bounded "$REMOTE_TIMEOUT" git --git-dir="$m" ls-remote --heads -- "$remote" </dev/null 2>/dev/null)" \
      || { NESTED_WHY="could not read live refs of $label's remote $remote"; return 0; }
    out="$(cut -f1 <<<"$out" | tr '\n' ' ')"
    tips="$tips $out"
    # an advertised tip this repo has not fetched yet must still be able to prove ancestry: fetch it by id (objects
    # only, no ref written; a pattern refspec cannot be fetched without a destination ref)
    out="$(for tip in $out; do git --git-dir="$m" cat-file -e "$tip^{commit}" 2>/dev/null || printf '%s ' "$tip"; done)"
    # shellcheck disable=SC2086 # one argument per missing tip id
    [ -z "$out" ] || GIT_TERMINAL_PROMPT=0 run_bounded "$REMOTE_TIMEOUT" git --git-dir="$m" fetch -q --no-write-fetch-head \
      -- "$remote" $out </dev/null >/dev/null 2>&1 \
      || { NESTED_WHY="could not fetch the live branches of $label's remote $remote"; return 0; }
  done < <(git --git-dir="$m" remote)
  # a symlinked registry is not searched by find, and a linked checkout's HEAD and changes live outside this repo
  if [ -e "$m/worktrees" ] || [ -L "$m/worktrees" ]; then
    out="$(ls -A "$m/worktrees" 2>/dev/null)" && [ ! -L "$m/worktrees" ] && [ -z "$out" ] \
      || { NESTED_WHY="$label has other worktrees (or they could not be listed)"; return 0; }
  fi
  ! git --git-dir="$m" rev-parse -q --verify refs/stash >/dev/null 2>&1 || { NESTED_WHY="$label has a stash"; return 0; }
  # `submodule deinit -f` leaves the module's own index behind: staged blobs there exist nowhere else
  git --git-dir="$m" diff-index --cached --quiet HEAD -- >/dev/null 2>&1 \
    || { NESTED_WHY="$label has staged changes in its index (or the index could not be read)"; return 0; }
  # A repo git cannot read lists nothing, and git warns on stderr yet exits 0 when one ref is unreadable: either would
  # pass with a ref unchecked, so any stderr output or an empty result keeps the tree.
  errf="$(mktemp)" || { NESTED_WHY="$label's refs could not be checked (no temp file)"; return 0; }
  if refs="$(git --git-dir="$m" rev-parse HEAD 2>>"$errf")" && [ -n "$refs" ] \
    && out="$(git --git-dir="$m" for-each-ref --format='%(refname) %(objectname)' 2>>"$errf")" && [ ! -s "$errf" ]; then :
  else rm -f "$errf"; NESTED_WHY="$label has no readable refs"; return 0; fi
  rm -f "$errf"
  while IFS= read -r line; do
    case "$line" in refs/remotes/*|"") ;; *) refs="$refs"$'\n'"${line#* }" ;; esac
  done <<<"$out"
  while IFS= read -r c; do
    ok=0
    for tip in $tips; do
      # a tip whose object is not here cannot prove anything; another tip may
      git --git-dir="$m" merge-base --is-ancestor "$c" "$tip" 2>/dev/null && { ok=1; break; }
    done
    # a ref that is not a commit (a tag of a tree, a notes commit) is never an ancestor of a tip, so it keeps the tree
    [ "$ok" = 1 ] || { NESTED_WHY="$label has a commit no live remote branch contains (may be unpushed)"; return 0; }
  done <<<"$refs"
  return 1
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
# Every module repo under modules/ (a dir holding config, HEAD and objects/) that is not one of the checked checkouts
# (`submodule deinit` and `git rm` leave the repo and its local branches there) gets the same live-remote proof, in
# module_repo_reason. Commits reachable only from refs/remotes/* or a reflog are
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
    ! module_repo_reason "$m" "submodule $rel" || return 0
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
      # a deinited or removed submodule leaves its repo here with no checkout: it gets the same proof as a checked one
      if [ -z "$m" ] || ! grep -qxF -- "$m" <<<"$seen"; then
        [ -n "$m" ] || { NESTED_WHY="submodule repo $rel could not be resolved"; return 0; }
        ! module_repo_reason "$m" "submodule repo $rel" || return 0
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

# show-ref --exists: 0 = present, 2 = missing, 1 = lookup error. Only a missing ref proves the branch is gone.
ref_rc() { git -C "$1" show-ref --exists "$2" >/dev/null 2>&1; echo "$?"; }
# report_branch_delete <repo> <branch>: call after delete_branch succeeded
report_branch_delete() {
  case "$(ref_rc "$1" "refs/heads/$2")" in
    2) echo "removed branch $2  ($1)" ;;
    0) echo "keep    branch $2  (still exists after the delete: recreated or not deleted)" ;;
    *) echo "keep    branch $2  (the delete succeeded but the ref lookup failed, so its state is unverified)" ;;
  esac
}

# delete_branch <repo> <branch> <expected sha>: compare-and-delete. `update-ref -d <ref> <old>` fails when the tip is not
# <old> (a commit landed after the proof), and a branch another worktree has checked out is refused as `branch -D` would.
delete_branch() {
  local held
  held="$(git -C "$1" worktree list --porcelain 2>/dev/null)" || return 1
  ! grep -qxF "branch refs/heads/$2" <<<"$held" || return 1
  git -C "$1" update-ref -d "refs/heads/$2" "$3" >/dev/null 2>&1
}

dev_of() { stat -c %d "$1" 2>/dev/null || stat -f %d "$1" 2>/dev/null; }

# quarantine_worktree <repo> <worktree> -> moves the worktree and its private git dir (which holds its submodule repos,
# their stashes, branches and index) into $QUARANTINE_ROOT/<date>/<name>-<time>-<pid>/{tree,gitdir} with mv on one
# volume (a rename: atomic, nothing copied or deleted), and prints the destination. Nothing the script does here can
# lose data, so a repo that changes after the checks still ends up whole in quarantine. Any failure keeps the tree.
quarantine_worktree() {
  local gd rgd dest d1 d2 d3
  gd="$(git -C "$2" rev-parse --absolute-git-dir 2>/dev/null)" && gd="$(physical "$gd")" && [ -n "$gd" ] || return 1
  rgd="$(git -C "$1" rev-parse --absolute-git-dir 2>/dev/null)" && rgd="$(physical "$rgd")" && [ -n "$rgd" ] || return 1
  # the git dir must be this repo's own registration of the worktree, not a clone or another repo's
  [ "${gd%/*}" = "$rgd/worktrees" ] || return 1
  dest="$QUARANTINE_ROOT/$(date +%F)/${2##*/}-$(date +%s)-$$"
  mkdir -p -- "$dest" || return 1
  d1="$(dev_of "$2")" && d2="$(dev_of "$gd")" && d3="$(dev_of "$dest")" && [ -n "$d1" ] && [ "$d1" = "$d3" ] && [ "$d2" = "$d3" ] \
    || { rmdir -- "$dest" 2>/dev/null; return 1; }
  printf 'worktree: %s\ngitdir: %s\nrestore: mv gitdir to the gitdir path, mv tree to the worktree path\n' "$2" "$gd" >"$dest/RESTORE.txt" \
    || { rmdir -- "$dest" 2>/dev/null; return 1; }
  mv -- "$2" "$dest/tree" || return 1
  if ! mv -- "$gd" "$dest/gitdir"; then
    mv -- "$dest/tree" "$2" || echo "FAILED  $2  (moved to $dest/tree but its git dir would not move and the tree could not be put back; see $dest/RESTORE.txt)" >&2
    return 1
  fi
  printf '%s\n' "$dest"
}

remove_worktree() { # repo path branch reason [--force: tree holds submodule repos, so quarantine it] [proven head]
  local kb mb dest; kb="$(du -sk "$2" 2>/dev/null | head -n1 | cut -f1)"; mb=$(( ${kb:-0} / 1024 ))
  if [ "$DRY_RUN" = 1 ]; then echo "would   $2  ($3, $4, ${mb}M${5:+, to quarantine})"; return; fi
  # the parent branch must still sit on the proven head (the remote round trips were slow); the compare-and-delete
  # below enforces it again at the delete itself
  if [ -n "${6:-}" ] && [ -n "$3" ]; then
    [ "$(git -C "$1" rev-parse -q --verify "refs/heads/$3" 2>/dev/null)" = "$6" ] \
      || { echo "keep    $2  ($3: the branch moved off the proven head while it was being checked)"; return; }
  fi
  if [ -n "${5:-}" ]; then
    # a tree with submodule repos is moved, never deleted: their stashes, index and unpushed refs live in its git dir
    if ! dest="$(quarantine_worktree "$1" "$2")"; then
      echo "keep    $2  ($3: could not move it to quarantine $QUARANTINE_ROOT (different volume, or a move failed))"; return
    fi
    echo "quarantined $2  ($3, $4, ${mb}M) -> $dest"
  elif git -C "$1" worktree remove "$2"; then
    echo "removed $2  ($3, $4, ${mb}M)"
  else
    echo "FAILED  $2  ($3)"; return
  fi
  [ -n "$3" ] || return 0
  if [ -n "${6:-}" ] && delete_branch "$1" "$3" "$6"; then
    report_branch_delete "$1" "$3"
  else
    echo "keep    branch $3  (not deleted: it moved off the proven head, another worktree holds it, or git refused)"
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
  # a repo with one checkout and one branch has nothing to prune; skip it without calling gh
  [ "$(git -C "$repo" worktree list | wc -l)" -gt 1 ] \
    || [ "$(git -C "$repo" for-each-ref --format=x refs/heads | wc -l)" -gt 1 ] || return 0
  # without PR state nothing is removed from this repo, but idle node_modules are still stripped
  can_remove="$HAVE_GH"; merged=""; open=""
  if [ "$HAVE_GH" = 1 ]; then
    merged="$(pr_heads "$repo" merged)" || can_remove=0
    open="$(pr_heads "$repo" open)" || can_remove=0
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
        if is_busy "$path"; then echo "keep    $path  ($label: a process is running inside it)"; continue; fi
        idle="$(idle_hours "$path")"
        removed=0
        # every path below that leaves the worktree in place says why (keepwhy), so no worktree is skipped silently
        keepwhy=""
        if [ "$can_remove" != 1 ]; then
          keepwhy="no PR state (gh missing or gh pr list failed for this repo)"
        elif ! tree_clean "$path"; then
          keepwhy="uncommitted changes or untracked files (or git status failed)"
        else
          head="$(git -C "$path" rev-parse HEAD)"
          sha=""; [ -n "$branch" ] && sha="$(awk -v b="$branch" '$1==b{print $2; exit}' <<<"$merged")"
          has_open=0; [ -n "$branch" ] && awk -v b="$branch" '$1==b{f=1} END{exit !f}' <<<"$open" && has_open=1
          reason=""
          if [ "$has_open" = 1 ]; then
            keepwhy="an open PR uses the branch name"
          elif [ -n "$sha" ] && [ "$head" = "$sha" ]; then
            reason="merged"
          elif [ "$idle" -ge "$PRUNE_IDLE_HOURS" ] && grep -qxF -- "$head" <<<"$live_heads"; then
            reason="pushed, idle ${idle}h"
          elif [ -n "$sha" ]; then
            keepwhy="HEAD is not the commit GitHub merged (may hold unpushed commits)"
          elif grep -qxF -- "$head" <<<"$live_heads"; then
            keepwhy="pushed but idle only ${idle}h (threshold ${PRUNE_IDLE_HOURS}h)"
          else
            keepwhy="no merged PR and HEAD is not the tip of a live remote branch"
          fi
          if [ -n "$reason" ]; then
            if why="$(env_data_reason "$path" "$repo")"; then
              echo "keep    $path  ($label: $why)"
            elif nested_checkout_reason "$path"; then
              echo "keep    $path  ($label: $NESTED_WHY)"
            else
              remove_worktree "$repo" "$path" "$branch" "$reason" "$NESTED_FORCE" "$head"; removed=1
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
  # the default branch comes from GitHub, not from the optional local origin/HEAD (absent or stale in many clones);
  # when it cannot be established this pass fails closed and deletes nothing
  default_branch="$(cd "$repo" && gh repo view --json defaultBranchRef -q .defaultBranchRef.name 2>/dev/null)"
  if [ -z "$default_branch" ]; then
    echo "skip    branches in $repo: could not determine the default branch"; return 0
  fi
  checked_out="$(git -C "$repo" worktree list --porcelain | sed -n 's|^branch refs/heads/||p')"
  git -C "$repo" for-each-ref --format='%(refname:short) %(objectname)' refs/heads \
    | while read -r branch tip; do
        grep -qxF -- "$branch" <<<"$checked_out" && continue
        # promotion PRs (staging -> main) are merged PRs whose head is a long-lived branch: never delete those
        case "$branch" in main|master|staging|develop|"$default_branch") continue ;; esac
        if why="$(held_reason "" "$branch")"; then echo "keep    branch $branch  (held: $why)"; continue; fi
        sha="$(awk -v b="$branch" '$1==b{print $2; exit}' <<<"$merged")"
        [ -n "$sha" ] || continue
        if awk -v b="$branch" '$1==b{f=1} END{exit !f}' <<<"$open"; then
          echo "keep    branch $branch  (name reused by an open PR)"; continue
        fi
        if [ "$tip" != "$sha" ]; then
          echo "keep    branch $branch  (tip is not the merged commit, may hold unpushed commits)"; continue
        fi
        if [ "$DRY_RUN" = 1 ]; then echo "would   branch $branch  ($repo)"; continue; fi
        # compare-and-delete: fails when the tip moved since $tip was read, and refuses a checked-out branch
        if ! delete_branch "$repo" "$branch" "$tip"; then
          echo "keep    branch $branch  (tip changed since it was checked, or a worktree holds it)"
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

rc=0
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
