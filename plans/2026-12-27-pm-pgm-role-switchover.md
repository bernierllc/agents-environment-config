---
status: proposed
owner: agents-environment-config maintainers
---

# Role switchover: traffic cop to project manager, program cop to program manager

Work slug: `work:pm-pgm-switchover`. This plan holds the AEC-side steps, owners and dates; work in other repos is
tracked by their own owners.

## Root cause

The roles were renamed on 2026-12-25. The rule files moved (`project-manager.md`, `program-manager.md`; the old
`traffic-cop.md` and `program-cop.md` are stubs). Nothing else moved: thread titles, registry roles
(`traffic_cop`, `program_cop`) and the hooks and helpers that match those strings still use the old names. The
rename step had no plan, no owner and no date.

## Correct fix (in order; each step ships on its own)

1. **Registry and hooks accept both names, as one registration.** This step has two parts with different owners,
   because the registry service and its confirmation helper are not part of this repo.
   - 1a, registry (owned by the registry's own repo and release, tracked by that repo's owner, not shipped by
     an AEC PR): `project_manager`/`program_manager` and `traffic_cop`/`program_cop` resolve to the same live
     registration, so a holder registered under the old name can still look up, confirm and rotate by the new name and
     the reverse. Every registry operation that takes a role is covered: list, lookup, claim, confirm, ready, transfer,
     cancel rotation, fence issue and fence check. Every operation whose `role` argument is optional and defaults to the
     legacy value (lookup, claim, confirm, ready, transfer, cancel rotation, fence issue and fence check) gets a new
     default, and tests send requests that omit the role. The stored role values need a registry-owned database
     migration, because the database currently rejects the new values. The registry owner also owns the data move:
     tenure, history, lease gaps and fence behaviour are preserved, and historical lookup by either name still
     returns the registered holder. Tests run each role-bearing operation with each name, including a
     legacy-name holder confirming, transferring and cancelling a rotation by the new name, and any downstream writer
     that validates fences.
   - 1b, AEC side (an AEC PR): the hooks, rule files and blurb templates this repo ships accept and document both
     names, with a behaviour test per hook match, and one line in the rule file says which name is canonical. Helper
     scripts outside this repo follow 1a and are tracked by their owners.

   Owner: registry owner for 1a, AEC maintainers for 1b.
2. **Thread titles and registry data move to the new names, as two separate pieces of work.**
   - Thread-title sweep: the program manager renames the remaining titles (titles already renamed stay), with its own
     date of 2026-12-28 18:00Z. The sweep starts only after dual-name support is verified in 1a (deployed to
     production), in 1b (the AEC release), and in every external script and scheduled task that matches titles; that
     verification is a written confirmation from each external script and scheduled-task owner (a comment or message the
     program manager links in the sweep's own record), one per owner, before the first title is renamed. Scripts outside this repo and their rollout are tracked there, not here.
     The AEC-side check includes active copies of this repo's own title-based commands and skills (for example the
     review and merge-handoff commands that tell an author which thread title to look for): every checkout in use must
     carry the 1b release before any title is renamed. Checkouts are not enough, because `aec install` places
     independent copies of skills and commands (the global directory and each project's own), so the check also
     searches the copies sessions actually load, in the global directory and in every project directory in use, for the
     old title text, and records each copy as updated or reinstalled. The sweep date is conditional on that check.
   - Registry data: moved only by the registry owner as part of its 1a rollout (preserving tenure, history, lease gaps
     and fences), at each holder's next quiet point, earliest 2026-12-29. Holders do not move their own registrations;
     AEC records this move as a dependency.

   Owner: program manager for the sweep, registry owner for the registry data; AEC cop sequences.
3. **Stubs removed** once a grep across the organisation's repos finds no reference to the old file names. Owner: AEC cop.
4. **Legacy names retired from the registry API, hooks and helpers** only when both hold: (a) a caller inventory
   (every role-bearing registry operation, by role value, over the last 7 days, counting calls that omit the role and
   take the legacy default, counted on the role as submitted before defaulting or normalization, and downstream fence validators) shows no caller still depending on a legacy value,
   and (b) where the project keeps a record of role-signed messages (a coordination log or thread history), 7 days with no
   message signed with a legacy role name in it; a project with no such record skips (b) and relies on (a). Message wording alone does
   not prove callers migrated. Scheduled callers are found from the job definitions themselves (every scheduler in use, listing each job that names a role or a thread title, and following each job through every script, template or included file it runs to where the role or title is actually resolved), not from the 7-day call data. A scheduled caller that runs less often than every 7 days needs a verified run on the new
   name or its owner's written confirmation before its legacy name is removed. Owner: AEC cop; the measurement owner counts.

## Dates (date rule)

Step 1b (AEC PR): effort about 2 hours (hooks, rule-file line, per-hook tests); wait: review about 2 hours after the
push; blocked earlier only by the queue of AEC PRs ahead of it. Committed date 2026-12-28 12:00Z; earliest about
2026-12-28 06:00Z if review is immediate and no earlier PR holds the queue.

Step 1a (registry): effort, review, migration and deploy wait belong to the registry owner, who sets the date; it is not estimated here. Every later date in this plan is conditional on 1a being live in
production, and is restated when that date is set.

Step 2, title sweep: effort about 1 hour for the program manager; wait is step 1a live; earliest 2026-12-28 18:00Z if
1a is live by 12:00Z. Step 2, registry data: effort about 15 minutes per holder; wait is each holder's next quiet point
and 1a being live; earliest 2026-12-29.

Step 3: effort about 1 hour (grep across the organisation's repos, delete the stubs, one review round of about 2 hours);
blocked by step 2; earliest 2026-12-30. Step 4: effort about 2 hours (remove legacy names, tests, one review round of
about 2 hours); the wait is the 7-day observation window, so it cannot be earlier than 7 days after the last legacy
use. 2027-01-05 is only a lower bound if step 2 completes 2026-12-29; the retirement date is set from the actual last
legacy use plus review time.

## Affected surfaces

Registry roles and the lookup/confirm schemas, helper scripts outside this repo, hooks matching
"Program Cop" or "Traffic Cop" (the message guard matches thread ids, other hooks match titles), thread titles,
`~/.claude/references/*` and global instruction-file mentions, scheduled tasks that search titles.

## Done when

All four steps hold: both names resolve during the transition, no live title or registry role uses an old name, no
stub remains, and the caller inventory (plus the role-message record count, where the project keeps one) shows no legacy use. Verified by the measurement owner
reading the registry and the log.
