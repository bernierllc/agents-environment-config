"""Hook installation orchestrator.

Pure merge helpers live here alongside the `install_item_hooks` /
`remove_item_hooks` entrypoints. The helpers operate on plain dicts with no
I/O so they can be tested in isolation — this file grows across Tasks 9a-9g.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path
from typing import Dict, List, Sequence

from ..atomic_write import atomic_write_json
from ..confine import escapes
from ..console import Console
from . import git_blocks, state as hook_state
from .fingerprint import fingerprint_hook
from .git_hooks_path import HUSKY_V8_BOOTSTRAP, resolve_hooks_dir
from .predicates import evaluate_when
from .schema import HooksFile, load_hooks_file
from .translator import translate_to_agent
from .validator import validate_hooks_file


_RUN_SCRIPT_PREFIX = "aec run-script"

# Per-agent config directory a hook write lands under. Cursor/Claude/Gemini all
# expect a *directory* here; a stray file at the same path (e.g. a hand-written
# `.cursor` JSON, which Cursor itself never reads — it uses a `.cursor/` dir)
# makes mkdir(exist_ok=True) raise [Errno 17]. We skip that agent rather than
# crash or clobber the user's file. `aec doctor` surfaces the same conflict.
_AGENT_CONFIG_DIR = {"claude": ".claude", "gemini": ".gemini", "cursor": ".cursor"}


def config_dir_blocked(repo_root: Path, agent: str) -> Path | None:
    """Return the conflicting path if `agent`'s config dir is occupied by a
    non-directory (a file where a directory is expected), else None."""
    rel = _AGENT_CONFIG_DIR.get(agent)
    if rel is None:
        return None
    path = repo_root / rel
    return path if path.exists() and not path.is_dir() else None


def _is_repo_local(script_path: Path, repo_root: Path) -> bool:
    """True if `script_path` lives inside `repo_root`."""
    try:
        script_path.relative_to(repo_root)
    except ValueError:
        return False
    return True


# How a resolved script path is written into each agent's config. Claude Code
# exports $CLAUDE_PROJECT_DIR, so a repo-local script can be addressed
# portably — the same settings.json then works in a clone, a worktree, or on a
# teammate's machine. Git hooks run with cwd at the repo root, so a plain
# relative path is enough there. Gemini CLI documents $GEMINI_PROJECT_DIR (its
# own hook example is `$GEMINI_PROJECT_DIR/.gemini/hooks/x.sh`). Cursor documents
# that project hooks run from the project root, with paths relative to it
# (`.cursor/hooks/x.sh`, not `./hooks/x.sh`). So neither needs an absolute path.
# ponytail: per-agent rendering, not a plugin registry — add one when a fourth
# agent needs a third rendering.
# The rendering claude gets. Also the marker drift detection keys on: a command
# STARTING with this is a resolved repo-local script path, not just any hook that
# happens to mention the variable.
CLAUDE_PROJECT_DIR_PREFIX = '"$CLAUDE_PROJECT_DIR"/'
# Gemini CLI runs the command with `bash -c` and rewrites `$GEMINI_PROJECT_DIR`
# (and the `$CLAUDE_PROJECT_DIR` alias) textually, in place, with a shell-quoted
# copy of the project path (hookRunner.ts `expandCommand`; also exported as an
# env var). The variable must therefore stay UNQUOTED: inside double quotes the
# inserted backslashes would be literal and a path with a space would break.
GEMINI_PROJECT_DIR_PREFIX = "$GEMINI_PROJECT_DIR/"
# Gemini's expandCommand rewrites five names (hookRunner.ts): the project dir and
# its CLAUDE alias, GEMINI_CWD, GEMINI_PLANS_DIR and GEMINI_SESSION_ID. Only the
# unbraced `$NAME` form is rewritten (no word boundary, so `$GEMINI_CWDX` too);
# the bare name and `${NAME}` are ordinary strings the shell expands itself.
GEMINI_SUBSTITUTED_RE = re.compile(
    r"\$(?:GEMINI_PROJECT_DIR|CLAUDE_PROJECT_DIR|GEMINI_CWD|GEMINI_PLANS_DIR|GEMINI_SESSION_ID)")


def _relative_or_self(path: Path, root: Path) -> Path:
    try:
        return path.relative_to(root)
    except ValueError:
        return path


def _reject_gemini_substituted(hook_id: str, literals: List[str]) -> None:
    """Refuse literals Gemini would rewrite before bash runs the command.

    Gemini substitutes `$GEMINI_PROJECT_DIR` textually anywhere in the string,
    quoted or not, so every literal we emit (script name, item-directory path
    components, interpreter tokens, arguments, notice text) must be free of it.
    The project-directory references the renderer itself emits are not in
    `literals`, so they are unaffected.
    """
    for token in literals:
        if GEMINI_SUBSTITUTED_RE.search(token):
            raise ValueError(
                f"hook {hook_id!r}: {token!r} contains a variable "
                "Gemini CLI substitutes in hook commands; rename it"
            )


# Shell that prints the main checkout's root: the parent of the git common dir,
# which is the same directory in the primary checkout and in every linked
# worktree. Falls back to $CLAUDE_PROJECT_DIR when git can't answer (not a repo,
# bare layout), so the fallback lookup simply misses and the hook reports OFF.
# `cd`+`pwd` rather than `--path-format=absolute`, which needs git >= 2.31.
MAIN_CHECKOUT_ASSIGN = (
    'r=$(cd "$CLAUDE_PROJECT_DIR" 2>/dev/null && cd "$(git rev-parse --git-common-dir 2>/dev/null)/.." 2>/dev/null '
    '&& pwd || printf %s "$CLAUDE_PROJECT_DIR")'
)
MAIN_CHECKOUT_PREFIX = '"$r"/'
# Same lookup for Gemini, with $GEMINI_PROJECT_DIR left unquoted (see above).
GEMINI_MAIN_CHECKOUT_ASSIGN = (
    'r=$(cd $GEMINI_PROJECT_DIR 2>/dev/null && cd "$(git rev-parse --git-common-dir 2>/dev/null)/.." 2>/dev/null '
    '&& pwd || printf %s $GEMINI_PROJECT_DIR)'
)
_MAIN_CHECKOUT_ASSIGN = {"claude": MAIN_CHECKOUT_ASSIGN, "gemini": GEMINI_MAIN_CHECKOUT_ASSIGN}


def _render_script_path(script_path: Path, repo_root: Path, agent: str) -> str:
    """Render `script_path` the way `agent` should see it."""
    try:
        rel = script_path.relative_to(repo_root)
    except ValueError:
        # Global install (or otherwise outside the repo): absolute is the only
        # thing that resolves.
        return shlex.quote(str(script_path))
    if agent == "claude":
        return CLAUDE_PROJECT_DIR_PREFIX + shlex.quote(str(rel))
    if agent == "gemini":
        return GEMINI_PROJECT_DIR_PREFIX + shlex.quote(str(rel))
    # git and cursor both run from the repo / project root.
    return shlex.quote(str(rel))


# Skill/agent/rule sources are frequently untracked (a repo may gitignore
# `.claude/`, or simply never have committed the installed skill), while
# settings.json IS tracked. A clone then wires a hook to a file that isn't
# there and every matching edit fails with 127. Guarding on the interpreter's
# own terms keeps the hook dormant instead of broken.
#
# `if ...; then ...; fi` rather than `[ -f P ] && P`: the latter exits 1 when
# the file is absent, which Claude Code reports as a failed hook.
#
# `-f`, not `-x`: the command names its interpreter (`interpreter_for`), so the
# exec bit is irrelevant. Git tracks +x itself, so a script committed at 0644
# lands non-executable in every clone; a `-x` guard kept those hooks silently
# dormant everywhere but the installing machine.
GUARD_PREFIX = "if [ -f "

# Agents whose command string is evaluated by a POSIX shell. claude runs hooks
# through `sh -c`; git hooks ARE shell scripts; Gemini CLI spawns the command
# with `bash -c` (hookRunner.ts, google-gemini/gemini-cli main, 2026-11-28).
# Cursor's docs don't say how the command string is spawned, so it stays
# unguarded: a missing script there fails the hook instead of going dormant.
_SHELL_GUARD_AGENTS = frozenset({"claude", "git", "gemini"})


def guard_script_command(rendered_path: str, command: str, missing: str = "") -> str:
    """Wrap `command` so it only runs when `rendered_path` exists.

    `missing`, when given, runs instead of the script when it's absent.
    """
    orelse = f"; else {missing}" if missing else ""
    return f"{GUARD_PREFIX}{rendered_path} ]; then {command}{orelse}; fi"


def missing_script_notice(agent: str, item_ref: str, hook_id: str,
                          user_scope: bool = False) -> str:
    """Shell command that warns a blocking hook is off because its item is absent.

    A guard that silently isn't there is worse than one that's loud about it:
    the checkout looks protected. Claude shows `systemMessage` to the user
    without blocking the tool call; a git hook's stderr reaches the terminal.
    """
    item_type, _, name = item_ref.partition(":")
    text = (
        f"aec: blocking hook {hook_id} is OFF in this checkout: {item_ref} is not "
        f"installed. Run: aec install {item_type} {name}{' -g' if user_scope else ''}"
    )
    if agent == "claude":
        return "printf '%s\\n' " + shlex.quote(json.dumps({"systemMessage": text}))
    return "echo " + shlex.quote(text) + " >&2"


def is_guarded(command: str) -> bool:
    """True if `command` already carries the missing-script guard."""
    return command.startswith(GUARD_PREFIX)


def interpreter_for(script_path: Path) -> List[str]:
    """argv prefix that runs `script_path` without relying on its exec bit.

    The shebang's interpreter plus its optional argument kept as ONE word, the
    way the kernel passes it (`#!/usr/bin/env -S FOO="a b" sh` must reach env
    intact); `sh` when there is none, which is what a POSIX shell does with a
    shebang-less file.
    """
    # ponytail: assumes a text script; a compiled binary under scripts/ would
    # need to be exec'd directly — detect magic bytes if one ever ships.
    try:
        with script_path.open("rb") as f:
            first = f.readline(512)
    except OSError:
        return ["sh"]
    if first.startswith(b"#!"):
        return first[2:].decode("utf-8", errors="replace").strip().split(None, 1) or ["sh"]
    return ["sh"]


def _resolve_script_commands(
    hf, item_dir: Path, repo_root: Path, agent: str, item_ref: str,
    user_scope: bool = False,
) -> Dict[str, str]:
    """Rewrite `aec run-script <item> <script> [args...]` to a real path.

    Looks for `<item_dir>/scripts/<script>`. Raises FileNotFoundError if the
    referenced script does not exist. The rendering is agent-specific — see
    `_render_script_path`. A user-scope hook has no project directory to be
    relative to: it gets the absolute path and a plain existence guard.
    """
    resolved: Dict[str, str] = {}
    for h in hf.hooks:
        cmd = h.command
        if cmd.startswith(_RUN_SCRIPT_PREFIX):
            parts = shlex.split(cmd)
            if len(parts) >= 4 and parts[:2] == ["aec", "run-script"]:
                script_name = parts[3]
                extra = parts[4:]
                # The run-script CLI consumes its own option separator.
                if extra[:1] == ["--"]:
                    extra = extra[1:]
                script_path = item_dir / "scripts" / script_name
                if not script_path.exists():
                    raise FileNotFoundError(
                        f"hook {h.id!r}: script not found: {script_path}"
                    )
                if agent == "gemini":
                    _reject_gemini_substituted(
                        h.id,
                        [script_name, *extra, *interpreter_for(script_path), item_ref, h.id,
                         str(script_path) if user_scope
                         else str(_relative_or_self(script_path, repo_root))],
                    )
                # Run through the interpreter rather than exec'ing the path: git
                # tracks +x itself, so a chmod here is an unstaged mode change
                # that every clone, worktree and CI checkout lacks.
                rendered = (shlex.quote(str(script_path)) if user_scope
                            else _render_script_path(script_path, repo_root, agent))
                interp = [shlex.quote(p) for p in interpreter_for(script_path)]
                extra_q = [shlex.quote(p) for p in extra]
                cmd = " ".join(interp + [rendered] + extra_q)
                if agent in _SHELL_GUARD_AGENTS and (
                    user_scope or _is_repo_local(script_path, repo_root)
                ):
                    notice = (missing_script_notice(agent, item_ref, h.id, user_scope)
                              if h.blocking else "")
                    if agent in _MAIN_CHECKOUT_ASSIGN and not user_scope:
                        # Installed skills are often gitignored, so a linked
                        # worktree has none: fall back to the main checkout's
                        # copy before declaring the hook off.
                        main_path = MAIN_CHECKOUT_PREFIX + shlex.quote(
                            str(script_path.relative_to(repo_root)))
                        main_cmd = " ".join(interp + [main_path] + extra_q)
                        notice = (f"{_MAIN_CHECKOUT_ASSIGN[agent]}; "
                                  + guard_script_command(main_path, main_cmd, notice))
                    cmd = guard_script_command(rendered, cmd, notice)
        resolved[h.id] = cmd
    return resolved


def _merge_claude_entries(config: dict, entries: List[dict]) -> dict:
    settings = dict(config) if config else {}
    hooks = settings.setdefault("hooks", {})
    for entry in entries:
        arr = hooks.setdefault(entry["event_key"], [])
        new_payload = entry["payload"]
        fp_new = fingerprint_hook(new_payload)
        if any(fingerprint_hook(existing) == fp_new for existing in arr):
            continue
        arr.append(new_payload)
    return settings


def _merge_gemini_entries(config: dict, entries: List[dict]) -> dict:
    settings = dict(config) if config else {}
    hooks = settings.setdefault("hooks", {})
    for entry in entries:
        arr = hooks.setdefault(entry["event_key"], [])
        new_payload = entry["payload"]
        fp_new = fingerprint_hook(new_payload)
        if any(fingerprint_hook(existing) == fp_new for existing in arr):
            continue
        arr.append(new_payload)
    return settings


def _merge_cursor_entries(config: dict, entries: List[dict]) -> dict:
    cfg = dict(config) if config else {}
    hooks = cfg.setdefault("hooks", {})
    for entry in entries:
        arr = hooks.setdefault(entry["event_key"], [])
        fp_new = fingerprint_hook(entry["payload"])
        if any(fingerprint_hook(existing) == fp_new for existing in arr):
            continue
        arr.append(entry["payload"])
    return cfg


def _remove_from_claude(config: dict, event_key: str, fingerprint: str) -> dict:
    """Drop one entry; an emptied event list stays (see `_prune_created_events`)."""
    settings = dict(config) if config else {}
    hooks = settings.get("hooks", {})
    if event_key in hooks:
        hooks[event_key] = [e for e in hooks[event_key] if fingerprint_hook(e) != fingerprint]
    return settings


def _prune_empty_events(settings: dict, only: "frozenset | set") -> None:
    """Drop the empty event lists named in `only`; other empty lists are not ours."""
    hooks = settings.get("hooks", {})
    for key in [k for k, v in hooks.items() if not v and k in only]:
        del hooks[key]
    if "hooks" in settings and not hooks:
        settings.pop("hooks")


def _remove_from_gemini(config: dict, event_key: str, fingerprint: str) -> dict:
    return _remove_from_claude(config, event_key, fingerprint)


def _remove_from_cursor(config: dict, event_key: str, fingerprint: str) -> dict:
    return _remove_from_claude(config, event_key, fingerprint)


# Agents whose hooks live in one JSON settings file under the config root.
_SETTINGS_REL = {
    "claude": ".claude/settings.json",
    "gemini": ".gemini/settings.json",
    "cursor": ".cursor/hooks.json",
}
_MERGE = {
    "claude": _merge_claude_entries,
    "gemini": _merge_gemini_entries,
    "cursor": _merge_cursor_entries,
}


def _read_config(path: Path) -> dict:
    return json.loads(path.read_text()) if path.exists() else {}


def _event_of(installed: dict) -> str:
    return installed["target_json_pointer"].split("/")[2]


# Every entry AEC writes into a settings file ends with this shell comment, so
# ownership is provable from the file itself: uninstall and repair look for the
# marker instead of inferring ownership from state. Claude, Gemini and Cursor all
# run a hook command as `<shell> -c <command>`, where the comment is inert.
_MARK = "# aec:"


def item_marker(item_type: str, item_key: str) -> str:
    return f"{_MARK}{item_type}.{item_key}"


def _commands(node):
    """Every `command` string under a settings entry, however it is nested."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "command" and isinstance(v, str):
                yield v
            else:
                yield from _commands(v)
    elif isinstance(node, list):
        for v in node:
            yield from _commands(v)


def _owned(entry, marker: str) -> bool:
    """True if `entry` carries `marker` as the trailing comment of a command."""
    return any(c.endswith(marker) and c[:-len(marker)][-1:] in (" ", "\n")
               for c in _commands(entry))


def _mark_commands(node, marker: str):
    if isinstance(node, dict):
        if "args" in node:
            # Exec form: `command` is an executable path, so a comment would break it.
            # Such an entry (like one with no command at all, e.g. a prompt hook) is
            # owned by its recorded fingerprint, which install saves before writing.
            return node
        return {k: (_append_marker(v, marker) if k == "command" and isinstance(v, str)
                    else _mark_commands(v, marker)) for k, v in node.items()}
    if isinstance(node, list):
        return [_mark_commands(v, marker) for v in node]
    return node


def _append_marker(command: str, marker: str) -> str:
    if _owned({"command": command}, marker):
        return command
    # A multi-line command may end in a heredoc terminator: the marker gets a line.
    return command + ("\n" if "\n" in command else " ") + marker


def mark_entries(entries: List[dict], item_type: str, item_key: str) -> List[dict]:
    """`entries` with the item's marker on every command (settings agents only)."""
    marker = item_marker(item_type, item_key)
    return [{**e, "payload": _mark_commands(e["payload"], marker)} for e in entries]


def _resolved(root: Path, agent: str) -> str:
    """The file `agent`'s settings path resolves to today (links followed).

    Relative to `root` when it lands inside it, so state survives moving the repo
    or renaming the home; absolute only for a link that leaves `root`.
    """
    real = os.path.realpath(root / _SETTINGS_REL[agent])
    try:
        return str(Path(real).relative_to(os.path.realpath(root)))
    except ValueError:  # outside root: an absolute path is the only name for it
        return real


def _created_key(agent: str, rpath: str, event: str) -> str:
    return f"{agent}::{rpath}::{event}"


def _split_created(key: str):
    agent, _, rest = key.partition("::")
    rpath, _, event = rest.rpartition("::")
    return agent, rpath, event


def _created_at(keys, agent: str, rpath: str) -> set:
    """Event names in `keys` that this agent's install created in the file `rpath`."""
    return {e for a, p, e in map(_split_created, keys) if (a, p) == (agent, rpath)}


def _co_owned(repo_root: Path, item_type: str, item_key: str) -> set:
    """(agent, event, fingerprint) other items record. Only entries an older
    release wrote without a marker can be shared (they dedupe on merge); a marked
    entry belongs to exactly one item."""
    return {
        (h["agent"], _event_of(h), h["content_fingerprint"])
        for other in hook_state.list_installed_items(repo_root)
        if other != (item_type, item_key)
        for h in hook_state.load_state(
            repo_root, item_type=other[0], item_key=other[1]
        ).hooks_installed
        if h["agent"] != "git"
    }


def _unmarked(node, marker: str) -> bool:
    """True if a hook inside `node` cannot be found by its marker."""
    if isinstance(node, list):
        return any(_unmarked(c, marker) for c in node)
    if isinstance(node, dict) and isinstance(node.get("hooks"), list):
        return _unmarked(node["hooks"], marker)
    return isinstance(node, dict) and not _owned(node, marker)


def _scrub(entry, marker: str):
    """`entry` without the commands that carry `marker`; None when nothing is left.

    A matcher group keeps any command a user added beside ours."""
    children = entry.get("hooks") if isinstance(entry, dict) else None
    if isinstance(children, list):
        kept = [c for c in children if not _owned(c, marker)]
        if len(kept) == len(children):
            return entry
        return {**entry, "hooks": kept} if kept else None
    return None if _owned(entry, marker) else entry


def _retire_from(config: dict, marker: str, recorded: set, co_owned: set, keep: set) -> None:
    """Remove this item's entries: marked commands, plus unmarked entries a record
    names (released versions, exec-form and prompt hooks) that no other item records."""
    hooks = config.get("hooks", {})
    for event, arr in hooks.items():
        if not isinstance(arr, list):
            continue
        out = []
        for e in arr:
            k = (event, fingerprint_hook(e))
            if k in keep:
                out.append(e)
            elif k in recorded and k not in co_owned:
                continue
            else:
                s = _scrub(e, marker)
                if s is not None:
                    out.append(s)
        hooks[event] = out


def _stale_files(root: Path, agent: str, hooks: List[dict], rpath: str) -> List[Path]:
    """Files an earlier install wrote this agent's hooks to that the settings path no
    longer resolves to (a retargeted link). Only those that still exist."""
    names = {h["settings_file"] for h in hooks
             if h["agent"] == agent and h.get("settings_file")} - {rpath}
    return [p for p in (root / n for n in sorted(names)) if p.is_file()]


def _retire_stale(root: Path, agent: str, hooks: List[dict], rpath: str, marker: str,
                  recorded: set, co_owned: set) -> None:
    for p in _stale_files(root, agent, hooks, rpath):
        config = _read_config(p)
        before = json.dumps(config)
        _retire_from(config, marker, recorded, co_owned, set())
        if json.dumps(config) != before:
            atomic_write_json(p, config)


def _record(entry: dict, agent: str, item_version: str, updated: dict, rpath: str) -> dict:
    fp = fingerprint_hook(entry["payload"])
    arr = updated.get("hooks", {}).get(entry["event_key"], [])
    idx = next((i for i, e in enumerate(arr) if fingerprint_hook(e) == fp), -1)
    return {
        "hook_id": entry["source_hook_id"],
        "agent": agent,
        "settings_file": rpath,
        "target_json_pointer": f"/hooks/{entry['event_key']}/{idx}",
        "content_fingerprint": fp,
        "version": item_version,
    }


def _settings_target(root: Path, agent: str, user_scope: bool) -> Path:
    """The settings file `agent`'s hooks are written to.

    Repo scope refuses a symlink anywhere on the way (`aec.lib.confine`), so a
    linked file or directory can never carry a repo hook into a shared location.
    User scope follows links (a dotfiles-managed settings.json) because the
    caller says so; `atomic_write_json(follow_symlinks=True)` keeps the link.
    """
    path = root / _SETTINGS_REL[agent]
    if not user_scope:
        problems = escapes(root, [path])
        if problems:
            raise ValueError(
                "refusing to write hooks through a symlink: " + "; ".join(problems))
    return path


def _refuse_unsafe_user_targets(root: Path, agents: Sequence[str]) -> None:
    """User scope writes nothing when its settings files are not one file each.

    Two agents whose settings resolve to one file would share entries and event
    lists that only one of them owns, and a followed link whose target directory
    is gone would make the write recreate an agent directory the user removed.
    Both are refused with an error before any file is written.
    """
    seen: Dict[str, str] = {}
    for agent in agents:
        rpath = os.path.realpath(root / _SETTINGS_REL[agent])
        if rpath in seen:
            raise ValueError(
                f"refusing to write user hooks: {seen[rpath]} and {agent} settings "
                f"resolve to the same file {rpath}; unlink one of them")
        seen[rpath] = agent
        lexical = os.path.realpath(root) + os.sep + str(_SETTINGS_REL[agent])
        if rpath != lexical and not Path(rpath).parent.is_dir():
            raise ValueError(
                f"refusing to write user hooks: {agent} settings link to {rpath}, "
                f"whose directory does not exist; fix or remove the link")


def _plan_file(
    path: Path, rpath: str, agent: str, entries: List[dict], marker: str,
    recorded: set, co_owned: set, created: set, item_version: str,
):
    """The final config of one settings file, computed in memory with no write.

    Retires this item's entries that the new render no longer holds (the marked
    ones, plus legacy unmarked ones a released version recorded), merges
    `entries`, and drops only the empty event lists this install created for this
    agent in this file (`created` holds "<agent>::<resolved file>::<event>").
    Returns (config, records, created').
    """
    config = _read_config(path)
    keep = {(e["event_key"], fingerprint_hook(e["payload"])) for e in entries}
    _retire_from(config, marker, recorded, co_owned, keep)
    created = set(created)
    present = config.get("hooks", {})
    created |= {_created_key(agent, rpath, e["event_key"]) for e in entries
                if e["event_key"] not in present}
    config = _MERGE[agent](config, entries)
    _prune_empty_events(config, _created_at(created, agent, rpath))
    records = [_record(e, agent, item_version, config, rpath) for e in entries]
    live = config.get("hooks", {})
    still = {k for k in created
             if _split_created(k)[:2] != (agent, rpath) or _split_created(k)[2] in live}
    return config, records, still


def install_item_hooks(
    *,
    item_type: str,
    item_key: str,
    item_version: str,
    item_dir: Path,
    repo_root: Path,
    agents: Sequence[str],
    allow_custom_check: bool = False,
    configure: bool = False,
    assume_yes: bool = False,
) -> None:
    """End-to-end install: load → validate → translate → write, recording as it goes.

    The state records what was written, never what was intended: it is saved after
    each file is written, so a write that fails part-way leaves a record that
    covers exactly the hooks that are live. Uninstall, verify and repair act on
    that record only; re-running the install finishes the rest.
    """
    hooks_json = item_dir / "hooks.json"
    if not hooks_json.exists():
        return
    hf = load_hooks_file(hooks_json)
    errs, _warns = validate_hooks_file(hf, expected_version=item_version)
    if errs:
        messages = "; ".join(
            f"{e.hook_id + ': ' if e.hook_id else ''}{e.message}" for e in errs
        )
        raise ValueError(f"hooks.json validation failed: {messages}")

    user_scope = hf.scope == "user"
    if user_scope:
        # repo_root is the user's home; git has no user scope, and aec never
        # creates another agent's config directory in a home it doesn't know.
        agents = [a for a in agents if a == "claude"
                  or (a in ("gemini", "cursor") and (repo_root / _AGENT_CONFIG_DIR[a]).is_dir())]

    st = hook_state.load_state(repo_root, item_type=item_type, item_key=item_key)
    allow_custom_check = allow_custom_check or st.allow_custom_check
    if (configure or hf.directories) and not user_scope:
        from .setup import configure_install
        hf = configure_install(hf, repo_root, st, assume_yes=assume_yes)
    if any(h.when and h.when.custom_check for h in hf.hooks) and not allow_custom_check:
        raise PermissionError(
            "hooks.json contains when.custom_check; re-run with "
            "allow_custom_check=True to consent to running custom shell"
        )

    skipped: List[dict] = []
    kept: List = []
    for h in hf.hooks:
        result = evaluate_when(h.when, repo_root)
        if result.applied:
            kept.append(h)
        else:
            skipped.append({"hook_id": h.id, "reason": result.reason})
            Console.warning(f"{item_key}: hook {h.id} not installed: {result.reason}")

    filtered = HooksFile(
        version=hf.version,
        hooks=kept,
        claude=hf.claude,
        cursor=hf.cursor,
        gemini=hf.gemini,
        git=hf.git,
        schema_url=hf.schema_url,
        source_path=hf.source_path,
        scope=hf.scope,
    )

    # Render every agent's entries before touching any config: a failure here
    # (a missing script, say) must leave the previous install's hooks working.
    rendered: List = []
    for agent in agents:
        if agent not in ("claude", "gemini", "cursor", "git"):
            raise NotImplementedError(f"agent {agent!r} handled in later task")
        blocked = config_dir_blocked(repo_root, agent)
        if blocked is not None:
            reason = f"{blocked} is a file, not the {agent} config directory"
            skipped.append({"agent": agent, "reason": reason})
            Console.warning(
                f"skipping {agent} hooks: {reason}. Move it aside "
                f"(e.g. `mv {blocked} {blocked}.bak`) to enable {agent} hooks."
            )
            continue
        # Only hooks that apply: a skipped hook's script may legitimately be absent.
        resolved = _resolve_script_commands(
            filtered, item_dir, repo_root, agent, f"{item_type}:{item_key}",
            user_scope=user_scope)
        entries = translate_to_agent(filtered, agent, resolved_commands=resolved)
        rendered.append((agent, entries if agent == "git"
                         else mark_entries(entries, item_type, item_key)))

    # Retract what the previous install put in the config files before merging
    # the new payloads: the merge dedupes on an exact fingerprint only, so a
    # hook whose command changed would otherwise keep its old entry firing.
    # An unchanged hook (same agent, event, fingerprint) keeps its place.
    by_agent = dict(rendered)
    settings_agents = [a for a in _SETTINGS_REL if a in by_agent
                       or any(h["agent"] == a for h in st.hooks_installed)]
    if user_scope:
        _refuse_unsafe_user_targets(
            repo_root, [a for a in settings_agents if a in by_agent])
    else:
        for agent in settings_agents:
            _settings_target(repo_root, agent, False)  # refuses a symlink, before any write

    marker = item_marker(item_type, item_key)
    co_owned = _co_owned(repo_root, item_type, item_key)
    recorded = {a: {(_event_of(h), h["content_fingerprint"])
                    for h in st.hooks_installed if h["agent"] == a} for a in _SETTINGS_REL}

    st.agents_targeted = list(agents)
    st.hooks_skipped = skipped
    st.source_scope = "user" if user_scope else "repo"
    if allow_custom_check:
        st.allow_custom_check = True
    records: List[dict] = list(st.hooks_installed)
    # A created list bound to a file this agent no longer resolves to (a retargeted
    # link) is dropped, never acted on: it is not ours to edit now.
    current = {(a, _resolved(repo_root, a)) for a in _SETTINGS_REL}
    created = {k for k in st.created_event_lists if _split_created(k)[:2] in current}

    def checkpoint() -> None:
        st.hooks_installed = records
        st.created_event_lists = sorted(created)
        hook_state.save_state(repo_root, st)

    # State names the agents to look in before any file is written, so an
    # install that fails part-way is found and finished or removed by its marker.
    checkpoint()

    # One settings file per agent (aliases were refused above). Retirement only
    # edits a file that exists: it never creates a settings file or an agent
    # directory the user removed.
    for agent in settings_agents:
        path = _settings_target(repo_root, agent, user_scope)
        rpath = _resolved(repo_root, agent)
        entries = by_agent.get(agent, [])
        if not entries and not path.exists():
            records[:] = [r for r in records if r["agent"] != agent]
            created -= {_created_key(agent, rpath, e) for e in _created_at(created, agent, rpath)}
            checkpoint()
            continue
        config, recs, created = _plan_file(
            path, rpath, agent, entries, marker, recorded[agent],
            {(ev, fp) for a, ev, fp in co_owned if a == agent}, created, item_version)
        _retire_stale(repo_root, agent, st.hooks_installed, rpath, marker,
                      recorded[agent], {(ev, fp) for a, ev, fp in co_owned if a == agent})
        old = [r for r in records if r["agent"] != agent]
        if config != _read_config(path):
            if any(_unmarked(e["payload"], marker) for e in entries):
                # An entry that cannot carry the marker (exec form, prompt hook) is
                # found by its recorded fingerprint, so record it before it exists.
                records[:] = old + recs
                checkpoint()
            atomic_write_json(path, config, follow_symlinks=user_scope)
        records[:] = old + recs
        checkpoint()

    for h in [h for h in records if h["agent"] == "git"]:
        _remove_git(repo_root, _event_of(h), h, item_type, item_key)
        records.remove(h)
        checkpoint()
    for entry in by_agent.get("git", []):
        # Recorded before the block is written: removal looks at recorded blocks only.
        records.append({
            "hook_id": entry["source_hook_id"],
            "agent": "git",
            "target_json_pointer": f"/git/{entry['event_key']}/{entry['source_hook_id']}",
            "content_fingerprint": fingerprint_hook(
                {"command": entry["payload"]["command"], "hook_name": entry["event_key"]}),
            "version": item_version,
        })
        checkpoint()
        _write_git(repo_root, [entry], item_type, item_key, item_version)

    st.item_version = item_version
    st.hooks_file_hash = fingerprint_hook(json.loads(hooks_json.read_text()))
    checkpoint()


def remove_item_hooks(
    *, item_type: str, item_key: str, repo_root: Path,
) -> None:
    """Remove an item's hooks from every agent's settings file, then drop state.

    Ownership is read from the settings files: an entry is removed when it carries
    the item's marker (or is an unmarked entry a released version recorded for it
    and no other item records). State only says which agents and files to look at,
    and which empty event lists this item created. Idempotent: entries already gone
    are skipped, a file that is gone stays gone, and state is deleted last, so a
    failure part-way is finished by running it again.
    """
    st = hook_state.load_state(repo_root, item_type=item_type, item_key=item_key)
    follow = st.source_scope == "user"
    marker = item_marker(item_type, item_key)
    co_owned = _co_owned(repo_root, item_type, item_key)
    for agent in _SETTINGS_REL:
        recorded = {(_event_of(h), h["content_fingerprint"])
                    for h in st.hooks_installed if h["agent"] == agent}
        path = repo_root / _SETTINGS_REL[agent]
        _retire_stale(repo_root, agent, st.hooks_installed, _resolved(repo_root, agent),
                      marker, recorded, {(ev, fp) for a, ev, fp in co_owned if a == agent})
        if recorded:
            path = _settings_target(repo_root, agent, follow)  # refuses a repo link
        elif not follow and escapes(repo_root, [path]):
            continue  # repo scope never wrote through a link, so nothing of ours is there
        if not path.exists():
            continue
        try:
            config = _read_config(path)
        except json.JSONDecodeError:
            if recorded:
                raise
            Console.warning(f"{path} is not valid JSON; skipped while removing {item_key}")
            continue
        before = json.dumps(config)
        _retire_from(config, marker,
                     recorded, {(ev, fp) for a, ev, fp in co_owned if a == agent}, set())
        _prune_empty_events(
            config, _created_at(st.created_event_lists, agent, _resolved(repo_root, agent)))
        if json.dumps(config) != before:
            atomic_write_json(path, config, follow_symlinks=follow)
    for h in st.hooks_installed:
        if h["agent"] == "git":
            _remove_git(repo_root, _event_of(h), h, item_type, item_key)
    hook_state.remove_state(repo_root, item_type=item_type, item_key=item_key)


def _write_git(
    repo_root: Path,
    entries: List[dict],
    item_type: str,
    item_key: str,
    item_version: str,
) -> None:
    item_ref = f"{item_type}:{item_key}"
    resolution = resolve_hooks_dir(repo_root)
    hooks_dir = resolution.hooks_dir
    hooks_dir.mkdir(parents=True, exist_ok=True)
    header_line = HUSKY_V8_BOOTSTRAP if resolution.needs_v8_bootstrap else ""
    for entry in entries:
        git_blocks.write_block(
            hooks_dir / entry["event_key"],
            item_key=item_ref,
            hook_id=entry["source_hook_id"],
            version=item_version,
            command=entry["payload"]["command"],
            header_line=header_line,
        )


def _remove_git(
    repo_root: Path, event_key: str, installed: dict,
    item_type: str, item_key: str,
) -> None:
    hooks_dir = resolve_hooks_dir(repo_root).hooks_dir
    hook_file = hooks_dir / event_key
    git_blocks.remove_block(
        hook_file,
        item_key=f"{item_type}:{item_key}",
        hook_id=installed["hook_id"],
    )
