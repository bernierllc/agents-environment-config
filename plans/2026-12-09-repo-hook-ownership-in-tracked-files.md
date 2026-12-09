---
status: proposed
owner: agents-environment-config maintainers
---

# Repo hooks: ownership read from the tracked files, and only enabled agents wired

Found while rolling #250 (org apply vendors hook-bearing skills into repos) out to the 31 nevar repos on 2026-12-09.
#250 makes repo-scope installs routine. These gaps came with that and are out of its scope.

## Root cause

aec records which repo hook entries it owns in `.aec/installed-hooks/`, which repos gitignore. The tracked files it
writes (`.claude/settings.json`, `.cursor/hooks.json`, `.gemini/settings.json`, the git hooks under `core.hooksPath`)
carry no ownership aec reads back. A checkout that lacks the gitignored state (a fresh clone, another machine, a new
worktree) cannot tell its own older entries from a user's.

## Failures seen

1. **Stale entries from an older command template stay live.** #250 replaces an entry whose matcher and commands
   match the new one, which fixes a timeout-only change. But when aec changes the command template itself (the
   primary-checkout fallback added to wired commands), the old entry no longer matches and stays. nevar-mail#1277
   runs `pr-guard.py` twice, from the old and the new template.
2. **Git hooks in a tracked `core.hooksPath` are edited, not committed.** In nevar-contacts (`core.hooksPath=.githooks`)
   the apply appended `AEC:BEGIN` blocks to tracked `.githooks/commit-msg` and `.githooks/pre-commit`. The rollout
   PRs staged only `.claude` and `.cursor/hooks.json`, so those edits sit unstaged in the worktrees. aec needs a
   stated rule for whether a tracked hooks directory is the repo's (report, don't edit) or aec's (commit with the rest).
3. **Gemini hooks are written when the org disables gemini.** Every apply created an untracked `.gemini/settings.json`
   although `org/nevar.yaml` disables the agent. `install_hooks_for_item` defaults `agents` to all four.
4. **A fresh clone wires hooks whose scripts are gitignored.** Repos such as nevar-app gitignore most of
   `.claude/skills/*`. The committed `settings.json` then points at scripts a fresh clone lacks, and the hook fails open
   with an "OFF" `systemMessage` until `aec org apply` runs locally.
5. **`match` globs are not rendered, and Cursor commands are unguarded.** `translator.py` drops `match` by decision
   P1-D10, so a hook declared for `*.tsx|…` runs after every edit. #250 now re-checks `when` paths when a shell hook
   runs (Claude, Gemini, git), but Cursor's command string is unguarded, so in nevar-fund `route-scanner.py` (whose
   `repo_has_any` passes on `src/routes`, but which only scans `app/`/`src/app`) exits 1 after every Cursor edit.

## Correct fix

- Ownership is read from the written entry, not the gitignored state. Reuse the marker the user-scope plan introduces
  ([hook-install-crash-recovery](2026-12-07-hook-install-crash-recovery.md), `# aec:<type>.<key>` parsed by shell
  grammar) for repo-scope entries too, keyed by item and hook id. A reinstall replaces every entry carrying its key,
  whatever the template.
- Hook installs take the enabled agents from config (org `agents` preferences, `.aec.json`), never a default of all
  four.
- Decide and document tracked `core.hooksPath`: either aec commits its blocks with the item, or it reports and leaves
  the repo's hooks alone.
- `aec doctor` (or verify) reports a wired hook whose script is missing in this checkout, naming
  `aec org apply` as the fix, instead of relying on the in-session notice.
- Render `match` where the agent supports it (Claude Code's per-hook `if`, e.g. `Edit(*.tsx)`), and give Cursor the
  same script and `when` guards once how Cursor spawns the command string is verified.

## Affected surfaces

`aec/lib/hooks/installer.py` (`_merge_entries`, `_install_claude/_gemini/_cursor`, git block writer),
`aec/lib/hooks/lifecycle.py` (`install_hooks_for_item` agents default), `aec/lib/org_config/apply.py` (agents for repo
installs), doctor/verify, and the 31 nevar repos once re-applied.

## Acceptance

- nevar-mail re-applied ends with one pr-guard entry, without hand edits.
- An apply in a repo with gemini disabled writes no `.gemini/`.
- A test covers a stale-template entry being replaced, and a user's hand-written hook being kept.
