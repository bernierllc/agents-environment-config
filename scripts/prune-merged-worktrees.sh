#!/bin/bash
# Reclaims disk from linked git worktrees under $PROJECTS_ROOT (default ~/projects), one and two levels deep.
#
# Removes a worktree (and its local branch) when it is clean, holds no ignored .env* that differs
# from the primary checkout's, and either:
#   - merged: its branch has a merged PR and HEAD is exactly the commit GitHub merged, or
#   - pushed: HEAD is the exact tip of a branch a remote advertises right now (ls-remote), no open PR uses the branch name, no process has
#     its cwd inside it, and git has not touched it for PRUNE_IDLE_HOURS (default 24). This covers
#     review/detached worktrees, closed PRs and branches that never got a PR.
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
# PRUNE_HOLD_FILE=<file>: one worktree path (absolute) or branch name per line, `#` starts a comment (a trailing
# `  # reason` is shown in the report). A held worktree or branch is kept and reported `(held: <reason>)`: a hold
# bypasses worktree removal, branch deletion AND node_modules stripping, also under low-disk pressure. The caller
# builds the file from whatever knows about live dependents (scheduled tasks, watches); this script does not guess.
# A PRUNE_HOLD_FILE that is set but missing or unreadable fails closed: nothing is removed or stripped, exit 2.
# So does a hold-file line that resolves to nothing: only an absolute path to an existing directory or the name of an
# existing local branch is accepted, read literally (no `$VAR`, `~` or relative path), and the message names the line.
# DRY_RUN=1 only prints. Idempotent; schedule it hourly with launchd or cron.
set -uo pipefail
ROOT="${PROJECTS_ROOT:-$HOME/projects}"
DRY_RUN="${DRY_RUN:-0}"
PRUNE_IDLE_HOURS="${PRUNE_IDLE_HOURS:-24}"
STRIP_IDLE_DAYS="${STRIP_IDLE_DAYS:-3}"
LOW_DISK_GB="${LOW_DISK_GB:-30}"
LOW_DISK_CLEANUP="${LOW_DISK_CLEANUP:-0}"
REMOTE_TIMEOUT="${PRUNE_REMOTE_TIMEOUT:-30}"
# git status must not rewrite the index: its mtime is how idleness is measured
export GIT_OPTIONAL_LOCKS=0
HAVE_GH=1
command -v gh >/dev/null || { HAVE_GH=0; echo "gh not found in PATH=$PATH: no worktree is removed, idle node_modules are still stripped"; }

free_gb() { df -Pk "$HOME" | awk 'NR==2 {print int($4/1048576)}'; }
FREE_BEFORE="$(free_gb)"
LOW=0
if [ "$FREE_BEFORE" -lt "$LOW_DISK_GB" ]; then
  LOW=1; PRUNE_IDLE_HOURS=2; STRIP_IDLE_DAYS=1
fi
echo "== $(date '+%F %T') prune-merged-worktrees (DRY_RUN=$DRY_RUN, ROOT=$ROOT, free=${FREE_BEFORE}G, low_disk=$LOW, idle=${PRUNE_IDLE_HOURS}h, strip=${STRIP_IDLE_DAYS}d)"

# Holds: three lines per candidate from the parser (four once validate_holds adds the entry's real path): the hold-file line number, the entry, then its reason (a path may hold any byte
# but newline, so no in-line separator is safe). A hold file that was asked for and cannot be read must not read as "no holds":
# the caller meant something to survive, so nothing runs (exit 2) rather than guess.
HOLD_ENTRIES=""
if [ -n "${PRUNE_HOLD_FILE:-}" ]; then
  # Each step is in the condition: a failed read or parse must reach the else branch, never leave an empty list.
  # Where an entry ends is ambiguous: a path may contain " #" or end in blanks, and blanks before an inline
  # "# reason" cannot be told apart from the entry's own. So the parser guesses nothing: the whole line is a
  # candidate, and so is every split at a blank-then-"#", each with every prefix of its trailing blank run. The
  # extra candidates can only hold more, never less. A trailing CR is the same: a CRLF file's line ending or the
  # last byte of a directory name, so the raw and the CR-stripped line are both walked.
  if [ -f "$PRUNE_HOLD_FILE" ] && [ -r "$PRUNE_HOLD_FILE" ] && hold_raw="$(cat -- "$PRUNE_HOLD_FILE" 2>/dev/null)" \
    && HOLD_ENTRIES="$(awk 'function emit(e, reason,   base, tail, j) {
          base = e; sub(/[ \t]+$/, "", base); if (base == "") return
          tail = substr(e, length(base) + 1)
          for (j = 0; j <= length(tail); j++) print NR "\n" base substr(tail, 1, j) "\n" reason }
        function walk(line,   rest, off, pos, reason) {
          emit(line, "")
          rest = line; off = 0
          while (match(rest, /[ \t]#/)) {
            pos = off + RSTART
            reason = substr(line, pos + 1); sub(/^#[ \t]*/, "", reason)
            emit(substr(line, 1, pos - 1), reason)
            off = pos; rest = substr(line, off + 1)
          } }
        { line = $0; sub(/^[ \t]+/, "", line)
        crlf = line; sub(/\r$/, "", crlf)
        if (crlf == "" || crlf ~ /^#/) next
        walk(line)
        if (crlf != line) walk(crlf) }' <<<"$hold_raw")"; then
    :
  else
    echo "hold file $PRUNE_HOLD_FILE is missing or unreadable: removing and stripping nothing"
    exit 2
  fi
fi

physical() { (cd -P "$1" 2>/dev/null && pwd -P); }
# A real path may hold a newline (a symlink to such a directory), which would break the line-per-field hold records: stored paths are escaped.
escape_nl() { local s="$1"; s="${s//\\/\\\\}"; printf '%s' "${s//$'\n'/\\n}"; }

# held_reason PATH BRANCH: prints why and returns 0 when the hold file names this worktree path or its branch.
held_reason() {
  [ -n "$HOLD_ENTRIES" ] || return 1
  local path="$1" branch="$2" phys entry reason ephys hit
  phys="$(escape_nl "$(physical "$path")")"
  while IFS= read -r _; do
    IFS= read -r entry
    IFS= read -r reason || reason=""
    IFS= read -r ephys || ephys="" # the entry's real path, resolved once by validate_holds before anything was removed
    [ -n "$entry" ] || continue
    hit=0
    if [ -n "$branch" ] && [ "$entry" = "$branch" ]; then hit=1
    elif [ "$entry" = "$path" ]; then hit=1
    elif [ -n "$ephys" ] && [ -n "$phys" ]; then # absolute entry: compare real paths, so a symlinked root still matches
      [ "$ephys" = "$phys" ] && hit=1
    fi
    [ "$hit" = 1 ] || continue
    echo "${reason:-listed in the hold file}"; return 0
  done <<<"$HOLD_ENTRIES"
  return 1
}

# Local branch names of every repo the scan below will visit (checkouts under ROOT and their submodules). A failing
# git here lists nothing, so a branch entry then fails validation: the hold is rejected, never ignored.
known_branches() {
  local gitdir repo
  for gitdir in "$ROOT"/*/.git "$ROOT"/*/*/.git; do
    [ -e "$gitdir" ] || continue
    repo="${gitdir%/.git}"
    git -C "$repo" for-each-ref --format='%(refname)' refs/heads 2>/dev/null
    git -C "$repo" submodule foreach --quiet --recursive "git for-each-ref --format='%(refname)' refs/heads" 2>/dev/null
  done | sed 's|^refs/heads/||'
}

# A hold that cannot be matched must not read as "not held": the caller meant something to survive. So every hold-file
# line has to name something this script can resolve, or the run stops (exit 2) before any removal or strip.
# Supported forms, taken literally (no variable, tilde or command expansion, no relative path):
#   - an absolute path that resolves (symlinks followed) to the root of a git worktree;
#   - the name of a local branch that exists in a repo the scan visits.
# A line passes when any of its candidates (see the parser above) resolves.
validate_holds() {
  [ -n "$HOLD_ENTRIES" ] || return 0
  local n e r p top known all="" ok="" bad=0 resolved=""
  known="$(known_branches)"
  while IFS= read -r n; do
    IFS= read -r e; IFS= read -r r || r=""
    case " $all " in *" $n "*) ;; *) all="$all $n" ;; esac
    p=""
    [ -n "$e" ] && [ "${e#/}" != "$e" ] && p="$(physical "$e")"
    # An existing directory that is not a worktree root (a mistyped path, a parent folder) can never match a worktree, so it is no hold.
    if [ -n "$p" ]; then
      top="$(git -C "$p" rev-parse --show-toplevel 2>/dev/null)"
      { [ -n "$top" ] && [ "$(physical "$top")" = "$p" ]; } || p=""
    fi
    # Keep the real path now: an entry reached through a symlink inside a worktree this run removes would resolve to
    # nothing later and the worktree it named would read as unheld.
    resolved="$resolved$n"$'\n'"$e"$'\n'"$r"$'\n'"$(escape_nl "$p")"$'\n'
    case " $ok " in *" $n "*) continue ;; esac
    if [ -n "$e" ] && { [ -n "$p" ] || grep -qxF -- "$e" <<<"$known"; }; then
      ok="$ok $n"
    fi
  done <<<"$HOLD_ENTRIES"
  for n in $all; do
    case " $ok " in *" $n "*) continue ;; esac
    echo "hold file $PRUNE_HOLD_FILE line $n: cannot resolve \"$(sed -n "${n}p" <<<"$hold_raw")\" to an existing absolute worktree path or a local branch: removing and stripping nothing" >&2
    bad=1
  done
  [ "$bad" = 0 ] || exit 2
  HOLD_ENTRIES="$resolved"
}
validate_holds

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

# Another worktree, clone or submodule inside this one: `git worktree remove` deletes ignored
# content, which would take that nested checkout and its uncommitted work with it.
holds_nested_checkout() {
  # node_modules is searched too: a git dependency or linked checkout there can hold uncommitted work
  find "$1" -mindepth 2 -name .git -print -quit 2>/dev/null | grep -q .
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

remove_worktree() { # repo path branch reason
  local kb mb; kb="$(du -sk "$2" 2>/dev/null | head -n1 | cut -f1)"; mb=$(( ${kb:-0} / 1024 ))
  if [ "$DRY_RUN" = 1 ]; then echo "would   $2  ($3, $4, ${mb}M)"; return; fi
  if git -C "$1" worktree remove "$2"; then
    [ -n "$3" ] && git -C "$1" branch -D "$3" >/dev/null 2>&1
    echo "removed $2  ($3, $4, ${mb}M)"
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
  git -C "$repo" rev-parse --git-dir >/dev/null 2>&1 || { echo "skip $repo: .git is not a valid repository"; return 0; }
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
        if [ "$can_remove" = 1 ] && tree_clean "$path"; then
          head="$(git -C "$path" rev-parse HEAD)"
          sha=""; [ -n "$branch" ] && sha="$(awk -v b="$branch" '$1==b{print $2; exit}' <<<"$merged")"
          has_open=0; [ -n "$branch" ] && awk -v b="$branch" '$1==b{f=1} END{exit !f}' <<<"$open" && has_open=1
          reason=""
          if [ "$has_open" = 1 ]; then
            :
          elif [ -n "$sha" ] && [ "$head" = "$sha" ]; then
            reason="merged"
          elif [ "$idle" -ge "$PRUNE_IDLE_HOURS" ] && grep -qxF -- "$head" <<<"$live_heads"; then
            reason="pushed, idle ${idle}h"
          fi
          if [ -n "$reason" ]; then
            if why="$(env_data_reason "$path" "$repo")"; then
              echo "keep    $path  ($label: $why)"
            elif holds_nested_checkout "$path"; then
              echo "keep    $path  ($label: holds a nested worktree, clone or submodule)"
            else
              remove_worktree "$repo" "$path" "$branch" "$reason"; removed=1
            fi
          fi
        fi
        [ "$removed" = 1 ] && continue
        if [ "$idle" -ge $(( STRIP_IDLE_DAYS * 24 )) ]; then
          strip_node_modules "$path" "$label, idle ${idle}h"
        fi
      done
  git -C "$repo" worktree prune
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
        # re-read the tip: the snapshot above can be stale. `branch -D` stays the deleter because git owns
        # checkout protection there. shortcut: a commit landing in the instant between this check and the
        # delete is not caught (git has no compare-and-delete that also protects checked-out branches).
        if [ "$(git -C "$repo" rev-parse --verify -q "refs/heads/$branch")" != "$tip" ]; then
          echo "keep    branch $branch  (tip changed since it was checked)"; continue
        fi
        if git -C "$repo" branch -D "$branch" >/dev/null 2>&1; then
          echo "removed branch $branch  ($repo)"
        else
          echo "keep    branch $branch  (git refused to delete it, e.g. a worktree holds it)"
        fi
      done
}

# Submodules of a scanned checkout are repos too: their linked worktrees (e.g. .claude/skills/.worktrees) get the
# same merged proof, clean-tree and hold checks. Only the main checkout is walked: a linked worktree's own
# submodule checkouts are nested checkouts, which the worktree pass already keeps.
scan_submodules() {
  local repo="$1" status flag sm
  status="$(git -C "$repo" submodule status 2>&1)" \
    || { echo "skip    submodules of $repo: git submodule status failed: $status"; return 0; }
  while IFS=$'\t' read -r flag sm; do
    [ -n "$sm" ] || continue
    if [ "$flag" = "-" ]; then
      echo "skip    $repo/$sm: submodule is not initialised, its worktrees cannot be scanned"; continue
    fi
    if [ ! -e "$repo/$sm/.git" ]; then
      echo "skip    $repo/$sm: submodule has no checkout, its worktrees cannot be scanned"; continue
    fi
    scan_repo "$repo/$sm"
  done < <(awk '{ flag = substr($0, 1, 1); rest = substr($0, 2); sub(/^[0-9a-f]+ /, "", rest); sub(/ \([^)]*\)$/, "", rest)
                  if (rest != "") print flag "\t" rest }' <<<"$status")
}

for gitdir in "$ROOT"/*/.git "$ROOT"/*/*/.git; do
  [ -e "$gitdir" ] || continue
  scan_repo "${gitdir%/.git}"
done

rc=0
if [ "$LOW" = 1 ] && [ "$DRY_RUN" != 1 ]; then
  cleanup="$(dirname "$0")/cleanup-hung-processes.sh"
  # AEC_RECLAIM_ACTIVE stops the mutual recursion: cleanup-hung-processes.sh can run this script again
  # (CLEANUP_PRUNE_ON_LOW_DISK=1), so whichever starts first marks the nested call and each runs once
  if [ "$LOW_DISK_CLEANUP" = 1 ] && [ -z "${AEC_RECLAIM_ACTIVE:-}" ] && [ -x "$cleanup" ]; then
    echo "== low disk: running $cleanup"; AEC_RECLAIM_ACTIVE=1 "$cleanup" || { rc=$?; echo "cleanup failed (exit $rc)"; }
  fi
  msg="Free space was ${FREE_BEFORE}G (< ${LOW_DISK_GB}G); now $(free_gb)G after pruning worktrees"
  command -v osascript >/dev/null && osascript -e "display notification \"$msg\" with title \"Low disk space\"" 2>/dev/null
  echo "$msg"
fi
df -h "$HOME" | tail -1
exit "$rc"
