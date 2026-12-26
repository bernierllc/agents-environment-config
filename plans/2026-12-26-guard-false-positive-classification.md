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

The guard keeps no block log (`destructive-guard.py` writes only production-approval rows to `.otto/activity.jsonl`), so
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
   with "internal error (TypeError ...)". It fails closed, but the cause is a stale field name and the message hides it.
   Seen 2026-12-26 when an agent tried to delete a stateless staging service.
5. **No block log**, so every count above had to be rebuilt from transcripts, and two cases cannot be reproduced.

## Requirements

R0. **Measure before assigning source changes.** Pin both builds (the installed copy and the skill source at one commit) and
    replay the 213 against each. The installed destructive-guard has a "can run railway and is not plain" gate that the
    pinned skill source does not; measure what remains blocked on the source before deciding which change is needed. The
    counts 212 (strict, by rule) and 213 (replayed) are reconciled in the fixture file, one row per command.
R1. **Classify by the command actually run.** Depends on the claude-skills shared-reader (parser split) plan, which owns the
    parser migration and its parity table; this plan does not build a second parser. Judge each simple command that will
    execute. A quoted argument, heredoc or file path is data only where the parser proves it is never executed (a heredoc
    fed to an interpreter, or an argument an unresolved variable turns into a subcommand, is executable input and stays
    blocked). A variable in command position is classified by the values it can take: all read-only means allow, anything
    else or unknown means block.
R2. **Never widen a destructive set.** No new command class, no wildcard. Evidence is two things, not the hand sample alone:
    (a) the existing policy tests of each guard pass unchanged, and a rule-by-rule parity run against the pinned baseline
    shows no rule newly allows anything, except cases listed one by one with a written justification; unknown behaviour
    stays blocked. (b) A fixture file holds the 213 and the 575 as must-pass-allow or must-block with the correct verdict
    beside each (hand-classified; the EEA sample is the seed), and the test fails if a true positive is allowed.
R3. **Log every block, safely.** Each block appends one row to a generic, guard-owned log location chosen by the guard skill
    (a per-user state directory, overridable by an environment variable; never a project-tracked path and not `.otto/`).
    Fields: timestamp, guard, rule name, command class, the matched rule token, working directory, and a command with
    secret-shaped values removed. Raw matched text is not stored. Fixtures built from the log are sanitised the same way
    before they enter the repo. If the append fails, the original block still stands and the failure is reported on the
    block message, not swallowed.
R4. **A guard's own failure is not a policy block.** If a lookup, a file read or the guard itself fails, the guard still blocks
    (fail closed) but says which rule, which lookup, and what to do, never a raw exception text. Test: None, empty,
    non-string and expired values for every field read.
R5. **railway-backup-guard**: a null or missing credential is a credential-state failure, reported as an Unreadable error
    that names the rule and says "run railway whoami", never a raw TypeError. Which field holds the login is not settled:
    one machine's config shows `user.accessToken` null with `user.token` set, while the CLI source for v5.91.2 is reported
    to save OAuth credentials in `accessToken` and clear the legacy `token`. Before prescribing a field, record the CLI
    version, read the CLI's config source and the CLI API docs, and verify the intended path; consider the CLI's own
    authenticated `railway api` command instead of reading the file. One field or one path, no fallback chain. Policy
    cases cover stateless and stateful targets (delete a stateless service allowed, a stateful one blocked), and None,
    empty, non-string and expired values. No token value is ever printed. Keep the crude `railway` plus `delete` Bash rule
    only until R1 can classify the command it matches; it blocked a plain grep of a hook file (G).
R6. **Verified read-only Railway CLI calls** (`railway deployment list`, `railway status`) classify as read-only, not "not
    plain", only when the subcommand and every argument are known read-only. An unresolved argument or unknown subcommand
    stays blocked.
R7. **Replay in CI, then on the real environment.** The replay feeds each command to the hook as input and reads its
    decision; it never executes a submitted command. It runs in the guard skill's tests, then, before any install, against
    the real cwd and env of a sample of commands.

## Order of work and dates

1. **This plan** with root causes and requirements: 2026-12-26 23:00Z (effort about 3 h; no wait on this side).
2. **R0 measurement and fixture file.** Kickoff 2026-12-26 23:00Z. Effort about 3 h. Wait: none on this side. Blocker for
   an earlier date: none beyond the plan review. Earliest finish 2026-12-27 02:00Z.
3. **R4/R5 source change** (claude-skills). Kickoff after the plan review is clean. Effort about 4.5 h including the CLI
   auth-path check. Wait: one review loop, about 6 h. Blocker: the auth-path verification (R5). Earliest merge if cleared
   2026-12-27 12:00Z.
4. **R1/R3/R6 source change**, after the shared-reader plan lands the parser. Effort about 8 h. Wait: review rounds, set
   after the first round; dependency wait on the shared-reader plan, owner to confirm its date. Earliest merge not before
   the parser dependency; stated once the owner answers.
5. **Source complete** means items 2 to 4 merged in the guard skill source with the fixture and replay results reported.
   **Install and live verification are separate and belong to the machine owner**: a changed installed hook can loosen an
   enforcement hook, so the ASK carries the diff, the fixture result and the replay output.

## Done when

The fixture shows every old true positive still blocks and the measured false positives are allowed; the replay of the 213
and 575 against the new source is reported with counts; every block writes a log row; a Codex round on the resulting head
has no P1. Source completion is this list. After the owner installs the change, railway-backup-guard allowing a stateless
service delete is the live check, reported separately.
