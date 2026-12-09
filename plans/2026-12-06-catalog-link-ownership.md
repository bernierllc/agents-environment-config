---
status: approved
owner: agents-environment-config maintainers
---

# Catalog-link ownership: only remove, replace or adopt links AEC made

## Why this plan exists

PR #241 (stop linking the whole agent catalog into `~/.claude/agents`) went through four review rounds, all with P1s about deciding which `agents-environment-config` links are AEC's. In round 3 the PR tried to fix every path with one shared ownership classifier. Round 4 found that classifier was still wrong in new ways: it normalized `..` before resolving, it was not slot-aware, and it trusted a record that was itself filled by substring. Round 4 also found three defects that were already on `staging` before the PR. Under the adversarial-review DESIGN RESET, #241 was narrowed back to its core change. That change uses one exact-target check for the one slot it touches, `~/.claude/agents/agents-environment-config`. The defects that already existed come here.

The requirement every path below fails is the same one: **AEC may remove, replace or adopt a link only when it can show AEC made that exact link in that exact slot.** A link it cannot prove is AEC's is reported and left alone.

## Defects (each was already on `staging` when #241 forked; locations as of `8bf11668`)

1. **Substring adoption into the ownership record.** `aec/lib/managed_symlinks.py` `_legacy_store()` adopts any link in nine slots whose target contains one of `_LEGACY_SUBSTRINGS`. `persist_legacy_migration()`, called by every non-dry-run `aec agent-tools setup`, writes that adoption to disk. From then on, `is_our_symlink()` treats a user's link such as `~/my/agents-environment-config-fork` as AEC's. Doctor flags it, and cleanup paths that trust the record delete it.
2. **Marker-based recursive rollback.** `aec agent-tools rollback` (`aec/commands/agent_tools.py`, line 360) deletes all of `~/.agent-tools/` with `shutil.rmtree` when `.aec-managed` exists. That includes anything the user put there after migration (their own rules, agents or commands directories), and leaves dangling any link into it. #241 fixed the shell twin, `scripts/rollback-agent-tools.sh`: it deletes nothing, restores a backed-up link into an empty slot, replaces a link in an occupied slot only when the person confirms after seeing both targets (it cannot tell who made that link), and keeps `~/.agent-tools/`. Its one-line-per-link `symlinks.txt` cannot hold a newline in a path or target; O4's manifest fixes that. The Python command should match it; #241 only stops it removing a Claude slot the backup does not list. (DESIGN RESET on #241, rounds 14 to 16, choice (a) simplify: the requirement it kept failing was "never replace a link rollback cannot prove migration wrote", and every inference it tried, the current marker, a `created.txt` manifest, a legacy map of older migrations' links, had a new gap, so rollback no longer infers ownership and asks instead.)
3. **Setup and migration overwrite user links.** `scripts/setup-agent-tools.sh` `create_symlink` (around lines 51–60) and `scripts/migrate-to-agent-tools.sh` `create_symlink` replace any existing link at `~/.agent-tools/<kind>/agents-environment-config` and `~/.cursor/{rules,commands}/agents-environment-config`. Python migration removes every link in `symlinks_to_backup` (line 274), whoever made it, except the Claude agents slot, where #241 removes only AEC's exact link.
4. **Skill-link cleanup by substring.** `aec/commands/install.py` `_cleanup_legacy_symlinks()` removes `~/.claude/skills/agents-environment-config` and `~/.agent-tools/skills/agents-environment-config` when the resolved target contains `agent-tools` or `agents-environment-config`. Shell `migrate` and `rollback` remove the Claude links whatever their target.
5. **Doctor's stale-skills check** (`aec/commands/doctor.py`, line 399) reports any link at `~/.claude/skills/agents-environment-config` as AEC's legacy link and tells the user to run `aec install`. `aec install` (item 4) then deletes it when its resolved target contains `agent-tools` or `agents-environment-config`; any other link, such as one to `~/my-skills`, survives and doctor keeps reporting it as AEC's.
6. **Rollback restores a relative target against the cwd** (P2). Python `rollback` reads `symlinks.txt` and checks `target.exists()` relative to the process cwd, not the link's parent (the shell script resolves it against the link's directory since #241).

## The correct fix

- **One table of what AEC made, per slot.** For each slot AEC has ever written, list the exact absolute targets AEC wrote there, then and now: for example `~/.claude/agents/agents-environment-config` → `~/.agent-tools/agents/agents-environment-config` or `<checkout>/.claude/agents`. #241's `is_aec_agents_catalog_link` is the first row. Python reads the table; the shell scripts get the same table as data, generated from or checked against the Python one by a test.
- **Compare targets as written.** Use `os.readlink` with the parent made absolute, and never `resolve()`, `realpath` or `normpath` before comparing. Anything that does not match exactly is the user's: report it, keep it.
- **Retire substring adoption.** `_legacy_store()` adopts only links that match the table. A record entry that does not match the table for its slot is not proof of ownership. Migrate existing records by re-checking each entry against the table, and drop non-matching entries with a warning.
- **Rollback never decides who owns an occupied slot.** Migration writes a manifest of the exact paths and raw targets it recorded. Rollback restores each one into an empty slot, resolving relative targets against the link's parent; it replaces a link in an occupied slot only when the person says yes after seeing both targets, through the shared remove-aside helper (`remove_link_if` in Python, `remove_aec_link` in shell), and creates the link at exactly its path (`symlink(2)`, never `ln` into a directory). It never runs `rmtree` on `~/.agent-tools/`.
- **Setup and migration never replace a link that is not in the table** for its slot. They warn and skip.

## Affected surfaces

`aec/lib/managed_symlinks.py`, `aec/lib/filesystem.py` (`is_our_symlink`), `aec/commands/{install,agent_tools,doctor}.py`, `scripts/{setup-agent-tools,migrate-to-agent-tools,rollback-agent-tools,setup}.sh`, `scripts/test-agent-tools-setup.sh`, `tests/test_skills_cleanup.py`, `tests/test_doctor_cmd.py`, and the managed-symlink record tests.

## Tests (each a real filesystem in a temp HOME)

- For every slot: AEC's exact target is removed or replaced. A user target, a `hop/../` spelling, a relative spelling and another slot's AEC target are all kept.
- A record entry adopted by substring is dropped on migration, and the link stays.
- Rollback after the user adds `~/.agent-tools/rules/mine/` keeps it.
- Rollback restore with a relative target, run from an unrelated cwd, points at the right place and never overwrites a path that is in use.
- The shell and Python tables are equal (contract test).
- Windows: a junction is removed through `remove_symlink`, and the table comparison strips the `\\?\` prefix.

## Steps

- **O1.** Table plus exact-target check for every slot (Python), replacing substring checks in `_cleanup_legacy_symlinks`, doctor and migration.
- **O2.** Record migration: retire substring adoption, re-check existing entries.
- **O3.** Shell scripts read the same table; contract test.
- **O4.** Migration manifest (paths and raw targets, newline-safe), read by both rollbacks. Rollback restores relative to the link's parent and never decides who owns an occupied slot: it replaces one only on the person's yes, by the rule both scripts now follow (move the entry aside, check it, delete only what was checked, create links without clobbering). The Python rollback adopts the shell's consent prompt.

## Out of scope

The whole-catalog `~/.claude/agents` link itself (done in #241) and per-agent install (`aec install agent`, already shipped).
