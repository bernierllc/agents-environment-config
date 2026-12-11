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
3. **A POST must not weaken what already protects.** Reject bypass actors on create (existing policy), `enforcement` other than `active`, and any payload whose `required_status_checks` rule sets `strict_required_status_checks_policy` to false, drops an `integration_id` the repo's current config has for that context, or whose effective ref set fails the coverage predicate in item 9. Rulesets layer, so a second ruleset cannot cancel the first; these rules keep the new one from being a quiet exemption.
4. **Bind the validated request to the executed one.** The hook validates one set of bytes and one destination. It copies the validated bytes to a new hook-created file (mode 0400, in a mode 0700 directory it creates) and rewrites the approved command through `updatedInput` to send that file path, so `gh` never reopens the agent's file. Host and repository are pinned (`--hostname` and `GH_HOST` refused). A same-user process could still alter that file; the plan says so, because the access-control boundary is credential permissions, as the hook's own header states. The stub test runs the rewritten command as a separate process after the hook exits and asserts the method, host, path and body it receives.
5. **Bootstrap exception.** `repos-rulesets.md` allows a narrow disable-and-restore for a bootstrap PR. Under this plan a disable is a PUT and so is Matt's. The exception is retired in the same change, recovery is assigned to Matt, and `repos-rulesets.md` says so.
6. **Put the guard under version control.** Ship it as an AEC skill with its own vendored tests, one test file per rule, the same pattern as the `destructive-guard` skill, and have the user-level Claude settings call the installed copy. The existing `test_gh_api_write_guard.py` cases are ported first and must pass before the home copy is replaced.
7. **The ask marker is bound to the target and spent by closing it.** A POST passes only when the verified ask is an open issue naming the same repository and the sha256 of the payload bytes. Just before the send the hook closes the ask issue; a closed ask is never accepted. Closing is recorded by GitHub on the issue, is the same on every machine, and cannot be undone by deleting a comment. Reopening an `ask` issue is refused for agents (it is Matt's). A close that fails refuses the send. Recreating a deleted ruleset therefore needs a new ask, issued after the deletion. This tightens `ask_verified`, which today checks only that the issue is open and labelled `ask`. Rollout gate: the hook is a per-machine file, so asks are not accepted for POST until `aec doctor` shows the new hook version on every machine (Air and Mini today); until then ask#309 option A stays closed and the old hook is the only writer.
8. **Default-branch changes are refused for agents on every shell path.** A repository PATCH that sets `default_branch` and `gh repo edit --default-branch` are both refused; no same-run exception. Any PATCH to a repository endpoint whose body the hook cannot inspect (`--input` of any kind, a variable, an unparsed field) is refused outright. Repo bootstrap is not an agent shell command: it is the Platform Ops writer over HTTP, outside this hook.
9. **One coverage predicate.** A create is accepted when its effective ref set (includes minus excludes, excludes win) contains the default branch or an explicit main or staging ref. A main-only ruleset on a repo whose default is staging therefore passes (the bootstrap fixture). The same predicate is a shared function with one test table that both the hook and the Platform Ops writer import or copy under a parity test.
10. **Hook scope stays the agent's shell.** The writer's bootstrap resume and writer-side enforcement of items 3 and 9 are a separate plan owned by Platform Ops; this plan ships the hook, the single-use ledger and the shared predicate.
11. **The handoff is tested through the real hook protocol.** A stub test drives the PreToolUse envelope, then runs the rewritten command as its own process, and asserts exactly one send after approval and zero after denial.

## Tests

Fixture payloads and a stub `gh` (no network, no token), one test per case:

- POST to the collection with a clean active payload: allowed by the existing authority path
- POST with bypass actors, `enforcement` disabled or evaluate, strict policy off, a dropped `integration_id`, or a ref set failing the item 9 predicate: refused
- PUT to a numeric ruleset id: refused with and without a verified ask marker, including a payload identical to live and one that only adds a context
- a context inserted between validation and write (race): refused, since PUT is never agent-allowed
- PATCH, DELETE, classic branch-protection writes and GraphQL protection mutations: still refused (ported tests)
- POST to anything but the collection path, or with a non-numeric id segment: refused
- payload file replaced after validation: the stub receives the validated snapshot from the hook-created file, never the replaced file; the stub asserts the received body, method, host and path equal the validated ones
- ask for repo A used on repo B, or on an edited payload: refused
- the same ask used on two hook installations (two fixture homes, one shared fake issue): the second is refused after the first closes it; two simultaneous uses: exactly one send (close is the lock)
- agent `gh issue reopen` of an ask issue: refused
- close failure: no send
- the same ask used twice (delete then re-POST): second use refused
- repository PATCH with `--input` or an opaque body: refused
- `gh repo edit --default-branch` and the REST PATCH: both refused for agents
- effective-coverage table: includes, excludes (excludes win), default branch staging with a main-only ruleset (passes), a ruleset covering neither (refused)
- full PreToolUse envelope through the stub: exactly one send after approval, zero after denial
- `--hostname` or `GH_HOST` present: refused
- overlapping POST (second ruleset on the same branch): allowed only when it passes the weakening rules above
- malformed or oversized payloads, duplicate rule entries, unknown rule types: refused, naming the field
- the three real payloads from ANSWER 7595275201 (G, H, I) are re-run against the new guard; the Program Cop posts the result

## Design reset (round 3)

Three review rounds raised P0/P1 in the same area: how an agent-side guard should treat repo bootstrap, default branch and recreate. The requirement the area kept failing: the hook was trying to also own the Platform Ops writer's lifecycle (bootstrap resume, recreate after delete). Chosen option: (a) simplify plus (b) split. The hook now owns only the agent shell path (create-only, no PUT, no default-branch change, ask bound to repo and payload); writer lifecycle moves to its own Platform Ops plan. Dispositions of outstanding findings on this head: round 1 P1s fixed by create-only and byte binding; round 2 P1s fixed by items 4, 7, 8; round 3 P1s (gh repo edit, bootstrap retry) fixed by item 8 refusing both shell paths with no exception and leaving the writer untouched; round 3 P2s fixed by items 9 to 11. No requirement is changed or weakened.

## Design reset (item 7, rounds 4 to 7)

Item 7 failed four rounds in a row, each with a new way to replay an ask: an old ask after a delete, a pre-rollout ask, an ask used on two machines, a mixed-version rollout, a deleted receipt. The requirement it was failing: one approval buys one create. A local ledger, an epoch and a receipt comment each guarded a copy of that fact that something else could drop. Chosen: (a) simplify. The single fact is the ask issue's own state: the hook closes it, a closed ask is refused, reopening is Matt's. That removes the ledger, the epoch and the receipt comment, so none of those can be dropped or forked. Mixed versions are handled by the rollout gate in item 7, not by data. Dispositions: replay after delete, pre-rollout replay, two-machine replay, deleted receipt: closed by the close-on-use rule (the ask is spent in GitHub's own state). Mixed-version replay: closed by the rollout gate, with ask#309 option A closed until both machines run the new hook. Nothing is weakened; no gate is waived.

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
