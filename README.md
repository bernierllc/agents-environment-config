# `aec` — the package manager for AI-coding workspaces

> **One CLI, every agent.** Install rules, skills, and agents once. Set up new projects in seconds. Catch port collisions and test leaks before they bite. Cross-agent — Claude Code, Cursor, Codex, Gemini, Qwen.

```bash
git clone https://github.com/bernierllc/agents-environment-config.git
cd agents-environment-config
pip install -e .
aec install
```

> This is a **template repository**. Project-specific content goes in each project's `AGENTS.md` (or `AGENTINFO.md` in projects set up before AEC moved to AGENTS.md) — not here.

## What you get

| | What it does |
|---|---|
| **Cross-agent rule sync** | Write rules once. AEC ships them to Claude (`CLAUDE.md`), Cursor (`.mdc` w/ frontmatter), Codex (`AGENTS.md`), Gemini, and Qwen — formatted correctly for each, parity-checked on commit. |
| **Catalog package manager** | `aec install / uninstall / list / search / outdated / upgrade` for skills, rules, and agents. Semver dependencies, dismissals, and an automatic prompt to promote per-repo installs to a single global one once you've used it in N repos. |
| **Project bootstrapper** | `aec setup` drops agent files, lint/typecheck hooks (TS, Rust, Python, Go, Ruby), git essentials (`.gitignore`, CI, dependabot, PR/issue templates, LICENSE, CODEOWNERS), `.aec.json`, and Raycast launchers. |
| **Multi-project ops** | A central port registry (no more `:3000` collisions), test framework detection, scheduled cross-project test runs (launchd, cron, Task Scheduler), profiling, leak detection, and opt-in parallel lanes. |
| **Discovery + governance** | `aec discover` finds the agent/skill/rule files you already had and brings them under management. Org admins can publish a single YAML of required, blocked, and pinned items. |

Cross-platform: macOS, Linux, Windows (NTFS junctions, no admin needed). All driven by one [`agents.json`](agents.json) source of truth.

## Quick start

> **New to Python/pip?** `pip` requires Python 3.10+. See the [official pip installation guide](https://pip.pypa.io/en/stable/installation/).

```bash
git clone https://github.com/bernierllc/agents-environment-config.git
cd agents-environment-config
pip install -e .

aec install              # full setup
aec install --dry-run    # preview first
```

After `aec install` you'll have:

- `~/.agent-tools/{rules,agents,skills,commands}/` — central tooling shared by every agent
- Agent-specific symlinks for Claude (`~/.claude/`) and Cursor (`~/.cursor/`)
- User preferences: projects directory, plans directory, port registry, test scheduler, report viewer

Then point `aec` at any project — new or existing:

```bash
aec setup my-new-project
aec setup /path/to/existing/project
aec setup --all                       # walk your projects directory
```

`aec setup` detects your stack, drops agent files, installs lint hooks, registers ports, finds existing skills/agents/rules, and offers to fill in missing git essentials.

## Supported agents

AEC handles the format differences between agents automatically. You write rules once; each agent gets them in the format it expects.

| Agent | Instruction file | Detection | Hooks | Description |
|-------|------------------|-----------|-------|-------------|
| Claude Code | `CLAUDE.md` | `claude` command or `~/.claude` | Yes | Anthropic's CLI coding agent |
| Cursor | `.cursor/rules/*.mdc` | `cursor` command or `/Applications/Cursor.app` | Yes | AI-first IDE with Cursor rules |
| Codex | `AGENTS.md` | `codex` command | No | OpenAI's coding agent |
| Gemini CLI | `GEMINI.md` | `gemini` command | Yes | Google's CLI coding agent |
| Qwen Code | `QWEN.md` | `qwen` command | No | Alibaba's coding agent |

All non-Cursor agents read `.agent-rules/*.md` (plain markdown). Cursor reads `.cursor/rules/*.mdc` (with YAML frontmatter). AEC keeps both in sync from a single source. See [Rules architecture](docs/users/rules-architecture.md).

Adding another agent is one JSON entry — see [Adding agent support](docs/contributors/adding-agent-support.md).

## Solo, team, or org

- **Solo.** Clone, `aec install`, done. Every project picks up a coherent set of rules, agents, skills, and MCP servers.
- **Team.** Share `.agent-rules/` and `.cursor/rules/` across machines. AEC's parity check catches drift between formats.
- **Org.** IT/admin teams publish an **org config** — a single YAML describing required, recommended, blocked, and pinned items, plus default preferences. Users enroll with `aec org enroll <path>`. AEC never hosts org configs; each org publishes their own. (Phase 1, behind `pip install aec[org-configs-preview]`.) See [Org configs for users](docs/users/org-configs.md) and [Authoring org configs](docs/orgs/authoring-org-configs.md).

## Command cheat sheet

```bash
# Install / update
aec install                  # full setup
aec install <type> <name>    # one skill / rule / agent
aec update && aec upgrade    # fetch + apply upgrades
aec doctor                   # health check; also fails if a server listed in settings.required_mcp_servers is missing from an installed client

# Projects
aec setup [path]             # track a project
aec setup --all              # track everything in your projects dir
aec list                     # show installed items
aec search <term>            # search catalog

# Ports
aec ports list | check | register | unregister | validate

# Authority (who may act without the human owner)
aec authority compile policy.yaml [--out PATH]   # validate, write authority.json
aec authority check <action.target.env> --actor <role> [--gate <name>=pass|fail]...
                             # exit 0 agent, 1 human, 2 veto window; example: examples/authority/
                             # anything unproven answers human; a *.*.* entry must be human

# Tests
aec test run [-g]            # local / scheduled cross-project
aec test schedule            # set up automated daily runs
aec test report [-g]         # latest results

# Discovery
aec discover [-g]            # find existing items matching the catalog

# Instruction files
aec migrate agents-md [path] # move a project from AGENTINFO.md to AGENTS.md
aec rollback                 # list, inspect and undo recorded changes
```

Full reference: [CLI commands](docs/users/cli-reference.md).

## Project instructions: AGENTS.md

`aec setup` writes one shared instructions file, `AGENTS.md`. Codex and Cursor read it directly, and so does [Claude Code](https://code.claude.com/docs/en/memory#agents-md). `CLAUDE.md`, `GEMINI.md` and `QWEN.md` are one-line `@AGENTS.md` imports, with room below for anything specific to that agent. Every agent loads your project instructions directly, and there is one file to edit.

Projects set up by earlier AEC versions keep their `AGENTINFO.md` layout: AEC detects it and never changes it unless you ask. To move one over:

```bash
aec migrate agents-md --dry-run ~/projects/my-project   # see what would change
aec migrate agents-md ~/projects/my-project             # or --all for every tracked project
aec migrate agents-md --tidy-with codex                 # optional: an agent removes duplication
```

The migration is deterministic: AEC moves `AGENTINFO.md` into `AGENTS.md`, keeps anything you added to the per-agent files, and fixes references to `AGENTINFO.md`. An agent runs only if you pass `--tidy-with`, and you see its prompt first. Every change is recorded with before/after hashes under `~/.agents-environment-config/rollbacks/`, on every OS:

```bash
aec rollback                 # list recorded changes and browse them
aec rollback show <id>       # what a change did and what undoing it would do
aec rollback apply <id>      # restore the exact previous bytes
```

If a file changed after AEC recorded the change, `aec rollback apply` shows the diff and asks before overwriting it. An undo is itself recorded, so rolling back a rollback redoes the change. To keep writing the old layout in new projects: `aec preferences set instructions_layout agentinfo`.

## Plugins

AEC manages a fifth item type — **plugins** — alongside skills, rules, agents, and packages.

```bash
aec install plugin <name|url>   # install a plugin
aec uninstall plugin <name>     # remove a plugin
```

Plugins also appear in `aec list`, `aec info plugin <name>`, `aec search`, `aec outdated`, `aec export`, and `aec apply`.

### Install types

Each plugin declares its `install_type` in a `plugin.json` manifest:

- **`marketplace`** — Claude-only; AEC runs the marketplace install command after you confirm (or pass `--yes`).
- **`per-tool`** — per-agent install; if the plugin provides a `run` command, AEC runs it after confirmation; otherwise it prints `steps` as instructions only.
- **`external`** — AEC **never executes anything**; it prints the publisher's download URL and instructions verbatim.

### Never-auto-install guarantee

AEC never auto-installs any plugin. Installing a `marketplace` or `per-tool` plugin only runs its commands after explicit user confirmation (or `--yes`). `external` plugins are always instructions-only — no execution, ever.

The one exception is keeping already-installed `marketplace` plugins current: `aec update` and `aec upgrade` run Claude Code's own plugin commands without an extra prompt (below). They still respect `plugins.execution instructions-only` and `aec upgrade --dry-run`.

### Keeping marketplace plugins current

Claude Code owns the versions of `marketplace` plugins, so AEC asks it rather than trusting the version pinned in the catalog:

| AEC command | Claude Code command it runs |
|---|---|
| `aec update` | `claude plugin marketplace update <marketplace>` for each AEC-installed plugin's marketplace |
| `aec upgrade` | `claude plugin update <plugin>@<marketplace>` for each one (a no-op when already current); records the version Claude Code reports |
| `aec outdated` | nothing — marketplace plugins are listed as managed by Claude Code, since Claude Code has no check-only command |

Restart Claude Code after an upgrade to load updated plugins. Skills, rules and hooks have no Claude Code manager; AEC keeps updating those itself.

To downgrade every plugin to print-only (no execution even for `marketplace`/`per-tool`):

```bash
aec config set plugins.execution instructions-only   # print steps only, never run
aec config set plugins.execution default             # restore confirm-then-run
```

AEC installs a plugin only to the agents that both the plugin `supports` and are detected in your project.

Plugin publishers: ship a `plugin.json` loadout alongside your plugin. See [docs/loadout/](docs/loadout/) for the schema and examples.

## Documentation

**Using AEC**

- [CLI reference](docs/users/cli-reference.md)
- [Catalog: installing skills, rules, agents](docs/users/catalog.md)
- [Discovery](docs/users/discovery.md)
- [Lint hooks](docs/users/lint-hooks.md)
- [Port registry](docs/users/ports.md)
- [Test runner & scheduler](docs/users/test-runner.md)
- [Git essentials phase](docs/users/git-essentials.md)
- [`.aec.json` schema](docs/users/aec-json.md)
- [Preferences & local config](docs/users/preferences.md)
- [Org configs](docs/users/org-configs.md)
- [Headless usage for agents](docs/users/headless.md)
- [Raycast integration](docs/users/raycast.md)
- [Rules architecture](docs/users/rules-architecture.md)
- [Troubleshooting](docs/users/troubleshooting.md)

**Contributing**

- [Architecture](docs/contributors/architecture.md)
- [Generation pipeline](docs/contributors/generation-pipeline.md)
- [Testing](docs/contributors/testing.md)
- [Adding agent support](docs/contributors/adding-agent-support.md)
- [Adding hook language](docs/contributors/adding-hook-support.md)
- [Adding git provider](docs/contributors/adding-git-provider-support.md)
- [Adding test framework](docs/contributors/adding-test-framework-support.md)

## Repository layout

```
agents-environment-config/
├── aec/                  # Python CLI package
├── .agent-rules/         # Rules without Cursor frontmatter (generated)
├── .cursor/rules/        # Rules with frontmatter (source of truth)
├── .claude/{agents,skills}/   # Submodules: agency-agents, skills
├── agents.json           # Single source of truth for agent definitions
├── templates/            # Files copied into your projects (CLAUDE.md, etc.)
├── scripts/              # Setup, hooks, validators
├── raycast_scripts/      # Raycast launchers (parity-checked with scripts/)
└── docs/                 # User & contributor docs
```

## Trade-offs

| Benefit | Cost |
|---|---|
| Consistent rules across every agent | Maintain two file versions (`.mdc` + `.md`) |
| ~5% token savings per rule for non-Cursor agents | Pre-commit parity validation |
| User-extension points in `~/.agent-tools/` | A directory layout to learn |

## Related repos

- [agency-agents](https://github.com/bernierllc/agency-agents) — agent definitions
- [skills](https://github.com/bernierllc/skills) — skill definitions

## Security

- Never commit `.env` files. API keys go in `.env` (copy from `.env.template`).
- Review API key permissions — use least-privilege access.

## Hooks

On first installation, hook-bearing items ask whether to enable their hooks.
Items can also declare resource directories: AEC suggests the default, accepts a
custom repository-relative location, and creates it even if hooks are declined.
Locations are shared in `.aec/directories.json`; reinstalls, upgrades, and repairs
reuse saved choices. `-y` accepts defaults, while explicit `--answers` values take
precedence (for example `install.directory.verification` and
`install.hooks.enable.skill.verification-writer`). Once a shared location is saved,
installation rejects a different location: reuse the saved path or omit that
answer. Moving shared resources and their installed consumers is not an install
operation. Unmet detection conditions are reported, never silently
skipped. See [declaring hook resources](docs/contributors/adding-hook-support.md).

Hooks are **repo-scoped** by default — a skill's hooks are wired into `<repo>/.claude/settings.json` at install time, so a global install wires no hooks, unless the skill declares `"scope": "user"` (see User-scope hooks below).

- **`aec hooks verify`** — reports recorded hooks that have drifted out of the settings files (e.g. an out-of-band edit clobbered them). Add **`--repair`** to re-wire the missing hooks from source. `aec doctor` also surfaces a drift count across all tracked repos.
- **Installing a hook-bearing skill globally** (`aec install skill <name> --global`) warns that its repo-scope hooks stay dormant and lets you bail. Non-interactive runs must pass `--allow-dormant-hooks` to proceed.
- **User-scope hooks:** a skill whose `hooks.json` sets `"scope": "user"` is wired into your own agent settings (`~/.claude/settings.json`, plus `~/.gemini/settings.json` and `~/.cursor/hooks.json` when those directories exist) by `aec install skill <name> --global` or an org config item that names it. It merges into existing settings, `aec hooks verify --repair` restores it, and `aec uninstall skill <name> --global` removes it. User-scope manifests cannot use `when`, `directories` or git hooks; a repo install of such a skill wires nothing.
- **Uninstalling globally** never removes a repo-scoped copy of the item without consent. `aec uninstall <type> <name> --global` lists every repo that owns its own copy and asks; non-interactive runs select with `--repos all|none|<paths>` (default `none`).

### Hook key repair

Earlier versions of AEC wrote `.claude/settings.json` with camelCase hook keys (e.g., `postToolUse`) instead of the PascalCase keys Claude Code requires (`PostToolUse`). AEC automatically detects and fixes this in all tracked repos when you run `aec install`, `aec update && aec upgrade`, or `aec doctor`. No manual editing needed.
