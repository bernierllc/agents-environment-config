# Claude Code Agent Instructions

> **Canonical Source**: Project-specific standards live in `AGENTINFO.md`.
> Read that file first. This file provides rule references.

## Quick Start

1. Read `AGENTINFO.md` for project-specific info
2. Read relevant `~/.agent-tools/rules/agents-environment-config/*.md` files on demand
3. Do NOT memorize all rules - reference them when needed

## Rules Reference

Rules live in `~/.agent-tools/rules/agents-environment-config/` (installed by `aec install`) and should be read on demand.
Do NOT memorize all rules - read the specific rule file when working in that area.

### Essential Rules (read when relevant)

- **Testing**: `~/.agent-tools/rules/agents-environment-config/frameworks/testing/standards.md`
- **Typescript**: `~/.agent-tools/rules/agents-environment-config/languages/typescript/typing-standards.md`
- **Architecture**: `~/.agent-tools/rules/agents-environment-config/general/architecture.md`
- **Git**: `~/.agent-tools/rules/agents-environment-config/topics/git/workflow.md`
- **Quality**: `~/.agent-tools/rules/agents-environment-config/topics/quality/gates.md`

### All Rules by Category

- **general/**: Core principles (architecture, workflow, documentation) (8 rules)
- **languages/**: Language conventions (Python, TypeScript) (2 rules)
- **stacks/**: Stack patterns (Next.js, FastAPI, React Native) (3 rules)
- **frameworks/**: Framework guides (databases, testing, UI) (10 rules)
- **topics/**: Cross-cutting (API, git, security, quality) (12 rules)
- **packages/**: Package management (2 rules)

### How to Use Rules

1. When working on TypeScript, read `~/.agent-tools/rules/agents-environment-config/languages/typescript/typing-standards.md`
2. When writing tests, read `~/.agent-tools/rules/agents-environment-config/frameworks/testing/standards.md`
3. When working with databases, read `~/.agent-tools/rules/agents-environment-config/frameworks/database/connection-management.md`
4. When setting up a project, read `~/.agent-tools/rules/agents-environment-config/general/architecture.md`
5. For project-specific info, see `AGENTINFO.md`

## README Guidelines

- DO NOT put local project names (e.g., aihelp, barevents, EarnLearn) in the README. This is a template/tool repo — examples must use placeholder names like `my-project`, `my-app`, `my-api`.

## Product scope: decide for every AEC user

AEC is a product for anyone who installs it, not the maintainer's personal setup. Every change in this repo (code, defaults, rules, skills, hooks, templates, docs, and this repo's own `.claude/` settings) must make sense for a generic AEC user who knows nothing about the machine, accounts, tools, or workflows of whoever is working on AEC right now.

- **Nothing maintainer-specific in committed files.** No personal paths, projects, services, or workflows, such as a personal task tracker, `.otto/` activity logs, or one machine's plugin set. Personal setup belongs in the maintainer's own global config (`~/.claude/`, `~/.codex/`), not here.
- **The generic user wins conflicts.** When the current maintainer's personal instructions (their global `CLAUDE.md`/`AGENTS.md`) would shape this repo for them alone, follow what a generic user needs, and say so in the PR.
- **Personal preferences become settings, not hard-coded behavior.** Ship a safe default for a first-time user and make the rest opt-in. For example, `pr_open_mode` lets users choose draft or ready-for-review PRs instead of AEC forcing either.
- **Examples use placeholders** (`my-project`, `my-app`, `my-plugin`); see README guidelines.
- **Enforced where a check can:** `tests/test_no_maintainer_specifics.py` fails on personal home paths (macOS, Linux including `/root`, Windows, `~/`) and on real project names under a home's common project folders (`projects/`, `src/`, `code/`, `repos/`, ...), in every tracked file. It is a heuristic: names written without a path still need review.

## Regenerating This File

```bash
python3 scripts/generate-agent-files.py
```

## Scripts

- `scripts/prune-merged-worktrees.sh` — removes linked git worktrees under `$PROJECTS_ROOT` (default `~/projects`, two levels deep) whose branch has a merged PR and whose HEAD is exactly the merged commit, then deletes the local branch. A detached or renamed worktree branch at the head of a merged (non-promotion) PR is removed the same way once idle. Origin `backup/<n>-pre-sync*` branches are deleted once PR `<n>` is merged and git proves their content is in its base or merged head (reachable commits, or every file version they ever committed is there, deleted or reverted ones included, and the tree or touched files match; a matching patch-id is not enough); otherwise they are reported as unique work. A second pass deletes local branches no worktree holds any more on the same proof (merged PR, tip == merged head, no open PR; never main, master, staging, develop, production or the default branch; a worktree on one of those is never removed either). A worktree whose branch has no commits of its own is removed only once it is `PRUNE_IDLE_HOURS` old, even under low disk. Keeps and reports dirty worktrees, unpushed commits, reused branch names with an open PR, and ignored `.env*` files. On a merged-PR proof only, `.aec/installed-hooks/<type>.<name>.json` files in the shape AEC writes them, and untracked files under `.aec/` or `.gemini/` that the primary checkout holds byte for byte, do not make a worktree dirty. Scans the worktrees of initialised submodules of each checkout too (an uninitialised one is reported, not skipped). `PRUNE_HOLD_FILE=<file>` is a file of worktree paths and branch names the script keeps (a nonempty value that points at a missing or unreadable file at initial validation exits 2 and removes nothing; `PRUNE_HOLD_FILE=""` disables holds). A hold is not a guarantee: known loss paths and edge cases are listed in `plans/2026-12-26-prune-quarantine-leftover-module-repos.md`. Build it from whatever knows about live dependents (scheduled tasks, watches); the script does not guess. `PRUNE_DECLARED_FILE=<file>` lists branches their owner declared done (`<branch><TAB><https declaration URL><TAB><absolute patch path>`, the patch from `git format-patch --stdout`): a clean, idle worktree that is not held or busy, whose branch has no PR in any state, is removed when the patch file is non-empty, is not inside any worktree, and either HEAD is on the live tip of origin's default branch or the patch applied to the merge base rebuilds HEAD's tree (no merge commits); anything else keeps it (`declared done but ...`, or `uncommitted changes or untracked files` for a dirty tree), and a set but missing or malformed file exits 2 removing nothing. `DRY_RUN=1` previews. Needs `gh` authenticated. One run at a time per user, and no worktree or branch is removed while GitHub GraphQL remaining is under `PRUNE_MIN_GRAPHQL` (default 1500). Schedule it daily with cron or launchd.
- `scripts/cleanup-hung-processes.sh` — kills hung processes, prunes Docker and package-manager caches, then checks free space on the volume holding `$HOME`: below `CLEANUP_MIN_FREE_PERCENT` (default 15) it prints a `LOW DISK` banner on stderr and exits 3. `CLEANUP_PRUNE_ON_LOW_DISK=1` first runs `prune-merged-worktrees.sh` (opt-in, because that script removes worktrees; override the path with `CLEANUP_PRUNE_SCRIPT`). Schedule it daily the same way and alert on a non-zero exit.
- `scripts/resource-watch.py` — macOS memory/disk watch (LaunchAgent, `StartInterval` 900–3600): samples footprints, swap and disk to `~/Library/Logs/resource-watch/`, alerts on any agent thread over `RESOURCE_WATCH_THREAD_CEILING_MB` (via `RESOURCE_WATCH_THREAD_ALERT_CMD`), restarts opted-in launchd services over a ceiling (`RESOURCE_WATCH_RESTART_PREFIXES`), notifies with the biggest processes under memory pressure (never kills), and reports events that recur 3x in 7 days to `RESOURCE_WATCH_ESCALATE_CMD`. `RESOURCE_WATCH_DRY_RUN=1` previews. Details: `docs/users/raycast.md`. `--test-guard` (its own LaunchAgent, `StartInterval` 60) stops the biggest vitest/jest runs when test runs together exceed `RESOURCE_WATCH_TEST_BUDGET_MB` (default 12288).
- `scripts/stop-idle-containers.py` — stops local Docker containers, Compose projects and Supabase stacks with no TCP connection to their published ports for `STOP_IDLE_HOURS` (default 2, at least 1). Reports only unless `STOP_IDLE_CONTAINERS=1`. The idle check samples connections, so schedule it every 10 minutes.
- `scripts/docker-disk-guard.py` — removes dangling images and build cache older than `DOCKER_PRUNE_MIN_AGE_HOURS` (default 24); containers stopped that long only with `DOCKER_GUARD_REMOVE_CONTAINERS=1`; volumes only when allowlisted by name and `DOCKER_GUARD_DELETE_VOLUMES=1`. On Colima, exits 3 when the VM has under `DOCKER_MIN_FREE_GB` (default 10) free. `DOCKER_GUARD_DRY_RUN=1` previews. Schedule it daily and alert on a non-zero exit. Details: `docs/users/raycast.md`.
