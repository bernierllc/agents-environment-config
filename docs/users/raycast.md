# Raycast integration

During project setup (`aec setup` or `scripts/setup-repo.sh`), users are prompted to generate [Raycast](https://raycast.com/) launcher scripts. These scripts provide one-keystroke access to open a project in any detected agent.

Scripts are generated per-agent based on what is installed on the machine. The setup detects all supported agents (Claude, Cursor, Gemini, Qwen, Codex) and generates scripts for each one found.

| Script pattern | Example | Purpose |
|----------------|---------|---------|
| `{agent}-{project}.sh` | `cursor-my-app.sh` | Open project in the agent |
| `claude-{project}-resume.sh` | `claude-my-app-resume.sh` | Resume last Claude session |

The generated scripts include Raycast metadata (`@raycast.schemaVersion`, `@raycast.title`, etc.) so they appear in the Raycast command palette automatically.

To skip Raycast script generation during setup, pass `--skip-raycast` (Python CLI) or answer "N" at the prompt (shell script).

## Discovering existing repos from scripts

If you have existing Raycast scripts from before tracking was added, use `aec discover-repos` to retroactively populate the tracking log:

```bash
aec discover-repos              # Interactive - shows what was found, asks to add
aec discover-repos --dry-run    # Preview without making changes
aec discover-repos --auto       # Auto-add all discovered paths
```

## Cleanup hung processes

The `scripts/` and `raycast_scripts/` directories ship with cleanup helpers that kill hung development processes (vitest, jest, stale build tools) and run Docker cleanup. They only terminate processes that are actually hung (e.g., running >10 min for test runners, >30 min for build tools), not active ones.

| Platform | Script | Notes |
|----------|--------|-------|
| macOS / Linux | `scripts/cleanup-hung-processes.sh` | Also at `raycast_scripts/cleanup-hung-processes.sh` |
| Windows | `scripts/cleanup-hung-processes.ps1` | Run in PowerShell: `pwsh -File scripts/cleanup-hung-processes.ps1` |

Both scripts include timeouts on Docker commands to prevent hangs when the Docker daemon is slow or unresponsive.

### Docker runtime and Colima

The macOS/Linux script detects which runtime backs the `docker` CLI:

- **Colima running and the CLI targets its socket:** runs `docker system prune` (stopped containers, unused networks, dangling images, build cache) and removes images unused for 24h+. The VM is recycled (`colima stop`, `colima start`) only when `CLEANUP_RECYCLE_COLIMA=1` is set, because the stop interrupts every running container. When it runs, containers come back according to their restart policy: `unless-stopped`/`always` ones restart with the daemon, `no` ones stay stopped (for example the byo-* and redis containers). If Colima fails to come back up, the script exits non-zero and says so.
- **Docker Desktop (or another daemon):** prunes only; nothing is stopped. This includes a Colima VM that runs while the CLI targets another daemon.
- **No runtime:** Docker cleanup is skipped.

Anonymous volumes are pruned, including those of containers the cleanup just removed: a stopped database whose data sits in an anonymous volume loses that data. Keep dev data in named volumes, which are kept: they often hold a stopped dev database's data. Set `CLEANUP_PRUNE_NAMED_VOLUMES=1` to prune them too. Compose stacks whose project directory no longer exists (a removed worktree) are reported with the command to stop them, but never stopped automatically.

### Temp directory cleanup (macOS)

Each Chrome launch copies the whole app (about 1.5 GB) into `$TMPDIR/../X/com.google.Chrome.code_sign_clone/` for code-signature checks. Chrome removes the copy on a clean quit, but a crash, force quit or reboot leaves it behind, and dozens of them can fill a disk. The script removes a copy only when it is older than 10 minutes and no running Chrome started within 5 minutes before it was made (the copy's executable is a hard link to the installed app, so an open-file check cannot tell a live copy from a leftover; start time can). If the running Chrome processes cannot be listed, nothing is removed. `CLEANUP_CHROME_CLONE_DIR` overrides the directory. This removal is on by default, unlike the temp dir pass below: each copy is a regenerable copy of the installed app that only Chrome's own launch makes, a leftover has no owner that could still need it, and Chrome's own cleanup helper deletes the same copies when it gets the chance.

It also reports top-level directories in `$TMPDIR` with nothing modified for `CLEANUP_TMP_DAYS` (default 7, raised to one day longer than the oldest running `claude` session). It never removes them, because they can belong to any app or hold unpushed git work. A directory that is, or contains, a process's working directory, holds an open file or a socket, or has anything whose contents or metadata changed within the window, is not reported. An invalid `CLEANUP_TMP_DAYS` (not a whole number of at least 1) skips this pass and makes the script exit 1.

From the terminal, the `cleanup` shell function runs the script as a subprocess, so the shell stays open when it finishes.

### Stopping idle containers

`scripts/stop-idle-containers.py` stops local Docker containers nobody has used for `STOP_IDLE_HOURS` (default 2, at least 1). "Used" means an established TCP connection to one of the container's published host ports, from any client: a dev server's database pool, a test run, Studio open in a browser, a client on the LAN. CPU and network counters are not used, because a Supabase stack's services poll each other all day.

The check is sample-based: each run looks at the connections open at that moment (`lsof`) and resets a group's clock when it sees one. Use that starts and ends entirely between two runs is not seen, so run it every 10 minutes. Dev servers and test runs hold their connections open, so a 10-minute sample catches real sessions.

Containers are judged and stopped as groups:

| Group | Stopped with | Brought back with |
|-------|--------------|-------------------|
| Supabase CLI stack (`com.supabase.cli.project` label) | `supabase stop --project-id <id>` (keeps the data volumes) | `supabase start` in the project |
| Compose project (`com.docker.compose.project` label) | `docker compose -p <project> stop` (Compose finds the containers by label; no compose file needed) | `docker compose up -d` in the project |
| Any other container | `docker stop <name>` | the original `docker run` |

Use the "brought back with" commands rather than `docker start`: `cleanup-hung-processes.sh` prunes stopped containers, so a stopped container may be gone by the next morning. Named volumes survive the prune.

It never touches:

- groups with no published TCP ports (no way to tell they are idle);
- groups that publish a UDP port (`lsof` cannot show UDP use);
- groups with an `--rm` container (stopping deletes it);
- Compose projects and plain containers that mount an anonymous volume (the prune of stopped containers would take the volume's data with it). Supabase stacks use named volumes for their data and are still stopped;
- anything when the Docker CLI points at a non-local endpoint. Every call is pinned to the local unix socket it resolved.

Right before each stop the group is inspected and its connections sampled again: a group that was restarted or came into use during the run is kept, with a fresh clock. A client that connects in the seconds between that check and the stop is not seen. Idle time is keyed by the group, its container ids and their start times (`StartedAt`): a project that is recreated, restarted, or gains or loses a container starts a fresh clock. A run holds a lock beside the state file, and a run that starts while another is going does nothing and exits 0 (a long stop can outlast the 10-minute interval). The lock uses `fcntl`, so the script runs on macOS and Linux.

Known limit: use that never opens a connection to a published TCP port, such as `docker exec` into a container or work running entirely inside it, looks idle. Keep such a container off the idle check by giving it no published ports, or stop the job while you work that way.

Idle time is tracked across runs in `STOP_IDLE_STATE` (default `~/.local/state/aec/stop-idle-containers.json`), keyed by the group, its container ids and their start times: a group seen for the first time, or recreated under the same name, starts its clock then.

It only reports what it would stop unless `STOP_IDLE_CONTAINERS=1` is set. Schedule it every 10 minutes (launchd `StartInterval 600` or cron `*/10`) with a `PATH` that includes `docker`, `lsof` and, for Supabase stacks, `supabase`; without the Supabase CLI those stacks are skipped. Exit code 0 means fine (including Docker not running); 1 means a stop failed, `STOP_IDLE_HOURS` is invalid, the Docker endpoint could not be resolved, Docker is up but did not answer `docker ps`, the container list, connections or state file could not be read (nothing is stopped), or a group could not be re-checked before its stop (that group is kept; groups stopped earlier in the run stay stopped). 130 means the run was interrupted; the clocks it had already updated are saved.

### Docker disk guard

`scripts/docker-disk-guard.py` keeps a local Docker VM (Colima or Docker Desktop) from filling its disk without anyone noticing. Schedule it daily (cron or launchd) with a `PATH` that finds `docker` and `colima`, and alert on a non-zero exit.

Each run removes dangling images and build cache older than `DOCKER_PRUNE_MIN_AGE_HOURS` (default 24). It only reports containers that stopped at least that long ago; `DOCKER_GUARD_REMOVE_CONTAINERS=1` removes them, including whatever is in their writable layer.

Removal is opt-in because it makes a reversible stop permanent. With it on, a project that `stop-idle-containers.py` stopped with `docker compose stop` loses its containers after the age limit, and `docker compose up -d` has to recreate them. `cleanup-hung-processes.sh` already removes every stopped container with no age limit, so if you schedule it too, the age limit here protects nothing.

It keeps volumes. To let it delete some, name them exactly (no patterns) in `DOCKER_GUARD_VOLUME_ALLOWLIST` (comma or space separated) or in the file at `DOCKER_GUARD_VOLUME_ALLOWLIST_FILE` (one name per line, `#` comments). An allowlisted volume that no container uses is then only reported; with `DOCKER_GUARD_DELETE_VOLUMES=1` it is deleted, data included. With container removal also on, one run removes a stopped container and then deletes the allowlisted volume it held. `DOCKER_GUARD_DRY_RUN=1` (or `true`, `yes`) removes nothing and lists those volumes too; any other non-empty value exits 2 without removing anything. A Docker CLI pointed at a non-local endpoint is left alone.

On Colima it then reads the free space inside the VM and, under `DOCKER_MIN_FREE_GB` (default 10, in GiB), prints `LOW DISK` on stderr and exits 3. Docker Desktop's VM disk cannot be read this way, so the check is skipped with a message. Exit 0 with Docker down means it is confirmed stopped (`colima status` says so, or the daemon socket refuses the connection on other runtimes). Exit 1 means a step or setting failed, `docker` is not on `PATH`, or Docker is not answering and is not confirmed stopped.

### Growing the Colima disk

`colima stop; colima start --disk N` (N in GiB) enlarges the disk image, but the filesystem inside can keep its old size. `<profile>` below is the one the `LOW DISK` message names (usually `default`). Check with `colima ssh -p <profile> -- df -h /var/lib/docker`. If it did not grow, resize it offline. This stops every container, so back up anything you cannot recreate first, and check with `colima ssh -p <profile> -- lsblk` that the data disk is `/dev/vdb1`.

```bash
colima stop -p <profile>
colima start -p <profile> --disk N
colima ssh -p <profile> -- sudo bash -c 'set -e
systemctl stop docker.socket docker containerd
for m in /var/lib/docker /var/lib/containerd /var/lib/rancher /var/lib/cni /var/lib/ramalama /mnt/lima-colima; do
  if mountpoint -q "$m"; then umount "$m"; fi
done
e2fsck -fy /dev/vdb1 || [ $? -eq 1 ]  # 1 means errors were found and fixed
resize2fs /dev/vdb1'
colima stop -p <profile>
colima start -p <profile>
```

If unmounting fails, it stops before checking or resizing the filesystem. Run the last two commands to bring Docker back.

### Disk reclaim

Beyond processes and Docker, the macOS/Linux script frees disk that builds up silently:

- **Colima disk:** before any recycle it runs `colima ssh -- sudo fstrim -a`. The VM disk is sparse and only grows; trimming returns blocks freed by `docker system prune` to macOS.
- **App updater staging** (macOS only: Sparkle `Installation` and `*.ShipIt` directories under `~/Library/Caches`): keeps the newest entry, which may be waiting to install on quit, and removes older entries untouched for 7 days that no process has open.
- Package-manager caches (npm, pnpm, yarn, uv, pip, Homebrew) are cleaned only when that tool is installed.

### Worktree pruning

`scripts/prune-merged-worktrees.sh` reclaims disk from linked git worktrees under `$PROJECTS_ROOT` (default `~/projects`). It removes a clean worktree (and its local branch) when its PR merged at exactly its HEAD, or when HEAD is already pushed, no open PR uses the branch, no process has its cwd inside it, and git has not touched it for `PRUNE_IDLE_HOURS` (default 24). On a merged-PR proof only, two kinds of untracked file do not make a worktree dirty and are deleted with it: AEC's hook install state (`.aec/installed-hooks/<type>.<name>.json`, only in the shape AEC writes it; recognising it needs `python3`, and without it the file keeps the worktree unless the primary checkout holds an identical copy), and files under the top-level `.aec/` or `.gemini/` folders that the primary checkout holds byte for byte. Worktrees it keeps get their `node_modules` stripped after `STRIP_IDLE_DAYS` (default 3) idle; the next install restores them. Dirty worktrees, unpushed commits, worktrees with their own ignored `.env*` files and worktrees holding a nested worktree, clone or submodule are never removed. Only ignored `node_modules` directories with no tracked files inside are stripped.

`PRUNE_DECLARED_FILE=<file>` lets an owner declare a branch done so its worktree can go without a PR state: one line per branch, `<branch>`, `<https declaration URL>` and `<absolute patch path>` separated by tabs (blank lines and `#` lines are skipped). Save the patch with `git format-patch --stdout <base>..<branch> > <patch>`. The worktree is removed (`declared done (<URL>)`) only when it is clean, not held, not busy, idle for `PRUNE_IDLE_HOURS`, and its branch has no PR in any state (a branch with a PR follows the normal merged or pushed rules only). The patch file must exist, be non-empty and live outside every worktree, since removing a worktree that holds the only saved copy would lose it. HEAD's content must also be saved: HEAD is on the live tip of origin's default branch (checked with `ls-remote`, not the local `origin/*` ref), or the branch has no merge commit and applying the patch to the merge base gives exactly HEAD's tree (a plain `git diff <base>..<branch>` also passes: the proof is the content, not the history). A missing, empty, partial or foreign patch, a commit beyond the patch (unpushed work) or a merge commit keeps it, and the run prints `declared done but ...` with the reason. A dirty tree prints `uncommitted changes or untracked files`. A file that is set but missing, unreadable or malformed (wrong field count, a URL that is not https, a relative patch path, a branch listed twice) exits 2 and removes nothing. A line may outlive its branch, since the script deletes the branch it removes. `DRY_RUN=1` previews it as `would`.

Below `LOW_DISK_GB` free (default 30) it uses 2-hour / 1-day thresholds and posts a notification (macOS). Set `LOW_DISK_CLEANUP=1` to also run `cleanup-hung-processes.sh` at that point; it is opt-in because that script kills hung processes and prunes Docker, including anonymous volumes.

It runs on macOS and Linux. Without `gh` it removes nothing and only strips idle `node_modules`; without `lsof` (or `/proc` on Linux) it cannot tell which worktrees are in use and leaves them all alone. `DRY_RUN=1` prints what it would do. It is idempotent, so schedule it hourly (launchd `StartInterval 3600` or cron).

Only one run works at a time per user, `DRY_RUN` included: a second one prints one line and exits 0 without calling `gh`. The lock is the directory `${XDG_STATE_HOME:-~/.local/state}/aec/prune-merged-worktrees.lock`; one left by a dead run is taken over.

Before it spends any GitHub GraphQL quota it reads `gh api rate_limit`, which is free. With less than `PRUNE_MIN_GRAPHQL` points left (default 1500) it removes no worktree or branch, but still strips idle `node_modules` and handles low disk; it prints the remaining points and the reset time and exits 0. If the rate limit cannot be read it does the same and exits 1. A GitHub Enterprise Server that answers that rate limiting is not enabled has no quota, so the run proceeds.

Each `gh` call is killed after `PRUNE_GH_TIMEOUT` seconds (default 120; anything but a positive whole number exits 2). If the run holding the lock started over 3 hours ago, later runs exit 1 and name it.

### Memory and disk watch (macOS)

`scripts/resource-watch.py` is meant to run every 15 to 60 minutes from a LaunchAgent (`StartInterval` 900 to 3600; 900 catches a runaway agent session sooner) and logs to `~/Library/Logs/resource-watch/`, or `RESOURCE_WATCH_DIR` when set (`samples.jsonl` and `events.jsonl` keep 7 days; `run.log` is the launchd output). Each run it:

- samples the memory footprint of every process (top's `MEM`, which counts compressed pages; `ps` RSS misses a leaker once it is compressed), swap, memory-pressure free % and disk free % (disk is a trend only; `cleanup-hung-processes.sh` owns low-disk alerts);
- restarts any of your own launchd services (the comma-separated label prefixes in `RESOURCE_WATCH_RESTART_PREFIXES`, such as `com.example`, matched on whole label segments so `com.example` never matches `com.exampleevil`; unset means it restarts nothing) whose process tree uses `RESOURCE_WATCH_RESTART_CEILING_MB` (default 2048) or more, with `launchctl kickstart -k`;
- under memory pressure (swap 80%+ used or under 20% free), posts a notification naming the biggest processes, the Docker VM included. It never kills or stops anything else;
- when `sandboxd` uses 150 MB or more (it idles near 3 MB), posts a "macOS permission stall" notification. That growth means a privacy (TCC) prompt is probably waiting unanswered, and every file open sandboxd gates, such as files on an external volume, hangs until someone answers it. It counts as an event, so a recurring stall is escalated like the others;
- adds up the memory of each agent session's process tree (a `claude` process whose environment names its thread in `T3CODE_THREAD_ID`, plus the shells, typecheckers, test runners and MCP servers it started). A thread at `RESOURCE_WATCH_THREAD_CEILING_MB` (default 4096) or more is reported, at most once an hour per thread, on stdin to `RESOURCE_WATCH_THREAD_ALERT_CMD` (run with bash, thread id in `$RESOURCE_WATCH_THREAD_ID`; for example a webhook that wakes whoever manages your agents), or, unset, to a notification. The report names the biggest processes in that tree. It never stops the session;
- when the same event (a restart of one service, or memory pressure) happens 3 times in 7 days, reports it with the evidence so someone fixes the root cause instead of the watch repeating the cleanup, once per event key per 7 days (restarts are keyed per service). The report goes on stdin to `RESOURCE_WATCH_ESCALATE_CMD` (run with bash, event key in `$RESOURCE_WATCH_KEY`; for example a script that files an issue), or, unset, to a notification and `recurring.log`. `recurring.log` rotates to a single `recurring.log.1` past 1 MB (the older backup is overwritten), and a report already in either file is never appended twice in its 7 days;
- forwards every alert to `RESOURCE_WATCH_GUARDIAN_CMD` when set (run with bash, report on stdin; for example `t3 thread send <thread> -`, so an agent acts on it): notifications from any step, the test guard's stops, and thread alerts and escalations whether they went to their own command or to a notification. Each subject (a service, a thread, an event key, or the alert title) is pinged at most once per 30 minutes. Pings are spooled as files in `guardian-spool/` and sent at the end of the run, within a 2-minute budget so the watch keeps its interval; a failed send stays in the spool and is retried next run, and a ping still unsent after a day is dropped (its banner already showed). Sent pings are recorded in `guardian-pings.jsonl`. Unset, alerts go only to their banner or command.

A run holds `.lock` in the log dir and touches it when it starts, so a run that starts while another is going skips with exit 0, or exits 1 when the holder started over 3 hours ago, so a wedged run shows up as a failing job. Known limit: touching `.lock` (or dating it in the future) hides a wedged run; recover by stopping the stuck run (`pkill -f resource-watch.py`), not by deleting the lock, which would let two runs work at once. Exit 1 also means an action or notification failed, a report could not be sent to `RESOURCE_WATCH_ESCALATE_CMD` or written to `recurring.log`, the machine could not be sampled, a thread alert could not be sent, a guardian ping could not be spooled, sent or recorded, or the guardian's 2-minute send budget ran out with pings still waiting (they go next run), or a setting such as `RESOURCE_WATCH_RESTART_CEILING_MB` or `RESOURCE_WATCH_THREAD_CEILING_MB` is not a whole number above 0. A restart that fails is recorded under the same `restart:<label>` key (marked "kickstart failed"), so a service that keeps needing a restart is escalated whether or not the restarts work.

`RESOURCE_WATCH_DRY_RUN=1` prints what it would do, including an escalation this run would trigger, and writes nothing to disk. A LaunchAgent for it runs `/usr/bin/python3 <your AEC checkout>/scripts/resource-watch.py` (when your checkout is on an external volume, launchd's python is denied access to it: point the agent at a clone on the internal disk instead, such as `~/.local/share/<runner-name>`, and have its command run `git -C <clone> pull --ff-only` before the script so the clone stays current) with `StartInterval` 900 to 3600, a `PATH` that finds whatever your escalation command needs, plus your `RESOURCE_WATCH_*` settings in `EnvironmentVariables`, and both output paths set to `~/Library/Logs/resource-watch/run.log`.

### Test-run memory guard

`scripts/resource-watch.py --test-guard` is meant to run every minute from its own LaunchAgent (`StartInterval` 60, same runner clone as the memory watch). It adds up the memory of each test run. A run is a `node` or `bun` process whose entry script is vitest's or jest's own from `node_modules`, absolute or relative (`npx vitest`, `npm exec` and `pnpm exec` start that script as a child, and the child is the run), plus every process under it, so workers count whatever their title. The guard reads each candidate's real argument list from the kernel, not the space-joined `ps` line, so a project path with spaces or dashes is read correctly and a script that only passes a runner's path along is not a run. An unfamiliar `node` option before the script, or an argument list that cannot be read, means the process is left alone. The guard never stops a process by accident, but a process of the same user that deliberately disguises itself as a test run (for example by retitling itself `node (vitest)`) can be stopped, and that is out of scope since it gains nothing it could not already do to itself. Vitest 3 renames its main process `node (vitest)` and each worker `node (vitest 1)` and so on; those titles count as runs too, so a worker left behind by a stopped runner is stopped on the next pass. A process that only mentions vitest in its arguments, such as a server given a `vitest.config.ts` or `--runner node_modules/jest/bin/jest.js`, or inline code run with `-e`, `-p`, `-pe`, `--eval`, `--print` or from stdin, is never a run. When all test runs together go over `RESOURCE_WATCH_TEST_BUDGET_MB` (default 12288), it stops the biggest runs, sending SIGTERM and then SIGKILL after 5 seconds, until the rest fit. If a run will not stop, the next biggest run is stopped too. Each signal goes only to the process that was measured: each pid's start time is checked again right before it is signalled, and a pid the system has reused since is left alone. `ps` is read in the C locale so its start times parse the same under any language setting. It then sends a notification and writes a `test-guard` event to `test-guard-events/` in the log folder. The next memory-watch run merges that event into `events.jsonl`, so repeated stops escalate like any other recurring cleanup, and the guard never waits on the memory watch's lock. It stops only test runs, which can always be run again, because they are what fills memory within minutes, faster than a 15-minute sample can report. With no test run going it only runs `ps`, so the 60-second interval costs next to nothing. `RESOURCE_WATCH_DRY_RUN=1` prints which runs it would stop. An invalid budget exits 1. The guard reads its own LaunchAgent's environment, so set `RESOURCE_WATCH_GUARDIAN_CMD` there too: without it a stop shows only the banner and the event, and the guard says so on stderr each time it stops a run.

A test run's size starts with its worker count. Vitest defaults to one worker per CPU core minus one (half the cores in watch mode), and `VITEST_MAX_WORKERS` replaces that default but not a repo's own `maxWorkers` setting (checked on Vitest 3.2.7), so a repo that sets `maxWorkers` keeps its number. On a shared machine set the variable in the agents' environment anyway, for example in the `env` block of `~/.claude/settings.json`.
