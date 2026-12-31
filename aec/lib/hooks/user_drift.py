"""Drift between user-global hooks and the guards AEC ships. Read-only.

User-global hooks are hand-installed, so there is no install state to compare
against (unlike `drift.py`). The inventory comes from the agents' own user
settings; a file is matched to a shipped guard by its name.

Hook command text is never kept or returned: it can hold credentials.
"""

import hashlib
import json
import re
import shlex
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


def _inspect(path: Path, source: Optional[Path], agent: str, event: str) -> UserHook:
    hook = UserHook(Drift.UNMANAGED, agent, event, path=path, source=source)
    try:
        if not path.is_file():
            hook.status = Drift.MISSING
            return hook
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


def _commands(node, event: str = ""):
    """(event, command) for every hook command, whatever shape the agent nests it in."""
    if isinstance(node, dict):
        if isinstance(node.get("command"), str):
            yield event, node["command"]
        for key, value in node.items():
            yield from _commands(value, event or key)
    elif isinstance(node, list):
        for value in node:
            yield from _commands(value, event)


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
        configured = configured or settings.exists() or (home / hooks_rel).is_dir()
        if not settings.exists():
            continue
        try:
            data = json.loads(settings.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            hooks.append(UserHook(Drift.ERROR, agent, path=settings,
                                  detail=f"cannot read settings: {exc}"))
            continue
        section = data.get("hooks", {}) if isinstance(data, dict) else {}
        for event, command in _commands(section):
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
        for name, source in shipped.items():
            path = home / hooks_rel / name
            if path.is_file() and path not in referenced:
                extra = _inspect(path, source, agent, "")
                if extra.status is not Drift.ERROR:
                    extra.status, extra.detail = Drift.EXTRA, "installed but not wired in settings"
                hooks.append(extra)

    if configured and not shipped:
        hooks.append(UserHook(Drift.ERROR, "aec", path=skills_dir,
                              detail="no shipped guards found, nothing to compare against"))
    return hooks
