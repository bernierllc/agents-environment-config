"""High-level lifecycle helpers for hook install/remove.

Thin wrappers over `installer.install_item_hooks` / `remove_item_hooks` that
give command code a single best-effort entry point: no-op when there's
nothing to do, raise on real failures.
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence


def hooks_root_for(item_dir: Path, scope_key: str) -> Path | None:
    """Where an item's hooks are wired for an install at `scope_key`, or None.

    `scope_key` is "global" or a repo path. A `scope: user` manifest wires into
    the user's home on a global install only; a repo-scope manifest wires into
    the repo only. Anything else wires nothing (the dormant guard covers the
    repo-scope-on-global case).
    """
    from .schema import HooksSchemaError, load_hooks_file

    try:
        declared = load_hooks_file(item_dir / "hooks.json").scope
    except (HooksSchemaError, OSError):
        declared = "repo"  # install_item_hooks reports the real error
    if declared == "user":
        return Path.home() if scope_key == "global" else None
    return None if scope_key == "global" else Path(scope_key)


def sync_item_hooks(
    *,
    item_type: str,
    item_key: str,
    item_version: str,
    item_dir: Path,
    scope_key: str,
    allow_custom_check: bool = False,
    assume_yes: bool = False,
) -> bool:
    """Make the hooks wired for an install at `scope_key` match the item's manifest.

    Wires the manifest where `hooks_root_for` says. When the manifest has no
    hooks, or now declares a scope that does not belong to this install (a
    repo skill that became `scope: user`, or the reverse), the hooks this
    install recorded earlier are removed instead of being left firing.
    Returns True if hooks were wired.
    """
    scope_root = Path.home() if scope_key == "global" else Path(scope_key)
    target = hooks_root_for(item_dir, scope_key) if (item_dir / "hooks.json").is_file() else None
    if target is None:
        remove_hooks_for_item(item_type=item_type, item_key=item_key, repo_root=scope_root)
        return False
    return install_hooks_for_item(
        item_type=item_type, item_key=item_key, item_version=item_version,
        item_dir=item_dir, repo_root=target,
        allow_custom_check=allow_custom_check, assume_yes=assume_yes,
    )


def install_hooks_for_item(
    *,
    item_type: str,
    item_key: str,
    item_version: str,
    item_dir: Path,
    repo_root: Path,
    agents: Sequence[str] = ("claude", "gemini", "cursor", "git"),
    allow_custom_check: bool = False,
    assume_yes: bool = False,
) -> bool:
    """Install hooks declared by an item if it ships a hooks.json.

    Returns True if hooks.json was present and processed, False if the item
    has no hooks.json (nothing to do).
    """
    if not (item_dir / "hooks.json").exists():
        return False
    from .installer import install_item_hooks

    install_item_hooks(
        item_type=item_type,
        item_key=item_key,
        item_version=item_version,
        item_dir=item_dir,
        repo_root=repo_root,
        agents=list(agents),
        allow_custom_check=allow_custom_check,
        configure=True,
        assume_yes=assume_yes,
    )
    if item_type == "skill" and item_key == "playwright-test-generator":
        from .state import load_state
        from .legacy_pipeline import unwire_git_hooks
        if load_state(repo_root, item_type, item_key).hooks_enabled is False:
            unwire_git_hooks(repo_root)
    return True


def remove_hooks_for_item(
    *, item_type: str, item_key: str, repo_root: Path,
) -> bool:
    """Remove hooks recorded in state for an item.

    Returns True if state existed (and was removed), False if there was no
    state to act on. Driven entirely from the recorded state file so it works
    even when the source item directory has already been deleted.
    """
    from .state import _state_path, load_state, remove_state

    try:
        sp = _state_path(repo_root, item_type=item_type, item_key=item_key)
    except ValueError:
        # A grouped key such as "group/rule" is rejected as a state key, so
        # hooks were never recorded for it and there is nothing to remove.
        return False
    if not sp.exists():
        return False
    state = load_state(repo_root, item_type=item_type, item_key=item_key)
    if not state.hooks_installed:
        remove_state(repo_root, item_type=item_type, item_key=item_key)
        return True
    from .installer import remove_item_hooks

    remove_item_hooks(item_type=item_type, item_key=item_key, repo_root=repo_root)
    return True
