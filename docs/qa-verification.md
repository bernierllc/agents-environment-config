# QA Verification

Manual verification steps for AEC features. Run these checks after changes to the
relevant subsystems before merging.

## Agent Blurb (`aec configure-agent`)

### Install-time prompt
1. In a fresh repo with a `CLAUDE.md`, run `aec install skill foo` (any installable).
2. Verify prompt offers to add agent blurb. Accept.
3. Verify `<repo>/.aec/agent-blurb.json` is created.
4. Verify `CLAUDE.md` contains an `<!-- aec-blurb:start ... -->` block with valid hashes.

### Drift detection (each of the 5 states)
1. **clean** — immediately after install, run `aec configure-agent --check`; exit 0.
2. **not_installed** — delete `.aec/agent-blurb.json` and run `--check`; exit non-zero.
3. **upstream_update** — manually edit the stored `template_hash` in `.aec/agent-blurb.json` to a bogus value; `--check` reports upstream update.
4. **manual_edit** — hand-edit text inside the block in `CLAUDE.md`; `--check` reports manual edit.
5. **conflict** — combine 3 and 4; `--check` reports conflict.

### Refresh idempotency
1. Run `aec configure-agent --refresh` twice.
2. Verify the second run produces no diff in `CLAUDE.md`.

### Remove
1. Run `aec configure-agent --remove --yes`.
2. Verify block is gone from `CLAUDE.md`, surrounding user content preserved.
3. Verify `.aec/agent-blurb.json` is deleted.

### Both-scope install
1. Run `aec configure-agent --scope both --profile balanced --agent-files all --yes`.
2. Verify both `<repo>/.aec/agent-blurb.json` and `~/.aec/agent-blurb.json` exist.

### Decline persistence
1. On first prompt, decline.
2. Run another `aec install` — verify no prompt.
3. Bump AEC major version (e.g., locally edit `aec/__init__.py` `__version__`).
4. Run another `aec install` — verify prompt returns.

## Hook drift reconciliation (`aec hooks verify`)

### Drift detection + repair
1. In a fresh repo, install a hook-bearing skill: `aec install skill <hooked-skill>`.
2. Confirm the hook lands in `<repo>/.claude/settings.json` and a state file exists at `<repo>/.aec/installed-hooks/skill.<key>.json`.
3. Run `aec hooks verify`; exit 0, reports the hook OK.
4. Hand-edit `.claude/settings.json` to remove the hook entry (simulating an out-of-band clobber).
5. Run `aec hooks verify`; non-zero, reports the hook MISSING.
6. Run `aec hooks verify --repair`; the hook is re-wired into `settings.json` from source.
7. Run `aec hooks verify` again; exit 0.

### Doctor drift summary
1. Repeat the clobber from the section above in a tracked repo.
2. Run `aec doctor`; verify it counts the drifted hook and points at `aec hooks verify --repair`.

### User-global hook drift
Use a throwaway `HOME` for every step.
1. With no agent settings, run `aec hooks verify --user`; exit 0.
2. Copy `gh-api-write-guard.py` (a single-file guard; other guards report their companions `MISSING` unless those are copied too) into `$HOME/.claude/hooks/` and wire it in `$HOME/.claude/settings.json`; the command reports it `OK`, exit 0.
3. Append a line to the copy; it reports `MODIFIED`, exit 1, and the file is unchanged. `aec doctor` reports the same.
4. Delete the copy; it reports `MISSING`.
5. Restore the copy and remove the settings entry; it reports `EXTRA`.
6. Add `--repair`; exit 2, nothing changes.
7. Write `[]` to `$HOME/.claude/settings.json`; it reports `ERROR`, exit 1.
8. Restore the settings entry, add `"disableAllHooks": true`; it reports `ERROR`, exit 1. Move the entry and flag to `$HOME/.claude/settings.local.json` (with `{}` in `settings.json`) and drop the flag; the guard reports `OK` and says it applies only to sessions started in the home directory.
9. Copy the guard into `$HOME/.cursor/hooks/` and wire `./hooks/gh-api-write-guard.py` in `$HOME/.cursor/hooks.json` as `{"version": 1, "hooks": {"beforeShellExecution": [{"command": "..."}]}}`; it reports `OK`, not `EXTRA`.
10. Copy only `pr-guard.py` or `merge-guard.py` and wire it; each missing companion reports `MISSING`. Symlink `merge-guard.py` to the shipped file instead; its companions report `OK`.
11. With an empty `HOME` and a shipped hook file removed from a throwaway copy of the AEC repo, the command reports `ERROR`, exit 1.
12. With no hooks wired, `"disableAllHooks": "true"` in `$HOME/.claude/settings.json` reports `ERROR`; `true` (a boolean) reports nothing.
13. Wire the guard by a relative path (`python3 .claude/hooks/gh-api-write-guard.py`), or inside `sh -c '...'`; it reports `UNMANAGED`, plus `EXTRA` saying it could not tell whether the guard is wired.
14. Copy `merge-guard.py` and its companions, then run with `HOME` set to a symlink to that directory; `merge-guard.py` is listed once.
15. Run `aec doctor` and `aec hooks verify --user` from a copy of only the `aec/` package; both say the repository was not found, without a traceback.

### Required MCP servers
1. In `~/.agents-environment-config/preferences.json` set `"settings": {"required_mcp_servers": ["my-server"]}`.
2. With `my-server` registered in none of Claude Code (`~/.claude.json`), Cursor (`~/.cursor/mcp.json`) or Codex (`~/.codex/config.toml`) that is installed, run `aec doctor`; it prints one error per client and exits 1.
3. Register `my-server` with a real `command` in each client; `aec doctor` passes. Point `command` at a missing file; it fails with "does not exist".
4. Set the value to a string (`"my-server"`) instead of a list; `aec doctor` reports that it must be a list and exits 1.
5. Remove the setting; `aec doctor` reports "None required" and passes.

### gh-api-write-guard hook (hand-wired)
1. With no `gh-api-write-guard.py` entry in `~/.claude/settings.json`, run `aec doctor`; the "gh-api-write-guard hook" section prints an info line and no issue.
2. Wire the hook by hand as in `docs/users/hand-installed-user-hooks.md`; `aec doctor` prints the version the script reports for `--version`.
3. Change the command to a quoted or multi-line form; `aec doctor` reports a form it cannot verify. Set `"disableAllHooks": true`; it reports an issue.
4. Create `~/.config/gh-api-write-guard/install.json` with a malformed value; `aec doctor` names the field, never the value.

## Hook scripts run without their exec bit (#67)

1. In a git repo, install a skill whose `hooks.json` targets `git` (e.g. `pre_commit`) and whose script is committed at `100644` (`git ls-files -s <script>`).
2. Verify the script's mode is unchanged after install (`git status` shows no mode change).
3. Open `.git/hooks/pre-commit`; the AEC block reads `if [ -f <rel> ]; then <shebang interpreter> <rel>; fi`.
4. Commit something; verify the hook runs (no `Permission denied`, no exit 126).
5. Repeat in a fresh `git worktree add` checkout after `aec install` there — the hook still runs.
6. Hand-edit the block back to the old shape `if [ -x <rel> ]; then <rel>; fi`; `aec hooks verify` reports STALE, `--repair` restores the interpreter form.

## Dormant-hook guard (global install of a hook-bearing skill)

1. Run `aec install skill <hooked-skill> --global` interactively.
2. Verify a bold/colored warning states the hooks stay dormant (global installs wire no hooks) and offers to bail.
3. Decline — verify nothing is installed.
4. Re-run with `--global --yes` (non-interactive) — verify it refuses without `--allow-dormant-hooks`.
5. Re-run with `--global --yes --allow-dormant-hooks` — verify it installs.
6. Install a **hookless** skill `--global` — verify no dormant warning appears.

## Scope-aware global uninstall

### Repo installs spared by default
1. Install a skill globally, then install the same skill into two repos (`aec install skill foo` inside each).
2. Run `aec uninstall skill foo --global` interactively.
3. Verify the aggregated prompt lists both repos with options: all / each / show where / only globally (default).
4. Choose **only globally** — verify the global copy is gone but both repo copies (dir + hooks + manifest entry) remain.

### Non-interactive selection
1. With the same setup, run `aec uninstall skill foo --global --yes` — verify default `--repos none`: repo copies spared.
2. Run `aec uninstall skill foo --global --yes --repos all` — verify all repo copies removed.
3. Verify `--repos <path1>,<path2>` removes only the named repos (unknown paths ignored).

## Org configs: git source and `aec update` refresh

Use a scratch git repo you can push to, holding `org/my-org.yaml` (unsigned).

### Enroll and refresh
1. `aec org enroll 'git+https://<host>/<repo>.git#main:org/my-org.yaml' --allow-unsigned`; `aec org status` shows the git source, the commit, and "never applied".
2. `aec update` with no upstream change: the org reports "up to date" and the exit code is 0.
3. Bump `config_version` upstream and push. `aec update` prints the diff, reports "pending review", and exits 14. `aec doctor` fails and names `aec org apply --org my-org`. `~/.aec/orgs/my-org.yaml` is unchanged.
4. `aec org apply --dry-run`: nothing changes and the review stays staged. `aec org apply --yes < /dev/null` (no terminal): the change is left untouched, nothing is applied and the exit code is 14. `aec org apply --yes --org my-org`: the new version is enrolled and the pending is cleared.
5. Push another change, `aec update`, then `aec org apply --decline <first 7 of commit>`: the pending is cleared and the old version kept.

### `aec org check`
1. Right after enroll (before apply), `aec org check` prints `aec-org-check: FAIL ... run aec org apply` and exits 14. After `aec org apply --yes` it prints `aec-org-check: PASS org=my-org ...` and exits 0.
2. Re-enroll a changed config with `--replace`: the check fails again until the next apply.
3. `aec org check --repo <path>` fails for an untracked repo and passes for a tracked one, including a linked worktree of it.
4. A corrupt `~/.aec/orgs/my-org.state.json` or malformed org YAML gives one `FAIL` line, not a traceback. The check changes no file.

### Trust change
1. Change `trust.mode` upstream to a signed mode and push. `aec update` reports `trust_change` and exits 14.
2. `aec org apply --decline 0000000` and `aec org trust-rotate my-org` both refuse (exit 10).
3. `aec org enroll --replace my-org <source> --yes` refuses (exit 10). Without `--yes`, confirm at the prompt: the pending is cleared.

### Remove
1. `aec org remove my-org --yes` deletes `~/.aec/orgs/my-org.d/`.

### Custom sources
Use a second scratch repo holding `.agent-rules/team/example-rule.md` (`name: example-rule`, `version: 1.0.0`), and add it to `my-org.yaml` under `sources.custom` with `id: team-rules`, `ref: main`, `contributes: ["rules"]`, plus an item `rules.example-rule` with `source: team-rules` and `stance: required`.
1. `aec org apply --yes` installs the rule. `~/.aec/orgs/my-org.d/sources/team-rules/` holds the clone. The manifest record for `example-rule` has `"source": "my-org/team-rules"`.
2. Bump the rule to `1.1.0` in the source repo and push. `aec update` reports "pending review" (exit 14) and the rule stays at `1.0.0`. `aec org apply --yes --org my-org` installs `1.1.0`.
3. Pin the source with `commit:` set to a SHA that does not exist. Run `aec update` (exit 14). Without a terminal, plain `aec org apply --yes` exits 14 and leaves the review staged. `aec org apply --yes --org my-org` names the source, says "Nothing was applied", and exits 13.

### Repos behind their org
1. Run `aec org apply --yes` inside two scratch repos. Each gets `.aec/org-applied.json`, and `git check-ignore .aec/org-applied.json` matches. A new `.aec/.gitignore` shows as untracked: commit it so clones ignore the marker too.
2. Push a new `config_version` and run `aec update`. `aec org status` lists both repos, and `aec org check --session-start` inside one says it is behind.
3. `aec org apply --yes --org my-org --repo-only` in the first repo: only the second is still behind. `aec org apply --yes --all-repos` clears both.
4. Enroll with `--delivery managed`: no marker is written and no repo is flagged. Re-enrolling an already applied org this way also removes its markers from the repos on this machine's list, tracked repos and the current repo. `aec org remove` does the same. Known limit: if `~/.aec/orgs/org-checkouts.json` is lost, an applied repo that is neither tracked nor current keeps its marker, which is read again if the org returns to self delivery. `aec install --org-config <source> --allow-unsigned --yes` inside a repo writes the marker too.

## Hook resource setup

1. In a fresh Git repository, run `aec install skill verification-writer`. Accept
   `docs/verification` and hooks; verify the directory, `.aec/directories.json`,
   and `PostToolUse` entries exist. Execute the installed scan command: it exits 0.
2. Repeat in another repository, choosing `quality docs/checks`. Verify the scan
   cache and gitignore entry use that path, with no `docs/verification` created.
3. Decline hooks in a third repository. Verify the selected directory exists but
   no item hooks are installed; reinstall and verify the decline is preserved.
4. Install `playwright-test-generator` and `api-verification-writer` into the custom
   directory repository. Verify they reuse its location. Edit a verification doc
   and verify the Playwright manifest updates. Run `aec hooks verify`: no drift.
5. In unattended mode without answers or defaults, verify setup fails with the
   missing prompt ID. With `-y`, verify defaults are applied; explicit answers
   still override `-y`. Paths outside the repository and file collisions fail.

6. Supply a different explicit directory answer when installing a second item that
   shares the same key (and when reinstalling the first). Verify installation
   fails with the saved path to reuse, the mapping and existing hook settings are
   unchanged, and the new directory is not created. Retry without the conflicting
   answer; verify both items use the saved location and their commands execute.
7. In the AEC catalog, upgrade a wired item to a version introducing a directory
   declaration. Run `aec upgrade --yes` unattended and verify its default
   directory is created and the new hook version is recorded without prompting.

8. Install the Playwright pipeline with hooks enabled, then reinstall with hook
   consent disabled and decline script copying. Verify managed pipeline blocks
   are removed from pre-commit/pre-push, unrelated user commands still execute,
   and pipeline resource files remain. Repeat with Husky and a custom hooksPath.

## Feedback (`aec feedback`, AEC self-capture)

1. Without the `feedback-loop` skill installed, run `aec feedback status`. Verify it exits 1
   and names `aec install skill feedback-loop`.
2. Install the skill. Run `aec feedback disable`, then `aec feedback`: verify `config` shows
   `enabled: False`. Run `aec feedback enable`.
3. Make an AEC command crash (for example, make `~/.aec` unreadable, then run `aec list`). Verify
   `aec feedback review aec:aec` shows one high entry naming the command and the error type,
   with no paths or argument values.
4. Run `aec feedback opt-out aec:aec` and repeat step 3. Verify no new entry is added.
5. With the entry due and `AEC_NO_UPDATE_CHECK` unset, run any command twice. Verify the
   "aec has feedback due" line prints after the first run only.

## Authority policy (`aec authority`)

1. `aec authority compile examples/authority/authority.example.yaml --out /tmp/authority.json`; exit 0, prints the path.
2. `aec authority check merge.main.prod --actor project_manager --policy /tmp/authority.json --gate adversarial_review=pass --gate review_gate_green=pass --gate ci_green=pass --gate head_matches=pass`; prints `agent`, the matched key `merge.main.*` and its source; exit 0. The legacy actor name traffic_cop also passes.
3. Same with `--actor author`; prints `human` and "actor 'author' is not listed"; exit 1.
4. Same as 2 with `--gate ci_green=fail`, then with the `ci_green` gate left out; each prints `human` naming `ci_green`; exit 1.
5. From an empty directory with `AEC_AUTHORITY_FILE` unset and no `~/.config/aec/authority.json`: step 2 without `--policy` prints the missing-file reason on stderr and `human`; exit 1. Set `AEC_AUTHORITY_FILE` to a missing path while `~/.config/aec/authority.json` exists: still `human` (no fallthrough).
6. Add a duplicate key to a copy of the example and compile it; exit 1 naming the key and line.
7. Step 2 with `--gate ci_green=pass` given twice: prints `human` and "given twice"; exit 1.
8. Step 2 prints only the four answer lines: no update notice, org warning or prompt.
9. Compile a copy of the example with `*.*.*` set to `agent`: exit 1 (a non-human catch-all would make a missing rule fail open).
10. With `AEC_AUTHORITY_FILE` set to a valid policy, run `check` with `--policy ""`; then unset the flag and set `AEC_AUTHORITY_FILE=""`. Both answer `human`, exit 1 (an empty selection never falls through).
11. Run `check a.b.c --policy /tmp/authority.json` with no `--actor`, then with a trailing bare `--gate`, then with an unknown option. Each prints `human` with a `bad arguments` or `--actor` reason and exits 1, never 2 (2 means veto).
12. Point `--policy` at a file over 4 MiB (`truncate -s 5M /tmp/big.json`). It answers `human` at once ("larger than"), exit 1.

## Whole-catalog Claude link cleanup (`aec install`, `aec doctor`, migrate script)

Use a throwaway `HOME` (for example `HOME=$(mktemp -d)`) so your real links are not touched.

### Exact target removed
1. Link `~/.claude/agents/agents-environment-config` to `~/.agent-tools/agents/agents-environment-config`, or to this checkout's `.claude/agents`.
2. Run `aec install`. The link is gone.

### Alias kept and reported, warning stays visible
1. Link `~/.claude/agents/agents-environment-config` to this checkout's `.claude/agents` through a symlinked parent directory (another spelling of the same path).
2. Run `aec install` in an interactive terminal. The link is still there, and the warning naming its path stays on screen after the cleanup section ends (the section does not collapse over it).
3. Run `aec doctor`. It lists the same link as an issue.

### Private catalog is not reported
1. Point `~/.agent-tools/agents/agents-environment-config` at a directory of your own, and link `~/.claude/agents/agents-environment-config` to that same directory.
2. Run `aec install` and `aec doctor`. The link stays in place. Both may mention it in an informational `Left alone:` line, but neither flags it as a whole-catalog issue or warning.

### Migrate script reruns
1. With an alias link as above, run `scripts/migrate-to-agent-tools.sh`. It prints `Left alone: Claude agents` and exits 0.
2. Run it again and answer `y` to the re-run prompt. It exits 0 and the alias is still there.

## Merged worktree and pre-sync backup pruning (`scripts/prune-merged-worktrees.sh`)

1. Squash-merge a PR and delete its branch. Keep one clean worktree detached at the PR head and idle past `PRUNE_IDLE_HOURS`. `DRY_RUN=1` lists it as `would` with `merged PR head`; with an uncommitted file it is kept.
2. With `backup/<n>-pre-sync` on origin and PR `<n>` merged, `DRY_RUN=1` lists `would   remote branch`. Change a file on the backup so that it differs from both the base and the PR head: it is kept as `unique work`, also when the same patch landed there. A rebased snapshot whose touched files are identical on the base is listed as `would`. A backup that committed a file and then deleted or reverted it is kept as `unique work`.
3. Put the backup branch name in `PRUNE_HOLD_FILE`: it is kept as `held`.
4. Add a worktree with a new branch (no commits of its own) on a commit that a merged PR reports as its head. `DRY_RUN=1` keeps it with `no commits of its own` until it is `PRUNE_IDLE_HOURS` old, also when `LOW_DISK_GB` is high enough to shorten the idle rules.
5. Add an idle worktree on `production` (or the repo's default branch) at a commit a merged PR reports as its head: it is kept as `long-lived branch`. In an idle detached worktree at a merged head, commit, then check the merged head out again: it is kept because no ref contains that commit.
6. In a clean worktree whose PR merged at its HEAD, keep an untracked `.aec/installed-hooks/<type>.<name>.json` written by a hook install, add an untracked `.gemini/settings.json` identical to the primary checkout's: `DRY_RUN=1` lists it as `would`. Change `settings.json`, or add `.gemini/notes.md` or any other untracked file: it is kept.
7. While one run is going, start a second with `DRY_RUN=1`: it prints one line naming the lock and exits 0.
8. `DRY_RUN=1 PRUNE_MIN_GRAPHQL=999999999` says the quota is low, lists no line starting with `would` and three spaces (that covers `would   <path>` for a worktree, `would   remote branch` and `would   branch`), still lists `would strip` for the `node_modules` of idle worktrees and exits 0. Without `PRUNE_MIN_GRAPHQL`, the same candidates do show those `would   ` lines.
9. Declared-done worktrees. Setup: a temp dir `$TMP` with `projects/my-repo` (a git repo on `main`), a branch `feat/done` with one commit, `git worktree add "$TMP/wt" feat/done`, and a `gh` stub first on `PATH` that answers `api rate_limit` with `5000 2000-01-01T00:00:00Z`, `repo view` with `main`, and prints nothing for `pr list` (there is no GitHub remote). Run every check with `PROJECTS_ROOT="$TMP/projects" LOW_DISK_GB=0 XDG_STATE_HOME="$TMP/state" DRY_RUN=1`. Save `git format-patch --stdout main..feat/done > "$TMP/p.patch"` and write `printf 'feat/done\thttps://example.com/pr/1\t%s\n' "$TMP/p.patch" > "$TMP/declared"`. The proof is the content, so a plain `git diff main..feat/done` is accepted as the patch too; it keeps no history. Expected lines (temp paths shortened):
   - `PRUNE_DECLARED_FILE="$TMP/declared"` with the default 24 hour idle threshold, on a fresh worktree: `keep    TMP/wt  (feat/done: declared done but idle only 0h (threshold 24h))`. With `PRUNE_IDLE_HOURS=0`: `would   TMP/wt  (feat/done, declared done (https://example.com/pr/1), 0M)`. The remaining checks use `PRUNE_IDLE_HOURS=0`.
   - Empty the patch: `declared done but the patch file TMP/p.patch is empty`. Delete it: `declared done but the patch file TMP/p.patch is missing or unreadable`.
   - Regenerate the patch, commit once more in the worktree and do not regenerate: `declared done but HEAD <12 hex> is neither on the live tip of origin/main nor rebuilt by the saved patch (unpushed commits beyond the patch, or a partial or foreign patch?)`.
   - An untracked file in the worktree (`echo scratch > "$TMP/wt/scratch.txt"`): `uncommitted changes or untracked files (or git status failed)` (no `declared done but`). Then delete it (`rm "$TMP/wt/scratch.txt"`), or every later check prints this line instead of its own.
   - Copy the patch to `$TMP/wt/in.patch`, add `*.patch` to `$TMP/projects/my-repo/.git/info/exclude` (so the tree stays clean) and declare that path: `declared done but the patch file is inside the worktree TMP/wt: removing it would delete the only saved copy`. The same holds for another letter case of the path on a case-insensitive volume and for the `/System/Volumes/Data` spelling.
   - Make the stub print `7` for `pr list`: `declared done but the branch has PR #7 (any state): only the normal merged or pushed proof applies`.
   - Without `PRUNE_DECLARED_FILE`: `no merged PR and HEAD is not the tip of a live remote branch`. `PRUNE_DECLARED_FILE=/nonexistent` exits 2 printing `declarations file /nonexistent is missing or unreadable: removing and stripping nothing`.

## Test-run memory guard (`scripts/resource-watch.py --test-guard`)

Use a temporary `RESOURCE_WATCH_DIR` and never point it at the real log folder. The budget applies to every test run on the machine, so the live guard only ever runs here with `RESOURCE_WATCH_DRY_RUN=1`; the stop step signals the fake's own pid and nothing else.

1. Make `"$TMP/Project With Spaces/node_modules/.bin/vitest"` containing `setTimeout(()=>{},60000)` and start it with `node ... &`. Right away, save its pid and start time: `FAKE=$!; FAKE_START="$(LC_ALL=C ps -o lstart= -p "$FAKE" | xargs)"`. Also start `node -pe 'vitest = 0; setTimeout(()=>{},60000)'` and a long-running `node server.js --runner node_modules/jest/bin/jest.js`.
2. Run `RESOURCE_WATCH_DRY_RUN=1 RESOURCE_WATCH_TEST_BUDGET_MB=1 python3 scripts/resource-watch.py --test-guard`. It prints a `DRY-RUN would:` line for the fake vitest, names its folder, exits 0, writes no files and lists neither of the other two processes. (A line for any other run is a real test run on this machine; leave it alone.)
3. Stop only the fake, by its pid, through the guard's own stop code: `python3 -c 'import importlib.util as u,sys; s=u.spec_from_file_location("rw","scripts/resource-watch.py"); rw=u.module_from_spec(s); s.loader.exec_module(rw); print(rw.stop_pids({int(sys.argv[1]): sys.argv[2]}))' "$FAKE" "$FAKE_START"` prints `True` and the fake is gone. It uses the start time saved at launch, so if the fake already exited and its pid went to another process, nothing is signalled. The other two keep running.
4. `python3 -m pytest tests/test_resource_watch_test_guard.py tests/test_resource_watch.py` passes; it covers the notification, the `test-guard-events/` file and the memory watch merging it into `events.jsonl` once.
5. With no test run going, the guard exits 0 without running `top`. `RESOURCE_WATCH_TEST_BUDGET_MB=abc` exits 1 and names the variable.

## Guardian pings and the sandboxd stall alert (`scripts/resource-watch.py`)

Use a temporary `RESOURCE_WATCH_DIR` and a guardian command that only writes to a file: `export RESOURCE_WATCH_DIR="$TMP/rw" RESOURCE_WATCH_GUARDIAN_CMD="cat >> $TMP/pings.txt"`. Never point it at a real thread while testing.

1. Run `python3 scripts/resource-watch.py` on a machine with no alert, then `RESOURCE_WATCH_GUARDIAN_CMD='exit 1'` with a spooled ping present (`python3 -c 'import importlib.util as u; s=u.spec_from_file_location("rw","scripts/resource-watch.py"); rw=u.module_from_spec(s); s.loader.exec_module(rw); rw.queue_guardian("qa","QA","test")'` with the exports above). The run exits 1 and `$RESOURCE_WATCH_DIR/guardian-spool/` still holds the ping.
2. Run again with the working command from the setup line: it exits 0, `$TMP/pings.txt` gains one `MACHINE ALERT ... QA: test` block, the spool is empty and `guardian-pings.jsonl` has a `qa` row.
3. Spool the same key again and run: nothing new in `pings.txt` (within 30 min), and the spool is empty.
4. `RESOURCE_WATCH_DRY_RUN=1` spools nothing and runs no guardian command.
5. The `--test-guard` run only writes to `guardian-spool/`; it never runs the guardian command (covered by `test_the_guard_spools_guardian_pings_and_never_sends_them`).
6. sandboxd: `pytest tests/test_resource_watch.py -k sandboxd` passes: 2.5 GB is reported as `macOS permission stall`, and 3 MB is quiet. On a live machine, `top -l 1 -o mem -stats pid,mem,command | grep -w sandboxd` shows the memory footprint (MEM column) the watch compares with its 150 MB ceiling; `ps` RSS is a different number.
