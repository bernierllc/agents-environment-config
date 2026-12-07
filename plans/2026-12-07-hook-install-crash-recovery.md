---
status: approved
owner: agents-environment-config maintainers
---

# Recovery from interrupted installs

Split out of PR #243 (user-scope hooks) by the Program Cop's ruling on #218 (comment 7475282153).

## Goal

A hook install that is interrupted (a crash, or a failed state save, between a settings write and its record) is
detected and finished or removed by aec, with no live marked entry left that no record describes.

## Requirement

Today's contract, shipped in #243: crash recovery is "re-run the same install"; verify reports STALE, never OK, until
then; a symlinked settings file whose recorded target moved or was never saved is refused. That holds only while the
environment is unchanged between the interruption and the re-run. This plan removes that condition.

## Acceptance

Findings from the Codex high review of head `f49123ab0a27445bde018e7882a60ed0370a8594` on PR #243, verbatim. The
review posted no inline threads; the findings are in the review report to the Traffic Cop for #243.

1. `installer.py:504/737`: an interrupted reinstall (adding gemini through a symlink, record save fails) keeps the old
   completion version, so `incomplete` is false and the link guard lets a retargeted link through. Parent-directory
   links are not covered. Fix: invalidate the completion version at the first checkpoint and check unknown targets per
   agent.
2. `installer.py:705`: reinstall with a shrunk agent list after an interrupted run leaves the dropped agent's marked
   hook live and unrecorded.
3. `drift.py:259/332`: verify and repair enumerate state files only, so a live marked entry whose state file is lost is
   invisible.

Each finding gets a test that fails on `main` of this plan's start and passes after the fix.
