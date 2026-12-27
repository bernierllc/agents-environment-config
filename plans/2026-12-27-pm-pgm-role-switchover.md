---
status: proposed
owner: agents-environment-config maintainers
---

# Role switchover: traffic cop to project manager, program cop to program manager

Work slug: `work:pm-pgm-switchover`. The rename is tracked in the maintainers' coordination tracker; this plan holds
the steps, owners and dates.

## Root cause

The roles were renamed on 2026-12-25. The rule files moved (`project-manager.md`, `program-manager.md`; the old
`traffic-cop.md` and `program-cop.md` are stubs). Nothing else moved: thread titles, registry roles
(`traffic_cop`, `program_cop`) and the hooks and helpers that match those strings still use the old names. The
rename step had no plan, no owner and no date.

## Correct fix (in order; each step ships on its own)

1. **Registry and hooks accept both names, as one registration.** The registry lookup and confirm schemas currently
   expose only the legacy role values. `project_manager`/`program_manager` and `traffic_cop`/`program_cop` must resolve
   to the same live registration, so a holder registered under the old name can still look up, confirm and rotate by
   the new name and the reverse. `coordinators-confirm.py`, `rotation-actor.py` and the role-matching hooks accept both.
   Behaviour tests run each entry point (a role confirm, a lookup, a rotation, a hook match) once with each name,
   including an existing legacy-name holder confirming by the new name. One line in the rule file says which name is
   canonical. Owner: AEC cop.
2. **Thread titles and registry data move to the new names.** Titles already renamed stay; the program manager sweeps
   the remaining titles. A title is renamed only after its registry role resolves under both names (step 1). Owner:
   program manager for the sweep, each holder for its own registry data; AEC cop sequences.
3. **Stubs removed** once a grep across the organisation's repos finds no reference to the old file names. Owner: AEC cop.
4. **Legacy names retired from the registry API, hooks and helpers** only when both hold: (a) a caller inventory
   (registry lookups and confirms by role value over the last 7 days) shows no caller still sending a legacy value,
   and (b) 7 days with no message signed with a legacy role name on the coordination log. Message wording alone does
   not prove callers migrated. Owner: AEC cop; the measurement owner counts.

## Dates (date rule)

Step 1:
- Effort: about 3 hours (registry resolution, helper edits, per-entry-point tests, rule-file line).
- Wait: review about 2 hours after the push; no other wait, because the coordinators helper lives in this repo's
  tooling directory and ships in the same PR.
- What blocks an earlier date: the review round and the queue of earlier AEC PRs ahead of it; effort plus review is
  about 5 hours.
- Committed date 2026-12-28 12:00Z; earliest about 2026-12-28 06:00Z if review is immediate and no earlier PR holds
  the queue.

Step 2: effort about 1 hour per holder; wait is each holder's next quiet point; blocked by step 1 merging; earliest
the day after step 1 merges, so 2026-12-29 if step 1 lands on time. The program manager's sweep date for remaining
titles is set by the program manager once step 1 merges.

Steps 3 and 4: dated after step 2 completes; step 4 cannot be earlier than 7 days after the last legacy signature.

## Affected surfaces

Registry roles and the lookup/confirm schemas, `coordinators-confirm.py`, `rotation-actor.py`, hooks matching
"Program Cop" or "Traffic Cop" (the message guard matches thread ids, other hooks match titles), thread titles,
`~/.claude/references/*` and global instruction-file mentions, scheduled tasks that search titles.

## Done when

All four steps hold: both names resolve during the transition, no live title or registry role uses an old name, no
stub remains, and the caller inventory plus the log count show no legacy use. Verified by the measurement owner
reading the registry and the log.
