# Installing a user-scope hook by hand

AEC does not yet install hooks into your user-level `~/.claude/settings.json`; it installs them per repo (see [Lint hooks](lint-hooks.md)). Until user-scope hooks ship (tracked in [`plans/2026-12-07-hook-install-crash-recovery.md`](../../plans/2026-12-07-hook-install-crash-recovery.md)), a hook that must fire outside any repo is installed by hand. This page is that interim. It ends when user-scope hooks ship.

AEC does not repair a hook installed this way. It can report drift from the guards it ships (see [Check for drift](#check-for-drift)), and `aec doctor` also checks one hook's wiring by name (see below). Repeat the steps on every machine, and keep the script in a repository you control so a new machine does not lose it.

## Steps

1. Put the script in `~/.claude/hooks/`, for example `~/.claude/hooks/my-hook.py`, and make it executable.
2. Register it in `~/.claude/settings.json` under the event it should run on. Add to an existing `hooks` object instead of replacing it:

   ```json
   {
     "hooks": {
       "SessionStart": [
         {
           "hooks": [
             {
               "type": "command",
               "command": "python3 \"$HOME/.claude/hooks/my-hook.py\"",
               "timeout": 10
             }
           ]
         }
       ]
     }
   }
   ```

3. Start a new Claude Code session. A hook that errors or times out is reported in the session; one that stays silent by design should write to a log file you can read.

## Verify

- `python3 -c "import json,pathlib; json.loads(pathlib.Path.home().joinpath('.claude/settings.json').read_text())"` exits 0 (the file is still valid JSON).
- Run the script once by hand and check it exits 0.
- Open a new session and confirm the effect the hook is meant to have.

## Check for drift

`aec hooks verify --user` reads `~/.claude/settings.json`, `~/.claude/settings.local.json`, `~/.gemini/settings.json` and `~/.cursor/hooks.json`, lists the script files their hooks run with SHA-256 and version, and compares the hook scripts AEC ships in its skills (`destructive-guard.py`, `gh-api-write-guard.py`, `merge-guard.py`, `pr-guard.py`, `railway-backup-guard.py`, and the files they cannot work without) by file name. Copy those companion files too: a guard installed alone reports each one `MISSING`. They are looked for beside the guard, or beside the link target for a symlinked `merge-guard.py`. A relative path in `~/.cursor/hooks.json` is resolved against `~/.cursor/`, where Cursor runs user hooks; a relative path in Claude or Gemini settings depends on the project and is not followed: it is listed as `UNMANAGED`, and a shipped guard it may point at in the agent's hooks directory also shows as `EXTRA`. Wire it with `~/` to have it compared. Claude Code reads `~/.claude/settings.local.json` only in sessions started in the home directory, and hooks found there say so. A guard installed under another name is listed as `UNMANAGED` and not compared.

| Status | Meaning | Drift |
|---|---|---|
| `OK` | Same content as the shipped guard (line endings ignored) | no |
| `UNMANAGED` | Your own script, or an inline command | no |
| `MISSING` | Settings run a script that is not there, or a guard lacks the second file it ships with | yes |
| `OUTDATED` | Differs, and its version is lower than the shipped one | yes |
| `MODIFIED` | Differs any other way, including a copy with no version marker | yes |
| `EXTRA` | A shipped guard is in an agent's hooks directory but no settings run it, or a command names it in a form the check cannot read (the finding says which) | yes |
| `ERROR` | A settings file, command or script could not be read, `disableAllHooks` turns wired Claude hooks off or is not a boolean (wired or not), or a shipped file is missing from AEC's own catalog | yes |

It exits 1 on any drift and changes nothing; there is no repair option. To fix a finding, compare your file with the shipped source it prints, then copy it over yourself. `aec doctor` reports the same drift. Command text is never printed.

Not covered: managed (administrator) settings, a relocated config directory such as `CLAUDE_CONFIG_DIR`, scripts run from inside a quoted `sh -c` string, and unquoted Windows backslash paths.

## Check a hand-wired hook with `aec doctor`

`aec doctor` has a "gh-api-write-guard hook" section for the hook of that name (from the skills repo). It is opt-in: with no entry naming the hook in `~/.claude/settings.json`, doctor only prints an info line.

Doctor treats an entry as the guard's wiring only when it is a `command` hook under a `Bash` matcher and the command is the script alone or an interpreter plus the script, with the script named `gh-api-write-guard.py`. A leading `~/` or `$HOME` is the home directory. For example:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [{ "type": "command", "command": "python3 $HOME/.claude/hooks/gh-api-write-guard.py", "timeout": 10 }]
      }
    ]
  }
}
```

Doctor runs that command with `--version` (no shell, 10 second limit) and prints the version it reports. A command that cannot run, times out, exits nonzero or prints anything but a `major.minor.patch` version is an issue. Doctor never prints the command line or the hook's output. A manifest or a skill directory is not evidence, because the version that counts is the one the hand-wired executable reports.

Doctor also reads `~/.config/gh-api-write-guard/install.json`. No file means the one allowed ruleset create is off (not an issue). A file that is not a regular file, cannot be read, or has a missing or malformed `doppler_project`, `doppler_config`, `owner`, `ask_repository` (an `owner/repo` pair) or `authority_key` (a string) is an issue; doctor names the fields, never their values. The home directory comes from the user database, as the guard resolves it, not from `$HOME`.

If your home directory path holds anything but letters, digits, `_`, `.`, `/` and `-` (a space, for example), Bash splits an unquoted `$HOME`, so doctor reports `$HOME` commands as unverifiable; use `~/` or an absolute path instead.

The hook entry may carry only `type`, `command` and `timeout`; any other option (such as `async`, which stops the hook from blocking) is reported as unverifiable. An interpreter other than an absolute path must be `python` or `python3`, and doctor reports it as unverifiable when `PATH` has an empty or relative entry.

The script path must be absolute (or start with `~/` or `$HOME/`), because a user-wide hook runs from any directory; a relative script path is reported as unverifiable.

Doctor reads the whole command as one string with single spaces only; a newline, tab, quote or any other shell syntax is reported as a form it cannot verify. If the user settings set `"disableAllHooks": true`, doctor reports an issue, because Claude Code then runs no hook. Claude Code also validates the settings file as a whole and loads no hooks from a file with an invalid part, so doctor reports an issue when any hook setting has a shape Claude Code rejects (a non-string matcher, a `timeout` that is not a finite number above zero, a non-boolean `disableAllHooks`), even when the guard's own entry is fine. This shape check covers hook settings only and is best-effort, not Claude Code's own validator (a bad value in any other setting, such as a quoted boolean, also makes Claude Code reject the file; doctor prints a reminder and does not check those): for the authoritative answer run `claude doctor` for settings errors and `/hooks` inside a session to list the hooks that actually loaded.

What doctor does not do: it does not run the one allowed create, does not check the install file's owner or permissions (the guard itself refuses an untrusted file), and does not prove that no other hook or setting overrides the guard. Those stay with the rollout checklist in the skill.

## Remove

Delete the hook's entry from `~/.claude/settings.json`, then delete the script.

## Why not a repo hook

A repo-level hook (`.claude/settings.json` in a project) only fires inside that project. A hook that has to run in every session, such as one that trims another plugin's hooks, needs the user-level file.
