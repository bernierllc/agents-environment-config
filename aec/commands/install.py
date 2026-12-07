"""Install command: aec install - Full setup of agents-environment-config."""

import json
import os
import shlex
from pathlib import Path
from typing import Optional

from ..lib import Console, get_repo_root, init_aec_home
from ..lib.git import is_git_repo, has_gitmodules, init_submodules, update_submodule
from ..lib.prompt_ids import (
    INSTALL_BATCH_PROJECT_SETUP_SCAN_MODE,
    INSTALL_BATCH_PROJECT_SETUP_START,
    INSTALL_CLAUDE_STATUSLINE,
    INSTALL_QUALITY_REPORT_RETENTION_DAYS,
    INSTALL_QUALITY_REPORT_RETENTION_MODE,
    INSTALL_QUALITY_REPORT_VIEWER,
    INSTALL_SETTINGS_PLANS_COMPLETION,
    INSTALL_SETTINGS_PLANS_DIR,
    INSTALL_SETTINGS_PLANS_DIR_CUSTOM,
    INSTALL_SETTINGS_PLANS_GITIGNORED,
    INSTALL_SETTINGS_PR_OPEN_MODE,
    INSTALL_SETTINGS_PROJECTS_DIR,
    configurable_instruction_prompt_id,
)
from ..lib.prompt_catalog.install_flow_area import (
    INSTALL_BATCH_PROJECT_SETUP_PER_PROJECT,
    INSTALL_QUALITY_REPORT_VIEWER_COMMAND,
)
from ..lib.prompts import prompt as _prompt, yes_no_hint
from . import agent_tools, rules


def _update_submodules_from_config(repo_root: Path, dry_run: bool = False) -> None:
    """Update submodules listed in scripts/sync-config.json.

    Args:
        repo_root: Path to the repository root.
        dry_run: If True, report what would happen without making changes.
    """
    sync_config_path = repo_root / "scripts" / "sync-config.json"
    if not sync_config_path.exists():
        Console.warning("scripts/sync-config.json not found — skipping submodule updates")
        return
    try:
        sync_config = json.loads(sync_config_path.read_text())
    except json.JSONDecodeError:
        Console.warning("scripts/sync-config.json is malformed — skipping submodule updates")
        return
    for key, entry in sync_config.get("submodules", {}).items():
        sub_path = entry.get("path")
        if not sub_path:
            Console.warning(f"Submodule '{key}' has no 'path' — skipping")
            continue
        display = entry.get("display_name", key)
        if (repo_root / sub_path).exists():
            Console.print(f"  Updating {display}...")
            success, result = update_submodule(repo_root, sub_path, dry_run)
            if success:
                Console.success(f"{display.capitalize()} updated to {result}")
            else:
                Console.warning(f"{display}: {result}")


def _aec_agents_catalog_targets(agent_tools_dir: Optional[Path] = None) -> set:
    """The absolute targets AEC wrote at ~/.claude/agents/agents-environment-config."""
    from ..lib import AGENT_TOOLS_DIR

    expected = {str((agent_tools_dir or AGENT_TOOLS_DIR) / "agents" / "agents-environment-config")}
    repo = get_repo_root()
    if repo is not None:
        expected.add(str(repo / ".claude" / "agents"))
    return expected


def is_aec_agents_catalog_link(link_path: Path, agent_tools_dir: Optional[Path] = None) -> bool:
    """True only for the link AEC itself made at ~/.claude/agents/agents-environment-config.

    AEC wrote that link with one of two absolute targets: ~/.agent-tools/agents/agents-environment-config
    (aec agent-tools setup, setup-agent-tools.sh, migrate-to-agent-tools.sh) or this checkout's
    .claude/agents (the old direct layout). The raw link text is compared, never parsed into a Path
    (which drops `./`) and never resolved, so a link spelled any other way is not removed automatically.
    """
    from ..lib import is_symlink

    if not is_symlink(link_path):
        return False
    try:
        raw = os.readlink(link_path)
    except OSError:
        return False
    return is_aec_agents_catalog_target(raw, agent_tools_dir)


def is_aec_agents_catalog_target(raw: str, agent_tools_dir: Optional[Path] = None) -> bool:
    """True when `raw`, a link's text as read, is one of the targets AEC wrote at the Claude agents slot."""
    if os.name == "nt" and raw.startswith("\\\\?\\"):  # Windows junctions read back with the \\?\ prefix
        raw = raw[4:]
    return raw in _aec_agents_catalog_targets(agent_tools_dir)


def resolves_to_aec_agents_catalog(link_path: Path, agent_tools_dir: Optional[Path] = None) -> bool:
    """True when the link reaches this checkout's agent catalog through another spelling.

    The old shell installer wrote the checkout path as seen through `pwd`, so a checkout reached
    through a symlinked directory left a link that is AEC's but does not match exactly. Such a link
    still loads the whole catalog, so it is reported, never deleted. Only the checkout's own
    .claude/agents counts: the shared ~/.agent-tools slot may point anywhere, including a user's
    private catalog. Identity is the filesystem's (os.path.samefile), so case-insensitive volumes match.
    """
    from ..lib import is_symlink

    repo = get_repo_root()
    if repo is None or not is_symlink(link_path):
        return False
    try:
        return os.path.samefile(link_path, repo / ".claude" / "agents")
    except OSError:  # dangling link or missing catalog: not the catalog
        return False


def _cleanup_agents_catalog_link(
    claude_agents_dir: Path, agent_tools_dir: Path, dry_run: bool = False
) -> None:
    """Remove AEC's old whole-catalog link from ~/.claude/agents, and nothing else there."""
    from ..lib import get_symlink_target, is_symlink, remove_link_if

    link_path = claude_agents_dir / "agents-environment-config"
    if dry_run and is_aec_agents_catalog_link(link_path, agent_tools_dir):
        Console.info(f"Would remove legacy symlink: {link_path}")
        return
    if dry_run:
        outcome, kept = "refused", None
    else:
        outcome, kept = remove_link_if(link_path, lambda raw: is_aec_agents_catalog_target(raw, agent_tools_dir))
    if outcome == "removed":
        Console.success(f"Cleaned up legacy symlink: {link_path}")
    elif outcome == "kept":
        Console.warning(f"Left alone: {link_path} changed while it was being removed; it is kept at {kept}")
    elif outcome == "failed":
        Console.warning(f"Left alone: {link_path} could not be removed ({kept}); delete only the link by hand if you want it gone")
    elif outcome == "refused":
        if resolves_to_aec_agents_catalog(link_path, agent_tools_dir):
            Console.warning(
                f"{link_path} -> {get_symlink_target(link_path)} reaches AEC's whole agent catalog through another path. "
                "Not removed automatically; if you did not make it, delete that link (only the link, not the catalog it points to)."
            )
        elif is_symlink(link_path):
            Console.notice(f"Left alone: {link_path} -> {get_symlink_target(link_path)} is not AEC's catalog link")


def _cleanup_legacy_symlinks(
    claude_skills_dir: Optional[Path] = None,
    agent_tools_skills_dir: Optional[Path] = None,
    dry_run: bool = False,
    claude_agents_dir: Optional[Path] = None,
) -> None:
    """Remove AEC-created skill symlinks from known paths.

    Only removes symlinks whose targets contain 'agent-tools' or
    'agents-environment-config' in the resolution chain.
    """
    if claude_skills_dir is None:
        from ..lib import CLAUDE_DIR
        claude_skills_dir = CLAUDE_DIR / "skills"
    if agent_tools_skills_dir is None:
        from ..lib import AGENT_TOOLS_DIR
        agent_tools_skills_dir = AGENT_TOOLS_DIR / "skills"

    targets = [
        claude_skills_dir / "agents-environment-config",
        agent_tools_skills_dir / "agents-environment-config",
    ]

    for link_path in targets:
        if not link_path.is_symlink():
            continue
        resolved = str(link_path.resolve())
        if "agent-tools" in resolved or "agents-environment-config" in resolved:
            if dry_run:
                Console.info(f"Would remove legacy symlink: {link_path}")
            else:
                link_path.unlink()
                Console.success(f"Cleaned up legacy symlink: {link_path}")

    if claude_agents_dir is None:
        claude_agents_dir = claude_skills_dir.parent / "agents"  # sibling of skills in the same .claude dir
    _cleanup_agents_catalog_link(claude_agents_dir, agent_tools_skills_dir.parent, dry_run)


def _find_projects(projects_dir: Path, git_only: bool = True) -> list[Path]:
    """Find project directories in the projects root."""
    if not projects_dir.is_dir():
        return []

    results = []
    for item in sorted(projects_dir.iterdir()):
        if not item.is_dir():
            continue
        if item.name.startswith("."):
            continue
        if git_only and not (item / ".git").is_dir():
            continue
        results.append(item)

    return results


def _batch_project_setup(dry_run: bool = False) -> None:
    """Walk projects directory and offer to setup each one.

    Args:
        dry_run: If True, list projects that would be set up without prompting.
    """
    from ..lib.preferences import get_setting

    projects_dir = get_setting("projects_dir")
    if not projects_dir:
        return

    projects_path = Path(projects_dir)
    if not projects_path.is_dir():
        Console.warning(f"Projects directory not found: {projects_dir}")
        return

    if dry_run:
        # In dry-run mode, scan git repos and list what would be set up
        projects = _find_projects(projects_path, git_only=True)

        if not projects:
            Console.info("No projects found.")
            return

        Console.subheader(f"Projects in {projects_dir} ({len(projects)} found):")
        from . import repo
        for project in projects:
            Console.info(f"  Would setup: {project.name}")
        return

    response = _prompt(
        INSTALL_BATCH_PROJECT_SETUP_START,
        "\nWould you like to setup your project directories now? [Y/n]: ",
        type="yes_no",
        default=True,
    ).strip().lower()

    if response == "n":
        return

    Console.print("\nScan for projects:")
    Console.print("  1) Only git repositories (recommended)")
    Console.print("  2) All directories")
    scan_choice = _prompt(
        INSTALL_BATCH_PROJECT_SETUP_SCAN_MODE,
        "Choice [1]: ",
        type="enum",
        default="1",
        choices=["1", "2"],
    ).strip()

    git_only = scan_choice != "2"
    projects = _find_projects(projects_path, git_only=git_only)

    if not projects:
        Console.info("No projects found.")
        return

    Console.print(f"\nFound {len(projects)} project(s):\n")

    from . import repo

    for i, project in enumerate(projects):
        if i > 0:
            Console.print(f"\n  {Console.dim('─' * 40)}")
        response = _prompt(
            INSTALL_BATCH_PROJECT_SETUP_PER_PROJECT,
            f"\n  Setup {project.name}? [Y/n/q]: ",
            default="y",
            choices=["y", "n", "q", ""],
        ).strip().lower()

        if response == "q":
            Console.info("Stopped project setup.")
            break
        if response == "n":
            continue

        repo.setup(str(project), skip_raycast=True, batch=True)


def _bare_dirname(value: str) -> str:
    """A single directory name: no separators, no '..', not absolute, not all digits."""
    name = value.strip()
    if not name or "/" in name or "\\" in name or name in (".", "..") or name.isdigit():
        raise ValueError(f"{name!r} is not a directory name like .plans or docs")
    return name


def _plans_dir_answer(value: str) -> str:
    """Menu choice 1/2/3, the org-config names dotplans/plans/custom, or a bare
    directory name (the ``enum[dotplans,plans,custom]_or_bare_dirname`` contract).

    Returns "1"/"2"/"3" or the directory name. All-digit answers other than
    1-3 are re-asked, so a typo like "4" never becomes a directory.
    """
    text = value.strip()
    named = {"dotplans": "1", "plans": "2", "custom": "3"}
    if text in ("1", "2", "3"):
        return text
    if text.lower() in named:
        return named[text.lower()]
    try:
        return _bare_dirname(text)
    except ValueError:
        raise ValueError(f"{text!r} is not 1, 2, 3, or a directory name like docs") from None


def _prompt_settings(dry_run: bool = False, show_header: bool = True) -> None:
    """Prompt for settings if not already configured.

    In dry-run mode, the user walks through the same prompts interactively
    but answers are reported as "Would save" instead of persisted to disk.
    Already-configured settings are shown as-is and not re-prompted.

    Args:
        dry_run: If True, run prompts but don't persist answers.
        show_header: If True, print a subheader before prompts.
    """
    from ..lib.preferences import get_setting, set_setting
    from ..lib import get_projects_dir

    # Check if all settings are already set
    required_settings = ["projects_dir", "plans_dir", "plans_gitignored", "plans_completion"]

    if not dry_run and all(get_setting(k) is not None for k in required_settings):
        return

    if show_header:
        Console.subheader("Configuration")

    # Helper: persist or report based on dry_run
    # In dry-run mode, keep an in-memory dict so later prompts can reference
    # earlier answers (e.g. plans_dir prompt references projects_dir answer)
    dry_run_settings: dict[str, object] = {}

    def _save(key: str, value: object) -> None:
        if dry_run:
            dry_run_settings[key] = value
            Console.info(f"Would save: {key} = {value}")
        else:
            set_setting(key, value)

    def _get(key: str) -> object:
        """Get a setting, checking dry-run in-memory values first."""
        if dry_run and key in dry_run_settings:
            return dry_run_settings[key]
        return get_setting(key)

    # 1. Projects directory
    current = get_setting("projects_dir")
    if current is not None:
        if dry_run:
            Console.success(f"projects_dir = {current}")
    else:
        default_dir = str(get_projects_dir())
        response = _prompt(
            INSTALL_SETTINGS_PROJECTS_DIR,
            f"Where is your projects root directory? [{default_dir}]: ",
            type="path",
            default=default_dir,
        ).strip()
        projects_dir = response or default_dir
        _save("projects_dir", str(Path(projects_dir).expanduser().resolve()))

    # 2. Plans directory
    current = get_setting("plans_dir")
    if current is not None:
        if dry_run:
            Console.success(f"plans_dir = {current}")
    else:
        Console.print("\nWhere should plan files go in your projects?")
        Console.print("  1) .plans/ (recommended)")
        Console.print("  2) plans/")
        Console.print("  3) Other (type your own)")
        response = _prompt(
            INSTALL_SETTINGS_PLANS_DIR,
            "Choice [1]: ",
            type="enum",
            default="1",
            validator=_plans_dir_answer,
        )

        if response == "1":
            _save("plans_dir", ".plans")
        elif response == "2":
            _save("plans_dir", "plans")
        elif response == "3":
            custom = _prompt(
                INSTALL_SETTINGS_PLANS_DIR_CUSTOM,
                "Plans directory name [.plans]: ",
                type="bare-dirname",
                default=".plans",
                validator=_bare_dirname,
            )
            _save("plans_dir", custom)
        else:
            _save("plans_dir", response)  # a directory name answered directly

    # 3. Plans gitignored
    current = get_setting("plans_gitignored")
    if current is not None:
        if dry_run:
            Console.success(f"plans_gitignored = {current}")
    else:
        plans_dir = _get("plans_dir")
        response = _prompt(
            INSTALL_SETTINGS_PLANS_GITIGNORED,
            f"Should {plans_dir}/ be tracked in git? [y/N]: ",
            type="yes_no",
            default=False,
        ).strip().lower()
        tracked = response in ("y", "yes")
        _save("plans_gitignored", not tracked)

    # 4. Plans completion behavior
    current = get_setting("plans_completion")
    if current is not None:
        if dry_run:
            Console.success(f"plans_completion = {current}")
    else:
        plans_dir = _get("plans_dir")
        Console.print(f"\nWhen a plan is completed, should the agent:")
        Console.print(f"  1) Archive to {plans_dir}/archive/ (recommended)")
        Console.print(f"  2) Delete the plan file")
        response = _prompt(
            INSTALL_SETTINGS_PLANS_COMPLETION,
            "Choice [1]: ",
            type="enum",
            default="1",
            choices=["1", "2"],
        ).strip()
        _save("plans_completion", "archive" if response == "1" else "delete")

    # 5. Pull request open mode (rendered into the git workflow rule)
    current = get_setting("pr_open_mode")
    if current is not None:
        if dry_run:
            Console.success(f"pr_open_mode = {current}")
    else:
        Console.print("\nWhen an agent opens a pull request, should it be:")
        Console.print("  1) Ready for review (recommended)")
        Console.print("  2) A draft first, marked ready later")
        response = _prompt(
            INSTALL_SETTINGS_PR_OPEN_MODE,
            "Choice [1]: ",
            type="enum",
            default="1",
            choices=["1", "2"],
        ).strip()
        _save("pr_open_mode", "ready" if response == "1" else "draft")


def _prompt_configurable_instructions(dry_run: bool = False) -> None:
    """Prompt user to configure per-agent instruction toggles.

    Checks each configurable instruction. If not yet configured, shows
    the prompt and lets the user choose per agent. If already configured,
    skips silently.

    Args:
        dry_run: If True, report what would happen without persisting.
    """
    from ..lib.configurable_instructions import (
        CONFIGURABLE_INSTRUCTIONS,
        get_all_agent_keys,
        get_agent_display_name,
        apply_instruction_config,
        scan_file_for_instruction,
        get_agent_global_file,
    )
    from ..lib.preferences import (
        is_instruction_configured,
        set_instruction_config,
    )
    from ..lib.tracking import list_repos as tracking_list_repos

    for key, instruction in CONFIGURABLE_INSTRUCTIONS.items():
        if is_instruction_configured(key):
            Console.success(f"{instruction['description']} (already configured)")
            continue

        # Show the prompt
        Console.print(instruction["prompt"])

        agent_keys = get_all_agent_keys()
        agent_configs = {}

        # Check which agents currently have the instruction
        for agent_key in agent_keys:
            display = get_agent_display_name(agent_key)
            global_file = get_agent_global_file(agent_key)
            has_it = False
            if global_file:
                has_it = scan_file_for_instruction(global_file, key)

            if has_it:
                hint = " (currently present)"
            else:
                hint = ""

            response = _prompt(
                configurable_instruction_prompt_id(key, agent_key),
                f"  Keep for {display}?{hint} {yes_no_hint(instruction['default_enabled'])}: ",
                type="yes_no",
                default=instruction["default_enabled"],
            ).strip().lower()

            if response == "":
                enabled = instruction["default_enabled"]
            elif response in ("y", "yes"):
                enabled = True
            elif response in ("n", "no"):
                enabled = False
            else:
                enabled = instruction["default_enabled"]

            agent_configs[agent_key] = enabled

        if dry_run:
            Console.info("Would save configurable instruction preferences:")
            for agent_key, enabled in agent_configs.items():
                display = get_agent_display_name(agent_key)
                status = "keep" if enabled else "remove"
                Console.info(f"  {display}: {status}")
        else:
            set_instruction_config(key, agent_configs)

            # Apply changes to all tracked repos
            tracked = tracking_list_repos()
            repo_paths = [r.path for r in tracked if r.exists]

            results = apply_instruction_config(
                key, agent_configs, repo_paths, dry_run=False
            )

            if results["removed"]:
                Console.success(
                    f"Removed instruction from {len(results['removed'])} file(s)"
                )
            if results["added"]:
                Console.success(
                    f"Added instruction to {len(results['added'])} file(s)"
                )
            if not results["removed"] and not results["added"]:
                Console.info("No changes needed")

        Console.print()


def _prompt_quality_settings(dry_run: bool = False) -> None:
    """Prompt for quality infrastructure settings.

    Handles port registry and scheduled test configuration. When scheduled
    tests are enabled, also prompts for report viewer and retention policy.

    Args:
        dry_run: If True, report what would happen without persisting.
    """
    from ..lib.preferences import get_preference, set_setting

    Console.subheader("Quality Infrastructure")

    # Helper: persist or report based on dry_run
    def _save(key: str, value: object) -> None:
        if dry_run:
            Console.info(f"Would save: {key} = {value}")
        else:
            set_setting(key, value)

    # Check if scheduled tests are enabled (from OPTIONAL_FEATURES prompt)
    scheduled_enabled = get_preference("scheduled_tests_enabled")
    if not scheduled_enabled:
        Console.info("Scheduled tests not enabled — skipping viewer/retention prompts.")
        return

    # Report viewer selection
    viewer_value = None
    try:
        from aec.lib.viewers import detect_viewers  # type: ignore[import-not-found]

        viewers = detect_viewers()
        if viewers:
            Console.print("\nAvailable report viewers:")
            for i, viewer in enumerate(viewers, 1):
                Console.print(f"  {i}) {viewer['display_name']}")
            Console.print(f"  {len(viewers) + 1}) None")
            choice = _prompt(
                INSTALL_QUALITY_REPORT_VIEWER,
                "Choose a viewer [1]: ",
                type="enum",
                default="1",
                choices=[str(i) for i in range(1, len(viewers) + 2)],
            ).strip()
            idx = int(choice) - 1
            if idx < len(viewers):
                viewer_value = viewers[idx]["key"]
        else:
            viewer_value = None
    except ImportError:
        Console.print(
            "\nEnter a command to open test reports (use {file} as placeholder),\n"
            'or "none" to skip:'
        )
        cmd = _prompt(
            INSTALL_QUALITY_REPORT_VIEWER_COMMAND,
            "Viewer command [none]: ",
            default="none",
        ).strip() or "none"
        if cmd.lower() != "none":
            viewer_value = cmd

    _save("report_viewer", viewer_value)

    # Report retention mode
    Console.print(
        "\nHow should test reports be managed?\n"
        "  1. Automatically prune after N days (default: 30)\n"
        "  2. Manage manually"
    )
    retention_choice = _prompt(
        INSTALL_QUALITY_REPORT_RETENTION_MODE,
        "Choice [1]: ",
        type="enum",
        default="1",
        choices=["1", "2"],
    ).strip()

    if retention_choice == "1":
        _save("report_retention_mode", "auto")
        days_str = _prompt(
            INSTALL_QUALITY_REPORT_RETENTION_DAYS,
            "Prune reports after how many days? [30]: ",
            type="int",
            default=30,
        )
        _save("report_retention_days", int(days_str))
    else:
        _save("report_retention_mode", "manual")


def _prompt_claude_statusline(repo_root: Path, dry_run: bool = False) -> None:
    """Offer AEC's Claude Code statusline when Claude Code is installed.

    Asked once: the answer is stored as ``settings.claude_statusline``. An
    existing ``statusLine`` in ~/.claude/settings.json is never overwritten,
    and neither is a ~/.claude/statusline.sh that AEC does not own.
    """
    import shutil

    from ..lib import CLAUDE_DIR, IS_WINDOWS, create_symlink, is_our_symlink
    from ..lib.atomic_write import atomic_write_json
    from ..lib.preferences import get_setting, set_setting

    if IS_WINDOWS or not agent_tools._is_claude_installed():
        return

    settings_path = CLAUDE_DIR / "settings.json"
    try:
        settings = (
            json.loads(settings_path.read_text(encoding="utf-8"))
            if settings_path.exists() else {}
        )
    except (json.JSONDecodeError, OSError) as exc:
        Console.warning(f"Could not read {settings_path} ({exc}) - skipping statusline")
        return
    if not isinstance(settings, dict):
        Console.warning(f"{settings_path} is not a JSON object - skipping statusline")
        return

    source = repo_root / ".claude" / "statusline.sh"
    target = CLAUDE_DIR / "statusline.sh"
    if "statusLine" in settings:
        if is_our_symlink(target) and target.resolve() != source.resolve():
            if dry_run:
                Console.info(f"Would repoint {target} -> {source}")
                return
            target.unlink()  # repo moved or recloned: repoint the managed link
            create_symlink(source, target)
        Console.success("Claude Code statusline already configured")
        return
    if get_setting("claude_statusline") is not None:
        return  # already answered; a removed statusLine is the user's choice

    answer = _prompt(
        INSTALL_CLAUDE_STATUSLINE,
        "Install the Claude Code statusline (model, context %, rate limits, "
        "git branch, project)? [y/N]: ",
        type="yes_no",
        default=False,
    ).strip().lower()
    wanted = answer in ("y", "yes")

    if dry_run:
        Console.info(f"Would {'install' if wanted else 'skip'} the Claude Code statusline")
        return
    if not wanted:
        set_setting("claude_statusline", False)
        Console.info(f"Skipped statusline (re-offer: {Console.cmd('aec config reset claude_statusline')})")
        return

    linked = target.is_symlink() and target.resolve() == source.resolve()
    if not linked and (target.exists() or target.is_symlink()) and not is_our_symlink(target):
        Console.warning(f"{target} exists and isn't AEC's - leaving statusline alone")
        return

    # Settings first: if that write fails, nothing has been changed yet.
    settings["statusLine"] = {"type": "command", "command": shlex.quote(str(target)), "padding": 0}
    try:
        atomic_write_json(settings_path.resolve(), settings)
    except OSError as e:
        Console.warning(f"Couldn't write {settings_path} ({e}) - statusline not installed")
        return

    if not linked:
        if target.is_symlink():
            target.unlink()  # stale AEC link (repo moved or recloned)
        if not create_symlink(source, target):
            Console.error(f"Failed to link {target} -> {source}")
            del settings["statusLine"]  # roll back so the next install re-offers
            atomic_write_json(settings_path.resolve(), settings)
            return
    set_setting("claude_statusline", True)
    Console.success(f"Claude Code statusline installed ({Console.path(target)})")
    if shutil.which("jq") is None:
        Console.warning("The statusline needs jq - install it (e.g. brew install jq)")


def install(dry_run: bool = False) -> None:
    """
    Full setup of agents-environment-config.

    This command:
    1. Initializes ~/.agents-environment-config/
    2. Updates git submodules (agents, skills)
    3. Generates .agent-rules/ from .cursor/rules/
    4. Sets up ~/.agent-tools/ structure

    Args:
        dry_run: If True, report what would happen without making changes.
    """
    Console.header("Agents Environment Config Setup")

    if dry_run:
        Console.warning("DRY RUN MODE - No changes will be made\n")

    repo_root = get_repo_root()
    if not repo_root:
        Console.error("Could not find agents-environment-config repository")
        Console.print("Make sure you're running this from within the repo or it's properly installed.")
        raise SystemExit(1)

    Console.print(f"Repository: {Console.path(repo_root)}")

    # Initialize AEC home directory
    with Console.section("Initializing configuration directory...", collapse=not dry_run):
        init_aec_home(dry_run)
        if not dry_run:
            Console.success("~/.agents-environment-config/ initialized")

    # Update submodules
    if is_git_repo(repo_root) and has_gitmodules(repo_root):
        with Console.section("Updating submodules...", collapse=not dry_run):
            # Initialize submodules
            success, message = init_submodules(repo_root, dry_run)
            if success:
                Console.success(message)
            else:
                Console.warning(f"Submodule init: {message}")

            # Update each submodule defined in sync-config.json
            _update_submodules_from_config(repo_root, dry_run)
    else:
        Console.info("Not a git repository or no submodules - skipping submodule update")

    # Generate .agent-rules/
    with Console.section("Generating .agent-rules/ directory...", collapse=not dry_run):
        cursor_rules = repo_root / ".cursor" / "rules"
        if cursor_rules.exists():
            rules.generate(dry_run)
        else:
            Console.warning(".cursor/rules/ not found - skipping rule generation")

    # Setup agent-tools
    with Console.section("Setting up ~/.agent-tools/ structure...", collapse=not dry_run):
        agent_tools.setup(dry_run)

    # Clean up legacy skill symlinks
    with Console.section("Cleaning up legacy symlinks...", collapse=not dry_run):
        _cleanup_legacy_symlinks(dry_run=dry_run)
        if not dry_run:
            Console.success("Legacy symlink cleanup complete")

    # Skills install/update step
    with Console.section("Skills management...", collapse=False):
        from . import skills
        skills.install_step(dry_run=dry_run)

    # Detect and display agents
    with Console.section("Detecting installed agents...", collapse=not dry_run):
        from ..lib import detect_agents
        detected = detect_agents()
        if detected:
            agent_names = ", ".join(detected.keys())
            Console.success(f"Found: {agent_names}")
            if not dry_run:
                Console.print("  During project setup, we'll create instruction files for these agents.")
        else:
            Console.warning("No supported agents detected.")

    # Claude Code statusline (interactive, Claude users only — never collapse)
    with Console.section("Claude Code Statusline", collapse=False):
        _prompt_claude_statusline(repo_root, dry_run)

    # Prompt for settings (interactive — never collapse)
    with Console.section("Configuration", collapse=False):
        _prompt_settings(dry_run, show_header=False)

    # Quality infrastructure preferences (interactive — never collapse)
    with Console.section("Quality Infrastructure", collapse=False):
        _prompt_quality_settings(dry_run)

    # Regenerate rules with new settings applied
    with Console.section("Applying settings to rules...", collapse=not dry_run):
        if not dry_run:
            cursor_rules_dir = repo_root / ".cursor" / "rules"
            if cursor_rules_dir.exists():
                rules.generate()
        else:
            Console.info("Would regenerate rules with applied settings")

    # Repair hook key casing in all tracked repos
    with Console.section("Repairing hook configurations...", collapse=not dry_run):
        from ..lib.tracking import list_repos as tracking_list_repos
        from ..lib.hooks import repair_hook_keys, AGENT_HOOK_CONFIGS

        tracked = tracking_list_repos()
        fixed_count = 0
        for repo in tracked:
            if not repo.exists:
                continue
            if dry_run:
                results = repair_hook_keys(repo.path)
                for agent_key, status in results.items():
                    if status == "fixed":
                        Console.warning(
                            f"Would fix hook key casing: {repo.path.name}/{AGENT_HOOK_CONFIGS[agent_key]['config_path']}"
                        )
                        fixed_count += 1
            else:
                results = repair_hook_keys(repo.path)
                for agent_key, status in results.items():
                    if status == "fixed":
                        Console.success(
                            f"Fixed hook key casing: {repo.path.name}/{AGENT_HOOK_CONFIGS[agent_key]['config_path']}"
                        )
                        fixed_count += 1

        if fixed_count == 0:
            Console.success("All hook configs use correct key casing")
        elif dry_run:
            Console.info(f"Would fix {fixed_count} hook config(s)")

    # Configure per-agent instructions (interactive — never collapse)
    with Console.section("Configurable Instructions", collapse=False):
        _prompt_configurable_instructions(dry_run)

    # Batch project setup (interactive — never collapse)
    _batch_project_setup(dry_run)

    # Final summary
    if dry_run:
        Console.header("DRY RUN COMPLETE")
        Console.warning("No changes were made.")
        Console.print("\nRun without --dry-run to apply changes.")
    else:
        Console.header("Setup Complete")
        Console.success("All components installed successfully!")
        Console.print()
        Console.print("What was set up:")
        Console.print(f"  - ~/.agents-environment-config/  (local config)")
        Console.print(f"  - ~/.agent-tools/                (shared agent content)")
        Console.print(f"  - ~/.claude/skills/              (installed skills)")
        Console.print(f"  - .agent-rules/                  (frontmatter-stripped rules)")
        Console.print()
        Console.print("Next steps:")
        Console.print(f"  1. Setup a project: {Console.cmd('aec repo setup <project>')}")
        Console.print(f"  2. Manage skills:   {Console.cmd('aec skills list')}")
        Console.print(f"  3. Check health:    {Console.cmd('aec doctor')}")
        Console.print()
