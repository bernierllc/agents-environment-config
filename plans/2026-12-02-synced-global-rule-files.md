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
2. **Registration.** A new preference `rules_source` (an https/ssh git URL, or an absolute local checkout path) in AEC's preferences, off by default. Unset means no check runs and nothing is read. This is an opt-in setting with a safe default, per the product-scope rule.
3. **The manifest.** The source repo carries `rules.manifest.json`: for each file, `src` (path inside the source repo), `dst` (agent-relative destination, from the same allow-list the delivery plan defines) and a sha256 of the source bytes. Completeness is enforced from the source side, not trusted from the manifest: the source repo's `rules/` directory is the independent enumeration, and the manifest must list exactly the regular files tracked under it (a tracked file the manifest omits, an entry whose `src` is missing, a symlink, or a path escaping the repo are each `manifest-invalid`; an empty manifest over a non-empty `rules/` is `manifest-invalid`). A pre-commit hook or a CI step in the *source* repo regenerates the manifest and fails on any of those conditions, so it cannot be edited by hand and left stale. That hook is a convenience only: `aec rules check` re-derives the same conditions itself on every run, so deleting or bypassing the hook cannot make an incomplete manifest read as clean (the guard lives in the check, which the source's author cannot delete).
4. **The check.** `aec rules check` resolves `rules_source` and fetches the source's default branch through the existing `aec/lib/org_config/git_source.py` (reuse, no second git fetcher; a cached fetch, and a partial or interrupted read is treated as a fetch failure). `rules_source` is an `https://` or `git@host:path` URL, which the incumbent's `validate_git_source()` already accepts. A local checkout path is also allowed (item 2, and the tests need one), but the incumbent rejects file transport on purpose (an org config must not point an enrolled machine at a local path), so that mode is an explicit, separate extension: a new `fetch_local_git_source()` beside the existing functions, called only by `aec rules`, sharing the incumbent's argument-injection checks, size limits and byte reader, requiring an absolute path to a git repository the user owns. `validate_git_source()` and the org-config path are not loosened; a test pins that an org config with a `file://` or path source is still rejected. It then reads the manifest, validates it against the tracked `rules/` files as in item 3, hashes each destination file on this machine and prints one line per file: `ok`, `differs`, `missing-here`, `not-in-source`. Exit 0 only when every file is `ok`; exit 1 on any `differs`, `missing-here` or `not-in-source`; exit 2 (reported as `unverified`, never clean) on bad input, an unreadable source, or `manifest-invalid` (a manifest that cannot be trusted as the reference means no per-file verdict can be given, so it is never exit 1 and never clean). One classification, used by the checker, the hook adapter (item 5) and every test. Local-only backup files (`.bak-*`) are ignored by a documented glob.
5. **Session start.** `rules_source` set is itself the opt-in, and AEC registers the check with its own `aec rules install-hook` / `aec rules uninstall-hook` (no MCP item required, so a user with only `rules_source` set is covered). The hook entry reuses the single dispatcher shape the MCP-launcher plan defines if that has landed, and otherwise is a plain SessionStart command entry; the entry point is settled with that plan's owner before code starts (Affected surfaces). Supported clients are the ones AEC already writes hooks for, listed in the README; a client without session hooks gets `aec rules check` run by hand and a documented note. Output is model-visible in every non-clean state, not only on a difference: `RULE FILES DIFFER FROM <source>: <names>` (exit 1), `RULE FILES UNVERIFIED: <reason>` (exit 2, source unreachable or manifest invalid), and `RULE CHECK FAILED TO RUN: <reason>` when the checker is missing or crashes (the adapter maps any non-zero exit and any non-launch to a message; silence is only ever exit 0). Each message names the fix: which side is newer (by the source's last commit touching the file versus this machine's mtime) and the command to apply the source copy. No automatic overwrite in this step.
6. **Tests (real files, no mocks).** A temp directory acts as the agent home and a local git repo as the source (through the local-path extension above): identical → exit 0; one edited file → `differs` names exactly that file; a missing file; a file only here; an unreachable source → exit 2 and `unverified`, never exit 0; a hand-edited or stale manifest → exit 2, never 0 or 1; `.bak-*` ignored; a manifest hash that no longer matches the source's own bytes is itself reported (a stale manifest must not read as clean); a tracked `rules/` file omitted from the manifest, an empty manifest, a missing or symlinked `src`, and a hook-less source repo are each non-clean (exit 2); a truncated fetch is a fetch failure. Hook tests: opting in with only `rules_source` (no MCP item installed) registers the hook; model-visible output exists for exit 1, exit 2 and a checker that is absent or crashes, and is empty only for exit 0; uninstall removes exactly the entry it added.
7. **Docs.** README and `docs/` describe the `rules_source` layout with placeholder names (`my-rules`), and note that the user's own global rules say where to edit.

## Step 2: delivery from the source (depends on the incumbent plan)

1. Do not build a second delivery path. When "Org-config settings & file delivery" ships its `files` section, point the user's org config at the same `rules_source` repo so `aec update` applies the source copy to every machine. Until then the drift check from Step 1 is the guard and the fix is a manual copy named in its output. The incumbent treats delivered files as exec-capable, so delivery is gated by its trust rules: unsigned changes need interactive confirmation (a pending-review state, not an automatic apply), and unattended application needs signed, verified content under managed mode. "Reaches every machine with no hand copy" holds only for a user who has enrolled and signed the source under those rules; the plan's done-when says so.
2. Two comparisons, kept distinct. The incumbent's drift compares local bytes against the **last-applied** bytes (did someone edit the delivered file locally?); `aec rules check` compares local bytes against the **current source** bytes (is this machine stale?). After an upstream edit an unchanged machine has no org-config drift but must still report `differs` here, so `aec rules check` never calls the incumbent's drift result as its answer. What is shared is the hashing primitive (`aec/lib/org_config/hashing.py`): when Step 2 lands, `aec rules check` imports it instead of keeping its own hash code, and the duplicate is deleted in the same PR. Tests cover upstream-only change (check says `differs`, incumbent drift says none), local-only edit (both flag it) and simultaneous change.
3. Cutover: edits to a rule go to the source repo only; a machine-local edit is reported by the next session start, not lost. Tests cover both delivery states: unsigned source → pending review, nothing applied; signed source under managed mode → applied, and the next `aec rules check` is clean.

## Affected surfaces

- New: `aec rules check` (command), the `rules_source` preference, `rules.manifest.json` schema, the manifest-regeneration step for the source repo, tests, docs.
- Reused, not rewritten: `aec/lib/org_config/git_source.py` (source fetch) and `aec/lib/org_config/hashing.py` (hash primitive). One addition to the incumbent: `fetch_local_git_source()` in `git_source.py` for a local checkout path, used only by `aec rules`; `validate_git_source()` and the org-config path stay as they are.
- Shared with: the MCP-launcher plan (session-start hook), the org-config delivery plan (`files` section and its destination allow-list). Settle the allow-list and the hook entry point with those plans' owners before Step 1 code starts; do not invent a second one.
- Not touched: the global rule file's content, any existing rule or reference file, the user's own SessionStart hook.

## Done when

- A rule file that differs between a machine and the source is named at the next session start on that machine, with the fix.
- An unreachable source, an invalid or incomplete manifest, or a checker that fails to run never reads as "all files match": each produces a model-visible message at session start.
- A user who sets only `rules_source` (no MCP item) gets the session-start check.
- After Step 2, for a user who has enrolled and signed the source under the org-config trust rules, an edit made in the source reaches every machine with no hand copy; an unsigned source stops at pending review.
