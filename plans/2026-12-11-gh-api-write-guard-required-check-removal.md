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

An agent cannot change or remove any existing ruleset: every PUT, PATCH and DELETE of a ruleset is refused through `gh api`, `curl` and `wget`, whatever ask marker is present. The one write that stays open is a POST that creates a ruleset, under a verified open ask, in the single Doppler-wrapped shape in item 1, because a create cannot remove a check from an existing ruleset. A removal or weakening is therefore always Matt's (or the Platform Ops writer's) by code.

## Fix

Review rounds 1 to 8 (Codex high) showed that every agent design that can change an existing ruleset needs one more control to guard the last. The design is therefore to remove the agent's path to change or delete a ruleset and to keep only the create (see the design resets below, and the ruling that narrowed the second reset).

1. **An agent never changes or deletes a ruleset through a tool the hook can read.** Every `gh api` PUT, PATCH or DELETE of a repository ruleset, every GraphQL mutation that writes one, and every `curl` or `wget` write of any method to a `/rulesets` path of the GitHub API from an agent shell is refused; so is any `curl` or `wget` write to the GitHub `/graphql` endpoint whose body names a ruleset mutation or cannot be inspected (a `@file`, stdin or a variable), and the hook's GraphQL check applies to `gh api graphql` in the same way, with or without an ask marker. **One create stays:** a `gh api -X POST` to a repository's rulesets collection, with `--input <file>` and a verified `# ask: <URL>` marker (an open issue labelled `ask`), in exactly this single-command shape: `doppler run --only-secrets GH_TOKEN -p <project> -c <config> -- gh api -X POST repos/<owner>/<repo>/rulesets --input <file>`. `<project>`, `<config>` and `<owner>` are not free: they must equal the values the machine's authority row for ruleset apply names (read from the authority table, never from the command), the actor must be the authorized one, and the existing `authority_allows` and `ask_verified` checks stay mandatory; any other value is refused. Nothing broader passes: no `$(...)` token fetch, no other wrapper, no other flags. A create adds a ruleset and cannot remove or weaken a check in an existing one (rulesets stack, and the strictest applies), so this keeps the Platform Ops bootstrap working. The Platform Ops writer over HTTP also creates missing rulesets and reports differences on existing ones; a change to an existing ruleset is Matt's. Reads stay allowed. **Stated limit:** a script, an interpreter one-liner or any client the hook cannot parse that holds a credential with repository administration rights can still write; the access boundary there is credential permissions, as the hook's header says, and the hook is a guard rail for the agent's own shell, not a substitute. The code PR lists the credentials that carry that right on agent machines so Matt can narrow them; that is tracked in the Platform Ops plan.
2. **Why not a payload-compare rule.** Rounds 1 to 8 each found a new way past a design that let an agent change a ruleset by comparing payloads: whole-object PUT with no precondition, a weakened context, a validated request that differs from the executed one, and eight variants of replaying one approval. Each needed another control to guard the previous one. Refusing PUT, PATCH and DELETE is the one rule none of them can reach, and a create has no existing check to remove, so none of those findings applies to it.
3. **The writer owns the weakening rules.** What a created ruleset may contain (no bypass actors, `enforcement` active, strict policy kept, `integration_id` kept, one coverage predicate) is enforced in the Platform Ops writer by its own plan, not by this hook.
4. **`ask_verified` keeps its one caller.** The create path in item 1 is the only caller of `ask_verified`. Its ask check is unchanged and its tests stay; the code PR deletes only the apply-to-existing branches of `ruleset_apply_allowed`. The ask-binding and single-use ideas from rounds 4 to 8 move, unbuilt, to the Platform Ops plan as options if a create ever needs replay protection. **Residual, stated and accepted by the owners (see the narrowing below):** one open ask can admit more than one create, on another repo or payload file, and a ruleset a human deleted can be created again under an open ask. Each adds a ruleset and removes nothing, and the hook does not judge payload content or workflow presence (a created ruleset that requires a check whose workflow is missing, the first-PR deadlock, and a weaker re-creation after a delete are the writer's checks, item 3 above, in the Platform Ops plan). The hook never claims single-use.
5. **Bootstrap exception.** `repos-rulesets.md` allows a narrow disable-and-restore for a bootstrap PR from an agent shell. A disable is a write to an existing ruleset and is refused. Platform Ops confirmed on the ACK log that the exception is obsolete, because its repo creation script puts the gate workflows on staging before any ruleset exists. The exception is retired in the same change, recovery is Matt's or the writer's, and `repos-rulesets.md` says so.
6. **Put the guard under version control.** Ship it as an AEC skill with its own vendored tests, one test file per rule, the same pattern as the `destructive-guard` skill, and have the user-level Claude settings call the installed copy. The existing `test_gh_api_write_guard.py` cases are ported first and must pass before the home copy is replaced.
7. **Rollout and the interim.** The hook is a per-machine file, so closing ask#309 does not close the hole by itself. The interim, ruled by the Program Cop on #296, is already installed on both machines (Mini and Air) as an edit to the installed copy, with the previous file kept beside it: PUT, PATCH and DELETE of an existing ruleset are refused through `gh api`, `curl` and `wget`; the create POST stays open under a verified ask; and the one Doppler-wrapped create shape in item 1 is accepted (backups `*.bak-2026-12-11-doppler-shape`). The code PR replaces that edited copy from the repo with the version-controlled one, and `aec doctor` reports the hook version. Until `aec doctor` shows the new version on every machine, ask#309 option A stays closed. A create path found later that can weaken an existing ruleset widens the refusal; the Program Cop is told on #296.
8. **Default-branch changes are refused for agents on every shell path.** A repository PATCH that sets `default_branch` and `gh repo edit --default-branch` are both refused; no same-run exception. Any PATCH to a repository endpoint whose body the hook cannot inspect (`--input` of any kind, a variable, an unparsed field) is refused outright. Repo bootstrap is not an agent shell command: it is the Platform Ops writer over HTTP, outside this hook.
9. **Reads and the rest are unchanged.** GET of rulesets, branch-protection reads and all other existing guard behaviour are ported as they are and pinned by the ported tests. The existing curl check in the hook only classifies `railway run` probes, so it does not cover a direct shell call. The new hook gets its own top-level check: a `curl` or `wget` write method (any of POST, PUT, PATCH, DELETE) aimed at a `/rulesets` path of the GitHub API is refused as a direct command, with a test per client form and per method. The only create is the `gh api` shape in item 1.
10. **Hook scope stays the agent's shell.** The writer's lifecycle (bootstrap resume, recreate after delete, the weakening rules and the coverage predicate) is a separate plan owned by Platform Ops. This plan ships the hook change, the version-controlled install and the rule text.
11. **The refusal is tested through the real hook protocol.** A stub test drives the PreToolUse envelope for each refused write form and asserts zero sends, and for the allowed create asserts exactly one.

## Tests

Fixture payloads and a stub `gh` (no network, no token), one test per case:

- POST to the rulesets collection in the Doppler-wrapped shape of item 1, clean payload file, with a verified ask marker: allowed; without a marker, with a closed or non-ask issue, with a bare `gh api` (no wrapper), with a `$(...)` token fetch, with a different wrapper, with extra flags or with `--input -` or a heredoc: refused
- PUT, PATCH or DELETE of a numeric ruleset id, with and without a verified ask marker, including a payload identical to live and one that only adds a context: refused
- the three real payloads from ANSWER 7595275201 (G, H, I): all refused as PUT or PATCH; the Program Cop posts the result
- every other input form of a create: `--input -`, heredoc, `-f` or `-F` fields, `--hostname` or `GH_HOST` present, an inline `AEC_ACTOR=` prefix: refused, each with its own message
- `curl` and `wget` writes of every method to a rulesets URL of the GitHub API, including POST: refused; a script that does so is out of the hook's reach and named as the stated limit in item 1
- the allowed create with a project, config or owner that differs from the authority row, or an unauthorized actor: refused
- `curl` or `wget` write to the GitHub `/graphql` endpoint with a ruleset mutation, with a `@file` or stdin body, and `gh api graphql` with a ruleset mutation: refused; a non-ruleset GraphQL read: allowed
- GET of rulesets and of branch protection: allowed
- the interim in item 7 refuses a PUT, PATCH or DELETE of a branch ruleset under a verified ask on the old hook's own test table, and still accepts the Doppler-wrapped create
- classic branch-protection writes, GraphQL protection mutations and default-branch changes (REST PATCH and `gh repo edit --default-branch`, and any opaque repository PATCH body): refused (ported tests plus new ones)
- agent `gh issue reopen` or close of an ask issue is out of scope for this plan and stays as today
- full PreToolUse envelope through the stub: zero sends for every refused form, one send for the allowed create
- the old and new guards are compared on the ported test table: only the ruleset write rows change

## Design reset (round 3, superseded by the reset of rounds 4 to 8)

Historical. The create-only and byte-binding design recorded here was removed by the later reset; the current design is items 1 to 11 above.

Three review rounds raised P0/P1 in the same area: how an agent-side guard should treat repo bootstrap, default branch and recreate. The requirement the area kept failing: the hook was trying to also own the Platform Ops writer's lifecycle (bootstrap resume, recreate after delete). Chosen option: (a) simplify plus (b) split. The hook now owns only the agent shell path (create-only, no PUT, no default-branch change, ask bound to repo and payload); writer lifecycle moves to its own Platform Ops plan. Dispositions of outstanding findings on this head: round 1 P1s fixed by create-only and byte binding; round 2 P1s fixed by items 4, 7, 8; round 3 P1s (gh repo edit, bootstrap retry) fixed by item 8 refusing both shell paths with no exception and leaving the writer untouched; round 3 P2s fixed by items 9 to 11. No requirement is changed or weakened.

## Design reset (rounds 4 to 8, narrowed below)

Historical for the "no agent write at all" choice and the pending approval, both superseded by the narrowing below; the current design is items 1 to 11.

Rounds 4 to 8 all raised P0/P1 in the same area: making an approved agent create of a ruleset safe. The requirement the area kept failing: one approval buys exactly one create, on one repo and one payload. Each fix (stdin, hook-owned file, bound ask, ledger, epoch, receipt comment, close-on-use) needed a further fix for the previous one, and round 8 still found three open replay paths. Chosen: (a) simplify. An agent does not write rulesets at all; the writer and Matt do. The class cannot occur because the path does not exist. Dispositions of every outstanding P0/P1: the byte-binding and opaque-body findings (rounds 4 to 5), the ledger, epoch, mixed-version, two-machine, receipt-deletion and unused-second-ask findings (rounds 5 to 8), and the close race: all withdrawn as not applicable, because there is no agent create to bind or spend. The default-branch findings stay fixed by the refusal of both shell paths. Option (c) caveat: this narrows what an agent may do under `repos-rulesets.md`; that rule belongs to Platform Ops, whose approval is requested on the ACK log. No security, merge-gate or contract requirement is weakened.

## Narrowing of the second reset (ruling, 2026-12-11)

The Program Cop ruled on the ACK log (comment 7623048139) that the create POST stays open under a verified ask, because Platform Ops creates rulesets on every new repo and a create cannot remove a check from an existing ruleset; Platform Ops, the owner of `repos-rulesets.md`, confirmed the narrowing (comment 7623359009: agent apply to existing rulesets and the disable-and-restore exception go away; the create under a verified ask with `--input` stays) and the Doppler-wrapped create shape was ruled in comment 7623747975. This changes option (a) of the second reset from "no agent write at all" to "no agent change or delete, create only". The owner of the changed requirement approved it in writing on the log, and no security, merge-gate or contract requirement is weakened: the findings of rounds 4 to 8 were about changing an existing ruleset or replaying one approval, and a create adds a ruleset without altering any existing one. Weakening content inside a new ruleset remains the writer's rule (item 3). **Dispositions on this head of the rounds 4 to 8 findings:** the byte-binding, opaque-body, ledger, epoch, mixed-version, two-machine, receipt-deletion, unused-second-ask and close-race findings were all about changing an existing ruleset or spending one approval once; they are withdrawn as not applicable to a create, since refusing PUT, PATCH and DELETE removes the path they described. The requirement "one approval buys exactly one create" is changed to "a create under a verified ask cannot weaken an existing ruleset", by the owners of that requirement (Program Cop ruling 7623048139, Platform Ops confirmation 7623359009), and the residual replay and recreation cases are stated in item 4 and left to the writer's plan. The default-branch findings stay fixed by item 8.

## Earlier findings to carry into the same change

- Heredoc input: a payload given by heredoc is refused today with a misleading message; give it its own.
- Inline `AEC_ACTOR=` prefix: refused today; reword the refusal to say where the actor must be set.
- Pre-push hook "Skip ... (not initialized)": ask whether the skip should fail closed (tracked separately in the pre-push hook plan).

## Rule to write down

Add to `platform-ops/repos-rulesets.md`, next to the URL-only rule: a required status check is removed only by Matt; the guard refuses every agent PUT, PATCH and DELETE of a ruleset, so no ask or authority row can authorise it, and the one agent write is the create in the Doppler-wrapped shape under a verified ask. The disable-and-restore bootstrap exception and any agent apply to an existing ruleset are removed. Credentials with administration rights are the boundary for clients the guard cannot parse.

## Date and owner

- Owner: agents-environment-config maintainers (Traffic Cop · agents-environment-config authors and merges through its own cop path; review by Codex high).
- This plan: PR opened 2026-12-11, before 16:35Z.
- Code PR (guard change, tests, move under version control): opens by 2026-12-13 18:00Z (the 2026-12-12 12:00Z date was missed because the plan wording waited on Platform Ops, whose answer landed 2026-12-11 14:19Z, and the plan review rounds that followed).
- Until it merges, ask#309 option A stays closed, as the Program Cop ruled. Nothing in this plan changes `ruleset-apply` authority.

## Done when

The test cases above pass in CI, the guard is installed from the repo on every machine, the rule is in `repos-rulesets.md`, and the Program Cop has re-run the G, H, I dry run against the new guard and posted the result.
