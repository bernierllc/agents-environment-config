---
status: approved
owner: EEA (Engineering Efficiency Agent, Mini), author of #241
priority: P1 — findings 1 and 3 are regressions #241 ships (122dc84); land before the next release that carries #241
---

# Rollback: read a backup without loss, restore without clobbering

Split out of #241 under the adversarial-review DESIGN RESET, choice (b), by Traffic Cop · aec's ruling (2026-12-07 06:04Z, ACK-log issue bernierllc/nevar-platform-ops#218): rounds 35, 36, 37 and 38 each raised P1s in how rollback reads a backup, so #241 ships without further rollback changes and the remaining P1s are fixed here, as one unit, with the shell and Python rollbacks held to one rule.

## Requirement that kept failing

Rollback restores exactly what a released migrate recorded, or refuses before it changes anything; and it never removes, overwrites or empties anything it cannot prove migration made (the catalog-link-ownership plan, O4).

## Why four rounds did not converge

Each round fixed the reader or the restore of one rollback at a time. The shell rollback already has a move-aside-and-check helper (`move_aec_link_aside`) and keeps `~/.agent-tools/`; the Python rollback grew its own staging-and-rename restore instead of matching it, and both readers were hardened one input at a time instead of validating the backup as bytes once.

## Findings carried here (Codex round 38 on 122dc84)

1. **Python rollback overwrites a regular file in a slot** (regression from 122dc84). `aec/commands/agent_tools.py` restore: `os.replace(staged, slot)` replaces a regular file holding user data with the symlink and exits 0. Staging's `create_symlink` refused an occupied non-link path.
2. **Python rollback deletes `~/.agent-tools` before it knows the restore can succeed** (already on staging; catalog-link-ownership item 2 and O4). With a current link into a marked `~/.agent-tools` tree and a target the OS refuses (8,192 bytes), rollback rmtrees the tree and the user's file in it, then exits 1 with a dangling link.
3. **A failed Windows replacement loses the current junction** (regression from 122dc84). The Windows branch removes the current junction before `os.replace`; a `PermissionError` there leaves the slot empty while the message says the current link was kept.
4. **The shell accepts lossy and failed reads.** `scripts/rollback-agent-tools.sh`: a legacy `symlinks.txt` record whose target holds a NUL (`/a\0b`) is read line by line by Bash, which drops the NUL (Bash 5 installs `/ab`, Bash 3.2 `/a`) and exits 0. `is_aec_written_link` (shared copy of `scripts/_aec-links.sh`) reads `readlink -n …; printf x`, so a failed `readlink` that printed `/partial` is accepted, and `move_aec_link_aside` can discard an entry it never verified.

Round 38's P1 4 (Bash 3.2 kept the backslash of `${x//\/\//\/}`, so a legacy record under a home spelled with `//` was refused) is fixed in #241 itself: macOS CI failed on it and the cop asked for it in the same push.

## Correct fix

- **One reader, bytes first.** Before either rollback reads lines, validate every backup file as bytes: refuse a NUL anywhere in `symlinks.txt` or `links/*` (the `links/` NUL check exists; extend it to the legacy file in the shell, as Python already does).
- **Every read stops on failure.** `is_aec_written_link` uses `$(readlink -n "$path" && printf x) || return 1`, in `_aec-links.sh` and its rollback copy together (the equality test keeps them equal), so `move_aec_link_aside`'s first check and its re-check both fail closed.
- **Python rollback matches the shell** (O4): it never runs `rmtree` on `~/.agent-tools/`; it restores into an empty slot with a no-clobber create (`os.symlink` to the slot path fails with `EEXIST`); an occupied slot that is a link is replaced only on the person's yes, through the move-aside-then-check rule, and a non-link entry, including one that appears during restore, is reported and left. On both platforms the verified entry stays aside (renamed beside the slot) until the new link is in place: `remove_link_if` as it stands deletes the aside entry before returning (`aec/lib/filesystem.py`), so the restore needs a variant that returns the aside path and deletes it only after the install succeeds. If the install fails, the aside entry is moved back with a no-clobber rename; if something new occupies the slot by then, the entry stays aside and the run prints where it is kept, as the shell's `move_aec_link_aside` already does.
- **One exit contract.** Each recorded slot ends in one of four outcomes: restored, already in place, declined (the person answered no at the replace prompt), or not restored. Both rollbacks exit 0 only when every slot is one of the first three; any other outcome exits 1. In the shell (`scripts/rollback-agent-tools.sh`) every `Left alone` branch except the declined one sets `failed=1`, as the `Not restored` branches already do: `exists and is not a symlink`, and both `changed while waiting` branches reached after a yes (`move_aec_link_aside` returning 2, with the entry kept aside, or any other nonzero code). That covers the replace-prompt race (round 40): a regular file that appears in the slot while the prompt is open, followed by a yes, is kept, reported and exits 1. The closing error line names the `Left alone` lines as well as the `Not restored` ones. Python's `rollback` follows the same four outcomes.

## Affected surfaces

`aec/commands/agent_tools.py` (`rollback`, `_read_backup`), `aec/lib/filesystem.py` (`remove_link_if`, junction creation), `scripts/rollback-agent-tools.sh`, `scripts/_aec-links.sh` and the copies its equality test pins, `tests/test_migrate_agent_tools_script.py`, `tests/test_filesystem.py`.

## Tests (each fails on #241's merged head)

- Both rollbacks: a regular file with user data in a recorded slot survives, the run says so, and exits nonzero.
- Python rollback: a marked `~/.agent-tools` with a user file and a target the OS refuses: the tree, the file and the current link all survive; exit 1.
- Both platforms: an existing link in the slot, the person says yes, and the new target is refused (`ENAMETOOLONG` for an 8,192-byte target): the original link is back in the slot; if a regular file appeared in the slot meanwhile, it is untouched and the original link is kept aside at the printed path.
- Windows branch (fault injection): `PermissionError` on the final install leaves the original junction in the slot.
- Shell rollback, Bash 3.2 and 5: a legacy record with a NUL in its target is refused; a `readlink` shim that prints `/partial` and exits 1 makes `move_aec_link_aside` return 1 and leaves the entry.
- Exit status, shell: `test_rollback_leaves_a_slot_that_changed_while_the_prompt_waited` (a regular file in the slot while the prompt is open, then y) and `test_rollback_keeps_an_entry_swapped_in_after_the_last_check` change their `returncode == 0` assertions to 1, and both fail on #241's head; the declined cases (`test_rollback_leaves_an_occupied_slot_unless_confirmed`, `test_rollback_restores_cursor_links_migration_replaced_and_keeps_later_ones`) keep exit 0 as guards. Python rollback: the same four outcomes, one test each.
- Run every script test through the script's shebang interpreter (as #241 now does), so macOS `/bin/bash` 3.2 runs locally too.
