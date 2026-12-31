"""Which org revision each checkout applied, and whether it is now behind.

The marker ``<checkout>/.aec/org-applied.json`` is the truth for a checkout. The
per-machine index ``org-checkouts.json`` only says where the markers are.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Iterable, Optional

from ..atomic_write import atomic_write_json
from ..scope import git_dirs
from .errors import OrgConfigError
from .paths import OrgPaths
from .state import OrgState

MARKER = Path(".aec") / "org-applied.json"
_HOOK_VERSION = "1"


def revision(st: OrgState) -> str:
    """Hash of everything approved for an org: config bytes, catalog commit, source commits."""
    approved = [st.config_hash, st.resolved_commit, sorted((st.source_commits or {}).items())]
    return "sha256:" + hashlib.sha256(json.dumps(approved).encode("utf-8")).hexdigest()


def repo_root(start: Path) -> Optional[Path]:
    """The checkout containing ``start``, or None outside git."""
    for directory in (start.resolve(), *start.resolve().parents):
        if git_dirs(directory)[0] is not None:
            return directory
    return None


def _read_json_object(path: Path) -> dict:
    """``{}`` when absent; ``OrgConfigError`` when unreadable or not an object."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise OrgConfigError(f"cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise OrgConfigError(f"{path} is not a JSON object")
    return data


def read_marker(root: Path) -> dict:
    return _read_json_object(root / MARKER)


def _index_path(paths: OrgPaths) -> Path:
    return paths.orgs_dir / "org-checkouts.json"


def recorded(paths: OrgPaths, org_id: str) -> list[Path]:
    return [Path(p) for p in _read_json_object(_index_path(paths)).get(org_id, [])]


def drop(paths: OrgPaths, org_id: str, root: Path) -> None:
    index = _read_json_object(_index_path(paths))
    index[org_id] = [p for p in index.get(org_id, []) if p != str(root)]
    atomic_write_json(_index_path(paths), index)


def forget(paths: OrgPaths, org_id: str, others: Iterable[Path] = ()) -> list[Path]:
    """Remove the org from the marker of every recorded checkout and of ``others``.

    Returns those that failed; they stay listed."""
    failed: list[Path] = []
    for root in dict.fromkeys([*recorded(paths, org_id), *others]):
        try:
            marker = read_marker(root)
            if marker.pop(org_id, None) is None:
                continue
            if marker:
                atomic_write_json(root / MARKER, marker)
            else:
                (root / MARKER).unlink()
        except (OSError, OrgConfigError):
            failed.append(root)
    index = _read_json_object(_index_path(paths))
    if org_id in index:
        index[org_id] = [str(root) for root in failed]
        if not failed:
            del index[org_id]
        atomic_write_json(_index_path(paths), index)
    return failed


def record(paths: OrgPaths, root: Path, st: OrgState, now: str) -> None:
    """Write the checkout's marker, then list it in the index. Callers hold the org operation lock."""
    marker = read_marker(root)
    marker[st.org_id] = {"applied_revision": revision(st), "applied_at": now}
    (root / MARKER).parent.mkdir(exist_ok=True)
    ignore = root / MARKER.parent / ".gitignore"
    # The marker is about this machine: a committed one would mark every clone.
    lines = ignore.read_text(encoding="utf-8").splitlines() if ignore.exists() else []
    if MARKER.name not in lines:
        ignore.write_text("\n".join([*lines, MARKER.name]) + "\n", encoding="utf-8")
    atomic_write_json(root / MARKER, marker)
    index = _read_json_object(_index_path(paths))
    index[st.org_id] = sorted({*index.get(st.org_id, []), str(root)})
    atomic_write_json(_index_path(paths), index)


def status(root: Path, st: OrgState) -> str:
    """``current``, ``stale`` or ``no-record``. A fetch or apply failure is not staleness."""
    entry = read_marker(root).get(st.org_id)
    if not isinstance(entry, dict):
        return "no-record"
    awaiting_approval = bool(st.pending) and st.pending.get("kind") == "review"
    if awaiting_approval or entry.get("applied_revision") != revision(st):
        return "stale"
    return "current"


def survey(paths: OrgPaths, st: OrgState, current: Optional[Path]) -> list[tuple[Path, str]]:
    """``(checkout, status)`` for every recorded checkout plus the current one; a recorded
    path that is gone is ``missing``. Managed orgs are never flagged, so they have none."""
    if st.delivery == "managed":
        return []
    roots = recorded(paths, st.org_id)
    if current is not None and current not in roots:
        roots.append(current)

    def one(root: Path) -> str:
        if not root.is_dir():
            return "missing"
        try:
            return status(root, st)
        except OrgConfigError:  # one bad marker must not hide the org's other checkouts
            return "unreadable"

    return [(root, one(root)) for root in roots]


def candidates(roots: Iterable[Path]) -> tuple[list[Path], list[str]]:
    """Checkouts under ``roots`` with neither ``.aec.json`` nor a marker, plus problems. Read-only."""
    from ...commands.install import _find_projects

    found: set[Path] = set()
    problems: list[str] = []
    for root in roots:
        if not root.is_dir():
            problems.append(f"not a directory: {root}")
            continue
        for project in _find_projects(root, git_only=True):
            listed = subprocess.run(
                ["git", "-C", str(project), "worktree", "list", "--porcelain"],
                capture_output=True, text=True, timeout=30,
            )
            if listed.returncode != 0:
                problems.append(f"cannot list worktrees of {project}: {listed.stderr.strip()}")
            found.add(project.resolve())
            found.update(
                Path(line[len("worktree "):]).resolve()
                for line in listed.stdout.splitlines() if line.startswith("worktree ")
            )
    return sorted(
        p for p in found
        if git_dirs(p)[0] is not None and not (p / ".aec.json").exists() and not (p / MARKER).exists()
    ), problems


def install_session_check(paths: OrgPaths) -> None:
    """Install or refresh the user-level SessionStart check with the hook installer."""
    from ..hooks.installer import install_item_hooks

    agents = [a for a in ("claude", "gemini") if (paths.home_dir / f".{a}").is_dir()]
    if not agents:
        return
    item_dir = paths.aec_dir / "org-session-check"
    item_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(item_dir / "hooks.json", {"version": _HOOK_VERSION, "hooks": [{
        "id": "org-session-check",
        "event": "session_start",
        "command": "command -v aec >/dev/null 2>&1 && aec org check --session-start || true",
        "description": "Say when the org config applied to this repo is behind (local state only).",
    }]})
    install_item_hooks(
        item_type="org", item_key="session-check", item_version=_HOOK_VERSION,
        item_dir=item_dir, repo_root=paths.home_dir, agents=agents,
    )
