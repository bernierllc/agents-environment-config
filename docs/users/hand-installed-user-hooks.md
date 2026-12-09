# Installing a user-scope hook by hand

AEC does not yet install hooks into your user-level `~/.claude/settings.json`; it installs them per repo (see [Lint hooks](lint-hooks.md)). Until user-scope hooks ship (tracked in [`plans/2026-12-07-hook-install-crash-recovery.md`](../../plans/2026-12-07-hook-install-crash-recovery.md)), a hook that must fire outside any repo is installed by hand. This page is that interim. It ends when user-scope hooks ship.

AEC does not track, verify or repair a hook installed this way. Repeat the steps on every machine, and keep the script in a repository you control so a new machine does not lose it.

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

## Remove

Delete the hook's entry from `~/.claude/settings.json`, then delete the script.

## Why not a repo hook

A repo-level hook (`.claude/settings.json` in a project) only fires inside that project. A hook that has to run in every session, such as one that trims another plugin's hooks, needs the user-level file.
