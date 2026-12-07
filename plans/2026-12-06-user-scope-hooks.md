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

## Failure model: ownership is in the settings file (design reset, round 6)

Rounds 1 to 5 kept finding holes in state that recorded intent or tried to recover a crash between a write and its
checkpoint (rollback, then a pending record, then reconcile). The state could not prove ownership, so every fix grew
the recovery machinery. Round 6 moves the proof into the file AEC writes: a simplification of the same requirements,
not a changed requirement.

1. **Marker ownership.** Every settings entry AEC writes (Claude, Gemini, Cursor) ends each `command` with the shell
   comment `# aec:<type>.<key>`. All three agents run a hook as `<shell> -c <command>`, which makes the comment inert
   (checked against Gemini's `hookRunner`, Cursor's terminal executor and Claude's `sh -c`, and in bash, zsh and sh).
   Uninstall, install (retiring a previous render) and repair remove an entry only when it carries the item's marker,
   so ownership is read from the file and a crash anywhere leaves nothing a re-run cannot find. There is no
   `pending_write`, no `reconcile_pending` and no `pending_install`. Removal works per command: a user's command
   added beside ours in a matcher group stays. Two kinds of hook cannot carry a marker: exec form (`args` present,
   so `command` is an executable path) and hooks with no command (prompt hooks). Round 7 (requirement change,
   option c, accepted by the Traffic Cop): validation refuses them at user and repo scope, naming the skill, the
   hook and the reason; nothing is skipped silently. Supporting them is step 6. Git blocks are recorded in state
   before they are written, because removal visits only recorded blocks.
   A settings link retargeted since install makes install, uninstall and verify refuse (`refuse_retargeted_links`,
   using the `settings_file` each record names); nothing is written or cleaned through a link, and the user
   points it back. Known limit: a legacy (pre-marker) group that holds a user's own sibling command is not
   removed, because legacy entries are matched as whole groups.
1a. **Recovery contract (round 8, option c).** Crash recovery is "re-run install", which is idempotent because
   ownership is the marker. The state record is never trusted to be complete. When a record is missing, has no
   completion version, or its saved version or manifest hash differs from the source today, verify reports STALE
   (never OK) and repair re-runs the install. Uninstall and reinstall act only on marker-identified entries inside
   the settings file the path resolves to now. For a settings path that is a symlink whose recorded target is moved
   or was never saved (an install that wrote through it and failed before its first record), install, uninstall
   and verify refuse and write nothing; the message says how to finish by hand. No new persistence points are
   added. A command that cannot take a trailing ` # aec:<key>` without changing what it does (it ends in a
   backslash) is unmarkable like the other forms and is refused at validation, as are empty `hooks` groups and
   non-object entries. The marker counts as ownership only in shell comment position (not after an escaped
   space), and an outdated record is reported STALE even when a hook also reads MISSING. Known limitation: the
   contract holds while the environment is unchanged between the interruption and the re-run; the rest is split
   into `2026-12-07-hook-install-crash-recovery.md`.
2. **State is a map, not a proof.** State names the agents and files to look in (saved before the first write), keeps
   the per-hook records that drift compares, and lists the event lists the install created. It is saved after each file
   is written; the item version and file hash change last, so an interrupted install reads as out of date (verify
   reports STALE, repair re-runs it). `remove_hooks_for_item` always scans, even when state lists no hooks, so an install
   that wrote but never recorded is still removed.
3. **Legacy entries (written before the marker).** An unmarked entry is removed only when the item's own record names
   its fingerprint and no other item records the same one (released versions deduped identical entries across items,
   so those stay until the last owner goes). Reinstall or repair of a legacy install replaces the unmarked entry with a
   marked one. The legacy path is covered by tests and can be deleted once no pre-marker release is in use.
4. **One agent per resolved file.** User scope refuses (a `ValueError`, nothing written) when two agents' settings
   resolve to one file, or when a followed link's resolved directory does not exist, so no entry or event list can
   belong to an agent that does not own it and no removed agent directory is recreated.
5. **Prune only what this item created, where it created it.** `created_event_lists` holds
   `<agent>::<resolved settings file>::<event>`; a list is removed once empty only for the agent and file it names, and
   a retargeted link leaves the new file alone. The file is stored relative to the repo or home root when it lies
   inside it, so state survives moving a repo; only a link that leaves the root is stored absolute. A crash can leak
   an empty list the install created; it never removes one the user made.
6. **Idempotent removal and repair.** `remove_item_hooks` skips entries already gone, never recreates a missing file,
   and deletes state last.
7. **Retirement never creates.** Retiring an agent's entries edits a file that exists; a missing settings file or
   agent directory is not recreated, and the agent's records are dropped.
8. **Migration order.** `migrate_item_to_global` places the global copy, wires its hooks (a failure raises and keeps
   the repo copies and records), removes each repo's hooks, copy and record, then records the global install.
9. **Uninstall resumes.** `_purge_scope` is idempotent per scope; `--repos all` runs even when the global files are
   already gone.
10. **Symlinks.** User scope follows a symlinked settings file by explicit parameter (`follow_symlinks=True`) and keeps
    the link. Repo scope runs `aec.lib.confine.escapes` on every settings target before any write and refuses a
    symlink on the path. The legacy repo setup writer (`write_hook_config`) uses the same check and the atomic writer.

### Known behaviour: an identical hook in two items runs twice

The marker is part of the command, so two items that declare the same hook each get their own entry and the hook runs
once per item. This is pinned by `test_two_items_with_an_identical_hook_each_get_an_entry_and_both_run`. Before the
marker, identical entries were deduped and uninstalling one item could delete the other's hook, which is the bug class
this design removes. Running twice is the safer failure. Step 5 below files dedup properly.

## Steps

1. Schema, validator, dormant count (tests).
2. Installer and renderer user-scope branch, state `source_scope` (tests against a temp HOME).
3. Install, uninstall, verify and repair wiring (tests).
4. Org apply test, docs (user-scope example and restrictions in `docs/contributors/adding-hook-support.md`), PR into `staging`.
5. (Follow-up, owner: agents-environment-config maintainers) Dedup an identical hook declared by several items: share
   one marked entry with an owner list (`# aec:a.x,b.y`), removed when the last owner goes. Ships with a release that
   drops the legacy unmarked path. Separate PR; not needed for this one.
6. (Follow-up, owner: agents-environment-config maintainers) Prompt and exec-form hooks: a way to own an entry
   that has no shell `command` to mark (for example a sidecar ownership record keyed by entry content, or a marker
   field each agent tolerates). Until then they are refused at validation for claude, gemini and cursor.

## Out of scope

- A downstream org catalog entry that ships a user-scope skill (separate repo, follows this).
- Unrelated cleanups noticed while working (plan-label marker copying, worktree-pruning exit codes): separate PRs.
- A hand-written entry identical to aec's is no longer taken as aec's: ownership is the marker, so uninstall leaves it.
  Entries written before the marker are removed by recorded fingerprint (failure model item 3).
