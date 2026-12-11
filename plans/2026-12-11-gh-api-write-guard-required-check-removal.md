---
status: approved
owner: agents-environment-config maintainers
---

# gh-api-write-guard: an agent can never remove a required status check

Source: Program Cop NUDGE on nevar-platform-ops#296 (comment 7620628598) and the dry run in ANSWER 7595275201 (real payload: case G allowed, H and I blocked). Rule from the Program Cop's REPLY 7595253496: removing a required status check is Matt's under the proof-of-authority rules, never an agent's.

## Root cause

`ruleset_apply_allowed` in `gh-api-write-guard.py` in the user-level Claude hooks directory (lines 509 to 519) lets an agent POST or PUT a branch ruleset from an `--input` file. The payload check `payload_is_branch_ruleset` only asks whether the payload says `"target": "branch"`. It never reads `rules`, so a PUT that drops a `required_status_checks` context passes the shape check. The only remaining gate is `authority_allows("ruleset-apply.bernierllc.prod")`, and with a verified `# ask: <URL>` marker (an open issue labelled `ask`) both gates pass. Any open ask-labelled issue therefore authorises any ruleset content, including a removal. That is a guard defect, not authority.

Two more facts found while reading it:

1. The guard file is not under version control. It lives only in the user-level Claude hooks directory, with a `.bak` beside it. Nothing reviews a change to it and nothing tests it in CI. This is itself part of the defect.
2. The guard answers "may an agent apply a ruleset" with a single key. Removal of a protection and addition of one are the same key, so one ask covers both.

## Answer to the Program Cop's question 2

Yes. After this plan the guard reads the payload and refuses an agent PUT or POST that removes a required status check context, so a removal is always Matt's by code, whatever ask marker is present.

## Fix

1. **Compare, do not trust.** For a PUT to `repos/<org>/<repo>/rulesets/<id>`, the guard reads the live ruleset with a GET (it already calls `_gh` for ask verification) and compares the set of `required_status_checks` contexts in `rules` with the payload's set. Refuse when any live context is missing from the payload, when the payload drops the `required_status_checks` rule entirely, when the payload turns the ruleset `enforcement` from `active` to anything else, or when the live ruleset cannot be read (fail closed).
2. **POST** (a new ruleset) has nothing to remove and keeps the existing path.
3. **A removal has no agent path.** Refusal text says a required-check removal is Matt's, names the context, and states there is no ask marker that passes it. The existing authority key is untouched; the new refusal sits before it, so no gate or marker can reach it.
4. **A payload the guard cannot parse for contexts** (a `rules` entry of a type it does not know, a malformed `required_status_checks`) fails closed with a message naming the field.
5. **Put the guard under version control.** Ship it as an AEC skill with its own vendored tests, one test file per rule, the same pattern as the `destructive-guard` skill and have the user-level Claude settings call the installed copy. The home copy stops being the source of truth.

## Tests

Fixture ruleset and payload files with a stub `gh` (no network, no token), one test per case:

- payload equal to live: allowed with the existing authority path
- payload adds a context: allowed
- payload removes one context: refused, with and without a verified ask marker
- payload drops the whole `required_status_checks` rule: refused
- payload sets enforcement to `disabled` or `evaluate`: refused
- live ruleset unreadable (stub exits non-zero): refused
- unknown rule type or malformed contexts: refused, names the field
- the three real payloads from ANSWER 7595275201 (G, H, I): G still allowed only if it removes nothing; H and I still blocked

## Earlier findings to carry into the same change

- Short-form `ask#<n>` marker: decide whether it is accepted, then document it in the refusal text.
- Heredoc input: a payload given by heredoc is refused today with a misleading message; give it its own.
- Inline `AEC_ACTOR=` prefix: refused today; reword the refusal to say where the actor must be set.
- Pre-push hook "Skip ... (not initialized)": ask whether the skip should fail closed (tracked separately in the pre-push hook plan).

## Rule to write down

Add to `platform-ops/repos-rulesets.md`, next to the URL-only rule: a required status check is removed only by Matt; the guard enforces it by reading the payload, so no ask or authority row can authorise it.

## Date and owner

- Owner: agents-environment-config maintainers (Traffic Cop · agents-environment-config authors and merges through its own cop path; review by Codex high).
- This plan: PR opened 2026-12-11, before 16:35Z.
- Code PR (guard change, tests, move under version control): 2026-12-12 12:00Z.
- Until it merges, ask#309 option A stays closed, as the Program Cop ruled. Nothing in this plan changes `ruleset-apply` authority.

## Done when

The nine test cases pass in CI, the guard is installed from the repo, the rule is in `repos-rulesets.md`, and the Program Cop has re-run the G, H, I dry run against the new guard and posted the result.
