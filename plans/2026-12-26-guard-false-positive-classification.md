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
4. **railway-backup-guard reads the wrong token field.** `gql()` reads `user.accessToken` from the Railway CLI's config file.
   The current CLI stores the login in `user.token` (with `refreshToken`, `tokenExpiresAt`) and leaves `accessToken` null.
   `"Bearer " + None` raises a `TypeError` outside the try block, so `decide()` blocks every Railway delete from an agent
   with "internal error (TypeError ...)". It fails closed, but the cause is a stale field name and the message hides it.
   Seen 2026-12-26 when an agent tried to delete a stateless staging service.
5. **No block log**, so every count above had to be rebuilt from transcripts, and two cases cannot be reproduced.

## Requirements

R1. **Classify by the command actually run.** Parse the command (the guards already vendor a shell parser) and judge each
    simple command it will execute. Heredoc bodies, quoted arguments and file-path arguments are data. A variable in
    command position is classified by the values it can take: all read-only means allow, anything else or unknown means block.
R2. **Never widen a destructive set.** No new command class, no wildcard. Every command the guards block today for a true
    reason still blocks. A fixture file holds both sets: the 213 and the 575 as must-pass-allow or must-block, each with the
    correct verdict beside it (hand-classified; the EEA sample is the seed). The test fails if a true positive is allowed.
R3. **Log every block.** Each block appends one row: timestamp, guard, rule name, command class, the matched text, the command
    with secrets redacted, cwd. Stored where the next count is a query (JSONL under the project's `.otto/`, or the session
    log). A false-positive count then needs no transcript mining.
R4. **A guard's own failure is not a policy block.** If a lookup, a file read or the guard itself fails, the guard still blocks
    (fail closed) but says which rule, which lookup, and what to do, never a raw exception text. Test: None, empty,
    non-string and expired values for every field read.
R5. **railway-backup-guard**: read `user.token` as the CLI now stores it. One field, no fallback chain. Missing,
    non-string or expired (`tokenExpiresAt`) is an Unreadable error naming the rule and "run railway whoami". Before it is
    called done, verify `user.token` is accepted as the bearer for the Railway GraphQL API with a read-only project query
    (the value is never printed). Keep the crude `railway` plus `delete` Bash rule only until R1 can classify the command
    it matches; it blocked a plain grep of a hook file (G).
R6. **Read-only Railway CLI calls** (`railway deployment list`, `railway status`) classify as read-only, not "not plain".
R7. **Replay in CI, then on the real environment.** The fixture replay runs in the guard skill's tests. Before any install,
    the same fixture runs against the real cwd and env of a sample of commands.

## Order of work and dates

1. **This plan** with root causes and requirements: 2026-12-26 23:00Z (effort about 3 h; no wait on this side).
2. Source change to the guard skills in claude-skills (R1 to R6) behind one review loop, fixture and replay included.
   Earliest merge 2026-12-27 12:00Z for R4/R5 (small); R1 and R3 are a larger change: effort about 8 h plus review rounds,
   so a merge date will be set after the first review round.
3. **Install is not part of this plan.** A changed installed hook is the machine owner's decision (it can loosen an
   enforcement hook). The ASK carries the diff, the fixture result and the replay output.

## Done when

The fixture shows every old true positive still blocks and the measured false positives are allowed; the replay of the 213
and 575 against the new source is reported with counts; every block writes a log row; railway-backup-guard deletes a
stateless service once the owner installs the fix; a Codex round on the resulting head has no P1.
