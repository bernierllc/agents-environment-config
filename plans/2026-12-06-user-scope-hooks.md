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

## Failure model: record what was written, no rollback (design reset, rounds 3 and 4)

Rounds 1 to 4 kept finding holes in rollback and in state that recorded intent. Rollback is removed and the state
is written from what actually reached disk. The model: act, then record what was written, and make every operation
re-runnable over the record.

1. **Written record.** `hooks_installed` and `created_event_lists` hold only what AEC wrote to a file. The install
   computes each file's final content in memory, writes it, then saves the state for that file (checkpoint per
   settings file, per git block). A write that fails leaves a record that covers exactly what is live. The item
   version and file hash change last, so an interrupted install still reads as out of date and a re-run finishes it.
   Intent is never recorded: an entry or event list AEC did not write is never removed by uninstall, verify or repair.
   **Pending record (round 5).** Before a settings file is written the planned records, retired entries and event
   lists are saved as `pending_write`, and `pending_install` names the version being installed. `reconcile_pending`
   (run first by install, uninstall, verify and repair) checks the file: every planned entry present and no retired one
   means the write landed and the plan becomes the written record; otherwise the old record stands. A failed save
   after a landed write is therefore recovered, and an install that never finished its last checkpoint verifies as
   STALE until repair re-runs it.
2. **One agent per resolved file.** User scope refuses (a `ValueError`, nothing written) when two agents' settings
   resolve to one file, so a shared entry or event list can never belong to only one of them. Each record carries the
   resolved file it was written to (`settings_path`), and so does each created event list
   (`<resolved file>::<event>`); co-ownership is judged per resolved file.
3. **Idempotent removal and repair.** `remove_item_hooks` works only from the record: entries already gone are
   skipped, a file that is gone stays gone, and the state is deleted last.
4. **Retirement never creates.** Retiring an agent's entries edits a file that exists. A missing settings file or
   agent directory (user removed it) is not recreated; the agent's records are dropped even when another item
   co-owns the entry (co-ownership only stops a live payload being deleted). A followed user link whose resolved
   directory does not exist is refused before any write, so no agent directory is recreated through a dangling link.
5. **Prune only what this item created, where it created it.** `created_event_lists` names the lists the install
   created and the resolved file they are in; only those are removed once empty. Uninstall, install and prune act on
   a record or list only while the agent's settings still resolve to the file it names; a retargeted link leaves the
   new file alone.
6. **Migration order.** `migrate_item_to_global` places the global copy, wires its hooks (a failure raises and keeps
   the repo copies and records), removes each repo's hooks, copy and record, then records the global install.
7. **Uninstall resumes.** `_purge_scope` is idempotent per scope; `--repos all` runs even when the global files are
   already gone.
8. **Symlinks.** User scope follows a symlinked settings file by explicit parameter
   (`follow_symlinks=True`) and keeps the link. Repo scope runs `aec.lib.confine.escapes` on every settings target
   before any write and refuses a symlink on the path (file or parent directory). The legacy repo setup writer
   (`write_hook_config`) uses the same check and the atomic writer.

## Steps

1. Schema, validator, dormant count (tests).
2. Installer and renderer user-scope branch, state `source_scope` (tests against a temp HOME).
3. Install, uninstall, verify and repair wiring (tests).
4. Org apply test, docs (user-scope example and restrictions in `docs/contributors/adding-hook-support.md`), PR into `staging`.

## Out of scope

- A downstream org catalog entry that ships a user-scope skill (separate repo, follows this).
- Unrelated cleanups noticed while working (plan-label marker copying, worktree-pruning exit codes): separate PRs.
- Known limit, same as repo scope: a hook entry that exactly matches one already in the settings file is treated
  as aec's own, so uninstall removes it. Distinguishing a hand-written identical entry needs an ownership marker in
  the settings schema; follow-up.
