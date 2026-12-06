"""aec uninstall <type> <name> -- remove a skill, rule, agent, or MCP server."""

import subprocess
from pathlib import Path
from typing import Optional

from ..lib.console import Console
from ..lib.prompt_catalog.install_flow_area import item_prompt_id
from ..lib.prompt_catalog.lifecycle_area import (
    UNINSTALL_MCP_PIP_UNINSTALL_PREFIX,
    UNINSTALL_MCP_REMOVE_ENTRY_PREFIX,
    UNINSTALL_MULTI_REPO_CHOICE_PREFIX,
    UNINSTALL_MULTI_REPO_EACH_PREFIX,
    UNINSTALL_PLUGIN_REMOVE_AND_RUN_PREFIX,
    UNINSTALL_PLUGIN_REMOVE_PREFIX,
    UNINSTALL_SCOPE_GLOBAL_PREFIX,
    UNINSTALL_SCOPE_REPO_PREFIX,
)
from ..lib.prompts import prompt as ask_prompt
from ..lib.filesystem import remove_installed_item, resolve_installed_path
from ..lib.installed_store import remove_item_install
from ..lib.manifest_v2 import load_manifest, save_manifest, remove_install, get_installed
from ..lib.scope import catalog_repo_here, resolve_scope, Scope, ScopeError
from ..lib.uninstall_scope import find_repos_with_install, resolve_repos_flag

VALID_TYPES = ("skill", "rule", "agent", "mcp", "plugin")
TYPE_TO_PLURAL = {
    "skill": "skills", "rule": "rules", "agent": "agents",
    "mcp": "mcps", "plugin": "plugins",
}


def _manifest_path() -> Path:
    """Return manifest path dynamically so monkeypatch can redirect Path.home()."""
    return Path.home() / ".agents-environment-config" / "installed-manifest.json"


def _uninstall_mcp(name: str, global_flag: bool, yes: bool) -> None:
    """Remove an MCP server: remove mcpServers entry from settings.json."""
    try:
        scope = resolve_scope(global_flag)
    except ScopeError as e:
        Console.error(str(e))
        raise SystemExit(1)

    manifest_file = _manifest_path()
    manifest = load_manifest(manifest_file)
    scope_key = "global" if scope.is_global else str(scope.repo_path.resolve())

    installed = get_installed(manifest, scope_key, "mcps")
    if name not in installed:
        Console.warning(f"MCP server not found in manifest: {name}")
        return

    item_meta = installed[name]
    pip_package = item_meta.get("package", "")

    if not yes:
        resp = ask_prompt(
            item_prompt_id(UNINSTALL_MCP_REMOVE_ENTRY_PREFIX, name),
            f"  Remove {name} mcpServers entry? [y/N]: ",
            type="yes_no",
            default=False,
        ).strip().lower()
        if resp != "y":
            Console.info("Skipped.")
            return

    from ..lib.mcp_settings import get_settings_path, remove_mcp_server
    settings_path = get_settings_path(scope)
    removed = remove_mcp_server(settings_path, name)
    if removed:
        Console.success(f"Removed {name} from mcpServers in {settings_path}")
    else:
        Console.warning(f"mcpServers entry for {name} not found in {settings_path}")

    # Offer pip uninstall (default no — user may have installed it independently)
    if pip_package and not yes:
        resp = ask_prompt(
            item_prompt_id(UNINSTALL_MCP_PIP_UNINSTALL_PREFIX, name),
            f"  Also pip uninstall {pip_package}? [y/N]: ",
            type="yes_no",
            default=False,
        ).strip().lower()
        if resp == "y":
            subprocess.run(["pip", "uninstall", "-y", pip_package])

    remove_install(manifest, scope_key, "mcps", name)
    save_manifest(manifest, manifest_file)
    remove_item_install("mcp", name)

    Console.success(f"Uninstalled MCP server: {name}")


def _uninstall_plugin(name: str, global_flag: bool, yes: bool) -> None:
    """Remove a plugin: run its loadout uninstall block under the execution policy.

    Mirrors ``_uninstall_mcp`` and ``_install_plugin``: resolve scope, read the
    recorded entry, re-load the registry loadout for the uninstall block, delegate
    to ``uninstall_plugin`` (which never auto-runs ``external`` plugins), then drop
    the record.
    """
    try:
        scope = resolve_scope(global_flag)
    except ScopeError as e:
        Console.error(str(e))
        raise SystemExit(1)

    manifest_file = _manifest_path()
    manifest = load_manifest(manifest_file)
    scope_key = "global" if scope.is_global else str(scope.repo_path.resolve())

    installed = get_installed(manifest, scope_key, "plugins")
    if name not in installed:
        Console.warning(f"Plugin not found in manifest: {name}")
        return

    from ..lib.loadout import LoadoutError, load_loadout
    from ..lib.plugin_install import uninstall_commands, uninstall_plugin
    from ..lib.config import detect_agents
    from ..lib.preferences import get_setting
    from ..lib.sources import get_source_dirs

    # Re-load the registry loadout to get the uninstall block.
    manifest_def = None
    source_dir = get_source_dirs().get("plugins")
    if source_dir and source_dir.exists():
        plugin_dir = source_dir / name
        try:
            manifest_def = load_loadout(plugin_dir)
        except LoadoutError:
            manifest_def = None

    detected = detect_agents()
    pref = get_setting("plugins.execution")
    if not yes:
        # One confirmation that shows the commands, instead of "Remove?" and
        # then a second "Run: ...?" for the same decision.
        scope_label = "global" if scope.is_global else str(scope.repo_path)
        cmds = uninstall_commands(manifest_def, detected, pref=pref) if manifest_def else []
        runs = f" This runs: {'; '.join(' '.join(c) for c in cmds)}." if cmds else ""
        # Removing the record and running third-party commands are different
        # authorizations: a pre-supplied answer to the remove-only prompt must
        # never be read as consent to run commands.
        prefix = UNINSTALL_PLUGIN_REMOVE_AND_RUN_PREFIX if cmds else UNINSTALL_PLUGIN_REMOVE_PREFIX
        resp = ask_prompt(
            item_prompt_id(prefix, name),
            f"  Remove {name} from {scope_label}?{runs} [y/N]: ",
            type="yes_no",
            default=False,
        ).strip().lower()
        if resp != "y":
            Console.info("Skipped.")
            return

    if manifest_def is None:
        # ponytail: registry loadout gone — drop the record and warn; no documented
        # command to fabricate. Add a stored-uninstall-block fallback if one ships.
        Console.warning(f"Plugin manifest not found in registry; manual cleanup may be required: {name}")
    else:
        def runner(cmd):
            return subprocess.run(cmd)

        uninstall_plugin(
            manifest_def, detected,
            runner=runner, confirm=lambda *a: True,  # approved above (or --yes)
            printer=Console.print, pref=pref,
        )

    remove_install(manifest, scope_key, "plugins", name)
    save_manifest(manifest, manifest_file)
    remove_item_install("plugin", name)

    Console.success(f"Uninstalled plugin: {name}")


def _confirm(prompt_id: str, text: str) -> bool:
    return ask_prompt(prompt_id, text, type="yes_no", default=False).strip().lower() in (
        "y",
        "yes",
    )


def _prompt_repo_selection(item_type: str, name: str, candidates: list[str]) -> list[str]:
    """Aggregated prompt: a repo install owns its copy, so ask before reaping it."""
    n = len(candidates)
    Console.warning(f"{item_type} '{name}' is also installed in {n} repo(s).")
    shown_once = False
    while True:
        print(f"  Uninstall from repos? [a] all {n}  [e] each  "
              f"[s] show where  [g] only globally (default)")
        choice = ask_prompt(
            item_prompt_id(UNINSTALL_MULTI_REPO_CHOICE_PREFIX, name),
            "  Choice [a/e/s/G]: ",
            default="g",
            choices=["a", "e", "s", "g", ""],
        ).strip().lower()
        if choice == "a":
            return list(candidates)
        if choice == "e":
            return [
                r
                for r in candidates
                if _confirm(
                    item_prompt_id(UNINSTALL_MULTI_REPO_EACH_PREFIX, r),
                    f"    Also uninstall from {r}? [y/N]: ",
                )
            ]
        if choice == "s" and not shown_once:
            # ponytail: a pre-answered "s" would loop forever, so it only lists once.
            shown_once = True
            for r in candidates:
                print(f"    - {r}")
            continue
        return []  # "g", empty, or a repeated "s" → only globally


def _remove_scope_hooks(item_type: str, name: str, scope: Scope) -> bool:
    """Remove the hooks this scope recorded for the item; True if there were any.

    A global install wires user-scope hooks into the home directory; a repo
    install wires into the repo. State records which, so removal is a no-op
    where the item wired nothing, and it works with the item's files gone.
    """
    hooks_root = Path.home() if scope.repo_path is None else scope.repo_path
    from ..lib.hooks.lifecycle import remove_hooks_for_item
    try:
        return remove_hooks_for_item(
            item_type=item_type, item_key=name, repo_root=hooks_root,
        )
    except Exception as e:  # noqa: BLE001 — reported, then uninstall stops with files and record intact
        Console.error(
            f"could not remove {name}'s hooks from {hooks_root}: {e}. "
            f"Nothing was uninstalled; fix the cause and re-run."
        )
        raise SystemExit(1) from e


def _purge_scope(item_type: str, name: str, plural: str, scope: Scope,
                 manifest: dict) -> None:
    """Remove the item dir, its hooks, and its manifest entry for one scope."""
    target_dir = getattr(scope, f"{plural}_dir")
    item_path = resolve_installed_path(target_dir, name)
    if item_path.exists():
        _remove_scope_hooks(item_type, name, scope)
        remove_installed_item(item_path)
    scope_key = "global" if scope.is_global else str(scope.repo_path.resolve())
    remove_install(manifest, scope_key, plural, name)


def run_uninstall(
    item_type: str,
    name: str,
    global_flag: bool = False,
    yes: bool = False,
    repos: Optional[str] = None,
) -> None:
    """Remove an installed skill, rule, agent, or MCP server.

    A repo-scoped install overrides + is owned independently of the global one,
    so a global uninstall never reaps repo installs without permission. `repos`
    (all|none|<paths>) drives that selection non-interactively (default none).
    """
    if item_type not in VALID_TYPES:
        Console.error(
            f"Unknown type: {item_type}. Must be one of: {', '.join(VALID_TYPES)}"
        )
        raise SystemExit(1)

    if item_type == "mcp":
        _uninstall_mcp(name, global_flag, yes)
        return

    if item_type == "plugin":
        _uninstall_plugin(name, global_flag, yes)
        return

    catalog = catalog_repo_here(global_flag)
    if catalog is not None:
        # The files are the catalog itself: unwire the hooks, keep the item.
        from ..lib import catalog_hooks

        if not yes:
            resp = ask_prompt(
                item_prompt_id(UNINSTALL_SCOPE_REPO_PREFIX, name),
                f"  Remove {name}'s hooks from {catalog}? Catalog files are kept. [y/N]: ",
                type="yes_no",
                default=False,
            ).strip().lower()
            if resp != "y":
                Console.info("Skipped.")
                return
        if catalog_hooks.unwire(catalog, item_type, name):
            Console.success(f"{name}: hooks removed from {catalog}; catalog files kept")
        else:
            Console.info(f"{name} has no hooks wired in {catalog}; catalog files are never removed")
        return

    plural = TYPE_TO_PLURAL[item_type]

    try:
        scope = resolve_scope(global_flag)
    except ScopeError as e:
        Console.error(str(e))
        raise SystemExit(1)

    target_dir = getattr(scope, f"{plural}_dir")
    item_path = resolve_installed_path(target_dir, name)

    if not item_path.exists():
        # Its files may be gone while its hooks are still wired.
        hooks_removed = _remove_scope_hooks(item_type, name, scope)
        # Drop the install record too, or a same-version apply would skip the absent item.
        mp = _manifest_path()
        manifest = load_manifest(mp)
        scope_key = "global" if scope.is_global else str(scope.repo_path.resolve())
        recorded = name in get_installed(manifest, scope_key, plural)
        if recorded:
            remove_install(manifest, scope_key, plural, name)
            save_manifest(manifest, mp)
            remove_item_install(item_type, name)
        if hooks_removed or recorded:
            Console.success(f"{name}: files were already gone; removed its recorded hooks and install record")
        else:
            Console.warning(f"{item_type.title()} not found: {name}")
        return

    mp = _manifest_path()
    manifest = load_manifest(mp)

    selected_repos: list[str] = []
    if scope.is_global:
        candidates = find_repos_with_install(manifest, plural, name)
        if yes:
            selected_repos = resolve_repos_flag(repos, candidates)
        elif candidates:
            selected_repos = _prompt_repo_selection(item_type, name, candidates)
        elif not _confirm(
            item_prompt_id(UNINSTALL_SCOPE_GLOBAL_PREFIX, name),
            f"  Remove {name} from global? [y/N]: ",
        ):
            Console.info("Skipped.")
            return
    elif not yes and not _confirm(
        item_prompt_id(UNINSTALL_SCOPE_REPO_PREFIX, name),
        f"  Remove {name} from {scope.repo_path}? [y/N]: ",
    ):
        Console.info("Skipped.")
        return

    try:
        _purge_scope(item_type, name, plural, scope, manifest)
        for repo in selected_repos:
            _purge_scope(item_type, name, plural, Scope(False, Path(repo)), manifest)
            Console.success(f"Uninstalled {name} from {repo}")
    finally:
        # Persist what was purged even if a later scope's hook removal stopped us.
        save_manifest(manifest, mp)

    # Dual-write to per-type installed file (best-effort during transition)
    remove_item_install(item_type, name)

    Console.success(f"Uninstalled {name}")
