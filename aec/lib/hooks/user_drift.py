"""Drift between user-global hooks and the guards AEC ships. Read-only.

User-global hooks are hand-installed, so there is no install state to compare
against (unlike `drift.py`). The inventory comes from the agents' own user
settings; a file is matched to a shipped guard by its name.

Hook command text is never kept or returned: it can hold credentials.
"""

import hashlib
import json
import os
import re
import shlex
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from .drift import Drift

# agent -> (user settings files, hooks directory), all relative to home
_USER_CONFIGS = {
    "claude": ((".claude/settings.json", ".claude/settings.local.json"), ".claude/hooks"),
    "gemini": ((".gemini/settings.json",), ".gemini/hooks"),
    "cursor": ((".cursor/hooks.json",), ".cursor/hooks"),
}
# skill -> the hook script it ships, then the files that script cannot load without.
# An explicit list: other skill scripts have "guard" in their name and are not hooks.
_SHIPPED_HOOKS = {
    "destructive-guard": ("destructive-guard.py", "vendored_pr_guard.py"),
    "gh-api-write-guard": ("gh-api-write-guard.py",),
    "pr-merge-flow": ("pr-guard.py", "check-guard-freshness.py"),
    "railway-backup-guard": ("railway-backup-guard.py",),
    "review-gate": ("merge-guard.py", "check-review-gate.py", "check-forged-review-gate.py",
                    "check-forged-gate-names.py", "check-security-scan.py",
                    "check-vendored-skill.py"),
}
# These load their companions from the resolved file, so a symlinked install finds them there.
_RESOLVES_SYMLINK = {"merge-guard.py"}
_SCRIPT_SUFFIXES = {".py", ".sh", ".js", ".mjs", ".cjs", ".ts", ".ps1", ".rb"}
_VERSION_RE = re.compile(r"""^(?:HOOK_VERSION|__version__)\s*=\s*["']([^"']+)["']""", re.M)
_SKILL_VERSION_RE = re.compile(r"^version:\s*[\"']?([\w.+-]+)", re.M)
_CLEAN = {Drift.OK, Drift.UNMANAGED}


@dataclass
class UserHook:
    status: Drift
    agent: str
    event: str = ""
    path: Optional[Path] = None
    sha256: Optional[str] = None
    version: Optional[str] = None
    source: Optional[Path] = None
    source_version: Optional[str] = None
    detail: str = ""

    @property
    def drifted(self) -> bool:
        return self.status not in _CLEAN


def shipped_guards(skills_dir: Path) -> Dict[str, Path]:
    """File name -> source for every hook script a shipped skill carries."""
    paths = (skills_dir / skill / "scripts" / name
             for skill, names in _SHIPPED_HOOKS.items() for name in names)
    return {p.name: p for p in paths if p.is_file()}


def _version(path: Path) -> Optional[str]:
    """The script's own version constant, else its skill's when it sits in one."""
    match = _VERSION_RE.search(path.read_text(encoding="utf-8", errors="replace"))
    skill_md = path.parent.parent / "SKILL.md"
    if match is None and path.parent.name == "scripts" and skill_md.is_file():
        match = _SKILL_VERSION_RE.search(skill_md.read_text(encoding="utf-8", errors="replace"))
    return match.group(1) if match else None


def _older(installed: Optional[str], shipped: Optional[str]) -> bool:
    numeric = re.compile(r"\d+(\.\d+)*")
    if not (installed and shipped and numeric.fullmatch(installed) and numeric.fullmatch(shipped)):
        return False
    return tuple(map(int, installed.split("."))) < tuple(map(int, shipped.split(".")))


def _problem(path: Path) -> Optional[str]:
    """None for a regular file, "absent", else why it must not be read.

    `exists()`/`is_file()` can answer False for an unsearchable parent or a
    dangling link, which would pass as nothing there. Reading a FIFO blocks.
    """
    try:
        path.lstat()
    except FileNotFoundError:
        dangling = path.parent.is_symlink() and not path.parent.exists()
        return "cannot access: dangling directory link" if dangling else "absent"
    except (OSError, ValueError) as exc:
        return f"cannot access: {exc}"
    try:
        mode = path.stat().st_mode
    except OSError as exc:
        return f"cannot access: {exc}"
    return None if stat.S_ISREG(mode) else "not a regular file"


def _inspect(path: Path, source: Optional[Path], agent: str, event: str) -> UserHook:
    hook = UserHook(Drift.UNMANAGED, agent, event, path=path, source=source)
    problem = _problem(path)
    if problem == "absent":
        hook.status = Drift.MISSING
        return hook
    if problem:
        hook.status, hook.detail = Drift.ERROR, problem
        return hook
    try:
        data = path.read_bytes()
        hook.sha256 = hashlib.sha256(data).hexdigest()
        hook.version = _version(path)
        if source is not None:
            shipped = source.read_bytes()
            hook.source_version = _version(source)
            # A checkout with CRLF line endings is the same guard.
            if data.replace(b"\r\n", b"\n") == shipped.replace(b"\r\n", b"\n"):
                hook.status = Drift.OK
            elif _older(hook.version, hook.source_version):
                hook.status = Drift.OUTDATED
            else:
                hook.status = Drift.MODIFIED
    except OSError as exc:
        hook.status, hook.detail = Drift.ERROR, f"cannot read: {exc}"
    return hook


def _commands(section):
    """(event, command) per hook command; command is None where the shape is wrong.

    Claude and Gemini nest commands under each entry's "hooks"; Cursor puts them
    on the entry itself.
    """
    if not isinstance(section, dict):
        yield "", None
        return
    for event, entries in section.items():
        if not isinstance(entries, list):
            yield event, None
            continue
        for entry in entries:
            nested = entry.get("hooks", []) if isinstance(entry, dict) else None
            if not isinstance(nested, list):
                yield event, None
                continue
            for hook in [entry, *nested]:
                if not isinstance(hook, dict) or not isinstance(hook.get("command", ""), str):
                    yield event, None
                elif "command" in hook:
                    yield event, hook["command"]


def _script_paths(command: str, home: Path, shipped: Dict[str, Path],
                  base: Optional[Path] = None) -> List[Path]:
    """User-global script files a command runs. Raises ValueError on bad quoting.

    `base` is the directory the agent runs user hooks from, when it has a fixed one.
    """
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    # shortcut: POSIX quoting only, so unquoted Windows backslash paths are not resolved.
    tokens = list(lexer)
    found: List[Path] = []
    skill_script = -1
    for i, token in enumerate(tokens):
        if i == skill_script:
            continue
        # The quoted string of `sh -c` is a command line, not a path.
        if i and re.fullmatch(r"-[a-z]*c", tokens[i - 1]) and re.search(r"\s", token):
            continue
        if token.startswith("skill:") and i + 1 < len(tokens) and i and tokens[i - 1] == "run-script":
            found.append(home / ".claude" / "skills" / token[len("skill:"):] / "scripts" / tokens[i + 1])
            skill_script = i + 1
            continue
        expanded = re.sub(r"^(~|\$HOME|\$\{HOME\})(?=/)", lambda _: home.as_posix(), token)
        path = Path(expanded)
        if not (path.suffix in _SCRIPT_SUFFIXES or path.name in shipped):
            continue
        if path.is_absolute():
            found.append(path)
        # Without a base, relative paths follow the project, as $PROJECT_DIR ones do.
        elif (base and not expanded.startswith(("$", "-")) and "://" not in expanded
              and ("/" in expanded or expanded in shipped)):
            found.append(base / path)
    return found


def verify_user_hooks(home: Path, skills_dir: Path) -> List[UserHook]:
    """Inventory and classify the user-global hooks under `home`."""
    shipped = shipped_guards(skills_dir)
    hooks: List[UserHook] = []
    seen = set()
    named = set()  # (agent, shipped file name) appearing anywhere in a hook command

    for agent, (settings_rels, _) in _USER_CONFIGS.items():
        # Cursor runs user hooks from ~/.cursor; Claude and Gemini run theirs in the project.
        base = home / ".cursor" if agent == "cursor" else None
        wired = False
        disabled = []
        for settings_rel in settings_rels:
            settings = home / settings_rel
            problem = _problem(settings)
            if problem == "absent":
                continue
            try:
                if problem:
                    raise OSError(problem)
                data = json.loads(settings.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("root is not an object")
            except (OSError, ValueError, RecursionError) as exc:
                hooks.append(UserHook(Drift.ERROR, agent, path=settings,
                                      detail=f"cannot read settings: {exc}"))
                continue
            flag = data.get("disableAllHooks", False)
            if agent == "claude" and flag is True:
                disabled.append((settings, "disableAllHooks is true: Claude Code skips these hooks"))
            elif agent == "claude" and flag is not False:
                hooks.append(UserHook(Drift.ERROR, agent, path=settings,
                                      detail="disableAllHooks is not a boolean: Claude Code rejects it"))
            note = ("wired in settings.local.json, which Claude Code reads only in sessions "
                    "started in the home directory") if settings.name == "settings.local.json" else ""
            for event, command in _commands(data.get("hooks", {})):
                if command is None:
                    hooks.append(UserHook(Drift.ERROR, agent, event, path=settings,
                                          detail="malformed hooks entry"))
                    continue
                wired = True
                # Whole basenames, so not-x.py and x.py.bak do not count as x.py.
                words = re.split(r"""[\s'"`/\\;|&()<>=]+""", command)
                named.update((agent, name) for name in shipped if name in words)
                try:
                    paths = _script_paths(command, home, shipped, base)
                except ValueError as exc:
                    hooks.append(UserHook(Drift.ERROR, agent, event, path=settings,
                                          detail=f"cannot parse a hook command: {exc}"))
                    continue
                if not paths:
                    hooks.append(UserHook(Drift.UNMANAGED, agent, event,
                                          detail=note or "inline command, no script file"))
                for path in paths:
                    if (agent, path) not in seen:
                        seen.add((agent, path))
                        hook = _inspect(path, shipped.get(path.name), agent, event)
                        hook.detail = "; ".join(filter(None, (hook.detail, note)))
                        hooks.append(hook)
        if wired:
            hooks.extend(UserHook(Drift.ERROR, agent, path=path, detail=detail)
                         for path, detail in disabled)

    referenced = {h.path for h in hooks if h.path}

    # Guards that ship together (same skill) have to be installed together.
    for hook in [h for h in hooks if h.source and h.status is not Drift.MISSING]:
        directory = hook.path.parent
        resolves = hook.path.name in _RESOLVES_SYMLINK
        for name, source in shipped.items():
            if source.parent != hook.source.parent or name == hook.path.name:
                continue
            # Only a linked file moves: resolving /var to /private/var would list it twice.
            linked = resolves and hook.path.is_symlink()
            sibling = (Path(os.path.realpath(hook.path)).parent if linked else directory) / name
            if sibling not in referenced:
                referenced.add(sibling)
                hooks.append(_inspect(sibling, source, hook.agent, hook.event))
            # A copy left beside a symlink is unused, not an unwired extra.
            referenced.add(directory / name)

    # A shipped guard sitting in a hooks directory that no settings run.
    for agent, (_, hooks_rel) in _USER_CONFIGS.items():
        hooks_dir = home / hooks_rel
        try:
            installed = set(os.listdir(hooks_dir))
        except FileNotFoundError:
            if not (hooks_dir.is_symlink() or hooks_dir.parent.is_symlink() and not hooks_dir.parent.exists()):
                continue
            installed = None
        except OSError:
            installed = None
        if installed is None:
            hooks.append(UserHook(Drift.ERROR, agent, path=hooks_dir,
                                  detail="cannot list hooks directory"))
            continue
        for name, source in shipped.items():
            path = hooks_dir / name
            if name in installed and path not in referenced:
                extra = _inspect(path, source, agent, "")
                if extra.status is not Drift.ERROR:
                    extra.status = Drift.EXTRA
                    extra.detail = (
                        "could not tell whether it is wired: a hook command names it in a form "
                        "this check does not read" if (agent, name) in named
                        else "installed but not wired in settings")
                hooks.append(extra)

    hooks.extend(
        UserHook(Drift.ERROR, "aec", path=skills_dir / skill / "scripts" / name,
                 detail="shipped hook file is missing from the AEC catalog")
        for skill, names in _SHIPPED_HOOKS.items() for name in names if name not in shipped)
    return hooks
