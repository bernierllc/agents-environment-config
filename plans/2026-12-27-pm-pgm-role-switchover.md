---
status: proposed
owner: agents-environment-config maintainers
---

# Role switchover: traffic cop to project manager, program cop to program manager

Tracking issue: nevar-eea#37 (EEA arbitrates "finished"; part of nevar-eea#46). Work slug: `work:pm-pgm-switchover`.

## Root cause

Matt renamed the roles on 2026-12-25. The rule files moved (`project-manager.md`, `program-manager.md`; the old
`traffic-cop.md` and `program-cop.md` are stubs). Nothing else moved: thread titles, registry roles
(`traffic_cop`, `program_cop`) and the hooks and helpers that match those strings still use the old names. The
rename step had no plan, no owner and no date.

## Correct fix (in order; each step ships on its own)

1. **Registry and hooks accept both names.** `coordinators-confirm.py`, `rotation-actor.py`, the role-matching hooks
   and the registry accept `project_manager`/`program_manager` and still accept the old names, with a behaviour test
   per entry point (a role confirm, a lookup, a hook match) run once with each name. One line in the rule file says
   which name is canonical. Owner: AEC cop. Date: 2026-12-28 12:00Z.
2. **Registry data and thread titles move to the new names.** Done by each role holder at its next quiet point,
   starting from the repos with no ask in flight; a title is renamed only after its registry role is. Owner: each
   holder; AEC cop sequences. Date: set after step 1 merges (earliest 2026-12-29).
3. **Stubs removed** once a grep across `bernierllc/*` finds no reference to the old file names. Owner: AEC cop.
4. **Old names dropped from hooks and helpers** after 7 days with no message signed with an old role name on the ACK
   log (nevar-platform-ops#479). Owner: AEC cop; EEA counts.

## Dates (date rule)

Step 1: effort about 3 hours; review wait about 2 hours; blocked earlier only by the review round (the coordinators
helper lives outside git, so its change needs a PR to the repo that will hold it first); earliest 2026-12-28 about
06:00Z if review is immediate.

## Affected surfaces

Registry roles, `coordinators-confirm.py`, `rotation-actor.py`, `pc-message-guard.py` and other hooks matching
"Program Cop" or "Traffic Cop" titles, thread titles, `~/.claude/references/*` and `~/.codex/AGENTS.md` mentions,
scheduled tasks that search titles.

## Done when

nevar-eea#37's four conditions hold, verified by EEA by reading.
