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
   the new name and the reverse. Every registry operation that takes a role is covered, not only lookup and confirm:
   list, lookup, claim, confirm, ready, transfer and cancel rotation. `coordinators-confirm.py`, `rotation-actor.py`
   and the role-matching hooks accept both. Behaviour tests run each role-bearing operation and each hook match once
   with each name, including an existing legacy-name holder confirming, transferring and cancelling a rotation by the
   new name. One line in the rule file says which name is canonical. Owner: AEC cop.
2. **Thread titles and registry data move to the new names, as two separate pieces of work.**
   - Thread-title sweep: the program manager renames the remaining titles (titles already renamed stay), with its own
     date of 2026-12-28 18:00Z. A title is renamed only after its registry role resolves under both names (step 1),
     so the sweep date depends on step 1 merging by 2026-12-28 12:00Z.
   - Registry data: each holder moves its own registration at its next quiet point, earliest 2026-12-29.

   Owner: program manager for the sweep, each holder for its registry data; AEC cop sequences.
3. **Stubs removed** once a grep across the organisation's repos finds no reference to the old file names. Owner: AEC cop.
4. **Legacy names retired from the registry API, hooks and helpers** only when both hold: (a) a caller inventory
   (every role-bearing registry operation, by role value, over the last 7 days) shows no caller still sending a legacy value,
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

Step 2, title sweep: effort about 1 hour for the program manager; wait is only step 1 merging; earliest
2026-12-28 18:00Z if step 1 merges by 12:00Z. Step 2, registry data: effort about 15 minutes per holder; wait is each
holder's next quiet point; blocked by step 1 merging; earliest 2026-12-29.

Step 3: effort about 1 hour (grep across the organisation's repos, delete the stubs, one review round of about 2 hours);
blocked by step 2; earliest 2026-12-30. Step 4: effort about 2 hours (remove legacy names, tests, one review round of
about 2 hours); the wait is the 7-day observation window, so it cannot be earlier than 7 days after the last legacy
use, and no earlier than 2027-01-05 if step 2 completes 2026-12-29.

## Affected surfaces

Registry roles and the lookup/confirm schemas, `coordinators-confirm.py`, `rotation-actor.py`, hooks matching
"Program Cop" or "Traffic Cop" (the message guard matches thread ids, other hooks match titles), thread titles,
`~/.claude/references/*` and global instruction-file mentions, scheduled tasks that search titles.

## Done when

All four steps hold: both names resolve during the transition, no live title or registry role uses an old name, no
stub remains, and the caller inventory plus the log count show no legacy use. Verified by the measurement owner
reading the registry and the log.
