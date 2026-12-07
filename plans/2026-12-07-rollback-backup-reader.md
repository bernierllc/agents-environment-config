---
status: approved
owner: EEA (Engineering Efficiency Agent, Mini), author of #241
priority: P1 — round 38 P1 1 and P1 3 are regressions #241 ships (122dc84); land before the next release that carries #241
---

# Rollback: read a backup without loss, restore without clobbering

## Goal

Fix every open rollback finding from #241's review in one PR, for the shell and Python rollbacks together. Split out of #241 by Traffic Cop · aec (DESIGN RESET (b), 2026-12-07); this file was then cut to its requirement and acceptance list (DESIGN RESET (a), Traffic Cop · aec, after round 41). It makes no design claim: the reader PR designs how rollback reads a backup and restores a slot, and that design gets its own review.

## Owner

EEA.

## Requirement

Rollback is the only way back for a Claude link #241 removes: it restores exactly what a released migrate recorded, or refuses before it changes anything.

## Acceptance

The reader PR is done when every item below is fixed with a test that fails on #241's merged head. Each item is the open review finding as written in its thread; a line number inside a finding refers to the file at the head that round reviewed.

1. **Round 38 P1 1** ([thread](https://github.com/bernierllc/agents-environment-config/pull/241#discussion_r4821616696)): Python rollback overwrites regular files. I put a regular file containing user data in the recorded Claude slot and confirmed rollback. It exited 0 and replaced the file with a symlink. The previous helper refused occupied non-link paths. Use a no-clobber install for an empty slot and preserve any occupied non-link entry, including one that appears during restore.
2. **Round 38 P1 2** ([thread](https://github.com/bernierllc/agents-environment-config/pull/241#discussion_r4821616703)): Python rollback deletes data before it knows restore can succeed. With a current link into a marked `~/.agent-tools` tree and an 8,192-byte backup target, rollback deleted the tree and its user file, then exited 1. The slot retained the original link text, but the link was dangling. Keep `~/.agent-tools` and its internal links during rollback, matching the shell path.
3. **Round 38 P1 3** ([thread](https://github.com/bernierllc/agents-environment-config/pull/241#discussion_r4821616710)): A failed Windows replacement loses the current junction. I exercised the Windows branch with a successful staging operation and injected `PermissionError` at the final `os.replace()`. Rollback exited 1 with the slot empty while reporting that it kept the current link. Move the original junction aside until installation succeeds, and put it back if installation fails.
4. **Round 38 P1 5** ([thread](https://github.com/bernierllc/agents-environment-config/pull/241#discussion_r4821616719)): The shell still accepts lossy and failed reads. A legacy record with target bytes `/a\0b` exited 0 and installed `/a` on Bash 3.2 and `/ab` on Bash 5. Separately, I made `readlink` emit `/partial` and exit 1. The move-aside helper accepted `/partial` as a successful match (also line 26). Validate the legacy manifest as bytes before Bash reads its lines, and propagate read failures from both move-aside checks so an unverified entry cannot be discarded.
5. **Round 39 P1** ([thread](https://github.com/bernierllc/agents-environment-config/pull/241#discussion_r4821758466)): The proposed POSIX restore loses the old link if it uses `remove_link_if` as written: that helper deletes the aside entry before returning (`aec/lib/filesystem.py:187`). An existing link, then an 8,192-byte target: the install fails with `ENAMETOOLONG` and the slot is empty, violating the plan's survival test at line 41. Specify that both platforms keep the verified entry aside until installation succeeds, and on failure restore it without clobbering a new occupant or report where it remains.
6. **Round 39 P2** ([thread](https://github.com/bernierllc/agents-environment-config/pull/241#discussion_r4821758479)): The plan requires both rollbacks to exit nonzero for an occupied regular-file slot, but its fix leaves the shell's status unchanged: a slot holding `user data` survives and the shell rollback exits 0 (`scripts/rollback-agent-tools.sh:312`).
7. **Round 40 P1 (the replace-prompt race)** ([thread](https://github.com/bernierllc/agents-environment-config/pull/241#discussion_r4821838233)): The new contract requires a nonzero exit whenever any recorded slot remains unrestored, but the proposed shell change covers only a slot already occupied by a regular file. If that file appears while the replacement prompt is open and the user answers `y`, rollback preserves the file, reports the slot as unrestored, and exits `0`. The existing regression test explicitly asserts that status (`scripts/rollback-agent-tools.sh:309`, `tests/test_migrate_agent_tools_script.py:356`). Update the follow-up plan to cover every skipped-slot branch under the stated contract and specify which status assertions must change.
8. **Round 41 P1 1 (`\r` versus CRLF)** ([thread](https://github.com/bernierllc/agents-environment-config/pull/241#discussion_r4821872865)): The NUL check leaves an ambiguity that violates the exact-restore-or-refuse requirement at line 13. The released shell writer emits identical bytes for a target ending in a literal `\r` and for a CRLF copy of a record for the same target without it (`scripts/migrate-to-agent-tools.sh:107-108` at the merge base); the shell exits 0 and installs `/old` from a record ending `/old\r\n`, Python also parses it as `/old`, and the CRLF fixture requires that reading (`tests/test_migrate_agent_tools_script.py:482`). The plan needs a rule that refuses ambiguous records or identifies their format reliably, plus a literal-CR test.
9. **Round 41 P1 2 (Windows junction restore)** ([thread](https://github.com/bernierllc/agents-environment-config/pull/241#discussion_r4821872875)): The specified `os.symlink` install can fail for a valid Windows directory backup under a standard account with Developer Mode off; the current Windows path uses a junction for that account (`aec/commands/agent_tools.py:474-476`, `aec/lib/filesystem.py:75-85`). Specify a no-clobber Windows junction install and cover a successful restore alongside the fault-injection case at line 44.
10. **Round 41 P1 3 (Python pre-restore deletion, `aec/commands/agent_tools.py:429-451`)** ([thread](https://github.com/bernierllc/agents-environment-config/pull/241#discussion_r4821872883)): The plan removes `rmtree` and guards recorded slots but leaves Python's separate pre-restore deletion pass (`aec/commands/agent_tools.py:429-451`): with a backup holding only a Claude agents record, it deletes a user-created `~/.cursor/commands/agents-environment-config` link before any slot prompt, against line 13. Remove the pass explicitly and test that an unrecorded user link is preserved.

Round 38 P1 4 (Bash 3.2 and a home spelled with `//`) is fixed in #241 itself and is not carried here.
