# Systems review 2026-11-30: EEA items (P1, P15, P16, P18, P19, traffic-cop.md P2–P4, S7 cop-as-PM)

- **Source:** `~/projects/nevar.io/.otto/friction/reports/2026-11-30/aggregate.md` (on the Mini), §4, §4.2 and §6. Matt approved P1–P4 in §6, so this is an ordinary plan and none of these steps are Future.
- **Handoff:** Program Cop · nevar.io → EEA, `work:systems-review-2026-11-30`, 2026-11-30 ~17:31Z.
- **Owner:** EEA (Mini). The Program Cop maintains P1 after it is built and makes the `program-cop.md` edits for P2–P4. The EEA makes the `traffic-cop.md` edits. The PM thread is retired, so the EEA also holds the PM half of P19.
- **Priority:** P1 first, because the P2 veto-window rule reads it. After that P16, P15, P19 and P18 in that order: the token fixes save the most per day.

## Incumbents checked

| Item | What already exists | Gap |
|---|---|---|
| P1 | The rules are prose in `AGENTS.md`, `traffic-cop.md`, `program-cop.md` and `platform-ops.md`. `~/.claude/hooks/destructive-guard.py`, `gh-api-write-guard.py`, `pc-message-guard.py` and `block-draft-pr.py` each hard-code their own allow and deny lists. | Nothing is data. No lookup by action/target/env exists, and each guard duplicates the rules (the "each piece of code does its own job" rule applies). |
| P15 | The ACK-log comment on the current issue (`ack-log-issue.sh`) is the only ACK store. The coordinator service exists (`coordinators_claim`/`lookup`, staging and prod). | Each ACK is one GitHub comment. Issue #1 hit its 2,500-comment cap in 7 days. |
| P16 | `~/.claude/scripts/cop-watch.py` runs from launchd `com.mattbernier.cop-watch` every 3 min (Mini only). State is in `~/.config/cop-watch/`, with a heartbeat in `state.json`. | No run lock, no per-watch re-fire floor, and nothing reads the heartbeat. Failover watcher `ec279354` runs an LLM on every firing. |
| P18 | `~/.claude/hooks/test_gh_api_write_guard.py` and `test_pc_message_guard.py` exist. `rules-changed.sh` lists changed rules at SessionStart. | The other hooks have no tests, no hook message cites its rule, and nothing checks the rule files against each other. |
| P19 | The Prompts MCP registry holds the scheduled-job prompts. `~/.otto/pm-prompts` holds the fallback copies. | The weekly audit (2026-11-30, ACK-log comment 7283173282) found that pm-triage/project-manager ran on fallback 8 of 8 days because their sessions lack the Prompts tools. The fallback copies carry local edits that are not in the registry. No hash is recorded and nothing checks capabilities. |

## Steps

### S1 — P1 authority matrix as data (target 2026-12-03)
1. `authority/authority.yaml` in this repo. Each entry has a key `action.target.env` (e.g. `merge.main.prod`, `send.slack.*`, `deploy.railway.staging`), a level (`matt` | `agent` | `agent+notify` | `veto-window:<h>`), an owner, and a `source:` pointing at the rule line it encodes.
2. `aec authority compile` writes `authority.json`. It fails on duplicate keys, unknown levels, and entries with no `source`.
3. `aec authority check <key>` prints the level and source and exits 0, 1 or 2 for agent, matt and veto respectively. Lookup is exact first, then wildcard fallback from most to least specific (`merge.main.*`, then `merge.*.*`, then `*`). An unmatched key returns `matt`, so a missing rule fails closed.
4. Tests: wildcard precedence, fail-closed default, and one golden case per seeded rule.
5. Seed it from the current rules: the AGENTS.md Decision autonomy section, traffic-cop merge authority and the platform-ops queue.
6. Readers: the MATT-item writer and `destructive-guard.py` / `gh-api-write-guard.py` call `authority check` in place of their own lists, one guard per PR, each with its behavioral test (S5).
- **Done when:** `aec authority check merge.main.prod` returns `agent` with its source line; at least two guards read it; and the Program Cop has ACKed taking over maintenance.

### S2 — traffic-cop.md P2–P4 text (target 2026-12-01)
Back up to `~/.claude/references/.bak-2026-12-01-systems-review/` first.
- **P2:** never wait on a notification. A veto window applies only to classes marked `veto-window:<h>` in the P1 matrix. Silence never creates permission for spend, destructive, prod, security, customer or secret actions.
- **P3:** decide at first contact. After 1 h of peer-agent silence on independent work, record `FYI PROCEEDED` and go on. Never overwrite a peer's files or plans; otherwise send `RULING NEEDED`.
- **P4:** at the 1 h rung, diagnose and revive. Use `t3_thread_read`. If the thread is idle, kick it with the pending item. If it failed or is lost, start a new thread seeded from its transcript and checkpoint, and post `FYI revived` to the ACK log. A stale coordinator claim triggers this automatically.
- **Done when:** the text is in `traffic-cop.md` and an `FYI work:systems-review-2026-11-30` line has been posted. The `program-cop.md` side is the Program Cop's.

### S3 — P16 token fixes (target 2026-12-02)
1. cop-watch run lock using `fcntl.flock` on `~/.config/cop-watch/run.lock`. If the lock is held, exit 0 with a log line.
2. Per-watch `min_refire_s` with a default of 900. `state.json` stores `last_fired` per watch.
3. Heartbeat alert: the Air runs a launchd check every 15 min. If the Mini's `state.json` heartbeat is more than 10 min old (read over `ssh mini`), the Air posts one `BLOCKED cop-watch` line to the ACK log, deduplicated per outage. Air failover is the follow-up only if alerts recur.
4. Failover watcher `ec279354`: a script prefilter decides whether any cop's latest failure is a credit limit. The LLM runs only when it is.
5. `traffic-cop.md` (EEA) and `platform-ops.md` (owner's call; routed via the ACK log) each get:
   - one timer-owner line;
   - FYIs go to the ACK log, never `t3_thread_send`;
   - rotate a cop thread at about 10k items, with a state file;
   - check-ins keep the `schedule_task` id in state (no transcript grep).
6. A Sonnet 5.5 medium spot-check of cop threads, posted to the ACK log.
- **Done when:** all of §4.2 row P16 holds, and the lock and re-fire floor have a test (two concurrent runs: one does the work).

### S4 — P15 less chatter (target 2026-12-04)
1. **ACK store choice: a coordinator-service claim.** Each request becomes a claim on `coordinators_claim` with the key `work:<slug>` and the holder's thread id. An ACK means taking the claim; `lookup` answers "who has it". A GitHub reaction was rejected: it has no payload (ETA, holder) and cannot be queried across issues. The comment form remains only as the fallback when the coordinator service is down.
2. Write that into `traffic-cop.md` with the fallback rule.
3. One FYI digest per cop per day: the cop batches its `FYI` lines into one comment at its day end.
4. A weekly bookkeeping-share metric (ACK/FYI/NUDGE comments ÷ all ACK-log comments, per cop), computed by script and posted with the weekly ledger audit (task 98a265f1). Target below 30%.
- **Done when:** the store is written in `traffic-cop.md`, the first digest day is observed, and the first weekly metric is posted.

### S5 — P18 rule hygiene as a test (target 2026-12-07)
1. `scripts/rules-contradiction-check`, a weekly launchd job. It extracts dated rule claims (`(Matt, <date>)` blocks) from `AGENTS.md` and `~/.claude/references/*.md`, flags pairs with the same subject and opposite modality, and fails loudly with a `BLOCKED` ACK-log line. Its first version is a keyword and subject heuristic with a pinned fixture of known past contradictions.
2. Every enforcing hook's deny message cites its rule (`file → section`). A test walks `~/.claude/hooks/*.py` and asserts that each deny path's message has a `→` citation.
3. One behavioral test per enforcing hook (deny case plus allow case), extending the two existing ones.
- **Done when:** all three run in CI or launchd and fail red on a planted violation.

### S6 — P19 immutable prompts for scheduled jobs (target 2026-12-05)
1. Each scheduled job resolves one artifact (a registry prompt at a version), computes its sha256, and writes `prompt=<name>@<sha12>` into its Task Runs ledger summary.
2. A startup capability check: the job lists the tools it needs and aborts with a logged `BLOCKED` if one is missing. It never silently falls back to a stale local copy.
3. PM half: diff `~/.otto/pm-prompts` against the registry, push the local edits into the registry as new versions (on the Program Cop's ACK for each prompt), then delete the fallback copies. Also fix the pm-triage/project-manager task sessions' missing Prompts MCP: route that to the task owner's project config.
- **Done when:** every scheduled job's ledger row carries a hash, and a job with a missing tool fails loudly in a test run.

### S7 — Traffic cop as the repo's project manager (Matt, §6 item 2; aggregate.md sha 1b338697182f) (target 2026-11-30; text landed)
1. `traffic-cop.md`: the header and the first Shape bullet now say "project manager and merger". A new Shape bullet, "Project manager for the repo", covers: ordering approved plan steps, one active item per author thread, in-repo calls logged as `FYI … DECIDED:` plus an Activity Log row, starting, redirecting, reviving and stopping author threads, never writing code, and the limits (Program Cop for cross-repo work, `program-cop.md` 2a, Matt-gated classes). The aggregator thread on the Air relayed this with Matt's go-ahead.
2. The file is synced to the Air (both copies sha `7af6207`). The pre-edit backup is in `.bak-2026-11-30-systems-review/` on both machines.
3. Model check: sample the cops' DECIDED calls over the first week (through 12-07) and judge whether Sonnet 5.5 medium makes sound in-repo calls. Report to the Program Cop. Any change goes into the Model bullet, which stays the single source.
- **Done when:** the text is on both machines (done), the ACK is logged, and the model verdict is posted by 12-07.

## Tracking
- Tracker: [PLACE row](https://app.notion.com/p/4284efecc95a814e8b9efe94004995fa).
- ACK-log thread: `work:systems-review-2026-11-30` on the current ACK-log issue.
