---
status: approved
owner: agents-environment-config maintainers
---

# User-scope hooks: recovery from interrupted installs and shell-safe ownership

Split out of PR #243 (user-scope hooks, issue #242) by the Program Cop's ruling on #218 (comment 7475282153). #243
closes into this plan. Its implementation, with 4226 tests passing, is the branch `feat/user-scope-hooks` at head
`ca71803cce4759d01a5e31c782f1817053300dc7`; the plan's owner starts from it. Do not delete the branch or its worktree
until this plan is done.

## Goal

A skill's `hooks.json` may declare `scope: user` and `aec install skill <name> -g` wires it into the user's agent
settings, merging without clobbering. An install that is interrupted (a crash, or a failed state save, between a
settings write and its record) is detected and finished or removed by aec, and aec recognises its own entries by shell
grammar, never by text that merely looks like its marker.

## Requirement

- Ownership of a written entry is read from the settings file (the `# aec:<type>.<key>` marker). A hand-written hook is
  never removed, and aec's own hook is never left live or duplicated.
- Verify reports STALE, never OK, for any item whose install did not complete.
- A command aec writes executes exactly what the manifest declares; the marker never changes what runs.

## Acceptance

Findings from the Codex high review of head `f49123ab0a27445bde018e7882a60ed0370a8594` on PR #243, verbatim. That
review posted no inline threads; the findings are in the review report to the Traffic Cop for #243.

1. `installer.py:504/737`: an interrupted reinstall (adding gemini through a symlink, record save fails) keeps the old
   completion version, so `incomplete` is false and the link guard lets a retargeted link through. Parent-directory
   links are not covered. Fix: invalidate the completion version at the first checkpoint and check unknown targets per
   agent.
2. `installer.py:705`: reinstall with a shrunk agent list after an interrupted run leaves the dropped agent's marked
   hook live and unrecorded.
3. `drift.py:259/332`: verify and repair enumerate state files only, so a live marked entry whose state file is lost is
   invisible.

Findings from the Codex high review of head `ca71803cce4759d01a5e31c782f1817053300dc7`, verbatim:

4. P1, `installer.py:389` (and the plan's shell-comment ownership rule): "Ownership can delete a hand-written hook or
   leave a repaired hook running twice. A valid command ending in a heredoc delimiter named `# aec:skill.my-skill` is
   treated as owned and deleted on uninstall. Conversely, replacing the space before a real marker with a tab makes
   repair leave the old hook live and add a second one. Verify then reports `OK`, and uninstall leaves the tabbed hook
   live."
5. P1, `installer.py:372`: "A multiline skill name changes what the hook executes. AEC accepts a literal-block skill
   name containing a newline. The marker writes the second line outside the shell comment. In an isolated global
   install, a hook declared as `true` exited `127` when the shell tried to run the second line. Verify reported `OK`."
6. P2, `installer.py:332`: "Uninstall removes a pre-existing empty `hooks` map. Starting from `{"hooks": {}}`,
   installing and uninstalling one user-scoped hook leaves `{}`. The pruning code drops the top-level key even though it
   predates AEC's install."

Each item gets a test that fails on the branch head above and passes after the fix.
