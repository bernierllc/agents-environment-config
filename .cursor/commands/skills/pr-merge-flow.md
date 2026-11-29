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
   `Traffic Cop · <repo>` thread merges after a live recheck of reviews and threads:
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

- `gh pr merge --admin`, always: never bypass required checks; fix the red check or ask Matt;
- `gh pr merge --auto`, always (see rule 2), and any `gh pr merge` without `--match-head-commit <sha>` naming the full 40-hex SHA;
- `gh pr merge` unless every check is SUCCESS/SKIPPED/NEUTRAL, or, in a repo with `.github/required-checks.json`, unless
  the rules in "What blocks a merge" below pass (it asks
  `gh pr view --json statusCheckRollup`; an empty rollup or a `gh` failure blocks). Only the newest workflow run of each check counts, identified by the run id in its details URL (GitHub already lists only a run's latest attempt): an older red run superseded by a newer green run of the same workflow (a new PR's first Review Gate run) does not block, while a newer red or still-running run does. Same-named jobs inside one run are distinct jobs and each must be green, so a later green job never hides a failed sibling. A run's start is its earliest job's start, so a dependency-delayed job never makes an older run look newer. Runs started in the same second cannot be ordered, so all of them count (fail closed). An entry with no parsable run id in its details URL has an unknown run, so it supersedes nothing and must be green on its own (fail closed). A workflow is identified by its run's file path and event from the Actions API (one `gh api repos/<repo>/actions/runs?head_sha=<head>` call), never by its editable `name:`: a PR that adds a workflow also named `CI` cannot supersede the real CI's failed job. A run the API does not list (or an API failure) supersedes nothing (fail closed). Because `detailsUrl` is writable, an entry counts as a run's job only when that run's jobs API lists its job id with the same name and conclusion; a custom check pointing at a legitimate run supersedes nothing. Two PRs can share a head sha (one branch into staging and main), and the rollup lists both PRs' runs: a run counts for the merged PR only when its `pull_requests` list is exactly that PR, its head branch and repo are the PR's, and a review-gate run-name (`Review Gate - PR #<n>`, 3.2.6+) names no other PR. Any other run (another PR's, one listing several PRs, a fork's with none) supersedes nothing and must be green on its own (1.4.7). The lookups use the PR's own host and repo from its URL, so a URL selector from another checkout or an Enterprise `-R HOST/OWNER/REPO` resolves runs, and read JSON rather than `@tsv`, so a job name with a backslash or tab still matches (1.4.7). All of a merge check's `gh` calls share one 15 s budget under the hook's 20 s timeout; a run whose jobs lookup would overrun it supersedes nothing (fail closed). Boolean flags are last-wins like gh's own parser: `--disable-auto --disable-auto=false` merges and gets the full checks. PR #325 once
  merged on a CANCELLED check. The wanted shape is `gh pr merge <n> --squash --match-head-commit <sha>` (`--merge`
  for promotions into main);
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
No override comment or environment variable changes any of this.

**Identity in every mode:** with or without the file, a rollup entry joins the newest-run collapse only when
its check run is the Actions job it claims (above). A check run that copies a real job's details URL makes
that job claimed twice, so neither counts as that run's job and neither can move the run's start time.

**1.6.0 release note:** without `.github/required-checks.json`, the only change is the authenticated
collapse, which can only block more (a forged, backdated check run can no longer discard a newer failed
run). With it, only the pinned `doctor` may be red, and listed checks must be present, pinned and SUCCESS.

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
