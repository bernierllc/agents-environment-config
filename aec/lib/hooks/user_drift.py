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

# agent -> (user settings file, hooks directory), both relative to home
_USER_CONFIGS = {
    "claude": (".claude/settings.json", ".claude/hooks"),
    "gemini": (".gemini/settings.json", ".gemini/hooks"),
    "cursor": (".cursor/hooks.json", ".cursor/hooks"),
}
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
    """File name -> source for every guard script a shipped skill carries."""
    return {p.name: p for p in sorted(skills_dir.glob("*/scripts/*guard*.py"))}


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


def _script_paths(command: str, home: Path, shipped: Dict[str, Path]) -> List[Path]:
    """User-global script files a command runs. Raises ValueError on bad quoting."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    # shortcut: POSIX quoting only, so unquoted Windows backslash paths are not resolved.
    tokens = list(lexer)
    found: List[Path] = []
    for i, token in enumerate(tokens):
        if token.startswith("skill:") and i + 1 < len(tokens) and i and tokens[i - 1] == "run-script":
            found.append(home / ".claude" / "skills" / token[len("skill:"):] / "scripts" / tokens[i + 1])
            continue
        expanded = re.sub(r"^(~|\$HOME|\$\{HOME\})(?=/)", lambda _: home.as_posix(), token)
        path = Path(expanded)
        # Relative and $PROJECT_DIR paths belong to a repo, not the user.
        if path.is_absolute() and (path.suffix in _SCRIPT_SUFFIXES or path.name in shipped):
            found.append(path)
    return found


def verify_user_hooks(home: Path, skills_dir: Path) -> List[UserHook]:
    """Inventory and classify the user-global hooks under `home`."""
    shipped = shipped_guards(skills_dir)
    hooks: List[UserHook] = []
    seen = set()
    configured = False

    for agent, (settings_rel, hooks_rel) in _USER_CONFIGS.items():
        settings = home / settings_rel
        problem = _problem(settings)
        if problem == "absent":
            continue
        configured = True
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
        for event, command in _commands(data.get("hooks", {})):
            if command is None:
                hooks.append(UserHook(Drift.ERROR, agent, event, path=settings,
                                      detail="malformed hooks entry"))
                continue
            try:
                paths = _script_paths(command, home, shipped)
            except ValueError as exc:
                hooks.append(UserHook(Drift.ERROR, agent, event, path=settings,
                                      detail=f"cannot parse a hook command: {exc}"))
                continue
            if not paths:
                hooks.append(UserHook(Drift.UNMANAGED, agent, event,
                                      detail="inline command, no script file"))
            for path in paths:
                if (agent, path) not in seen:
                    seen.add((agent, path))
                    hooks.append(_inspect(path, shipped.get(path.name), agent, event))

    referenced = {h.path for h in hooks if h.path}

    # Guards that ship together (same skill) have to be installed together.
    for hook in [h for h in hooks if h.source and h.status is not Drift.MISSING]:
        for name, source in shipped.items():
            sibling = hook.path.parent / name
            if source.parent == hook.source.parent and sibling not in referenced:
                referenced.add(sibling)
                hooks.append(_inspect(sibling, source, hook.agent, hook.event))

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
        configured = True
        if installed is None:
            hooks.append(UserHook(Drift.ERROR, agent, path=hooks_dir,
                                  detail="cannot list hooks directory"))
            continue
        for name, source in shipped.items():
            path = hooks_dir / name
            if name in installed and path not in referenced:
                extra = _inspect(path, source, agent, "")
                if extra.status is not Drift.ERROR:
                    extra.status, extra.detail = Drift.EXTRA, "installed but not wired in settings"
                hooks.append(extra)

    if configured and not shipped:
        hooks.append(UserHook(Drift.ERROR, "aec", path=skills_dir,
                              detail="no shipped guards found, nothing to compare against"))
    return hooks
