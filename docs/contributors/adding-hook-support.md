# Adding Hook Support

This guide explains how to add new languages or agent hook support to the AEC lint hooks feature.

## Adding a New Language

Edit `aec/lib/hooks.py` and add an entry to `LANGUAGE_HOOKS`:

```python
LANGUAGE_HOOKS = {
    # ...existing languages...
    "elixir": {
        "display_name": "Elixir",
        "detect_files": ["mix.exs"],
        "command": "mix compile --warnings-as-errors 2>&1 | head -20",
    },
}
```

**Fields:**
- `display_name`: Human-readable name shown in prompts
- `detect_files`: List of files to check for in the project root. If any exist, the language is detected.
- `command`: Shell command to run after file edits. Should be piped through `| head -20` to limit output.

Then add tests to `tests/test_hooks.py`:

```python
def test_detects_elixir(self, temp_dir):
    (temp_dir / "mix.exs").write_text("")
    from aec.lib.hooks import detect_languages
    assert "elixir" in detect_languages(temp_dir)
```

## Adding Hook Support for a New Agent

Two things are needed:

### 1. Add to `AGENT_HOOK_CONFIGS` in `aec/lib/hooks.py`

```python
AGENT_HOOK_CONFIGS = {
    # ...existing agents...
    "new-agent": {
        "config_path": ".new-agent/hooks.json",
        "config_format": "json",
        "template": lambda commands: {
            "hooks": {
                "afterEdit": [
                    {"command": cmd} for cmd in commands
                ],
            },
        },
    },
}
```

**Fields:**
- `config_path`: Relative path from project root to the agent's hook config file
- `config_format`: Currently only `"json"` is supported
- `template`: A callable that takes a list of command strings and returns the complete config dict

### 2. Add `supports_hooks: true` to `agents.json`

```json
"new-agent": {
    "display_name": "New Agent",
    ...
    "supports_hooks": true
}
```

Then run `python3 scripts/generate-agent-config.py` to regenerate the shell config.

### Testing

Add tests to `tests/test_hooks.py`:

```python
def test_new_agent_config(self):
    from aec.lib.hooks import generate_hook_config
    result = generate_hook_config("new-agent", ["my-lint-cmd"])
    assert "hooks" in result
```

## Related Guides

- [Adding a Git Provider](adding-git-provider-support.md) — add GitLab, Bitbucket, or other providers to the git essentials checklist
- [Adding a Test Framework](adding-test-framework-support.md) — add new test framework detection

## Declaring directories for item hooks

In an item's `hooks.json`, declare resources that installation should create:

```json
{
  "version": "1.0.0",
  "directories": {"reports": "docs/reports"},
  "hooks": [{
    "id": "check-reports",
    "event": "on_file_edit",
    "command": "test -d {directory:reports}",
    "description": "Check the reports directory",
    "when": {"repo_has": ["docs/reports"]}
  }]
}
```

AEC asks for each resource location and whether to install the item's hooks. It
creates declared directories even when hooks are declined. Defaults must be
repository-relative paths; answers cannot escape the repository or replace a
file. Directory keys are shared across items: related skills should use the same
key, such as `verification`, rather than creating separate competing locations.

Locations are saved in `.aec/directories.json`; include this file in the project
so teammates and scripts use the same paths. Hook consent is saved in the item's
installation state. Reinstall, upgrade, and repair retain both choices. Explicit
answers can change hook consent. Saved directory locations are stable: a
conflicting answer fails before any resource/config write. Reuse the saved path
or omit the directory answer; individual installs cannot migrate all existing
hooks and runtime readers to a new location.

`{directory:reports}` in a generic hook command renders as a shell-quoted path.
Place it outside shell quotes; concatenate quoted fragments if needed. Matching
`when` paths are remapped to the selected location. Scripts that open the resource
must also read `.aec/directories.json` (defaulting only when the setting is absent).
Raw per-agent overrides do not support placeholders.

`when` remains detection, not a list of paths to manufacture. Do not declare source
folders such as `src/app` as resources. Unmet conditions are reported visibly.

## Declaring a user-scope hook

A hook that must run in every session of a user, not in one repo, sets
`"scope": "user"` at the top of the item's `hooks.json`. `aec install skill <name> -g`
(or an org item that names the skill) wires it into `~/.claude/settings.json`, and into
`~/.gemini/settings.json` and `~/.cursor/hooks.json` only when that agent's directory
already exists; aec never creates an agent's directory in a home. `aec uninstall skill
<name> -g` removes it, and `aec hooks verify [--repair]` checks it.

```json
{
  "version": "1.0.0",
  "scope": "user",
  "hooks": [{
    "id": "trim-plugin-hook",
    "event": "session_start",
    "command": "aec run-script my-skill trim.py",
    "description": "Trim a plugin's SessionStart hook from the per-user plugin cache"
  }]
}
```

A user-scope manifest may not use `when`, `directories` or git hooks, because all three
are relative to a repository; validation rejects them. The command is rendered as an
absolute script path guarded by `if [ -f ... ]`, so a missing script leaves the hook
dormant instead of failing. A repo-scope install of a user-scope skill wires nothing and
says to use `-g`.

Every settings entry aec writes ends each command with a shell comment, `# aec:<type>.<key>`
(Claude, Gemini and Cursor all run hooks through `<shell> -c`, so it is inert). Uninstall, verify
and repair find an item's entries by that marker, not by state, so a write that fails part-way is
finished by re-running the same command, or `aec hooks verify --repair`, and an interrupted install
can always be removed. Two items that declare an identical hook each get their own entry, so the hook
runs once per item. A user-scope settings file that is a symlink (dotfiles) is followed and keeps its
link; repo-scope installs refuse any symlinked settings file or agent directory. A user-scope install
also refuses, writing nothing, when two agents' settings resolve to one file or when a settings
link points into a directory that no longer exists. If a settings link was retargeted after the
install, install, uninstall and verify all refuse, naming the file the hooks were written to and where
the link points now; point it back, then re-run.

Prompt hooks (no `command`) and exec-form hooks (`args`) are not supported for Claude, Gemini or
Cursor, at user or repo scope: they cannot carry the ownership marker, so validation fails with an
error naming the skill, the hook and the reason. Use a shell `command`. A command that ends in a
backslash, an empty `hooks` group and a non-object entry in `hooks` are refused the same way. If an
install was interrupted, **re-run the same install**: `aec hooks verify` reports it STALE, never OK,
until then (also when another hook of the item reads MISSING), and `--repair` does the same re-run. For
a symlinked settings file whose earlier target aec never recorded, aec refuses and tells you how to
clean up by hand. A command counts as aec's only when the marker is a real shell comment: after an
escaped space (`foo\ # aec:...`) the `#` is argument text, so uninstall leaves that hand-written hook.
Support for prompt and exec-form hooks is tracked as step 6 of `plans/2026-12-06-user-scope-hooks.md`.

Known limitation: this holds while the environment is unchanged between the interruption and the
re-run. An interrupted reinstall followed by a retargeted settings link, a smaller agent list, or a
lost state file is not recovered automatically; it is tracked in
`plans/2026-12-07-hook-install-crash-recovery.md`.
