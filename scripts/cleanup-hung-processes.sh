#!/bin/bash
# Cleanup hung processes and Docker resources.
# Only kills actually hung/unresponsive processes, not active ones.
# Safe to run from Raycast or CLI.
# Exit codes: 0 ok; 1 a Colima restart failed or a setting such as CLEANUP_TMP_DAYS is invalid; 3 free space is still under
# CLEANUP_MIN_FREE_PERCENT (default 15) after cleanup. See low_disk_check.


# Run a command with timeout (macOS doesn't have GNU timeout)
# Usage: run_with_timeout SECONDS command [args...]
# The command runs in its own process group and the whole group is killed on
# expiry: killing only the leader leaves children (brew's ruby, pnpm workers)
# holding stdout open, so a `$(...)` caller would still wait for EOF forever.
# Exit status: the command's, or 124 on timeout (same as GNU timeout).
run_with_timeout() {
    local seconds="$1"
    shift
    perl -e '
        my $seconds = shift @ARGV;
        my $pid = fork;
        die "fork: $!" unless defined $pid;
        if ($pid == 0) { setpgrp(0, 0); exec @ARGV; exit 127 }
        setpgrp($pid, $pid);  # also from the parent: closes the race with an early signal
        my $kill_group = sub {
            kill "-TERM", $pid; sleep 2; kill "-KILL", $pid; waitpid $pid, 0;
        };
        $SIG{ALRM} = sub { $kill_group->(); exit 124 };
        # Ctrl-C: kill the group, then die of the same signal so the calling
        # shell sees an interrupt and aborts instead of running the next step.
        $SIG{INT} = $SIG{TERM} = sub {
            my $sig = shift; $kill_group->(); $SIG{$sig} = "DEFAULT"; kill $sig, $$;
        };
        alarm $seconds;
        waitpid $pid, 0;
        exit(($? & 127) ? 128 + ($? & 127) : $? >> 8);
    ' -- "$seconds" "$@"
}

# Clean a package-manager cache without letting it hang the script.
# Usage: clean_pm_cache SECONDS label command [args...]
# - stdin from /dev/null: Corepack shims (node's bundled yarn/pnpm) prompt
#   "Do you want to continue? [Y/n]" on a TTY stdin when the tool isn't
#   downloaded yet; with stderr piped the prompt is invisible and blocks forever.
# - COREPACK_ENABLE_NETWORK=0: a missing tool fails fast instead of being
#   downloaded by a cleanup script.
# - run_with_timeout: same guard the Docker steps already have.
# - cd "$HOME": these caches are global, but the tools still read the caller's
#   project config, and a project .npmrc with an unset ${NPM_TOKEN} makes
#   `yarn cache clean` fail when the script runs from that repo.
clean_pm_cache() {
    local seconds="$1" label="$2"
    shift 2
    echo "  $label..."
    local out
    if out=$(cd "$HOME" && COREPACK_ENABLE_NETWORK=0 run_with_timeout "$seconds" "$@" </dev/null 2>&1); then
        echo "    $(tail -n1 <<<"$out")"
    else
        echo "    ($label failed or timed out: $(tail -n1 <<<"$out"))"
    fi
}

# Check if process has been running longer than N minutes based on ps etime
# etime formats: MM:SS, HH:MM:SS, D-HH:MM:SS
# Returns 0 (true) if old enough, 1 (false) otherwise
is_process_older_than_minutes() {
    local pid="$1"
    local min_minutes="$2"
    local etime
    etime=$(ps -o etime= -p "$pid" 2>/dev/null | tr -d ' ')
    [ -z "$etime" ] && return 1

    # Has days (e.g. 1-02:30:00) -> definitely old
    [[ "$etime" =~ ^[0-9]+- ]] && return 0

    # HH:MM:SS format - parse hours
    if [[ "$etime" =~ ^([0-9]+):([0-9]{2}):([0-9]{2})$ ]]; then
        local hours="${BASH_REMATCH[1]}"
        local mins="${BASH_REMATCH[2]}"
        local total_mins=$((10#$hours * 60 + 10#$mins))
        [ "$total_mins" -ge "$min_minutes" ] && return 0
        return 1
    fi

    # MM:SS format
    if [[ "$etime" =~ ^([0-9]+):([0-9]{2})$ ]]; then
        local mins="${BASH_REMATCH[1]}"
        [ "$mins" -ge "$min_minutes" ] && return 0
    fi

    return 1
}

# The daemon socket of the default Colima profile, the only one this script
# starts, stops and recycles.
COLIMA_DOCKER_HOST="unix://$HOME/.colima/default/docker.sock"

# Endpoint the Docker CLI will talk to. Precedence per `docker --help`:
# DOCKER_CONTEXT, then DOCKER_HOST, then the current context.
active_docker_endpoint() {
    if [ -n "${DOCKER_CONTEXT:-}" ]; then
        run_with_timeout 10 docker context inspect "$DOCKER_CONTEXT" --format '{{.Endpoints.docker.Host}}' 2>/dev/null
    elif [ -n "${DOCKER_HOST:-}" ]; then
        echo "$DOCKER_HOST"
    else
        run_with_timeout 10 docker context inspect --format '{{.Endpoints.docker.Host}}' 2>/dev/null
    fi
}

# Which Docker runtime backs the CLI: "colima" (VM running and the CLI targets
# its socket), "desktop" (another daemon answers) or "none". `colima status`
# alone is not enough: with another daemon in use, the CLI would not talk to Colima.
detect_docker_runtime() {
    if command -v colima >/dev/null 2>&1 && colima status >/dev/null 2>&1 \
        && [ "$(active_docker_endpoint)" = "$COLIMA_DOCKER_HOST" ]; then
        echo colima
    elif run_with_timeout 10 docker info >/dev/null 2>&1; then
        echo desktop
    else
        echo none
    fi
}

# Poll until the Docker daemon answers. Usage: wait_for_docker SECONDS
# The deadline is wall-clock: a hung `docker info` can take most of the timeout.
wait_for_docker() {
    local deadline=$((SECONDS + $1))
    until run_with_timeout 10 docker info >/dev/null 2>&1; do
        [ "$SECONDS" -ge "$deadline" ] && return 1
        sleep 2
    done
}

# Free space on the volume holding $HOME, in KiB.
free_kb() {
    df -Pk "$HOME" | awk 'NR==2 {print $4}'
}

# Free space on the volume holding $HOME, as a whole percent of used + free.
# Fails (prints nothing) when df fails or its row is not usable numbers, so a
# broken measurement is never read as a number.
free_percent() {
    local out
    out=$(df -Pk "$HOME") || return 1
    printf '%s\n' "$out" | awk 'NR==2 && $3 ~ /^[0-9]+$/ && $4 ~ /^[0-9]+$/ && $3 + $4 > 0 {print int($4 * 100 / ($3 + $4)); ok=1} END {exit !ok}'
}

# Fails loudly (banner on stderr, return 1) when free space is under
# CLEANUP_MIN_FREE_PERCENT (default 15). A full disk stops apps from writing
# their own state, so a scheduled run must say so instead of ending quietly.
# CLEANUP_PRUNE_ON_LOW_DISK=1 first runs the sibling prune-merged-worktrees.sh
# (override the path with CLEANUP_PRUNE_SCRIPT); off by default because that
# script removes worktrees and each user opts in to that themselves.
low_disk_check() {
    local min="${CLEANUP_MIN_FREE_PERCENT:-15}" pct
    local prune="${CLEANUP_PRUNE_SCRIPT:-$(dirname "${BASH_SOURCE[0]}")/prune-merged-worktrees.sh}"
    case "$min" in
        ''|*[!0-9]*|????*) echo "LOW DISK check failed: CLEANUP_MIN_FREE_PERCENT must be a whole number from 0 to 100 (got '$min')." >&2; return 1 ;;
    esac
    [ "$((10#$min))" -le 100 ] || { echo "LOW DISK check failed: CLEANUP_MIN_FREE_PERCENT must be a whole number from 0 to 100 (got '$min')." >&2; return 1; }
    min=$((10#$min))
    pct=$(free_percent) || { echo "LOW DISK check failed: could not read free space on the volume holding $HOME." >&2; return 1; }
    [ "$pct" -ge "$min" ] && return 0
    # AEC_RECLAIM_ACTIVE: prune-merged-worktrees.sh can run this script (LOW_DISK_CLEANUP=1), so whichever
    # starts first marks the nested call; a nested call skips the prune and each script runs once
    if [ "${CLEANUP_PRUNE_ON_LOW_DISK:-0}" = 1 ] && [ -z "${AEC_RECLAIM_ACTIVE:-}" ]; then
        if [ -x "$prune" ]; then
            echo "  Free space is ${pct}%, under ${min}%: running $prune"
            AEC_RECLAIM_ACTIVE=1 "$prune" || echo "  (prune exited non-zero: $prune)"
            pct=$(free_percent) || { echo "LOW DISK check failed: could not re-read free space after the prune." >&2; return 1; }
            [ "$pct" -ge "$min" ] && return 0
        else
            # A symlinked invocation looks for the sibling next to the link, so name the fix.
            echo "  CLEANUP_PRUNE_ON_LOW_DISK=1 but no executable prune script at $prune (set CLEANUP_PRUNE_SCRIPT)." >&2
        fi
    fi
    echo "LOW DISK: only ${pct}% free on the volume holding $HOME (threshold ${min}%)." >&2
    echo "  Free space by removing unused worktrees, build output and caches, then re-run." >&2
    return 1
}

# Stop/start bookkeeping for the Colima recycle. on_exit makes sure an
# interrupted run still brings Colima back.
COLIMA_STOPPED_BY_US=0
RESTART_FAILED=0
CONFIG_FAILED=0  # a setting such as CLEANUP_TMP_DAYS was invalid
LOW_DISK=0

# Start Colima again. Containers are not started here: the daemon restarts
# those whose restart policy is unless-stopped/always, and leaves `no` ones down.
restart_colima() {
    [ "$COLIMA_STOPPED_BY_US" = 1 ] || return 0
    echo "  Starting Colima..."
    # An interrupt does not reach the else branch: the INT/TERM trap exits first,
    # so the flag stays set and the EXIT handler retries the start.
    if run_with_timeout 300 colima start >/dev/null 2>&1 && wait_for_docker 120; then
        COLIMA_STOPPED_BY_US=0
        echo "  Colima is back up"
    else
        COLIMA_STOPPED_BY_US=0
        echo "  ERROR: Colima did not come back up. Run 'colima start' by hand." >&2
        RESTART_FAILED=1
        return 1
    fi
}

# Stop Colima, then restart it. Opt-in: it shuts down the VM and every container
# in it. Usage: recycle_colima (with CLEANUP_RECYCLE_COLIMA=1)
recycle_colima() {
    if [ "${CLEANUP_RECYCLE_COLIMA:-0}" != "1" ]; then
        echo "  Colima recycle skipped (set CLEANUP_RECYCLE_COLIMA=1 to stop and restart the VM)"
        return 0
    fi
    echo ""
    echo "Recycling Colima (stop, then start)..."
    # Set before stopping: a stop that fails or times out partway can still leave the VM down.
    COLIMA_STOPPED_BY_US=1
    if ! run_with_timeout 180 colima stop >/dev/null 2>&1; then
        echo "  colima stop failed or timed out; starting Colima in case it stopped partway"
    fi
    restart_colima
}

# Compose stacks whose project directory no longer exists (a removed worktree).
# Reported only: a running stack may still be in use, so nothing is stopped.
report_orphan_compose_stacks() {
    local name dir
    while IFS=$'\t' read -r name dir; do
        [ -n "$name" ] || continue
        if [ -n "$dir" ] && [ ! -d "$dir" ]; then
            echo "  [REPORT] compose stack '$name' runs from a missing directory ($dir)"
            echo "           stop it with: docker ps -q -f label=com.docker.compose.project=$name | xargs docker stop"
        fi
    done < <(run_with_timeout 10 docker ps --filter label=com.docker.compose.project \
        --format '{{.Label "com.docker.compose.project"}}{{"\t"}}{{.Label "com.docker.compose.project.working_dir"}}' \
        2>/dev/null | sort -u || true)
}

# Run a package-manager cache clean in the background. Its output goes to
# $PM_LOG_DIR/NAME.log so parallel jobs don't interleave.
# Usage: start_pm_job NAME SECONDS label command [args...]
PM_JOB_NAMES=()
start_pm_job() {
    local name="$1"
    shift
    PM_JOB_NAMES+=("$name")
    clean_pm_cache "$@" >"$PM_LOG_DIR/$name.log" 2>&1 &
}

# App updaters (Sparkle, Squirrel's ShipIt) leave staged updates behind; Codex's
# Sparkle cache alone held 6.9GB. Each staged update is its own subdirectory; the
# parent's mtime changes on every update check, so age each entry, not the parent,
# and keep the newest one in case it is waiting to install on quit. Older entries go
# after 7 days unless a process (the updater) has files open in them.
# Usage: prune_updater_staging DIR...
prune_updater_staging() {
    local staging staged
    # lsof must be present and able to see this shell, or "nothing open" would be a guess
    if ! lsof -t -p $$ 2>/dev/null | grep -qx "$$"; then
        echo "  Skipping app update staging: lsof is missing or cannot list open files"; return 0
    fi
    for staging in "$@"; do
        [ -d "$staging" ] || continue
        # shellcheck disable=SC2012 # names are generated (update.XXXX), never contain newlines
        ls -td "$staging"/*/ 2>/dev/null | tail -n +2 | while IFS= read -r staged; do
            staged="${staged%/}"
            # an older entry untouched for a week with no process holding files in it is long installed
            find "$staged" -maxdepth 0 -mtime +7 -print -quit 2>/dev/null | grep -q . || continue
            if lsof -t +D "$staged" 2>/dev/null | grep -q .; then  # exit code is unreliable on macOS
                echo "  Keeping app update $staged (in use)"; continue
            fi
            echo "  Removing stale app update $staged ($(du -sh "$staged" 2>/dev/null | awk '{print $1}'))"
            rm -rf "$staged" || echo "    (could not remove $staged)"
        done
    done
}

# Start times (epoch seconds) of running Google Chrome browser processes, one per
# line. Helpers have other names, so this matches only the browser. Computed as now
# minus elapsed time, so time zones, DST and locale can't shift it. Fails when ps
# fails or an elapsed time can't be read, so a broken read never looks like "no
# Chrome running".
chrome_start_epochs() {
    local out now
    now=$(date +%s)
    out=$(LC_ALL=C ps -axo etime=,comm=) || return 1
    awk -v now="$now" '{e=$1; $1=""; sub(/^ /, "")} $0 ~ /\/Google Chrome$/ {
        d=0; if (e ~ /-/) {split(e, a, "-"); d=a[1]; e=a[2]}
        n=split(e, f, ":"); if (n < 2 || n > 3 || e !~ /^[0-9:]+$/) {bad=1; next}
        s=f[n] + 60*f[n-1] + (n == 3 ? 3600*f[1] : 0) + 86400*d
        print now - s
    } END {exit bad}' <<<"$out"
}

# Chrome copies itself into code_sign_clone.XXXXXX (~1.5GB, an APFS clone that
# stops sharing blocks once Chrome updates) at every launch, including a launch
# that only hands off to a running Chrome, and a Chrome that is killed instead of
# quit leaves its copy behind: 129GB of them once. Each browser process makes its
# copy once, as it starts (Chromium code_sign_clone_manager.mm). The copy's main
# executable is a hard link to the installed app, so lsof can't tell copies apart;
# a copy is live when a running Chrome started up to 5 minutes before it was made.
# Copies younger than 10 minutes are left for a Chrome that is still starting.
# Usage: prune_chrome_code_sign_clones DIR
prune_chrome_code_sign_clones() {
    local root="$1" starts clone birth s live now
    [ -d "$root" ] || return 0
    starts=$(chrome_start_epochs) || { echo "  Skipping Chrome copies: could not list running Chrome processes"; return 0; }
    now=$(date +%s)
    for clone in "$root"/code_sign_clone.*; do
        [ -d "$clone" ] || continue
        birth=$(stat -f %B "$clone" 2>/dev/null) || { echo "  (could not read the creation time of $clone)"; continue; }
        [ $((now - birth)) -ge 600 ] || continue
        live=0
        for s in $starts; do
            [ "$birth" -ge "$s" ] && [ "$birth" -le $((s + 300)) ] && live=1
        done
        if [ "$live" = 1 ]; then
            echo "  Keeping Chrome copy $clone (its Chrome is running)"; continue
        fi
        echo "  Removing leftover Chrome copy $clone ($(du -sh "$clone" 2>/dev/null | awk '{print $1}'))"
        rm -rf "$clone" || echo "    (could not remove $clone)"
    done
}

# Days a temp dir must sit untouched before it counts as stale: CLEANUP_TMP_DAYS
# (default 7), raised to one more than the age in days of the longest-running
# agent session, so nothing a live session made can qualify.
stale_tmp_days() {
    local days="${CLEANUP_TMP_DAYS:-7}" pid etime d
    case "$days" in ''|*[!0-9]*) echo "CLEANUP_TMP_DAYS must be a whole number (got '$days')" >&2; return 1 ;; esac
    days=$((10#$days))
    [ "$days" -ge 1 ] || { echo "CLEANUP_TMP_DAYS must be at least 1 (got '$days')" >&2; return 1; }
    while read -r pid; do
        etime=$(ps -o etime= -p "$pid" 2>/dev/null | tr -d ' ')
        [[ "$etime" =~ ^([0-9]+)- ]] || continue
        d=$((10#${BASH_REMATCH[1]} + 1))
        [ "$d" -gt "$days" ] && days=$d
    done < <(pgrep -a -x claude 2>/dev/null || true)  # -a: include the session running this script
    echo "$days"
}

# True when DIR may still be in use by recency: anything under it (the dir itself
# included) was modified or had its inode changed within DAYS days, or find could
# not read all of it. ctime catches copies that keep old mtimes (cp -p, tar, rsync -a).
tmp_dir_recent() {
    local out
    out=$(find "$1" \( -mtime "-$2" -o -ctime "-$2" \) -print -quit 2>/dev/null) || return 0
    [ -n "$out" ]
}

# Reports top-level dirs in the user temp dir with nothing modified in
# stale_tmp_days days, no open file under them and no process working in them.
# Report-only: they can belong to any app or hold unpushed git work, and deletion
# belongs to the single gate in plans/2026-12-26-scratch-dir-sweep.md.
# Returns 1 when CLEANUP_TMP_DAYS is invalid.
# Usage: report_stale_tmp DIR
report_stale_tmp() {
    local root="${1%/}" days cwds dir
    [ -d "$root" ] || return 0
    days=$(stale_tmp_days) || return 1
    if ! lsof -t -p $$ 2>/dev/null | grep -qx "$$"; then
        echo "  Skipping temp dirs: lsof is missing or cannot list open files"; return 0
    fi
    cwds=$(lsof -a -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')
    for dir in "$root"/*/; do
        dir="${dir%/}"
        [ -d "$dir" ] && [ ! -L "$dir" ] || continue
        tmp_dir_recent "$dir" "$days" && continue
        # a listening unix socket shows up in neither lsof +D nor a cwd
        if find "$dir" -type s -print -quit 2>/dev/null | grep -q .; then
            echo "  Keeping temp dir $dir (holds a socket)"; continue
        fi
        # cwds come from lsof as /private/var/...; compare with and without the prefix
        if awk -v d="${dir#/private}" '{p=$0; sub(/^\/private/, "", p)} p == d || index(p, d "/") == 1 {f=1} END {exit !f}' <<<"$cwds"; then
            echo "  Keeping temp dir $dir (a process is working in it)"; continue
        fi
        if lsof -t +D "$dir" 2>/dev/null | grep -q .; then  # exit code is unreliable on macOS
            echo "  Keeping temp dir $dir (in use)"; continue
        fi
        echo "  [REPORT] stale temp dir $dir ($(du -sh "$dir" 2>/dev/null | awk '{print $1}'), untouched ${days}d+)"
    done
}

# Usage: user_temp_cleanup USER_TMP   (the .../T dir from getconf DARWIN_USER_TEMP_DIR)
user_temp_cleanup() {
    local tmp="${1%/}"
    # Chrome keeps its launch copies in the sibling X dir, not in T
    prune_chrome_code_sign_clones "${CLEANUP_CHROME_CLONE_DIR:-${tmp%/T}/X/com.google.Chrome.code_sign_clone}"
    report_stale_tmp "$tmp"
}

on_exit() {
    restart_colima || true
    [ -n "${PM_LOG_DIR:-}" ] && rm -rf "$PM_LOG_DIR"
}

KILLED_COUNT=0
trap on_exit EXIT
trap 'exit 130' INT TERM
FREE_BEFORE_KB=$(free_kb)

echo "Checking for hung processes..."
echo "================================="

# 1. Zombie processes (state Z) - kill parent to reap
echo ""
echo "Checking for zombie processes..."
ZOMBIES=$(ps aux | awk '$8=="Z" || $8~/^Z/ {print $2}')
if [ -n "$ZOMBIES" ]; then
    for pid in $ZOMBIES; do
        PARENT_PID=$(ps -o ppid= -p "$pid" 2>/dev/null | tr -d ' ')
        if [ -n "$PARENT_PID" ] && [ "$PARENT_PID" != "1" ]; then
            echo "  Killing parent $PARENT_PID of zombie $pid"
            if kill -9 "$PARENT_PID" 2>/dev/null; then
                ((KILLED_COUNT++)) || true
            fi
        fi
    done
else
    echo "  No zombie processes found"
fi

# 2. Vitest - only kill if running > 10 minutes (likely hung)
echo ""
echo "Checking for hung vitest processes (>10 min)..."
while read -r pid; do
    if is_process_older_than_minutes "$pid" 10; then
        echo "  Killing hung vitest: PID $pid"
        kill -9 "$pid" 2>/dev/null && ((KILLED_COUNT++)) || true
    fi
done < <(pgrep -f "vitest" 2>/dev/null || true)
echo "  Vitest check complete"

# 3. Jest - only kill if running > 10 minutes (likely hung)
echo ""
echo "Checking for hung jest processes (>10 min)..."
while read -r pid; do
    [[ -z "$pid" ]] && continue
    if is_process_older_than_minutes "$pid" 10; then
        echo "  Killing hung jest: PID $pid"
        kill -9 "$pid" 2>/dev/null && ((KILLED_COUNT++)) || true
    fi
done < <(pgrep -f "jest" 2>/dev/null | grep -v "majestic" || true)
echo "  Jest check complete"

# 4. Stuck I/O (D state) - node/npm only
echo ""
echo "Checking for stuck I/O processes (node/npm)..."
STUCK_IO=$(ps aux | awk '$8~/^D/ && ($11~/node/ || $11~/npm/) {print $2}')
if [ -n "$STUCK_IO" ]; then
    for pid in $STUCK_IO; do
        PROC_NAME=$(ps -o comm= -p "$pid" 2>/dev/null)
        echo "  Killing stuck I/O: $pid ($PROC_NAME)"
        kill -9 "$pid" 2>/dev/null && ((KILLED_COUNT++)) || true
    done
else
    echo "  No stuck I/O processes found"
fi

# 5. High CPU node - report only, do not kill
echo ""
echo "Checking for runaway node processes (>80% CPU)..."
HIGH_CPU=$(ps aux | awk '$3>80 && $11~/node/ && $1!="root" {print $2, $3, $11}')
if [ -n "$HIGH_CPU" ]; then
    echo "$HIGH_CPU" | while read -r pid cpu cmd; do
        echo "  [REPORT] High CPU node: PID $pid at ${cpu}% (not killing - may be legitimate)"
    done
else
    echo "  No runaway node processes found"
fi

# 6. Stale build processes (esbuild, webpack, tsc) - only if > 30 min
echo ""
echo "Checking for stale build processes (>30 min)..."
for proc in "esbuild" "webpack" "tsc"; do
    while read -r pid; do
        [[ -z "$pid" ]] && continue
        if is_process_older_than_minutes "$pid" 30; then
            ELAPSED=$(ps -o etime= -p "$pid" 2>/dev/null | tr -d ' ')
            echo "  Killing stale $proc: PID $pid (running $ELAPSED)"
            kill -9 "$pid" 2>/dev/null && ((KILLED_COUNT++)) || true
        fi
    done < <(pgrep -f "$proc" 2>/dev/null || true)
done
echo "  Stale build check complete"

echo ""
echo "================================="
echo "Process cleanup complete: $KILLED_COUNT processes killed"
echo ""

# Docker cleanup (with timeouts to prevent hangs)
echo "Starting Docker cleanup..."
echo "================================="

DOCKER_TIMEOUT=60
DOCKER_RUNTIME=$(detect_docker_runtime)

if ! command -v docker >/dev/null 2>&1; then
    echo "docker CLI not installed, skipping cleanup"
elif [ "$DOCKER_RUNTIME" = "none" ]; then
    echo "No Docker runtime running (Colima and Docker Desktop are both down), skipping cleanup"
else
    echo "Runtime: $DOCKER_RUNTIME"
    report_orphan_compose_stacks

    echo ""
    echo "Current Docker disk usage:"
    run_with_timeout "$DOCKER_TIMEOUT" docker system df 2>&1 || echo "  (Docker df timed out or failed)"

    echo ""
    echo "Cleaning up Docker..."

    STOPPED=$(run_with_timeout 10 docker ps -aq -f status=exited 2>/dev/null || true)
    if [ -n "$STOPPED" ]; then
        STOPPED_COUNT=$(echo "$STOPPED" | wc -l | tr -d ' ')
        echo "  Removing $STOPPED_COUNT stopped containers..."
        echo "$STOPPED" | xargs docker rm 2>/dev/null || true
    fi

    echo "  Running docker system prune..."
    run_with_timeout "$DOCKER_TIMEOUT" docker system prune -f 2>&1 || echo "  (Prune timed out)"

    # Default is anonymous-only: named volumes (Supabase stacks, compose projects)
    # hold databases, and a stopped stack's volumes are unreferenced once its
    # containers are removed above. Set CLEANUP_PRUNE_NAMED_VOLUMES=1 to also
    # delete those (-a), e.g. when local DBs are ephemeral.
    if [ "${CLEANUP_PRUNE_NAMED_VOLUMES:-0}" = "1" ]; then
        echo "  Pruning unused volumes (named included)..."
        run_with_timeout 60 docker volume prune -a -f 2>&1 || echo "  (Volume prune failed or timed out)"
    else
        echo "  Pruning anonymous volumes (set CLEANUP_PRUNE_NAMED_VOLUMES=1 to include named)..."
        run_with_timeout 60 docker volume prune -f 2>&1 || echo "  (Volume prune failed or timed out)"
    fi

    echo "  Pruning unused images (unused 24h+)..."
    run_with_timeout "$DOCKER_TIMEOUT" docker image prune -a -f --filter "until=24h" 2>/dev/null || echo "  (Image prune timed out)"

    if [ "$DOCKER_RUNTIME" = "colima" ]; then
        # Colima's VM disk is a sparse file that only grows: blocks Docker just freed stay
        # allocated on the Mac until the guest discards them (13.5GB in one run).
        echo "  Trimming Colima VM disk (fstrim)..."
        run_with_timeout 120 colima ssh -- sudo fstrim -a 2>&1 | tail -n1 || echo "  (fstrim failed or timed out)"
        recycle_colima
    fi

    echo ""
    echo "Docker disk usage after cleanup:"
    run_with_timeout "$DOCKER_TIMEOUT" docker system df 2>&1 || echo "  (Docker df timed out)"

    echo ""
    echo "Docker cleanup complete"
fi

# Cache directory cleanup (>.next, node_modules/.cache, etc. older than 48h)
echo ""
echo "Starting cache directory cleanup..."
echo "================================="

PROJECTS_DIR="$HOME/projects"
CACHE_DIRS_DELETED=0
CACHE_BYTES_FREED=0

if [ -d "$PROJECTS_DIR" ]; then
    # Known cache directory patterns to clean. `dist` is deliberately absent:
    # it is build output that workspace consumers import, not a cache.
    CACHE_PATTERNS=(".next" ".nuxt" ".turbo" ".parcel-cache" ".cache" ".output" ".svelte-kit")

    for pattern in "${CACHE_PATTERNS[@]}"; do
        while IFS= read -r cache_dir; do
            [[ -z "$cache_dir" ]] && continue
            # Check if directory is older than 48 hours (modified time)
            if find "$cache_dir" -maxdepth 0 -mmin +2880 -print -quit 2>/dev/null | grep -q .; then
                DIR_SIZE=$(du -sk "$cache_dir" 2>/dev/null | awk '{print $1}')
                DIR_SIZE=${DIR_SIZE:-0}
                echo "  Removing $cache_dir ($(( DIR_SIZE / 1024 ))MB, >48h old)"
                rm -rf "$cache_dir" 2>/dev/null && {
                    ((CACHE_DIRS_DELETED++)) || true
                    CACHE_BYTES_FREED=$((CACHE_BYTES_FREED + DIR_SIZE))
                }
            fi
        done < <(find "$PROJECTS_DIR" -maxdepth 3 -type d -name "$pattern" 2>/dev/null)
    done

    # Also clean node_modules/.cache directories (webpack/babel/eslint caches)
    while IFS= read -r cache_dir; do
        [[ -z "$cache_dir" ]] && continue
        if find "$cache_dir" -maxdepth 0 -mmin +2880 -print -quit 2>/dev/null | grep -q .; then
            DIR_SIZE=$(du -sk "$cache_dir" 2>/dev/null | awk '{print $1}')
            DIR_SIZE=${DIR_SIZE:-0}
            echo "  Removing $cache_dir ($(( DIR_SIZE / 1024 ))MB, >48h old)"
            rm -rf "$cache_dir" 2>/dev/null && {
                ((CACHE_DIRS_DELETED++)) || true
                CACHE_BYTES_FREED=$((CACHE_BYTES_FREED + DIR_SIZE))
            }
        fi
    done < <(find "$PROJECTS_DIR" -maxdepth 4 -type d -path "*/node_modules/.cache" 2>/dev/null)

    echo ""
    echo "  Cache cleanup: $CACHE_DIRS_DELETED directories removed (~$(( CACHE_BYTES_FREED / 1024 ))MB freed)"
else
    echo "  Projects directory not found at $PROJECTS_DIR, skipping"
fi

# Claude temp file cleanup
echo ""
echo "Starting Claude temp file cleanup..."
echo "================================="

CLAUDE_CLEANED=0

# 1. /tmp/claude and /tmp/claude-* directories (session temp files, safe to clean if >48h)
for tmp_dir in /tmp/claude /tmp/claude-*; do
    [ -d "$tmp_dir" ] || continue
    while IFS= read -r subdir; do
        [[ -z "$subdir" ]] && continue
        if find "$subdir" -maxdepth 0 -mmin +2880 -print -quit 2>/dev/null | grep -q .; then
            echo "  Removing $subdir"
            rm -rf "$subdir" 2>/dev/null && ((CLAUDE_CLEANED++)) || true
        fi
    done < <(find "$tmp_dir" -mindepth 1 -maxdepth 1 -type d 2>/dev/null)
done

# 2. macOS temp dir claude files (var/folders)
MACOS_TMP="${TMPDIR:-/tmp}"
for tmp_item in "$MACOS_TMP"/claude-*; do
    [ -e "$tmp_item" ] || continue
    if find "$tmp_item" -maxdepth 0 -mmin +2880 -print -quit 2>/dev/null | grep -q .; then
        echo "  Removing $tmp_item"
        rm -rf "$tmp_item" 2>/dev/null && ((CLAUDE_CLEANED++)) || true
    fi
done

# 3. ~/.claude/projects - clean JSONL conversation logs older than 7 days
#    (These are the biggest space consumers - conversation histories)
if [ -d "$HOME/.claude/projects" ]; then
    JSONL_FREED=0
    while IFS= read -r jsonl_file; do
        [[ -z "$jsonl_file" ]] && continue
        FILE_SIZE=$(du -sk "$jsonl_file" 2>/dev/null | awk '{print $1}')
        FILE_SIZE=${FILE_SIZE:-0}
        # Only clean files > 1MB and older than 7 days
        if [ "$FILE_SIZE" -gt 1024 ]; then
            echo "  Removing old conversation log: $(basename "$(dirname "$jsonl_file")")/$(basename "$jsonl_file") ($(( FILE_SIZE / 1024 ))MB)"
            rm -f "$jsonl_file" 2>/dev/null && {
                ((CLAUDE_CLEANED++)) || true
                JSONL_FREED=$((JSONL_FREED + FILE_SIZE))
            }
        fi
    done < <(find "$HOME/.claude/projects" -name "*.jsonl" -mtime +7 2>/dev/null)
    [ "$JSONL_FREED" -gt 0 ] && echo "  Freed ~$(( JSONL_FREED / 1024 ))MB from old conversation logs"
fi

# 4. ~/Library/Caches/claude-cli-nodejs - safe to clean entirely if >48h old
CLAUDE_CACHE="$HOME/Library/Caches/claude-cli-nodejs"
if [ -d "$CLAUDE_CACHE" ]; then
    if find "$CLAUDE_CACHE" -maxdepth 0 -mmin +2880 -print -quit 2>/dev/null | grep -q .; then
        CACHE_SIZE=$(du -sh "$CLAUDE_CACHE" 2>/dev/null | awk '{print $1}')
        echo "  Clearing Claude CLI cache ($CACHE_SIZE)"
        rm -rf "$CLAUDE_CACHE" 2>/dev/null && ((CLAUDE_CLEANED++)) || true
    fi
fi

# 5. Playwright MCP browser profiles (~/Library/Caches/ms-playwright/mcp-chrome-*),
#    one per workspace, unused for 30 days. Chrome rewrites "Local State" on every
#    exit, so its mtime is the profile's last use.
for profile in "$HOME/Library/Caches/ms-playwright"/mcp-chrome-*; do
    [ -d "$profile" ] || continue
    last_use="$profile/Local State"
    [ -e "$last_use" ] || last_use="$profile"
    # SingletonLock -> "<host>-<pid>"; a crash leaves it behind, so skip only if that pid is alive.
    if [ -L "$profile/SingletonLock" ]; then
        lock_pid=$(readlink "$profile/SingletonLock" 2>/dev/null | sed 's/.*-//')
        kill -0 "$lock_pid" 2>/dev/null && continue
    fi
    if find "$last_use" -maxdepth 0 -mtime +30 -print -quit 2>/dev/null | grep -q .; then
        echo "  Removing Playwright MCP profile $(basename "$profile") ($(du -sh "$profile" 2>/dev/null | awk '{print $1}'), unused 30d+)"
        rm -rf "$profile" 2>/dev/null && ((CLAUDE_CLEANED++)) || true
    fi
done


echo ""
echo "  Claude cleanup: $CLAUDE_CLEANED items cleaned"

# User temp dirs (macOS only: they live under /var/folders)
if USER_TMP=$(getconf DARWIN_USER_TEMP_DIR 2>/dev/null) && [ -n "$USER_TMP" ]; then
    echo ""
    echo "Starting temp directory cleanup..."
    echo "================================="
    user_temp_cleanup "$USER_TMP" || CONFIG_FAILED=1
fi

# Package manager and system cache cleanup
echo ""
echo "Starting package manager cache cleanup..."
echo "================================="

# The caches are independent, so they run concurrently; the slowest one sets the wall time.
PM_LOG_DIR=$(mktemp -d)

if command -v pnpm >/dev/null 2>&1; then
    start_pm_job pnpm 120 "Pruning pnpm store" pnpm store prune
else
    echo "  pnpm not found, skipping"
fi

if command -v yarn >/dev/null 2>&1; then
    start_pm_job yarn 120 "Cleaning yarn cache" yarn cache clean
else
    echo "  yarn not found, skipping"
fi

if command -v brew >/dev/null 2>&1; then
    start_pm_job brew 300 "Running brew cleanup" brew cleanup --prune=all
else
    echo "  brew not found, skipping"
fi

# Skipped while an install runs: wiping _cacache under it fails with ENOENT/EINTEGRITY.
if pgrep -f "npm(-cli.js)? (ci|clean-install|ic|install-clean|install|i|in|ins|inst|insta|instal|isntall|add|update|up|upgrade)( |$)" >/dev/null 2>&1; then
    echo "  npm install in progress, skipping npm cache clean"
elif command -v npm >/dev/null 2>&1; then
    clean_pm_cache 300 "Cleaning npm cache" npm cache clean --force
else
    echo "  npm not found, skipping"
fi

if command -v uv >/dev/null 2>&1; then
    clean_pm_cache 120 "Pruning uv cache" uv cache prune
fi

if command -v pip >/dev/null 2>&1; then
    start_pm_job pip 120 "Purging pip cache" pip cache purge
elif command -v pip3 >/dev/null 2>&1; then
    start_pm_job pip 120 "Purging pip3 cache" pip3 cache purge
else
    echo "  pip not found, skipping"
fi

wait
for name in "${PM_JOB_NAMES[@]}"; do
    cat "$PM_LOG_DIR/$name.log"
done

prune_updater_staging "$HOME"/Library/Caches/*/org.sparkle-project.Sparkle/Installation "$HOME"/Library/Caches/*.ShipIt

echo ""
echo "Package manager cache cleanup complete"

low_disk_check || LOW_DISK=1

FREE_AFTER_KB=$(free_kb)
GIB=1048576
echo ""
echo "================================="
echo "All cleanup tasks complete"
echo "Free space: $((FREE_AFTER_KB / GIB)) GiB (was $((FREE_BEFORE_KB / GIB)) GiB, change $(((FREE_AFTER_KB - FREE_BEFORE_KB) / GIB)) GiB)"
echo "================================="

if [ "$RESTART_FAILED" != 0 ] || [ "$CONFIG_FAILED" != 0 ]; then
    exit 1
fi
# Exit 3: cleanup finished but the disk is still under the free-space threshold.
if [ "$LOW_DISK" != 0 ]; then
    exit 3
fi
exit 0
