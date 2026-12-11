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

Yes. After this plan an agent cannot write a ruleset at all: every POST, PUT, PATCH and DELETE is refused whatever ask marker is present. A removal is therefore always Matt's (or the Platform Ops writer's) by code.

## Fix

Review rounds 1 to 8 (Codex high) showed that every agent-write design needs one more control to guard the last. The design is therefore to remove the agent's ruleset write path (see the design reset below).

1. **An agent never writes a ruleset through a tool the hook can read.** Every `gh api` POST, PUT, PATCH or DELETE of a repository ruleset, every GraphQL mutation that writes one, and every `curl` or `wget` write to a `/rulesets` path of the GitHub API from an agent shell is refused, with or without an ask marker. Ruleset writes are made by the Platform Ops writer over HTTP (it already creates missing rulesets and reports differences on existing ones) or by Matt. This removes the `ruleset_apply_allowed` path, so no payload, ask or authority row can authorise a removal, and nothing about asks needs to be single-use, bound or replay-proof. Reads stay allowed. **Stated limit:** a script, an interpreter one-liner or any client the hook cannot parse that holds a credential with repository administration rights can still write; the access boundary there is credential permissions, as the hook's header says, and the hook is a guard rail for the agent's own shell, not a substitute. The code PR lists the credentials that carry that right on agent machines so Matt can narrow them; that is tracked in the Platform Ops plan.
2. **Why not a narrower rule.** Rounds 1 to 8 each found a new way past a create-only or payload-compare design: whole-object PUT with no precondition, a weakened context, a validated request that differs from the executed one, and eight variants of replaying one approval. Each needed another control to guard the previous one. Refusing the write class is the one rule none of them can reach.
3. **The writer owns the weakening rules.** What a created ruleset may contain (no bypass actors, `enforcement` active, strict policy kept, `integration_id` kept, one coverage predicate) is enforced in the Platform Ops writer by its own plan, not by this hook.
4. **`ask_verified` loses its only caller.** In the inspected hook the ruleset exception is the sole caller of `ask_verified`. The code PR deletes the function and its tests with the exception, rather than leaving a dead path. The ask-binding and single-use ideas from rounds 4 to 8 move, unbuilt, to the Platform Ops plan as options if the writer ever accepts agent-supplied asks.
5. **Bootstrap exception.** `repos-rulesets.md` allows a narrow disable-and-restore for a bootstrap PR from an agent shell. Under this plan a disable is a write and so is refused. The exception is retired in the same change, recovery is Matt's or the writer's, and `repos-rulesets.md` says so.
6. **Put the guard under version control.** Ship it as an AEC skill with its own vendored tests, one test file per rule, the same pattern as the `destructive-guard` skill, and have the user-level Claude settings call the installed copy. The existing `test_gh_api_write_guard.py` cases are ported first and must pass before the home copy is replaced.
7. **Rollout and the interim.** The hook is a per-machine file and the old one still accepts a PUT or POST under any open ask-labelled issue, so closing ask#309 does not close the hole. The first step on each machine, before the code PR, is a one-line change to the installed copy that makes `ruleset_apply_allowed` return false (a refusal, nothing else; the `.bak` beside it is kept). Owner: agents-environment-config maintainers; the Program Cop confirms the stopgap on #296. The stopgap covers `gh api` only; a direct `curl` or `wget` write stays open on the old hook until the code PR installs the new one, and the plan says so here rather than claiming otherwise. If Matt wants that gap closed sooner, the same one-line stopgap is extended with the curl and wget check; that is his call on #296. The code PR then replaces the installed copy from the repo, and `aec doctor` reports the hook version. Until `aec doctor` shows the new version on every machine (Air and Mini today), ask#309 option A stays closed.
8. **Default-branch changes are refused for agents on every shell path.** A repository PATCH that sets `default_branch` and `gh repo edit --default-branch` are both refused; no same-run exception. Any PATCH to a repository endpoint whose body the hook cannot inspect (`--input` of any kind, a variable, an unparsed field) is refused outright. Repo bootstrap is not an agent shell command: it is the Platform Ops writer over HTTP, outside this hook.
9. **Reads and the rest are unchanged.** GET of rulesets, branch-protection reads and all other existing guard behaviour are ported as they are and pinned by the ported tests. The existing curl check in the hook only classifies `railway run` probes, so it does not cover a direct shell call. The new hook gets its own top-level check: a `curl` or `wget` write method aimed at a `/rulesets` path of the GitHub API is refused as a direct command, with a test per client form and per method.
10. **Hook scope stays the agent's shell.** The writer's lifecycle (bootstrap resume, recreate after delete, the weakening rules and the coverage predicate) is a separate plan owned by Platform Ops. This plan ships the hook change, the version-controlled install and the rule text.
11. **The refusal is tested through the real hook protocol.** A stub test drives the PreToolUse envelope for each write form and asserts zero sends.

## Tests

Fixture payloads and a stub `gh` (no network, no token), one test per case:

- POST to the rulesets collection, clean active payload, with a verified ask marker and without: refused
- PUT, PATCH or DELETE of a numeric ruleset id, with and without a verified ask marker, including a payload identical to live and one that only adds a context: refused
- the three real payloads from ANSWER 7595275201 (G, H, I): all refused; the Program Cop posts the result
- every input form: `--input` file, `--input -`, heredoc, `-f` or `-F` fields, `--hostname` or `GH_HOST` present, an inline `AEC_ACTOR=` prefix: refused, each with its own message
- `curl -X DELETE`, `curl -X PUT` and `wget --method` to a rulesets URL of the GitHub API: refused; a script that does so is out of the hook's reach and named as the stated limit in item 1
- GET of rulesets and of branch protection: allowed
- the stopgap in item 7 refuses a PUT or POST of a branch ruleset under a verified ask on the old hook's own test table
- classic branch-protection writes, GraphQL protection mutations and default-branch changes (REST PATCH and `gh repo edit --default-branch`, and any opaque repository PATCH body): refused (ported tests plus new ones)
- agent `gh issue reopen` or close of an ask issue is out of scope for this plan and stays as today
- full PreToolUse envelope through the stub: zero sends for every refused form
- the old and new guards are compared on the ported test table: only the ruleset write rows change

## Design reset (round 3, superseded by the reset of rounds 4 to 8)

Historical. The create-only and byte-binding design recorded here was removed by the later reset; the current design is items 1 to 11 above.

Three review rounds raised P0/P1 in the same area: how an agent-side guard should treat repo bootstrap, default branch and recreate. The requirement the area kept failing: the hook was trying to also own the Platform Ops writer's lifecycle (bootstrap resume, recreate after delete). Chosen option: (a) simplify plus (b) split. The hook now owns only the agent shell path (create-only, no PUT, no default-branch change, ask bound to repo and payload); writer lifecycle moves to its own Platform Ops plan. Dispositions of outstanding findings on this head: round 1 P1s fixed by create-only and byte binding; round 2 P1s fixed by items 4, 7, 8; round 3 P1s (gh repo edit, bootstrap retry) fixed by item 8 refusing both shell paths with no exception and leaving the writer untouched; round 3 P2s fixed by items 9 to 11. No requirement is changed or weakened.

## Design reset (rounds 4 to 8)

Rounds 4 to 8 all raised P0/P1 in the same area: making an approved agent create of a ruleset safe. The requirement the area kept failing: one approval buys exactly one create, on one repo and one payload. Each fix (stdin, hook-owned file, bound ask, ledger, epoch, receipt comment, close-on-use) needed a further fix for the previous one, and round 8 still found three open replay paths. Chosen: (a) simplify. An agent does not write rulesets at all; the writer and Matt do. The class cannot occur because the path does not exist. Dispositions of every outstanding P0/P1: the byte-binding and opaque-body findings (rounds 4 to 5), the ledger, epoch, mixed-version, two-machine, receipt-deletion and unused-second-ask findings (rounds 5 to 8), and the close race: all withdrawn as not applicable, because there is no agent create to bind or spend. The default-branch findings stay fixed by the refusal of both shell paths. Option (c) caveat: this narrows what an agent may do under `repos-rulesets.md`; that rule belongs to Platform Ops, whose approval is requested on the ACK log. No security, merge-gate or contract requirement is weakened.

## Earlier findings to carry into the same change

- Heredoc input: a payload given by heredoc is refused today with a misleading message; give it its own.
- Inline `AEC_ACTOR=` prefix: refused today; reword the refusal to say where the actor must be set.
- Pre-push hook "Skip ... (not initialized)": ask whether the skip should fail closed (tracked separately in the pre-push hook plan).

## Rule to write down

Add to `platform-ops/repos-rulesets.md`, next to the URL-only rule: a required status check is removed only by Matt; the guard refuses every agent write to a ruleset, so no ask or authority row can authorise it. Credentials with administration rights are the boundary for clients the guard cannot parse.

## Date and owner

- Owner: agents-environment-config maintainers (Traffic Cop · agents-environment-config authors and merges through its own cop path; review by Codex high).
- This plan: PR opened 2026-12-11, before 16:35Z.
- Code PR (guard change, tests, move under version control): 2026-12-12 12:00Z.
- Until it merges, ask#309 option A stays closed, as the Program Cop ruled. Nothing in this plan changes `ruleset-apply` authority.

## Done when

The test cases above pass in CI, the guard is installed from the repo, the rule is in `repos-rulesets.md`, and the Program Cop has re-run the G, H, I dry run against the new guard and posted the result.
