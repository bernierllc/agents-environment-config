# One source for global agent rule files, and a session-start drift check

**Status:** approved plan work; every step proceeds (none is labeled Future or Backlog).
**Priority:** High (a rule edited on one machine silently misses the other; the miss is invisible until an agent acts on the stale copy).
**Origin:** Program Cop BETTER PRACTICE, 2026-12-02: the global rule file and the on-demand rule references are hand-copied per machine, so an edit made on one machine never reaches the other.

## Problem and root cause

A user who runs agents on two or more machines keeps two kinds of rule files as plain local files, one copy per machine:

| File | Read by | How it reaches a machine today |
|---|---|---|
| the global rule file (Codex reads it natively, Claude Code imports it) | every session, every turn | a hand copy |
| the on-demand rule-reference directory (one markdown file per topic) | a session that reaches the index row for that topic | a hand copy |

Nothing records which copy is authoritative, nothing compares the copies, and nothing tells a session that its copy is stale. An edit on machine A is correct there and silently absent on machine B, so two agents on the same day follow different rules. The existing session-start hook (`rules-changed.sh`-style, "files changed in the last 7 days") reports what moved on *this* machine only, so it cannot see the miss.

Measured 2026-12-02 (read-only, both machines): the global rule file and all 16 reference files were byte-identical. Only machine-local `.bak-*` backup files differed. The drift is a standing risk, not a current incident; the fix is a mechanism, not a one-off sync.

## Incumbents (checked before any step builds anything)

| Need | Already provides it | Gap |
|---|---|---|
| Deliver files to a machine from one source | `docs/superpowers/plans/2026-10-06-org-config-settings-delivery.md` (ROADMAP Tier 2, "Org-config settings & file delivery"): git-sourced org config with a `files` section (`src` → agent-relative `dst`, allow-list of destinations, drift refusal when the local copy was edited), applied by `aec org apply` / `aec update` | **status "proposed", not implemented** (no `agent_settings` / `files` handling under `aec/lib/org_config/`); twelve plan revisions, so it is a large unit that will not land soon |
| Detect that a managed file drifted | `scripts/check-vendored-drift.py` (vendored-file byte drift in this repo's CI), `aec doctor`, the agent-blurb drift state (`aec/lib/agent_blurb/`, `compute_drift`) | none reads the global rule file or the reference directory; none runs at session start |
| A drift check that reaches the model at session start | ROADMAP "MCP launcher catalog items" plan: "a drift check that reaches the model at session start", scheduling pending | the hook mechanism is shared; the *content* compared is different, so this plan reuses that hook rather than adding a second one |
| What changed this week on this machine | the user's own SessionStart hook (a `find -mtime -7` listing) | local only; cannot see another machine |

No new delivery engine is written here. Delivery is the incumbent plan's `files` section. This plan adds the part nothing provides: a recorded source of truth and a check that names differing files.

## Decision

Two steps, in this order. Each is useful on its own.

1. **Drift check first (flag it, rung 3 of the "remembering is a failure mode" ladder).** Cheap, no new delivery engine, and it closes the silent-miss immediately.
2. **Delivery second (do it for us, rung 1).** Once the incumbent `files` delivery ships, the source repo becomes the only place a rule is edited and the machines receive it; the Step 1 check keeps running as the guard against a local edit.

Rejected: comparing machine to machine over ssh. It needs both machines awake and reachable at every session start, and it breaks for a user with a single machine plus a cloud session. The check compares each machine to the *source*, which every machine can reach.

## Step 1: source of truth and drift check

1. **The source.** One private git repository owned by the user holds the global rule file and the reference directory (`rules/` layout below). It is the user's own repo, never this repository: rule content is personal or organisation-specific and the "Product scope" rule forbids it in committed files here. AEC ships the mechanism and a documented layout, not anyone's rules.
2. **Registration.** A new preference `rules_source` (a git URL or local checkout path) in AEC's preferences, off by default. Unset means no check runs and nothing is read. This is an opt-in setting with a safe default, per the product-scope rule.
3. **The manifest.** The source repo carries `rules.manifest.json`: for each file, `dst` (agent-relative destination, from the same allow-list the delivery plan defines) and a sha256 of its bytes. A pre-commit hook or a CI step in the *source* repo regenerates it, so the manifest cannot be edited by hand and left stale (a guard where the guarded thing cannot delete it).
4. **The check.** `aec rules check` resolves `rules_source`, reads the manifest at the source's default branch (a cached fetch; a fetch failure is reported as `unverified`, never as clean), hashes each destination file on this machine, and prints one line per file: `ok`, `differs`, `missing-here`, `not-in-source`. Exit 0 only when every file is `ok`; exit 1 on any difference; exit 2 on bad input or an unreadable source. Local-only backup files (`.bak-*`) are ignored by a documented glob.
5. **Session start.** The check runs from the SessionStart hook mechanism the MCP-launcher plan introduces (one shared hook, not a second one) and prints, only when something differs, `RULE FILES DIFFER FROM <source>: <names>`, so the model is told rather than expected to notice. The output names the fix: which side is newer (by the source's last commit touching the file versus this machine's mtime) and the command to apply the source copy. No automatic overwrite in this step.
6. **Tests (real files, no mocks).** A temp directory acts as the agent home and a local bare git repo as the source: identical → exit 0; one edited file → `differs` names exactly that file; a missing file; a file only here; an unreachable source → exit 2 and `unverified`, never exit 0; `.bak-*` ignored; a manifest hash that no longer matches the source's own bytes is itself reported (a stale manifest must not read as clean).
7. **Docs.** README and `docs/` describe the `rules_source` layout with placeholder names (`my-rules`), and note that the user's own global rules say where to edit.

## Step 2: delivery from the source (depends on the incumbent plan)

1. Do not build a second delivery path. When "Org-config settings & file delivery" ships its `files` section, point the user's org config at the same `rules_source` repo so `aec update` applies the source copy to every machine. Until then the drift check from Step 1 is the guard and the fix is a manual copy named in its output.
2. The incumbent's drift refusal (a machine-local edit is not silently overwritten) and Step 1's `differs` line are the same event seen twice; when Step 2 lands, `aec rules check` calls the incumbent's comparison rather than keeping its own hash code, and the duplicate is deleted in the same PR.
3. Cutover: edits to a rule go to the source repo only; a machine-local edit is reported by the next session start, not lost.

## Affected surfaces

- New: `aec rules check` (command), the `rules_source` preference, `rules.manifest.json` schema, the manifest-regeneration step for the source repo, tests, docs.
- Shared with: the MCP-launcher plan (session-start hook), the org-config delivery plan (`files` section and its destination allow-list). Settle the allow-list and the hook entry point with those plans' owners before Step 1 code starts; do not invent a second one.
- Not touched: the global rule file's content, any existing rule or reference file, the user's own SessionStart hook.

## Done when

- A rule file that differs between a machine and the source is named at the next session start on that machine, with the fix.
- An unreachable source never reads as "all files match".
- After Step 2, an edit made in the source reaches every machine with no hand copy.
