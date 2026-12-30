# Coordinator lease handoffs: old holders must not linger

**Status:** options for a decision. One recommendation (option A). Nothing is built.
**Priority:** P1. Duplicate live threads for one role cost tokens every turn and send messages and work to the wrong thread.
**Owner:** AEC maintainers (rotation reference text, closeout script); the engineering-effectiveness owner (measurement); the platform owner of the coordinators registry (option C, D).

## Problem

The maintainer's words (2026-12-27): "The coordinator lease handoffs are not being taken care of in a timely manner. Some of them are 'waiting till a quiet moment' and keeping their previous agent alive for sometimes days ... Either the old agent needs to redirect to the new agent, or the new one needs to archive the old one immediately, or something else."

Evidence from the problem issue, 2026-12-27: two replaced holder threads stayed unarchived for about 27 hours until the maintainer asked; a new holder told the maintainer a replaced thread was still the active one; a lease lapsed for about 23 hours while its thread was still the registered holder.

Evidence from the measurement script, run 2026-12-30 12:06Z on one machine (63 live role titles): 4 old-holder threads in 3 roles holding 2241 items between them, the oldest handed off 105.9 hours earlier; 3 more roles with a concurrent duplicate (not a handoff: both threads kept working). One of the old holders is on the same role this plan's owner holds.

## What already exists (the incumbent)

Read before choosing; no option below reimplements these.

- **The handoff itself is already tool-driven.** `coordinators_ready`, `coordinators_transfer` and `coordinators_cancel_rotation` move the registry slot and bump an epoch. The old holder stops being the registered holder at transfer, in one call.
- **The closeout script** (`rotation-closeout.py`, with its receipts directory) already records what was handed over, sends the predecessor a single reminder through `t3_thread_send` with an idempotency key, and records the acknowledgement when the predecessor archives itself.
- **The rule** says only the predecessor archives itself, and only after it independently verifies the receipt chain.
- **The confirm helper** (`coordinators-confirm.py`) renews a lease with one call; the lease lasts 10 minutes. There is deliberately no lease-only timer and no model heartbeat: renew on a real wake, a handoff or a write.
- **The rotation actor script** (`rotation-actor.py`) is the mechanical actor for rotation steps.

So the gap is narrow. The slot moves in one call; the old thread's archive waits on an agent that is idle and has been told to verify first. An idle thread woken by the reminder either verifies and archives, or defers to a "quiet point" that does not come.

## Root cause

1. The last step of a handoff (archive) is owned by the thread that has just lost the role and has no reason to act.
2. The closeout script verifies receipts itself, then hands the same verification to the predecessor again. The second verification is redundant work and is where the deferral happens.
3. Nothing times the gap, so a stalled archive is invisible until a person sees two threads.
4. A lease only renews on a turn, so an idle but correct holder looks lapsed.

## Options

### A. The new holder archives the old thread when closeout passes (recommended)

After the closeout script's receipt check passes and transfer has succeeded, the new holder archives the predecessor through the thread-organize tool, in the same step as the closeout. The reminder to the predecessor stays as a courtesy and an audit record, not a gate. The rule text changes from "only the predecessor archives itself" to "the new holder archives the predecessor once the receipts verify; the predecessor archives itself first if it is awake".

- **Effort:** about 3 hours. One step added to the closeout script, one paragraph changed in the rotation reference, one behaviour test that uses real receipt files and a fake thread store.
- **Owner:** AEC maintainers for the script and rule text.
- **Failure mode:** the new holder archives a thread that still has unique work. Mitigation: the closeout script already enumerates the predecessor's tasks, watches and open PRs; it refuses to archive when any is still live, and reports to the new holder instead. A failed archive call leaves the thread live and is reported, never swallowed.
- **Why recommended:** it is what the maintainer proposed first, it removes the redundant second verification, it needs no new service, and it makes the end of a handoff one step with one owner.

### B. Auto-redirect from the old thread to the new one

A message sent to an archived or replaced thread is forwarded to the current holder.

- **Effort:** about 2 days. T3 owns thread delivery, so this needs a feature request and a change outside this repo.
- **Owner:** the T3 maintainers.
- **Failure mode:** forwarded messages arrive without the context the sender assumed; the old thread still burns tokens until archived. It treats the symptom (wrong recipient) and leaves the lingering thread.
- **Use:** a good addition after A, not a replacement.

### C. A superseded flag in the registry

`coordinators_transfer` records the predecessor's thread id as superseded; lookups and thread listings can show it, and a reader that finds a superseded id is told the new holder.

- **Effort:** about 1 day in the registry service plus about 2 hours to read it in the closeout script.
- **Owner:** the platform owner of the coordinators registry.
- **Failure mode:** a flag nobody reads. It fixes "told the maintainer a stale id" but not "the old thread is still running".
- **Use:** cheap and useful for the wrong-thread symptom; do it with A if the registry owner agrees.

### D. A lease renewer

A mechanical process renews a holder's lease while its thread is alive.

- **Effort:** about 1 day.
- **Owner:** the platform owner of the coordinators registry.
- **Failure mode:** it reintroduces the model heartbeat and lease-only timer the rotation rules deliberately ban, and a renewer would keep a dead or replaced holder looking healthy, which hides exactly the problem this plan is about.
- **Verdict:** not recommended. A lapsed lease on an idle holder is a correct signal. The fix for "idle looks lapsed" is a registry "last real write" field, not a renewer.

## Recommendation

Do A now. Add C when the registry owner has time. Ask the T3 maintainers about B as a separate request. Do not build D.

## Measurement, and what it cannot see

The engineering-effectiveness owner's script counts live threads sharing a role title and calls the older ones old holders or concurrent duplicates. Its first run is the baseline above. Gaps, stated by that owner:

- Lapsed leases live in the registry and are not measured.
- "Status completed" is not in the thread store; a newer thread with the same title is the proxy, so a role retitled between holders is missed.
- Item count is not token count.
- One machine's store only.

**Success metric for A:** old-holder threads that are still live more than 1 hour after a verified transfer. Baseline on 2026-12-30: 4. Target: 0 from the first rotation after the change ships. Report in the weekly line.

## Done when

1. The closeout script archives the predecessor after a passing receipt check, refuses and reports when the predecessor still has live tasks, watches or open PRs, and has a behaviour test for both.
2. The rotation reference and the global rule text agree on who archives.
3. The measurement script reads 0 old-holder threads older than 1 hour after the next rotation.

## Dates

Each date answers: effort, queue or decision wait, what blocks earlier, and the earliest if that is removed.

- **This options file:** PR open 2026-12-30 20:00Z. Effort 2 hours. No decision wait. Earlier is blocked by other merges in the same queue. Earliest 2026-12-30 15:00Z.
- **Option A built:** PR open 2027-01-02 18:00Z once the maintainer or the program owner accepts the recommendation. Effort 3 hours plus review rounds. Decision wait: one acceptance, which the holder of the decision answers the same working session. Earliest: the day of acceptance plus 1 working day.
