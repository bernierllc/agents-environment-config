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


def _remove_from_claude(
    config: dict, event_key: str, fingerprint: str, *, prune: bool = True
) -> dict:
    """Drop one entry. `prune=False` keeps an emptied event list in place so a
    reinstall that re-adds to it doesn't move the key to the end of the file."""
    settings = dict(config) if config else {}
    hooks = settings.get("hooks", {})
    if event_key not in hooks:
        return settings
    hooks[event_key] = [e for e in hooks[event_key] if fingerprint_hook(e) != fingerprint]
    if prune:
        _prune_empty_events(settings, {event_key})
    return settings


def _prune_empty_events(settings: dict, only: "frozenset | set") -> None:
    """Drop the emptied event lists named in `only`; other empty lists are not ours."""
    hooks = settings.get("hooks", {})
    for key in [k for k, v in hooks.items() if not v and k in only]:
        del hooks[key]
    if "hooks" in settings and not hooks:
        settings.pop("hooks")


def _remove_from_gemini(config: dict, event_key: str, fingerprint: str, **kw) -> dict:
    return _remove_from_claude(config, event_key, fingerprint, **kw)


def _remove_from_cursor(config: dict, event_key: str, fingerprint: str, **kw) -> dict:
    return _remove_from_claude(config, event_key, fingerprint, **kw)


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
    """End-to-end install: load → validate → translate → merge → record state.

    Only `claude` is handled in this slice; other agents land in later tasks.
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
        rendered.append((agent, translate_to_agent(filtered, agent, resolved_commands=resolved)))

    # Retract whatever the previous install of this item put in the agent config
    # files before merging the new payloads. The merge only dedupes on an exact
    # content fingerprint, so without this a hook whose command changed (a
    # version bump in an argument, say) leaves the old entry behind AND appends
    # the new one — and the stale copy keeps firing.
    snapshot = _snapshot_configs(repo_root, st.hooks_installed, rendered)
    touched_events = {h["target_json_pointer"].split("/")[2] for h in st.hooks_installed}
    touched_events |= {e["event_key"] for _, entries in rendered for e in entries}
    try:
        keep = frozenset(
            (agent, e["event_key"], fingerprint_hook(e["payload"]))
            for agent, entries in rendered if agent != "git" for e in entries
        )
        _remove_recorded_hooks(
            repo_root, st.hooks_installed, item_type=item_type, item_key=item_key,
            keep=keep, prune=False,
        )
        _install_rendered(
            repo_root, rendered, st, skipped, item_type, item_key, item_version,
            agents, hooks_json, allow_custom_check,
        )
        st.source_scope = "user" if user_scope else "repo"
        _prune_agent_configs(repo_root, touched_events)
        hook_state.save_state(repo_root, st)
    except Exception:
        # All or nothing: a config or state write that fails part-way must not
        # leave earlier agents retracted, or hooks live that state doesn't record.
        _restore_configs(snapshot)
        raise


def _prune_agent_configs(repo_root: Path, events: "set | frozenset") -> None:
    """Drop the event lists this item's reinstall left empty (see `_remove_recorded_hooks`).

    `events` are the event keys the item's old or new hooks live under; an
    empty list anywhere else belongs to the user and is left as it is.
    """
    for rel in (".claude/settings.json", ".gemini/settings.json", ".cursor/hooks.json"):
        path = repo_root / rel
        if not path.is_file():
            continue
        config = json.loads(path.read_text())
        if any(not v and k in events for k, v in config.get("hooks", {}).items()):
            _prune_empty_events(config, events)
            atomic_write_json(path, config)


def _install_rendered(
    repo_root, rendered, st, skipped, item_type, item_key, item_version,
    agents, hooks_json, allow_custom_check,
) -> None:
    st.item_version = item_version
    st.hooks_file_hash = fingerprint_hook(json.loads(hooks_json.read_text()))
    st.agents_targeted = list(agents)
    st.hooks_installed = []
    st.hooks_skipped = skipped
    if allow_custom_check:
        st.allow_custom_check = True

    for agent, entries in rendered:
        if agent == "claude":
            _install_claude(repo_root, entries, st, item_version)
        elif agent == "gemini":
            _install_gemini(repo_root, entries, st, item_version)
        elif agent == "cursor":
            _install_cursor(repo_root, entries, st, item_version)
        else:
            _install_git(repo_root, entries, st, item_type, item_key, item_version)


def _snapshot_configs(repo_root: Path, hooks_installed: List[dict], rendered: List) -> dict:
    """Bytes and mode of every config file a (re)install may touch; None if absent.

    A path that exists but is not a file (a directory in the way) is left out:
    writes there fail before touching it, and restoring must not remove it.
    """
    paths = {repo_root / ".claude/settings.json", repo_root / ".gemini/settings.json",
             repo_root / ".cursor/hooks.json"}
    git_events = {h["target_json_pointer"].split("/")[2]
                  for h in hooks_installed if h["agent"] == "git"}
    git_events |= {e["event_key"] for agent, entries in rendered if agent == "git" for e in entries}
    if git_events:
        hooks_dir = resolve_hooks_dir(repo_root).hooks_dir
        paths |= {hooks_dir / ev for ev in git_events}
    return {p: (p.read_bytes(), p.stat().st_mode) if p.is_file() else None
            for p in paths if p.is_file() or not p.exists()}


def _restore_configs(snapshot: dict) -> None:
    for path, saved in snapshot.items():
        if saved is None:
            # Remove the file a symlinked config resolves to, never the link.
            Path(os.path.realpath(path)).unlink(missing_ok=True)
        else:
            path.write_bytes(saved[0])
            os.chmod(path, saved[1])


def _remove_recorded_hooks(
    repo_root: Path, hooks_installed: List[dict], *, item_type: str, item_key: str,
    keep: frozenset = frozenset(), prune: bool = True,
) -> None:
    """Delete every hook payload recorded in state from its agent config file.

    `keep` holds (agent, event_key, fingerprint) triples a reinstall is about to
    write again: they are left untouched, so an unchanged hook keeps its place
    in the file and a reinstall with no change writes no diff. `prune=False`
    leaves emptied event lists for the caller to prune once it has re-added.

    Settings entries are deduped by fingerprint on merge, so two items that
    render the same payload share one entry; it stays while another item's
    state still records it. Git blocks are keyed per item and never shared.
    """
    co_owned = {
        (h["agent"], h["target_json_pointer"].split("/")[2],
         h["content_fingerprint"])
        for other in hook_state.list_installed_items(repo_root)
        if other != (item_type, item_key)
        for h in hook_state.load_state(
            repo_root, item_type=other[0], item_key=other[1]
        ).hooks_installed
    }
    for installed in hooks_installed:
        agent = installed["agent"]
        event_key = installed["target_json_pointer"].split("/")[2]
        fp = installed["content_fingerprint"]
        if agent != "git" and ((agent, event_key, fp) in co_owned
                               or (agent, event_key, fp) in keep):
            continue
        if agent == "claude":
            _remove_claude(repo_root, event_key, fp, prune=prune)
        elif agent == "gemini":
            _remove_gemini(repo_root, event_key, fp, prune=prune)
        elif agent == "cursor":
            _remove_cursor(repo_root, event_key, fp, prune=prune)
        elif agent == "git":
            _remove_git(repo_root, event_key, installed, item_type, item_key)


def remove_item_hooks(
    *, item_type: str, item_key: str, repo_root: Path,
) -> None:
    """Remove an item's hooks from all recorded agents, then drop state."""
    st = hook_state.load_state(repo_root, item_type=item_type, item_key=item_key)
    snapshot = _snapshot_configs(repo_root, st.hooks_installed, [])
    try:
        _remove_recorded_hooks(
            repo_root, st.hooks_installed, item_type=item_type, item_key=item_key,
        )
        hook_state.remove_state(repo_root, item_type=item_type, item_key=item_key)
    except Exception:
        _restore_configs(snapshot)  # hooks and state stay in step
        raise


def _remove_claude(repo_root: Path, event_key: str, fp: str, *, prune: bool = True) -> None:
    settings_path = repo_root / ".claude/settings.json"
    if not settings_path.exists():
        return
    existing = json.loads(settings_path.read_text())
    updated = _remove_from_claude(existing, event_key, fp, prune=prune)
    atomic_write_json(settings_path, updated)


def _remove_gemini(repo_root: Path, event_key: str, fp: str, *, prune: bool = True) -> None:
    settings_path = repo_root / ".gemini/settings.json"
    if not settings_path.exists():
        return
    existing = json.loads(settings_path.read_text())
    updated = _remove_from_gemini(existing, event_key, fp, prune=prune)
    atomic_write_json(settings_path, updated)


def _remove_cursor(repo_root: Path, event_key: str, fp: str, *, prune: bool = True) -> None:
    settings_path = repo_root / ".cursor/hooks.json"
    if not settings_path.exists():
        return
    existing = json.loads(settings_path.read_text())
    updated = _remove_from_cursor(existing, event_key, fp, prune=prune)
    atomic_write_json(settings_path, updated)


def _install_git(
    repo_root: Path,
    entries: List[dict],
    st,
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
        event_key = entry["event_key"]
        payload = entry["payload"]
        command = payload["command"]
        hook_id = entry["source_hook_id"]
        hook_file = hooks_dir / event_key
        git_blocks.write_block(
            hook_file,
            item_key=item_ref,
            hook_id=hook_id,
            version=item_version,
            command=command,
            header_line=header_line,
        )
        fp = fingerprint_hook({"command": command, "hook_name": event_key})
        st.hooks_installed.append({
            "hook_id": hook_id,
            "agent": "git",
            "target_json_pointer": f"/git/{event_key}/{hook_id}",
            "content_fingerprint": fp,
            "version": item_version,
        })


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


def _install_claude(
    repo_root: Path, entries: List[dict], st, item_version: str
) -> None:
    settings_path = repo_root / ".claude/settings.json"
    existing = (
        json.loads(settings_path.read_text()) if settings_path.exists() else {}
    )
    updated = _merge_claude_entries(existing, entries)
    atomic_write_json(settings_path, updated)
    _record_entries(st, entries, updated, agent="claude", item_version=item_version)


def _install_gemini(
    repo_root: Path, entries: List[dict], st, item_version: str
) -> None:
    settings_path = repo_root / ".gemini/settings.json"
    existing = (
        json.loads(settings_path.read_text()) if settings_path.exists() else {}
    )
    updated = _merge_gemini_entries(existing, entries)
    atomic_write_json(settings_path, updated)
    _record_entries(st, entries, updated, agent="gemini", item_version=item_version)


def _install_cursor(
    repo_root: Path, entries: List[dict], st, item_version: str
) -> None:
    settings_path = repo_root / ".cursor/hooks.json"
    existing = (
        json.loads(settings_path.read_text()) if settings_path.exists() else {}
    )
    updated = _merge_cursor_entries(existing, entries)
    atomic_write_json(settings_path, updated)
    _record_entries(st, entries, updated, agent="cursor", item_version=item_version)


def _record_entries(
    st, entries: List[dict], updated: dict, *, agent: str, item_version: str
) -> None:
    for entry in entries:
        fp = fingerprint_hook(entry["payload"])
        arr = updated.get("hooks", {}).get(entry["event_key"], [])
        idx = next(
            (i for i, e in enumerate(arr) if fingerprint_hook(e) == fp),
            -1,
        )
        st.hooks_installed.append({
            "hook_id": entry["source_hook_id"],
            "agent": agent,
            "target_json_pointer": f"/hooks/{entry['event_key']}/{idx}",
            "content_fingerprint": fp,
            "version": item_version,
        })
