# Guards: classify by the command run, log every block, fail with the rule name

**Status:** not started.
**Priority:** P1. About 100 blocks a day, most of them on commands that do none of what the guard guards against.
**Owner:** AEC maintainers (source fix in the claude-skills guard skills; installing a changed hook is the machine owner's decision).

## Why

Two installed PreToolUse guards, `destructive-guard` and `gh-api-write-guard`, and `railway-backup-guard` block
commands that do not do what the guard exists to stop. Every false block costs a turn, tokens, and teaches agents to
route around the guard. Measured by an effectiveness audit of agent session transcripts, 2026-12-19 to 2026-12-26 on one
machine (counts only, nothing re-run; the audit's link is in the PR description):

| Guard | Blocks | Hand sample (30 total) |
|---|---|---|
| gh-api-write-guard | 212 | 7 of 8 no-`gh api` commands plainly unnecessary; 5 of 5 read-only `gh api` unnecessary; 2 of 5 writes correct by design |
| destructive-guard | 575, about 485 "can run railway and is not plain" | 9 of 12 plainly unnecessary, 2 read-only `railway deployment list`, 1 correct |

Measured cost: 2.8 to 6.3 agent-hours over 8 days (the upper end is a stated assumption), plus tokens and the nudge to work
around the guard. 102 of the 212 gh-api-write-guard blocks contain no `gh api` call at all.

## Cases logged so far

The guard keeps no block log, so
these come from agent reports and transcripts. "Reproduced" means a replay of the text through the hook; none has been
run yet by this plan.

| # | Guard | What the command was | What matched | Verdict to confirm |
|---|---|---|---|---|
| A | destructive-guard | read-only shell loop whose loop variable could expand to a Railway command | a variable in command position | Classify by the expanded command: allow only if every value the variable can take is read-only; otherwise block |
| B | destructive-guard | no description in an agent's report | not recorded | Unreproduced; stays open until the text is found |
| D1 | destructive-guard | `rm -rf tree-$1` under /tmp, `$1` unexpanded | recursive rm with an unexpanded variable | May be a true positive: `$1` could be empty or `/`. Judge on its merits first |
| D2 | destructive-guard | heredoc that edits a file, read as "this command can run railway" | the word railway inside heredoc text | False positive: heredoc body is data |
| E1 | destructive-guard | multi-line repo count | multi-line "not plain" | False positive if every line is read-only |
| E2 | destructive-guard | inline read-only Python block | "not plain" | False positive if the block calls no Railway or destructive API |
| F | destructive-guard | `python3 -I -c` one-liner reading key names of a config file under a path containing "railway" | "can run railway and is not plain" | False positive: the path is an argument, not a command |
| G | railway-backup-guard | `grep` whose text contained a delete-service word | cli_delete: the words `railway` and `delete` anywhere | False positive; deliberately crude today (see requirement 5) |
| H | gh-api-write-guard | read-only probe whose text held the words gh api and xargs | xargs/eval/exec/source near `api` | False positive |

Sources: three research agents' reports (cases A, D, E), linked from the PR description.

## Root causes

1. **Words, not commands.** Both guards match words anywhere in the line (`railway`, `delete`, `xargs`, `api`), including inside
   heredocs, quoted strings, file paths and `gh ... --body-file` text. Heredoc and quoted text is data, not a command.
2. **"Not plain" is treated as "unsafe".** A command that merely uses `$`, a heredoc, a redirect or a multi-line body is
   blocked whenever the guard thinks it *can* run a guarded tool, without checking what runs.
3. **The #246 change does not fix the measured blocks.** EEA replayed the 213 blocked commands as hook input (no execution,
   cwd /tmp, minimal env): the installed hook blocks 213 of 213, and claude-skills `main` with #246 (gh-api-write-guard 1.0.1)
   also blocks 213 of 213, for the same reasons (xargs/eval/exec/source 76, heredoc near a gh api call 37, unquoted
   expansions 23, command built at run time 33, graphql from file or variable 17). **This corrects the earlier claim that
   #246 fixes the false positive; it fixes one narrow case (a plain `grep -n xargs file`, which the installed hook already
   allowed).** The replay used a minimal environment, so it needs repeating with each command's real cwd before it is final.
4. **railway-backup-guard fails on a null credential.** `gql()` reads `user.accessToken` from the Railway CLI's config file.
   On the observed machine it is null while the CLI reports a login (the legacy `user.token` is set; whether that is the
   right field for the installed CLI version is open, see R5). `"Bearer " + None` raises a `TypeError` outside the try block, so `decide()` blocks every Railway delete from an agent
   with "internal error (TypeError ...)". It fails closed, but the message hides the real state (a null credential). Which
   field should hold the login is not yet verified (R5).
   Seen 2026-12-26 when an agent tried to delete a stateless staging service.
5. **No block log**, so every count above had to be rebuilt from transcripts, and two cases cannot be reproduced.

## Requirements

R0. **Measure before assigning source changes, per guard.** Two corpora, two guards: the 213 commands were blocked by
    gh-api-write-guard, the 575 by destructive-guard. For each guard, pin the installed copy and the skill source at one
    commit, and replay its own corpus against both. The replay input is the command plus every other decision input,
    captured sanitised: working directory, environment names the guard reads, payload or heredoc files, approval state,
    repository configuration, and Railway backup state. Value-dependent inputs (for example the actor and temp-dir
    variables) are recorded as safe equivalents. Each fixture row is marked faithful, reconstructed, or unreplayable
    (original context lost); only faithful and reconstructed rows count toward the pass criteria, and the unreplayable
    ones are listed with the count. The audit that produced the 213 and 575 is linked from the PR description. Lookups
    are controlled (fixed stubs), never live. The installed
    destructive-guard has a "can run railway and is not plain" gate that the pinned skill source lacks; measure what
    remains blocked on the source before deciding which change is needed. The counts 212 (strict, by rule) and 213
    (replayed) are reconciled in the fixture file, one row per command, and the extra row is named there.
R1. **Classify by the command actually run.** Depends on the claude-skills shared-reader (parser split) plan, which owns the
    parser migration and its parity table; this plan does not build a second parser. That plan covers destructive-guard
    only today. Migrating gh-api-write-guard is assigned to the claude-skills maintainers as a step of this plan's R1
    slice. railway-backup-guard source is now in claude-skills (1.2.1, merge `93c8ac2`, owner: claude-skills maintainers),
    so no owner confirmation is pending; this slice adopts that release (Platform Ops owns the installed copy),
    and R4/R5 starts only after that. Judge each simple command that will
    execute. A quoted argument, heredoc or file path is data only where the parser proves it is never executed (a heredoc
    fed to an interpreter, or an argument an unresolved variable turns into a subcommand, is executable input and stays
    blocked). A variable in command position is classified by the values it can take: all read-only means allow, anything
    else or unknown means block.
R2. **Never widen a destructive set.** No new command class, no wildcard. Evidence is two things, not the hand sample alone:
    (a) the existing policy tests of each guard pass unchanged, except tests on a named list of false-positive cases (for
    example a quoted heredoc that only holds protected-operation text). A test may change only if its case is on that
    list with a written justification and a fixture row marked must-allow; every other denial carries over unchanged.
    The parser migration itself keeps the zero-change parity gate. The follow-on change that applies this plan's exceptions
    applies the same reviewed list to the upstream parity test, so the two tests never disagree.
    A rule-by-rule parity run against the pinned baseline shows no rule newly allows anything outside that list; unknown
    behaviour stays blocked. (b) A fixture file holds the 213 and the 575 as must-pass-allow or must-block with the correct verdict
    beside each (hand-classified; seeded from a sanitized corpus of reported blocks that this plan's first slice commits under the test fixtures, with credentials and paths replaced by placeholders; sanitization keeps the command structure and every value the verdict depends on, and a case that cannot keep them is marked unreplayable and left out of the parity counts), and the test fails if a true positive is allowed.
R3. **Log every block, safely.** Each block appends one row to a generic, guard-owned log location chosen by the guard skill
    (a per-user state directory, overridable by an environment variable; never a project-tracked path and not `.otto/`).
    Fields are an allowlist: timestamp, guard, a fixed rule identifier, command class, and the event kind. The matched
    text and the working directory are not stored (a path can hold an opaque credential); only fixed identifiers and
    counts are logged. Replay output in any install ASK is structured verdicts and counts only, never the submitted
    command (the pinned destructive guard echoes it in its denial, so the harness strips that field). The command text is
    omitted unless a field is classified safe; free-form values (arguments, heredoc bodies, URLs,
    MCP inputs) are never stored, because removing only secret-shaped values leaves opaque credentials. Shell and MCP
    events each get their own safe-field list. Fixtures are built from the allowlisted fields plus hand-written commands.
    Tests cover redaction (an opaque token in an argument never reaches the log) and append failure. If the append fails,
    the original block still stands and the failure is reported on the block message, not swallowed.
R4. **A guard's own failure is not a policy block.** If a lookup, a file read or the guard itself fails, the guard still blocks
    (fail closed) but says which rule, which lookup, and what to do, never a raw exception text. Test: None, empty,
    non-string and expired values for every field read.
R5. **railway-backup-guard**: a null or missing credential is a credential-state failure, reported as an Unreadable error
    that names the rule and says "run railway whoami", never a raw TypeError. Version 1.2.1 already delegates
    authentication to the CLI's own `railway api` command, so the guard does not choose a credential field and this
    plan does not reopen that choice. The remaining work is to confirm against 1.2.1 that the error path above is the one
    taken when the CLI reports no login, and to add the test cases below. One path, no fallback chain. Policy
    cases keep the guard's existing self-test unchanged: a stateless service delete is allowed; a stateful delete is
    allowed only with a verified backup and blocked without one. Both backup outcomes get a case, plus the CLI's
    authentication failures (no login, expired login), injected as the failure `railway api` actually returns, each
    asserting the Unreadable verdict and the `railway whoami` guidance; no test invents a credential field. The live check feeds a synthetic delete event for a known stateless target
    directly to the installed hook, through its real credential and backup-read path, and reads the hook's decision; the
    delete is never dispatched. The Railway MCP `list-service-backups` and `describe-service` tools are used only to
    confirm the target is stateless beforehand. No token value is ever printed. Keep the crude `railway` plus `delete` Bash rule
    only until R1 can classify the command it matches; it blocked a plain grep of a hook file (G).
R6. **Verified read-only Railway CLI calls** (`railway deployment list`, `railway status`) classify as read-only, not "not
    plain", only when the subcommand and every argument are known read-only. An unresolved argument or unknown subcommand
    stays blocked.
R7. **Replay in CI, then on the real environment.** The replay feeds each command to the hook as input and reads its
    decision; it never executes a submitted command. It runs in the guard skill's tests, then, before any install, against
    the real cwd and env of a sample of commands. Delivery: the replay harness is built in step 2 (with R0) by the same
    author. The real-environment run is done by the AEC project manager on the machine that holds the installed hooks,
    and its structured result is part of the install ASK evidence in step 5.

## Order of work and dates

1. **This plan** with root causes and requirements: 2026-12-26 23:00Z (effort about 3 h; no wait on this side).
2. **R0 measurement and fixture file.** Kickoff 2026-12-26 23:00Z. Effort about 3 h. Wait: none on this side. Blocker for
   an earlier date: none beyond the plan review. Earliest finish 2026-12-27 02:00Z.
3. **R4/R5 source change.** Repository: claude-skills. The null-credential fix already shipped in 1.2.1 (`93c8ac2`),
   so only the remaining R4/R5 work is scheduled: confirm against 1.2.1 which of it is still open. Kickoff after the
   plan review is clean. Effort about 2 h including the CLI auth-path check. Wait: one review loop, about 6 h.
   Blocker: the auth-path verification (R5). Earliest merge if it clears 2026-12-27 12:00Z.
4. **R1/R3/R6 source change**, after the shared-reader plan lands the parser. Effort about 8 h. Wait (named separately):
   one review loop of about 6 h after the first push, plus the dependency wait on the shared-reader plan. Kickoff is the
   day steps 2 and 3 of the claude-skills plan `plans/2026-12-03-destructive-guard-parser-split-threat-model.md` (step 3 owns the parity table R2 needs; the parser PR into the guard skill source, merged on its default branch; this plan's R2 consumes it) merges (call it P); the Railway source owner is already settled (R1). Conditional earliest finish: P plus 8 h effort plus 6 h review, so about P plus 1.5
   working days. Blocker for an earlier date: the parser and parity-table merges. Earliest date if that is removed: kickoff the same day.
   The verified merges of both the parser and the parity table (checked in git by the assignee) are the kickoff trigger; no reply is awaited. Railway-guard parser adoption belongs
   to the same owner as R4/R5. The shared reader leaves variable expansion unresolved and its bindings do not cover a
   loop variable in command position (case A); that case stays blocked until the reader's owner proves support, and the
   fixture marks it must-block with that reason.
5. **Source complete** means items 2 to 4 merged in the guard skill source with the fixture and replay results reported.
   **Install and live verification are separate and belong to the machine owner**: a changed installed hook can loosen an
   enforcement hook, so the ASK carries the diff, the fixture result and the replay output.

## Done when

The fixture shows every old true positive still blocks and the measured false positives are allowed; the replay of the
faithful and reconstructed rows of the 213 and 575 against the new source is reported with counts, and the unreplayable
rows are listed with their count; every block writes a log row, or, when the append fails, the block
message reports that failure (the block itself still stands); a Codex round on the resulting head
has no P1. Source completion is this list. After the owner installs the change, railway-backup-guard allowing a stateless
service delete is the live check, reported separately.
