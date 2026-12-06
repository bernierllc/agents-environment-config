---
status: approved
owner: agents-environment-config maintainers
---

# User-scope hooks for skills and org configs

Issue: bernierllc/agents-environment-config#242.

## Root cause

A skill's `hooks.json` installs per repo only. `install_item_hooks` resolves every path and every settings
file against `repo_root`, and a global skill install wires no hooks (`_dormant_hook_guard` refuses it). A hook
that must run in every session of a user, such as one that trims a plugin's SessionStart hook out of the
per-user plugin cache, has no aec-managed home: it is hand-installed, aec does not track it, and a new machine
or a settings reset loses it silently. Org items carry skills, so an org cannot ship it either.

## Incumbent

`aec/lib/hooks/installer.py` already does merge-never-clobber, content fingerprints, per-item state, drift
(`aec hooks verify --repair`) and removal. Nothing new is built: the same code runs with `repo_root` = the
user's home, and one new manifest field selects it.

## Design

- `hooks.json` gains a top-level `"scope": "repo" | "user"` (default `repo`).
- `scope: user` wires into `~/.claude/settings.json`, and `~/.gemini/settings.json` and `~/.cursor/hooks.json`
  only when that agent's config directory already exists (aec never creates an agent's directory in a user's
  home). Git hooks have no user scope.
- A user-scope manifest may not use `when`, `directories` or git hooks/events (all repo-relative); the validator
  rejects them.
- Commands render the script as an absolute path guarded by `if [ -f ... ]` for Claude and Gemini, so a missing
  script is dormant, not a failing hook (Cursor commands stay unguarded, as for repo scope). No `$CLAUDE_PROJECT_DIR`, no main-checkout fallback.
- State lives at `~/.aec/installed-hooks/<type>.<key>.json` with `source_scope: user`, so verify, repair and
  uninstall reuse the repo code path against the home directory.
- `aec install skill <name> -g` wires a user-scope skill; the dormant guard no longer counts user-scope hooks and
  stays for repo-scope hooks. A repo-scope install of a user-scope skill wires nothing and says to use `-g`.
- `aec uninstall skill <name> -g` removes the recorded entries and state.
- `aec hooks verify [--repair]` also checks user-scope state in the home directory.
- Org: an org `skills` item that names the skill already installs it through `_install_single_item`; the global
  scope now wires its user-scope hooks, covered by an apply test against a temp HOME.

## Steps

1. Schema, validator, dormant count (tests).
2. Installer and renderer user-scope branch, state `source_scope` (tests against a temp HOME).
3. Install, uninstall, verify and repair wiring (tests).
4. Org apply test, docs (README/hook authoring doc), PR into `staging`.

## Out of scope

- A downstream org catalog entry that ships a user-scope skill (separate repo, follows this).
- Unrelated cleanups noticed while working (plan-label marker copying, worktree-pruning exit codes): separate PRs.
- Known limit, same as repo scope: a hook entry that exactly matches one already in the settings file is treated
  as aec's own, so uninstall removes it. Distinguishing a hand-written identical entry needs an ownership marker in
  the settings schema; follow-up.
