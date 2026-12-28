---
name: "pr-merge-flow"
description: "Use after opening or pushing to a pull request, while waiting on CI, or before merging the base branch (staging/main) into a feature branch. Keeps parallel PRs from restarting each other's CI and review — hand the merge to the repo's traffic cop (`gh pr merge <n> --squash --match-head-commit <sha>`, never `--auto`), wait on checks in the background, and sync the base only on a real conflict. Ships a PreToolUse guard that enforces it."
tags: ["skill"]
---

# PR merge flow

Several agents land PRs into the same base branch. Each merge to the base moves it. If
every other agent then merges the base into its own branch, each of those PRs rebuilds CI
and restarts review. Nothing merges, and every agent keeps paying to watch its own
rebuild. This skill stops that.

## Rules

1. **Don't sync the base into a mergeable PR.** Check first:
   `gh pr view <n> --json mergeStateStatus --jq .mergeStateStatus`
   - `DIRTY` → a real conflict: merge the base in, resolve, push.
   - `BEHIND` → the base's ruleset requires up-to-date branches: update (`gh pr update-branch <n>`).
   - `CLEAN` / `UNSTABLE` / `BLOCKED` / `HAS_HOOKS` → **leave the branch alone.** GitHub
     can already merge it. Pull requests are tested as the branch merged into the current
     base, and the base's own push CI catches anything that breaks once changes combine.
   - A base change to CI config or `.gitignore` is **not** a reason to sync: the PR picks
     up the new workflow on its next push anyway.
2. **Hand the merge to the traffic cop.** When the review loop is done, the repo's
   `Project Manager · <repo>` thread (an older thread may still be titled
   `Traffic Cop · <repo>`; search both) merges after a live recheck of reviews and threads:
   `gh pr merge <n> --squash --match-head-commit <sha>` (`--merge` for long-lived-branch promotions, e.g.
   staging → main). Never `--auto` or `--admin`: Review Gate does not re-run on late
   review or thread events, so auto-merge can land a PR a late P2 should have stopped.
   **Forged-check step (SEC-MVS-01):** required checks match by name, so a PR can publish
   its own `Review Gate`. Immediately before every `gh pr merge` into `staging` or `main`, the
   cop runs the detector on the head it is about to merge and requires exit 0
   (1 = forged, 2 = could not evaluate; both block):
   `set -o pipefail; gh api "repos/$REPO/commits/$SHA/check-runs?per_page=100&filter=all" --paginate | REPO=$REPO PR_NUMBER=<n> python3 ~/.claude/skills/review-gate/scripts/check-forged-review-gate.py`.
   `PR_NUMBER` lets the detector accept the bootstrap PR that replaces a legacy review-gate.yml
   (review-gate 3.2.2); without it such a job exits 2.
   Always run the copy in the installed `review-gate` skill, never `scripts/…` from a checkout:
   a PR controls its own checkout's scripts and could swap in one that exits 0.
   This stays required after review-gate 3.2.0 reaches a repo: the workflow scans once, and
   a PR job that publishes after that scan is caught only by this merge-time run.
3. **Wait for free.** Watch checks with `gh pr checks <n> --watch --fail-fast` run in the
   background (Claude Code: `run_in_background`). It costs nothing until it exits, and the
   harness wakes you. Never write a `sleep`/poll loop.
4. **Never sync worktrees in a loop.** `for w in …; do git -C $w merge origin/staging` is
   the exact pattern that rebuilt every open PR at once. Handle one PR at a time, by rule 1.
5. **PRs open ready for review unless aec's `pr_open_mode` is `draft`**
   (`~/.agents-environment-config/preferences.json` → `settings.pr_open_mode`), and on the right repo: in a fork, run
   `gh repo set-default <owner>/<repo>` once or pass `-R`.

## The guard

`hooks.json` wires `scripts/pr-guard.py` as a Claude Code PreToolUse hook into each repo
this skill is installed in (`aec install skill pr-merge-flow`; a global install leaves
hooks dormant). It blocks:

- `git merge|pull|rebase <base>` when the current branch's open PR into `<base>` is mergeable;
- the same command in a directory it can't resolve (`$w` in a loop);
- `gh pr create --draft` and `gh pr ready --undo`, unless `pr_open_mode` is `draft`;
- `gh pr create` without `-R` in a fork that has no `gh repo set-default` (it would open
  the PR on the upstream repo).

- `gh pr merge --admin`, always: never bypass required checks; fix the red check or ask Matt (the one temporary
  `not-green-ok` waiver for GitHub billing refusals on six named PRs, and its `--admin` exception for five of
  them while a bypass window is open, and the separate doctor-only waiver for six other named PRs, are under "What
  blocks a merge");
- `gh pr merge --auto`, always (see rule 2), and any `gh pr merge` without `--match-head-commit <sha>` naming the full 40-hex SHA;
- `gh pr merge` unless every check is SUCCESS/SKIPPED/NEUTRAL, or, in a repo with `.github/required-checks.json`, unless
  the rules in "What blocks a merge" below pass (it asks
  `gh pr view --json statusCheckRollup`; an empty rollup or a `gh` failure blocks). Only the newest workflow run of each check counts, identified by the run id in its details URL (GitHub already lists only a run's latest attempt): an older red run superseded by a newer green run of the same workflow (a new PR's first Review Gate run) does not block, while a newer red or still-running run does. Same-named jobs inside one run are distinct jobs and each must be green, so a later green job never hides a failed sibling. A run's start is its earliest job's start, so a dependency-delayed job never makes an older run look newer. Runs started in the same second cannot be ordered, so all of them count (fail closed). An entry with no parsable run id in its details URL has an unknown run, so it supersedes nothing and must be green on its own (fail closed). A workflow is identified by its run's file path and event from the Actions API (one `gh api repos/<repo>/actions/runs?head_sha=<head>` call), never by its editable `name:`: a PR that adds a workflow also named `CI` cannot supersede the real CI's failed job. A run the API does not list (or an API failure) supersedes nothing (fail closed). Because `detailsUrl` is writable, an entry counts as a run's job only when that run's jobs API lists its job id with the same name and conclusion; a custom check pointing at a legitimate run supersedes nothing. Two PRs can share a head sha (one branch into staging and main), and the rollup lists both PRs' runs: a run counts for the merged PR only when its `pull_requests` list is exactly that PR, its head branch and repo are the PR's, and a review-gate run-name (`Review Gate - PR #<n>`, 3.2.6+) names no other PR. Any other run (another PR's, one listing several PRs, a fork's with none) supersedes nothing and must be green on its own (1.4.7). The lookups use the PR's own host and repo from its URL, so a URL selector from another checkout or an Enterprise `-R HOST/OWNER/REPO` resolves runs, and read JSON rather than `@tsv`, so a job name with a backslash or tab still matches (1.4.7). All of a merge check's `gh` calls share one 15 s budget (plus 1 s per run that needs a jobs lookup, at most 5 s, never past the hook budget; only a run holding a not-yet-successful job of the same workflow and name needs one, and a lookup the merge check's own budget cuts short refuses like a spent hook budget, so a large all-green rollup does not spend the budget before superseded red runs are proven, 1.8.2), and a promotion's shared-head and freshness checks one more 20 s budget, and every lookup in one command (merges, `gh pr create` fork check, base-sync check) one 40 s hook budget, under the hook's 45 s timeout, since a timed-out hook lets the command through; a spent budget refuses, and a lookup it cut short never falls back to the all-green rule (1.7.0). A watchdog timer just inside that budget interrupts anything still running (a lookup, a FIFO body file, a retry sleep) and refuses. A merge runs alone: a Bash call that merges and also runs any other command, `cd`, `NAME=value` prefix, pipe, redirection, `$`/backtick expansion, `$'…'`/`$"…"` quoting, backslash outside single quotes (a comment or a single-quoted `--body 'C:\docs'` is fine) or unquoted `{}*?[]~` is refused, because the merge checks read the PR's repo, base, state and head before the command runs and anything else in the call could change them first (1.7.0); **Known gap, not closed by 1.7.0:** these checks run only on a merge the guard's parser recognises. A `gh` or `merge` spelled with `$'…'` or `$"…"` quoting (`$'\x67h' pr merge`, `$'gh\0junk' pr merge`, also when an earlier comment or quoted string holds a `$'`), or built at run time (`g[h]`, `g?`, `$G`, `eval`), is not recognised, so none of the merge checks run on it, the same as 1.6.6; a test pins this, and the fix is `plans/2026-12-06-pr-guard-quoting-scanner.md` (the shared tokenizer); a run whose jobs lookup would overrun it supersedes nothing (fail closed). Boolean flags are last-wins like gh's own parser: `--disable-auto --disable-auto=false` merges and gets the full checks. PR #325 once
  merged on a CANCELLED check. The wanted shape is `gh pr merge <n> --squash --match-head-commit <sha>` (`--merge`
  for promotions into main);
- a merge commit into `main` (a promotion: `--merge`/`-m`, or no method flag, since an interactive `gh` asks for the
  method after the hook ran) whose pinned head is not exactly this PR's open head
  (the repo's open PRs must list this PR and no other on that SHA: PRs sharing a head share
  its check suites, so one PR's guard result could stand in for the other's), or whose guard check is not fresh by
  the vendored `scripts/check-guard-freshness.py` beside this guard: exit 1 = not fresh (re-run the guard job on the
  PR, then merge), 2 or any other non-zero, a timeout, or the script missing = refuse. It runs on every promotion
  and every attempt, whether or not the checks App has published on the head (a guard attempt that fails before
  publishing must refuse too); nothing is cached. Until a released aec tag carries the script, every promotion
  into `main` is refused. Squash and rebase merges, and merges into any other base, are not
  routed through it (1.7.0; aec `plans/2026-11-16-unforgeable-required-checks.md`, S2b step 3). The script runs
  from this skill's install dir, never from the checkout, which the PR controls;
- a posted comment that mentions the Codex bot (the at-sign followed by `codex`, any case): `gh pr comment`,
  `gh issue comment`, `gh pr review`, and a `gh api` call whose `-f`/`-F`/`--field`/`--raw-field` value or
  `--input` file holds it (1.5.0). Each mention starts a Codex review on Matt's quota; Codex reviews a PR's
  first head only, and later heads get a fallback review plus the `Fallback review:` line in `## Review`.
  The body is scanned in the arguments and in a readable `--body-file`/`-F`, `-F body=@file` or `--input`
  file (a relative path against the hook's working directory). When the body comes from a file or stdin (`-`, `/dev/stdin`,
  `/dev/fd/0`), the command is also blocked when the mention appears anywhere in it, because that file may
  be written earlier in the same command (`cat > b.md <<EOF … && gh pr comment 5 -F b.md`). A body file the
  hook can't resolve before the shell runs is blocked too, with a message to write the body to a plain
  path (1.5.1). The hook resolves only an allowlist: a path of letters, digits and `_ . / + , : @ % = -`,
  not starting with `=`, with no quoting, backslash or `~`. Anything else fails closed,
  including every expansion (`$`, backtick, glob, brace, `<(...)`, zsh `=(...)` and `=cmd`, `$'...'`) and
  every `~` form (`~/`, `~+`, `~-`, `~user`). There is no cd tracking: when the command contains `cd`,
  `pushd`, `popd` or `chdir` as a word anywhere (after `builtin`/`command`/a backslash, inside `if`, a
  function, a loop, a subshell or a pipeline) or runs `env` with `--chdir` or a short option holding `C` (`-Csub`, `-iC sub`, even `-uC`), the directory is unknown, so a relative
  body path fails closed and only an absolute plain path (starting with `/`) is scanned. A body file over
  1 MiB is blocked as too large to scan, never scanned in part. Conservative blocks, by design: a quoted
  path with special characters (`'plain*.md'`), `~/body.md`, any relative body path in a command that
  contains `cd` (workaround: an absolute path), and any `gh api` call with an unresolvable body file
  unless its effective method is a literal `GET` (1.5.2): the last `-X`/`--method` in any spelling (`-X GET`,
  `-XGET`, `--method=GET`, `-iXGET`). A variable, `get`, or no `-X` (gh then POSTs when fields are given) is not
  GET. Inline `-f`/`-F` values are scanned even for GET. A mention split by a backslash-newline inside single
  quotes (`'@co\<newline>dex'`) is not a mention, since the shell keeps both characters there (1.5.2); in double
  quotes or unquoted the line joins and it blocks. When the command holds quoting a flat scan can't follow (a
  heredoc, `$(...)`, a backtick, `$'...'`, a quote in a comment) every backslash-newline is joined, so such a
  split still blocks. Wrappers (1.5.2): after `env`, `sudo`, `nice`, `timeout`, `xargs`, `nohup`, `time` and
  `exec` every later word is tried as the command, so no option argument hides `gh` or `git`
  (`env -u gh gh …`, `sudo -u x gh …`, `timeout 60 git rebase …`); `env` given any split-string
  option (`-S`, `-Sgh`, `-vS`, `-uXS`, `--split-string`, `--sp=…`) is blocked outright, since env expands and ends that
  string its own way, and so is an `env` option word or value the shell still expands (`$X`, a backtick, `{-S,x}`,
  `$'\x2dS'`); a NAME=value word ends env's options, so `env GH_TOKEN=$T gh …` is fine; a `# sync-base:` comment
  does not waive this check (1.6.1); a guard crash blocks with exit 2 instead of exiting 1, which let the command run (1.6.1); command words match by basename (`/usr/bin/env`, `/opt/homebrew/bin/gh`); a word that splits to `(` or `)` is never read as a subshell bound. Their options are not parsed, so the command's
  directory and root are known only behind no prefix, a plain `command`, or `env NAME=value…`; `env -C DIR` /
  `--chdir[=]DIR` keeps the root, so only an absolute plain body path is read. Behind anything else (any wrapper,
  any option such as `env -i`/`-u`, `command -p`, `sudo -D`/`-R`) no body file is read and the call blocks,
  and a base sync or merge there runs in an unresolved directory, even with an absolute `git -C` (blocked;
  workaround: run `gh`/`git` without the wrapper, or pass `-R owner/repo` to `gh pr merge`). A `gh pr create`
  there blocks unless it passes `-R owner/repo`, since the fork check can't run in an unknown directory. `env -i`/`env -u` before a body file are new false
  blocks (accepted). WONTFIX: a `gh …` that is only an argument after a wrapper (`env echo gh pr merge 1`) is
  checked as a command, since telling `echo` from a wrapper is the wrapper knowledge the guard avoids; rare,
  fails closed, workaround: drop the `env`. Out of scope: `bash -c 'cd …'`. A value consumed by `--body`/`-b` or another value flag is never read as a flag, an
  attached value (`-b<text>`) is scanned like a separate one, and short-flag clusters parse as gh's pflag does (`-iF body=@f`, `-iXPOST`). The mention is
  the at-sign plus `codex` as its own word, so an email address such as `bob@codex.io` does not count.
  Repo selectors (1.6.4): the status lookup runs in the hook's own environment, so a command with `gh` and `merge` in it
  blocks when it spells a selector variable (`GH_REPO`, `GH_HOST`, `GH_ENTERPRISE_TOKEN`, `GITHUB_ENTERPRISE_TOKEN`,
  `GH_CONFIG_DIR`, `XDG_CONFIG_HOME`, `BASH_ENV`, `SHELLOPTS`, `BASHOPTS`, or `HOME` as a plain word, in any quoting or position),
  `set -a`/`-k`/`-o allexport`/`-o keyword`, a builtin that sets a variable by a name it need not spell or changes what `gh`
  runs (`export`, `declare`, `typeset`, `readonly`, `local`, `eval`, `source`/`.`, `read`, `mapfile`, `getopts`, `let`, `unset`,
  `alias`, `unalias`, `function`, `shopt`, `enable`, `printf -v`), a function definition (`gh() { … }`), a nested shell
  (`bash`/`sh`/`zsh`/… as a command or wrapper argument; an argument of `grep`, `cd`, `ls`, `echo` and the like is data, as is one after a `git`/`gh` subcommand that never runs it; `git submodule foreach`, `rebase --exec` and `gh extension exec` do), or `env` next to an expansion or next to a selector the hook inherited. A literal value of
  `--subject`/`-t`/`--body`/`-b` is text and is not scanned. Pass the target as `-R owner/repo` (or `-R host/owner/repo`) and
  drop the rest. Leading redirections (`>/dev/null gh pr merge …`, `2>&1 gh …`) are skipped when finding the command word.
  Threat model: the guard stops an agent's mistake, not a hostile shell. A text rule cannot close every way a shell can
  rewrite a command at run time (a name built from pieces, `GH_$x`; a selector exported before the hook runs and not
  visible to `env`); the enforcement that holds against those is the server-side ruleset and review-gate's merge-guard.
  Known limits, not checked: a body built by command substitution (`--body "$(cat f)"`) or a variable;
  a file written by an earlier command; stdin piped from another command; `gh` not run as a bare word
  (an absolute path, `bash -c`); `gh pr create`/`edit` and `gh issue create`
  bodies; a comment line ending in a backslash, which folds the next line into the comment; and a heredoc
  nested in `$(...)` inside quotes. A heredoc that feeds no posting command (`cat > notes.md`) is never blocked;
- a `sleep` plus a status query (`gh pr checks|view|status`, `gh run view|watch|list`) in one
  command, loop or not. The wanted shape is `gh pr checks <n> --watch --fail-fast` run in the
  background.

The sync and draft rules fail open when there's no open PR, `gh` is unavailable, or GitHub reports `UNKNOWN`.

**Best-effort guard:** this is a quota guard, not a security boundary. It catches the
commands agents habitually run, not a determined evasion. Backslash-newline is joined first,
as the shell does, outside single quotes (the mention scan also reads the unjoined text), then comments and heredoc
bodies are dropped, and input `shlex` can't parse is split on every operator character. Wrappers fail closed
(every later word is tried as the command, in an unknown directory). Any shell form that rewrites the command after
the hook sees it is out of scope: `bash -c`, `eval`, variables and command substitution. A parity test
(`tests/test_pr_guard_parity.py`, in CI) replays every test and fixture input against the previous release and
fails when a block is lost, unless the input is listed in its `ALLOWED_FLIPS` with a reason. It reads the
claude-skills repo's `origin/main` history, so a vendored copy (any checkout where this skill's parent dir is not
the claude-skills repo root) skips it instead of failing (1.6.2). The guard checks the directory the command runs
in: `tool_input.dir_path` (Gemini `run_shell_command`) or `tool_input.workdir` (Codex `exec_command`, 1.6.3; every earlier release read only the session `cwd` for Codex, so a `gh pr merge` with no `-R` was checked against the session's repo, not the one it ran in) first, then the session `cwd` (1.6.2). It checks every
routed tool that carries a command (`tool_input` or `input`, `command` or `cmd`), whatever the harness names it
(`Bash`, `mcp__…__Bash`, `run_shell_command`), reading the payload the way review-gate's merge guard does; a command
that is present but not a string, or a string `tool_input` on a shell tool, blocks, and a string `tool_input` on any
other tool (`apply_patch`) is not a shell call (1.6.2). 1.6.1 and earlier checked only `tool_name == "Bash"`.

**Override:** when you genuinely need a specific commit from the base (a fix your tests
depend on), append `# sync-base: <reason>` to the command. Say which commit and why.
The reason stays in the transcript.

**Codex override:** only when Matt explicitly asked for a Codex review on this head, append
`# codex-review-ok: <reason>` (a shell comment with a reason; the colon is optional, so
`# codex-review-ok <reason>` works too; quoted text does not count).

**Temporary `not-green-ok` waiver:** see "What blocks a merge" below; it is not a general override.

Self-check: `python3 pr-merge-flow/tests/test_pr_guard.py`.

## What blocks a merge

Every check in a PR's rollup falls in one of three kinds (1.6.0):

1. **Required:** the union of the base branch's ruleset `required_status_checks`, its classic
   branch protection, and the repo's policy file. Each one must be on the current head, satisfy its pin,
   and be `SUCCESS`. `SKIPPED` and `NEUTRAL` do not count for a required check (a job skipped by an `if:`
   never ran). Missing: `required check <name> is MISSING on <sha>`; anything else:
   `required check <name> is <state> on <sha>`. Same-named jobs in the newest run are each judged.
2. **Advisory:** an entry on the guard's pinned `ADVISORY_CHECKS` list that no source requires. It may be
   red or pending and never blocks. Today the list holds one entry: job `doctor` from
   `.github/workflows/review-gate-doctor.yml` on `pull_request` (the review-gate doctor's drift report).
   It matches only through provenance and check-run identity, never by name: the run must be this PR's,
   the jobs API must list the job with the same name and conclusion, and exactly one check run on the head
   may claim that job, with its id equal to the job id and published by GitHub Actions. On an allowed merge
   the line `advisory check doctor is FAILURE (pinned advisory: …); not blocking` reaches the model as the
   hook's `additionalContext` (plain exit-0 stdout from a PreToolUse hook is not shown to the model).
3. **Everything else** must be green (SUCCESS, SKIPPED or NEUTRAL), as before. A red `Test & Build`,
   CodeQL or Security Scan blocks even where no rule requires it.

**The policy file** is `.github/required-checks.json`, read from the repo's **default branch** (the
contents call carries no ref, so neither a PR's head nor a base branch its author created can pick it):

```json
{"schema": 1, "required": [
  {"name": "Test & Build", "workflow": ".github/workflows/ci.yml", "event": "pull_request"},
  {"name": "Deploy preview", "app_id": 12345}
]}
```

Each entry names a check and exactly one pin: `workflow` + `event` (an Actions job, matched through
provenance) or `app_id` (a check run published by that app). Status contexts cannot be pinned in schema 1,
so a status context never satisfies an entry. The file can only add requirements; it has no way to exempt a
check. Any other key, schema or shape is a malformed file. Without the file (404) the repo has not opted in:
every check must be green and the guard makes no rules or protection lookups.

**Who can change the advisory list:** only a claude-skills PR to `pr-guard.py`, labelled `review:high`. A
deny-list test keeps tests, builds, security scans and Review Gate off it.

**The fallback:** when any lookup does not resolve (the policy file unreadable or malformed, the rules,
classic protection or check-runs call failing), the advisory exemption is off and every check must be green;
requirements from the sources that did resolve still apply. The block message adds
`required-check lookup unavailable: <source> <status or error>; using the all-green rule` per failed source.
No override comment or environment variable changes any of this (the one temporary exception is the
`not-green-ok` waiver below, which changes only the all-green rule for one named check shape).

**Temporary `not-green-ok` waiver (1.9.0, ask#463; bernierllc repos only, inert everywhere else):** GitHub refuses to start a job when the account's
payments have failed, and that refusal shows as a red check with no steps. The `ci/ubicloud-runners` PRs
exist to move jobs off those runners, so they cannot go green first. Matt decided this in session ("A is my
decision.", https://github.com/bernierllc/nevar-platform-ops/issues/463#issuecomment-8016600761, approving
https://github.com/bernierllc/nevar-platform-ops/issues/463#issuecomment-8013193245; the two ids in the marker).
Only the repo's traffic cop uses it, and only on a PR `ubicloud_pr` accepts (below). The cop ends the merge command with a real shell comment (not a quoted string, not an argument), either trailing or on its own second line:

```
gh pr merge <n> -R <owner>/<repo> --squash --match-head-commit <sha> # not-green-ok: ask#463 8013193245 8016600761 <sha>
```

It waives a check only when all of these hold. A miss is silent: the merge gets the ordinary `Review Gate: FAILURE`
block with no mention of a waiver, so check these when it does not apply (wrong or moved head, a PR off the list,
a lookup that failed, an earlier attempt that ran steps, no billing annotation):
- the marker's reason text is exactly the pinned one, and its sha equals the `--match-head-commit` pin
  and the PR's live head;
- host `github.com`, base `staging` (or `main` for the one PR `NOT_GREEN_MAIN_PRS` names, at its pinned head only; that PR is never
  waived on `staging`), and the PR is a `ubicloud_pr` (1.11.0; 1.9.0 and 1.10.0 pinned six PR numbers): its
  head branch is exactly `ci/ubicloud-runners` in a repo under `bernierllc/` (1.11.5: or exactly `ci/hub-runner-revendor`
  on a `staging` base only), or it is the one named exception,
  `bernierllc/nevar-plan` #178 on `ci/ubicloud-runners-v2` (1.11.3 removed the 1.11.2 exception for
  `bernierllc/nevar-platform-ops` #478); the head is in that same repo (no fork). Any other head branch
  name, a `ci/ubicloud-runners-v2` anywhere else, another org and a base other than `staging` (or `main` for the named PR) are outside it;
- the check is an authenticated Actions job of this PR (the provenance proof above) with conclusion
  `FAILURE`, zero steps in the jobs API, and at least one annotation, every one the exact GitHub billing-refusal
  message. Cancelled, timed-out, started or differently-failed checks are never waived, and neither is
  a status context;
- every attempt of a same-named job in this PR's runs of that workflow also ran zero steps, so a refused
  rerun never hides an earlier real failure.

`--auto` stays blocked, `--admin` stays blocked except as the next section allows, and every other check must still
pass its normal rule. A waived check that a ruleset requires counts as satisfied; a required check that is missing still blocks.

Each waived check comes back as a `WAIVED billing-failed check …` line in the hook's `additionalContext` on the
allowed merge (not plain stdout). The cop logs every line on nevar-platform-ops issue 463 and on the ACK log
(issue 384 there), with the PR, head sha and run id.

**Temporary `--admin` exception (1.10.0, widened in 1.11.0, ask#463; same marker, only while a window is open):** GitHub's
`gh pr merge` is refused under a `pull_request`-mode ruleset bypass unless it carries `--admin`. Matt decided
("Option 1, allow --admin for those five PRs",
https://github.com/bernierllc/nevar-platform-ops/issues/463#issuecomment-8018266995), and later, after Platform Ops put
two scope questions to him: "You have my approval to do the needful to get this working, then to get it secure. Do what
you need to do." (https://github.com/bernierllc/nevar-platform-ops/issues/463#issuecomment-8019777559, comment id
8019777559). That comment names neither question and picks no option. 1.11.0 follows the narrow reading Platform Ops and
the Program Cop recorded, which is theirs and not Matt's words: the same scoped procedure for the remaining repos'
`ci/ubicloud-runners` PRs into `staging` (and `nevar-plan` #178; 1.11.5 adds the `ci/hub-runner-revendor` PRs into `staging`), one per window. Not main promotions, and not a
widened waiver for a real non-billing failure (`mbernier.com` #348's Dependency Vulnerability Scan stays a block).
Platform Ops opens each
window (one bypass actor, at most 15 minutes) and the repo's traffic cop merges inside it. The merge is one
stand-alone command, with the marker in a comment (its own line or trailing):

```
gh pr merge <n> -R bernierllc/<repo> --squash --match-head-commit <sha> --admin
# not-green-ok: ask#463 8013193245 8016600761 <sha>
```

`--admin` is allowed only when every one of these holds. With no marker it gets the old "never bypass required
checks with --admin" block; with a marker that does not apply it gets the not-green block (a red check) or the
same `--admin` block naming the missing condition (an all-green PR, or a window, ruleset or protection lookup):
- the not-green waiver above applied and waived at least one billing-failed check (an all-green PR merges the plain way);
- the PR is a `ubicloud_pr` (above), into `staging`. 1.10.0 pinned each PR's ruleset id; 1.11.0 does not, because the
  per-repo ids are a table the guard would have to carry for roughly fifty repos;
- exactly one ruleset applies to the base branch, read live (`rules/branches/<base>`: one distinct integer
  `ruleset_id`; none, two or an unreadable answer refuses), because `--admin` skips every ruleset the token can bypass.
  That ruleset is the one whose window is checked below. The open window, which Platform Ops opens per repo, is what
  authorises the merge; the pattern only says which PRs may use one;
- every check the base branch requires (rulesets and classic protection) is green or waived, read from GitHub itself
  whether or not `.github/required-checks.json` exists and with no advisory exemption, because `--admin` stops GitHub
  enforcing them. A required check missing from the rollup blocks, and so does any required-check or policy-file lookup
  that fails or is cut short;
- the base branch has no classic branch protection (only a 404 "Branch not protected" counts; `--admin` skips it too);
- the ruleset's `current_user_can_bypass` reads exactly `pull_requests_only`, which is the open window.
  `never`, `always`, `exempt`, anything else and any failed or cut-short read mean closed.

`--auto` stays blocked (so does `--admin` with `--disable-auto`), the merge must still be alone in its command, and the
pin and live-head rules are unchanged. Scope: `--admin` skips everything the open window lets the cop's token
bypass, including the ruleset's `pull_request` rule (approvals, conversation resolution), not only the waived billing
check. The guard enforces required status checks and reads one ruleset, so review and thread state rest on the
required Review Gate check and the traffic cop's live recheck before the merge. Any other rule type in the pinned
ruleset (`workflows`, `code_scanning`, `required_deployments`) is skipped the same way and is not read, so whoever
opens a window checks the ruleset's rule types first.
Each allowed use adds an `ADMIN merge (--admin) …` line to the hook's `additionalContext`; the cop logs it on issue 463.

Expiry (1.11.0): the waiver and the `--admin` exception stop working after `NOT_GREEN_UNTIL`, 2026-12-31 (UTC, inclusive).
After that date a merge that carries the marker is blocked with a message naming the retirement owner (the AEC traffic
cop, tracked on ask#463); drop the marker and merge the plain way, or ask the AEC cop to extend it in a new release.

Main-based PRs (1.11.2): the ask#463 marker also covers a PR whose base is `main`, but only when `NOT_GREEN_MAIN_PRS`
names that (repo, PR number) at its full head sha, the PR is a `ubicloud_pr` (so it also needs its `NOT_GREEN_EXTRA_PRS`
entry when its head is not `ci/ubicloud-runners`; a `ci/hub-runner-revendor` head is never waived on `main`), and the marker sha, the `--match-head-commit` sha and the live head all
equal it. Every other rule above is unchanged: the same-repo head, the billing-failure proof, the live ruleset and classic
protection reads under `--admin`, no `--auto`, one stand-alone merge call, and the 2026-12-31 expiry. A push to the PR
moves its head, so the entry stops matching until a new release names the new sha. The table holds 15 PRs. 1.11.4 added the 14 held `ci/ubicloud-runners` PRs into main (tools #459, claude-skills #235,
agency-agents #22, nevar-aec-catalog #36, neverhub #1, brain-trust-mcp #22, communitycenter #2, retrograde #3, aihelp #5,
rondemo #6, spammer_evidence #18, review-gate-repro14 #7, symmetrical-octo-couscous-demo-repository #1, demo-repository #1),
each at its head, per the Program Cop's ruling work:ubicloud-rollout-finish (nevar-platform-ops issue 479 comment 8055038977,
quoting Matt: "Let's get the rest of the runners wrapped up, moved over to ubicloud please."). The 1.11.3 entry (1.11.3
replaced the 1.11.2 entry for #478) is `bernierllc/nevar-platform-ops` #466 at `96f76f49e34a4fcc893654ce198a7b08344842f0`
(head branch `ci/ubicloud-runners`, which carries the review-gate 5.4.1 re-vendor that main needs before any agent merge
there passes review-gate's vendored-skill check), named in the Program Cop's ruling at nevar-platform-ops issue 384
comment 8050713584, which quotes Matt on #478: "For #478, the nevar service template - we are a go on moving that
forward. Do the needful to keep that moving forward." #478 itself is not named: after #466 lands it syncs main and
merges on green checks with no marker. The marker's reason text is unchanged, so a cop's existing marker still works; the
Matt-words source is that comment, recorded here and in the guard source, not in the marker. Every other main-based PR
(for example nevar-aec-catalog #37) stays outside until the Program Cop posts a new comment
naming it with Matt's words and a new release adds it. A named PR is a feature PR, not a promotion, so it merges with
`--squash` and the promotion freshness check (merge-commit merges into `main`) does not apply.

Staging-only head branch (1.11.5): `NOT_GREEN_STAGING_BRANCHES` adds head branch `ci/hub-runner-revendor`, covered on a
`staging` base only. A PR with that head into `main` is never waived, even if `NOT_GREEN_MAIN_PRS` named it. Every other
rule is unchanged: same-repo head, the billing-failure proof, exactly one ruleset on staging under `--admin`, the marker
sha equal to the live head, no `--auto`, and the 2026-12-31 expiry. Basis: the Program Cop's ruling work:hub-runner-revendor
(nevar-platform-ops issue 479 comment 8059504641), which reads Matt's "You are approved to do what you need to do to get the
repos working on ubicloud" and "roll this out to all the repos" as covering these PRs and logs that reading as owed to
Matt; the branch is not named in Matt's own words. The branch match is exact: `-v2`, a prefix, a suffix, a case change and
another org are all refused.

Retirement (owner: the AEC traffic cop, tracked on ask#463): once the ask#463 PRs have merged, delete `NOT_GREEN_UNTIL`, `NOT_GREEN_MAIN_PRS`,
`waiver_expired`, their marker check at the merge call site and the expiry tests, plus `NOT_GREEN_ORG`,
`NOT_GREEN_BRANCH`, `NOT_GREEN_STAGING_BRANCHES`, `NOT_GREEN_EXTRA_PRS`, `ubicloud_pr`,
`NOT_GREEN_REASON`, `NOT_GREEN_BASE`, `BILLING_ANNOTATION`, `waiver_sha`, `waiver_applies`, `billing_failure`,
the `waive` argument and `waived` handling in `not_green`, the marker wiring at the merge call site, this section,
the 1.9.0 tests, and the `waive=None` in the parity-test stub. Also delete the 1.10.0 pieces:
`NO_CLASSIC_PROTECTION`, `admin_refusal`, `seen["waived"]`, the `--admin` branches in `check()`, the
`admin_window` fixture, the `--admin` tests, the `admin` argument and `forced` handling in `not_green`, and the stub's
`admin`, `classic` and `bypass` parameters, and restore the
unconditional `--admin` block. A merged PR cannot be merged again, so until then the code is inert.

**Temporary doctor-only waiver (1.11.1; a second path, apart from the ask#463 waiver and never `--admin`):** the hosted
review-gate `doctor` check is red on the GitHub Actions billing stop and is not a required check, yet a repo with no
`.github/required-checks.json` requires every check green, so a red `doctor` blocks the merge. Matt's answer, relayed by the Program Cop
and not read by the AEC cop: "Yes, doctor only (Recommended)", to "Allow a not-green waiver for ONE check only: the
hosted, non-required review-gate `doctor` check, which is red on the GitHub Actions billing stop? No --admin, no other
red check waived, the repo's traffic cop merges with --match-head-commit, and only for these PRs at their shas".
Thread: [Platform Ops Agent](t3-thread://v2/1c0b8f40-397d-471a-b754-95f25be35d88/mcp:launch:9eebc4ffcf9961cdfeab6912a664bdc48360b24a2470245f26c5ac7715e3e09b).
The marker goes in a comment (its own line or trailing) of the one stand-alone merge call:

```
gh pr merge <n> -R <owner>/<repo> --squash --match-head-commit <sha> # not-green-ok: doctor-only <sha>
```

- the table `DOCTOR_WAIVER_PRS` names exactly six (repo, number) pairs, each with its full head sha, as the Program Cop gave them (nevar-validator #8 and nevar.io #410
  were approved "once their repinned heads are green", a condition the guard cannot check: the merging cop must see
  every other check green on that head first):
  nevar-mail #1430 `89fc888e`, #1379 `b67d082d`, #1382 `3d199af4`; nevar-api #131 `96a53682`; nevar-validator #8
  `de1ce851`; nevar.io #410 `3dccebc0`. The marker sha, the `--match-head-commit` sha, the PR's live head and the
  table's sha must all be equal, so a moved head (a repin, a rebase) has no waiver until the AEC cop adds a new release;
- host `github.com`, base `staging`, a head branch in the PR's own repo;
- only a check named `doctor`, a job of `.github/workflows/review-gate-doctor.yml` on `pull_request`, published by
  GitHub Actions, that carries the billing refusal exactly as the ask#463 waiver reads it (conclusion FAILURE, zero
  steps, one annotation with GitHub's payments message, no earlier attempt that ran steps);
- `doctor` is not a required check by any source (policy file, ruleset, classic protection), and every lookup answered:
  an unreadable policy or a failed lookup waives nothing;
- every other check is green, skipped or neutral: another red check, a billing-failed one included, blocks the merge;
- `--admin` and `--auto` are refused with this marker, and it never combines with the ask#463 marker;
- the same `NOT_GREEN_UNTIL` expiry (2026-12-31, UTC inclusive) applies.

Each waived check adds a `WAIVED doctor check …` line to the hook's `additionalContext`; the cop logs it on issue 463.
Retirement (owner: the AEC traffic cop, tracked on ask#463): with the ask#463 retirement above, delete `DOCTOR_WAIVER_*`,
`DOCTOR_CHECK`, `DOCTOR_WORKFLOW`, `DOCTOR_EVENT`, `doctor_sha`, `doctor_applies`, `doctor_waived`, the `doctor` argument
of `not_green` with its `doc_waived`/`base_req` lines and the `WAIVED doctor check` note, its marker wiring at the merge
call site, the doctor-only refusals and expiry branch in `_check()`, this section and the doctor-only tests.

**Identity in every mode:** with or without the file, a rollup entry joins the newest-run collapse only when
its check run is the Actions job it claims (above). A check run that copies a real job's details URL makes
that job claimed twice, so neither counts as that run's job and neither can move the run's start time.

**1.6.0 release note:** without `.github/required-checks.json`, the only change is the authenticated
collapse, which can only block more (a forged, backdated check run can no longer discard a newer failed
run). With it, only the pinned `doctor` may be red, and listed checks must be present, pinned and SUCCESS.

## Grouping Dependabot updates

By default Dependabot opens one PR per action per workflow file, and every one of those PRs restarts CI and review, which is the churn this skill exists to stop. Grouping folds them into one PR. This skill installs a guard hook and writes no workflow files, so the snippet has no file list of its own: the workflow files in a repo come from the skills that install them (`review-gate`, `plan-labels`), and each of those documents its own list. This is documentation only: nothing writes `.github/dependabot.yml`, so add it yourself. A `tests` check fails if this skill ever gains an installer that writes a workflow file, until that file is named here.

```yaml
# .github/dependabot.yml
version: 2
updates:
  - package-ecosystem: "github-actions"
    directory: "/"
    schedule:
      interval: "weekly"
    groups:
      # One PR for every action bump in every workflow file under .github/workflows/.
      github-actions:
        patterns:
          - "*"
```

If the file already has a `github-actions` entry, add only the `groups:` block to it.

<!-- feedback-loop:begin -->
## Feedback

If the `feedback-loop` skill is installed, use it to improve this skill over time:

- When this skill's own instructions cause rework, a wrong default, a missed case or a needless
  pause, log it as it happens: subject `skill:pr-merge-flow`, with the phase or section at fault and the
  concrete fix to these instructions.
- When the project's own process causes friction during this skill's work (for example a flaky
  or slow CI job, a test that missed a regression, a plan that was wrong about the code), log it
  as subject `process:<project>` with `--area <ci|test|plan|review|deploy|dev>`.
- At the end of a run, check `skill:pr-merge-flow`; if a review is due, make the feedback-loop offer.

If `feedback-loop` is not installed, ignore this section.
<!-- feedback-loop:end -->
