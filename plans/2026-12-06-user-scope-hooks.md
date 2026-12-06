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

## Failure model: state first, no rollback (design reset, round 3)

Rounds 1 to 3 kept finding holes in snapshot/restore rollback (a restore that deletes a link target, a state
write that fails after the settings were restored, empty lists pruned that the item never emptied). Rollback is
removed. The model is: record intent, then act, and make every operation re-runnable over the record.

1. **State first.** `install_item_hooks` computes every agent file's final content in memory, saves the item's
   state as a superset (old records plus the new ones, `created_event_lists`, the old version and file hash),
   then writes each settings file, then saves the exact state with the new version. A write that fails part-way
   raises and leaves the state covering whatever is live. The old version stays in the superset save, so the next
   install, upgrade or refresh sees the item as out of date and redoes it.
2. **Idempotent removal and repair.** `remove_item_hooks` works only from the recorded state: entries already
   gone are skipped, it writes a file only when its content changes, and it deletes the state last. Re-running the
   same uninstall, `aec hooks verify --repair` or install converges. There is no partial state to roll back.
3. **Prune only what this item created.** State records `created_event_lists` (`<agent>/<event>`) for each event
   list the install created. Only those are removed once empty. An empty list the user owns is never touched.
4. **Migration order.** `migrate_item_to_global` places the global copy, wires its hooks (a failure raises and keeps
   the repo copies and records), removes each repo's hooks, copy and record, then records the global install.
5. **Uninstall resumes.** `_purge_scope` removes a scope's hooks, files and record independently and idempotently.
   `aec uninstall <type> <name> -g --yes --repos all` processes the selected repos even when the global files are
   already gone, so the same command resumes after a partial failure.
6. **Symlinks.** User scope follows a symlinked `settings.json` (dotfiles) and keeps the link
   (`follow_symlinks=True`). Repo scope never does: a repo file linked to user settings is replaced by a real file
   in the repo (`atomic_write_*` defaults to `follow_symlinks=False`).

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
