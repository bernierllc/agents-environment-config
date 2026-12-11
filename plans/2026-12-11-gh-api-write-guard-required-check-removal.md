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

Yes. After this plan an agent can only create a ruleset, never replace one, and a create cannot weaken protection. A removal is a PUT, so it is always Matt's by code, whatever ask marker is present.

## Fix

Round 1 review (Codex high, fc9dcb49) found the read-then-compare design unsound for existing rulesets: the write is whole-object replacement with no `If-Match`, so a compare can be stale by the time the PUT lands. The design therefore changes.

1. **An agent may only create.** The agent path is a POST of a new ruleset to the repo's rulesets collection endpoint, nothing else. This is the create-only behaviour the Platform Ops writer already has (`apply_ruleset` in its GitHub client: it creates missing rulesets and reports differences on existing ones). The guard reuses that contract instead of adding a second comparison engine.
2. **Every PUT to an existing ruleset is Matt's.** No marker, authority row or payload comparison opens it, because nothing can make the write atomic (no precondition header, and no exclusive control of every writer). Revisit only if GitHub adds a write precondition; that is a new plan.
3. **A POST must not weaken what already protects.** Reject bypass actors on create (existing policy), `enforcement` other than `active`, and any payload whose `required_status_checks` rule sets `strict_required_status_checks_policy` to false, drops an `integration_id` the repo's current config has for that context, or whose `conditions` do not include the default branch. Rulesets layer, so a second ruleset cannot cancel the first; these rules keep the new one from being a quiet exemption.
4. **Bind the validated request to the executed one.** The hook validates one set of bytes and one destination, and the sender consumes exactly those bytes: the hook hands the validated body to `gh` on stdin and refuses any `--input` file that is not stdin, so there is no second read to race. The host and repository are pinned (`--hostname` and `GH_HOST` refused), and the stub in tests asserts the method, host, path and body it actually receives. The plan's "never" is stated with the real boundary: shell checks stop accidental and agent-driven writes, and credential permissions are the access-control boundary (the hook's own header says so).
5. **Bootstrap exception.** `repos-rulesets.md` allows a narrow disable-and-restore for a bootstrap PR. Under this plan a disable is a PUT and so is Matt's. The exception is retired in the same change, recovery is assigned to Matt, and `repos-rulesets.md` says so.
7. **The ask marker is bound to the target.** A POST passes only when the verified ask names the same repository and the sha256 of the payload bytes; an ask for repo A cannot authorize a ruleset on repo B, and an edited payload needs a new ask. This tightens `ask_verified`, which today checks only that the issue is open and labelled `ask`.
8. **Default-branch changes are refused for agents on every shell path.** A repository PATCH that sets `default_branch` and `gh repo edit --default-branch` are both refused; there is no same-run exception in the hook. Repo bootstrap is not an agent shell command: it is the Platform Ops writer over HTTP, outside this hook, so its retry behaviour stays as it is and is covered by the Platform Ops plan below.
9. **One coverage predicate.** A create is accepted when its effective ref set (includes minus excludes, excludes win) contains the default branch or an explicit main or staging ref. A main-only ruleset on a repo whose default is staging therefore passes (the bootstrap fixture). The same predicate is a shared function with one test table that both the hook and the Platform Ops writer import or copy under a parity test.
10. **Hook scope stays the agent's shell.** Everything about the Platform Ops writer (recreate after a delete needing a fresh approval issued after the deletion, bootstrap resume after an interrupt, writer-side enforcement of items 3 and 9) is a separate plan owned by Platform Ops, linked from the Program Cop's #296 thread; this plan only ships the hook and the shared predicate.
11. **The handoff is tested through the real hook protocol.** The hook reads the PreToolUse envelope and returns allow or block; the plan's stdin handoff is the hook rewriting the approved command to read the validated bytes from a hook-owned file descriptor, or refusing the command if it cannot. A stub test drives the full envelope path and asserts exactly one send after approval and zero after denial.

6. **Put the guard under version control.** Ship it as an AEC skill with its own vendored tests, one test file per rule, the same pattern as the `destructive-guard` skill, and have the user-level Claude settings call the installed copy. The existing `test_gh_api_write_guard.py` cases are ported first and must pass before the home copy is replaced.

## Tests

Fixture payloads and a stub `gh` (no network, no token), one test per case:

- POST to the collection with a clean active payload: allowed by the existing authority path
- POST with bypass actors, `enforcement` disabled or evaluate, strict policy off, a dropped `integration_id`, or conditions missing the default branch: refused
- PUT to a numeric ruleset id: refused with and without a verified ask marker, including a payload identical to live and one that only adds a context
- a context inserted between validation and write (race): refused, since PUT is never agent-allowed
- PATCH, DELETE, classic branch-protection writes and GraphQL protection mutations: still refused (ported tests)
- POST to anything but the collection path, or with a non-numeric id segment: refused
- payload file changed after the hook read it, or any `--input` that is not stdin: refused; the stub asserts the received body, method, host and path equal the validated ones
- ask for repo A used on repo B, or on an edited payload: refused
- `gh repo edit --default-branch` and the REST PATCH: both refused for agents
- effective-coverage table: includes, excludes (excludes win), default branch staging with a main-only ruleset (passes), a ruleset covering neither (refused)
- full PreToolUse envelope through the stub: exactly one send after approval, zero after denial
- `--hostname` or `GH_HOST` present: refused
- overlapping POST (second ruleset on the same branch): allowed only when it passes the weakening rules above
- malformed or oversized payloads, duplicate rule entries, unknown rule types: refused, naming the field
- the three real payloads from ANSWER 7595275201 (G, H, I) are re-run against the new guard; the Program Cop posts the result

## Design reset (round 3)

Three review rounds raised P0/P1 in the same area: how an agent-side guard should treat repo bootstrap, default branch and recreate. The requirement the area kept failing: the hook was trying to also own the Platform Ops writer's lifecycle (bootstrap resume, recreate after delete). Chosen option: (a) simplify plus (b) split. The hook now owns only the agent shell path (create-only, no PUT, no default-branch change, ask bound to repo and payload); writer lifecycle moves to its own Platform Ops plan. Dispositions of outstanding findings on this head: round 1 P1s fixed by create-only and byte binding; round 2 P1s fixed by items 4, 7, 8; round 3 P1s (gh repo edit, bootstrap retry) fixed by item 8 refusing both shell paths with no exception and leaving the writer untouched; round 3 P2s fixed by items 9 to 11. No requirement is changed or weakened.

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

The test cases above pass in CI, the guard is installed from the repo, the rule is in `repos-rulesets.md`, and the Program Cop has re-run the G, H, I dry run against the new guard and posted the result.
