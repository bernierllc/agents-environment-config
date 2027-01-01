"""Repository setup commands: aec repo {setup|list|update}"""

import os
import re
import shutil
import stat
from pathlib import Path
from typing import Optional, List, Tuple

from ..lib import (
    Console,
    IS_MACOS,
    get_repo_root,
    require_repo_root,
    get_projects_dir,
    get_github_orgs,
    ensure_directory,
    copy_file,
    log_setup,
    is_logged,
    get_version,
    list_repos as tracking_list_repos,
    prune_stale as tracking_prune_stale,
    detect_agents,
    generate_raycast_script,
    VERSION,
    get_agent_files,
    get_gitignore_patterns,
    get_migration_files,
    AGENT_TOOLS_DIR,
)
from ..lib.prompt_catalog.install_flow_area import item_prompt_id
from ..lib.prompt_catalog.repo_area import (
    REPO_DISCOVER_SCAN,
    REPO_GIT_CODEOWNER,
    REPO_GIT_COMMIT_STRATEGY,
    REPO_GIT_ESSENTIALS,
    REPO_GIT_LICENSE_HOLDER,
    REPO_GIT_LICENSE_KIND,
    REPO_GIT_RUN_INIT,
    REPO_GIT_USE_GITHUB,
    REPO_HOOKS_EXISTING_CONFIG_PREFIX,
    REPO_HOOKS_LANGUAGES,
    REPO_HOOKS_MODE,
    REPO_PRUNE_CONFIRM,
    REPO_RAYCAST_GENERATE,
    REPO_RAYCAST_LAUNCHERS,
    REPO_SETUP_CREATE_DIRECTORY,
    REPO_SETUP_EXISTING_ACTION,
    REPO_SETUP_PROJECT_PATH,
    REPO_TEST_SUITES_SELECTION,
)
from ..lib.prompts import parse_selection, prompt, selection_validator
import subprocess
from ..lib.config import load_env_file
from ..lib.confine import escapes
from ..lib.errors import AecJsonError
from ..lib.git import clone_repo
from ..lib.git_providers import detect_git_provider, scan_git_essentials, GIT_PROVIDERS
from ..lib.git_setup import (
    DEFAULT_LICENSE_KIND,
    LICENSE_KINDS,
    build_composite_gitignore,
    ci_safe_commands,
    default_codeowner,
    default_copyright_holder,
    default_git_context,
    github_account_type,
    execute_commit_strategy,
    get_templates_root,
    github_owner,
    write_git_essential,
)

# Agent files derived from agents.json registry
AGENT_FILES = get_agent_files()


def _resolve_project_path(path_input: str) -> Path:
    """Resolve a project name or path to an absolute path."""
    p = Path(path_input).expanduser()

    # Check if it's an absolute path (works on both Unix and Windows)
    if p.is_absolute():
        return p.resolve()

    # If it looks like a relative path (contains separators or is . or ..),
    # resolve it relative to cwd instead of treating it as a project name
    if os.sep in path_input or path_input in (".", "..") or path_input.startswith(("./", "../")):
        return Path(path_input).resolve()

    # Otherwise, it's a project name - look in projects directory
    return get_projects_dir() / path_input


def _create_directories(project_dir: Path, dry_run: bool = False) -> None:
    """Create required directories in the project."""
    from ..lib.preferences import get_setting

    Console.subheader("Creating directories...")

    plans_dir = get_setting("plans_dir") or "plans"

    dirs = [
        project_dir / ".cursor" / "rules",
        project_dir / "docs",
        project_dir / plans_dir,
    ]

    for d in dirs:
        # Check if any ancestor is a file (not a directory)
        for ancestor in d.parents:
            if ancestor == project_dir:
                break
            if ancestor.exists() and not ancestor.is_dir():
                rel = ancestor.relative_to(project_dir)
                Console.error(
                    f"Cannot create {d.relative_to(project_dir)}: "
                    f"'{rel}' exists as a file, not a directory.\n"
                    f"Remove or rename it first, then re-run 'aec setup'."
                )
                raise SystemExit(1)

        if dry_run:
            if not d.exists():
                Console.info(f"Would create: {d}")
            else:
                Console.success(f"{d} (already exists)")
        else:
            ensure_directory(d)

    if not dry_run:
        Console.success(f"Created .cursor/rules/, docs/, {plans_dir}/")


AGENTS_MD_DOCS_URL = "https://code.claude.com/docs/en/memory#agents-md"


def _repo_layout(project_dir: Path) -> str:
    """The instructions layout this repo uses: its own if it has one, else the setting."""
    from ..lib.agents_md_layout import detect_layout
    from ..lib.preferences import get_setting

    layout = detect_layout(project_dir)
    if layout != "none":
        return layout
    return "agentinfo" if get_setting("instructions_layout") == "agentinfo" else "agents-md"


def _canonical_instructions_file(project_dir: Path) -> Path:
    """The file holding project-wide instructions: AGENTINFO.md in legacy repos, else AGENTS.md."""
    legacy = project_dir / "AGENTINFO.md"
    return legacy if legacy.exists() else project_dir / "AGENTS.md"


def _add_rules_reference(agents_md: Path, rules: str, dry_run: bool) -> None:
    """Append AEC's Rules Reference to an existing AGENTS.md that lacks one, since
    the per-agent files only import AGENTS.md. Nothing else in it is touched."""
    raw = agents_md.read_bytes().decode("utf-8")
    # The installed-rules path, not the heading: a user may have their own "Rules Reference".
    if "agent-tools/rules/agents-environment-config/" in raw:
        Console.skip("AGENTS.md already exists (skipping)")
        return
    if dry_run:
        Console.info("Would add the Rules Reference section to AGENTS.md")
        return
    nl = "\r\n" if "\r\n" in raw else "\n"
    agents_md.write_bytes((raw.rstrip() + nl * 2 + rules.replace("\n", nl) + nl).encode("utf-8"))
    Console.success("Added the Rules Reference section to AGENTS.md")


def _copy_agent_files(project_dir: Path, repo_root: Path, dry_run: bool = False) -> None:
    """Write missing agent instruction files in the repo's layout.

    Legacy (agentinfo) repos get the templates as-is. Everything else gets the
    AGENTS.md layout, rendered from the same templates by the migration transform.
    Existing files are never overwritten.
    """
    from ..lib.agents_md_layout import CURSOR_RULE, render_new_layout, split_stub

    Console.subheader("Copying agent files...")

    names = list(AGENT_FILES) + [CURSOR_RULE]
    templates = {}
    for name in names:
        source = repo_root / "templates" / name
        if source.exists():
            # bytes + decode keeps the template's line endings exactly
            templates[name] = source.read_bytes().decode("utf-8")
        else:
            Console.warning(f"{name} not found in templates/")

    layout = _repo_layout(project_dir)
    if layout == "agentinfo":
        contents = templates
    else:
        contents = render_new_layout(templates)
        # Files the transform leaves unchanged (none today) still come from the template.
        contents = {n: contents.get(n, t) for n, t in templates.items() if n != "AGENTINFO.md"}

    for name, text in contents.items():
        target = project_dir / name
        unsafe = escapes(project_dir, [target])
        if unsafe:  # a symlinked file or directory would send the write outside the repo
            Console.warning(f"Skipping {name}: {unsafe[0]}")
        elif name == "AGENTS.md" and layout != "agentinfo" and target.is_file():
            _add_rules_reference(target, split_stub(text)[0], dry_run)
        elif target.exists():
            Console.skip(f"{name} already exists (skipping)")
        elif dry_run:
            Console.info(f"Would create: {name}")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode("utf-8"))
            Console.success(f"Created {name}")

    if layout == "agentinfo":
        Console.info(
            "This repo uses the AGENTINFO.md layout. AGENTS.md can hold it instead: "
            "Codex and Cursor read AGENTS.md, and so does Claude Code"
        )
        Console.info(f"  ({AGENTS_MD_DOCS_URL}).")
        Console.info(
            f"  Switch with {Console.cmd('aec migrate agents-md')}; "
            f"undo any time with {Console.cmd('aec rollback')}."
        )


# Mapping of optional feature keys to their rule source files (relative to repo root)
OPTIONAL_RULE_FILES = {
    "leave-it-better": ".cursor/rules/general/leave-it-better.mdc",
}


def _copy_optional_rules(project_dir: Path, repo_root: Path, dry_run: bool = False) -> None:
    """Copy enabled optional rule files to the project."""
    from ..lib.preferences import get_preference

    for feature_key, rule_path in OPTIONAL_RULE_FILES.items():
        preference = get_preference(feature_key)

        # Only copy if explicitly enabled (True), skip if False or None
        if preference is not True:
            continue

        source = repo_root / rule_path
        if not source.exists():
            Console.warning(f"Optional rule source not found: {rule_path}")
            continue

        # Preserve the relative path structure under .cursor/rules/
        relative = Path(rule_path).relative_to(".cursor/rules")
        target = project_dir / ".cursor" / "rules" / relative

        if target.exists():
            Console.skip(f"{relative} already exists (skipping)")
        elif dry_run:
            Console.info(f"Would copy optional rule: {relative}")
        else:
            # Ensure parent directory exists
            ensure_directory(target.parent)

            if copy_file(source, target):
                Console.success(f"Added optional rule to .cursor/rules/{relative}")
            else:
                Console.error(f"Failed to copy optional rule: {relative}")


def _migrate_plans_dir(project_dir: Path, dry_run: bool = False) -> None:
    """Migrate legacy plans directories to the configured plans_dir.

    Checks for legacy locations (plans/, docs/plans/) and moves files
    to the target plans directory if they differ. Skips files that
    already exist in the target. Removes empty legacy dirs after migration.
    """
    from ..lib.preferences import get_setting

    plans_dir = get_setting("plans_dir") or "plans"
    target = project_dir / plans_dir

    legacy_dirs = [
        project_dir / "plans",
        project_dir / "docs" / "plans",
    ]

    for legacy in legacy_dirs:
        # Skip if legacy dir doesn't exist or has no files
        if not legacy.is_dir():
            continue

        # Skip if legacy IS the target (resolved to same path)
        if legacy.resolve() == target.resolve():
            continue

        files = list(legacy.iterdir())
        if not files:
            continue

        if not dry_run:
            # Ensure target directory exists
            ensure_directory(target)

        migrated = 0
        skipped = 0
        for item in files:
            dest = target / item.name
            if dest.exists():
                Console.skip(f"  {item.name} already exists in {plans_dir}/ (skipping)")
                skipped += 1
            elif dry_run:
                Console.info(f"  Would migrate: {item.name} -> {plans_dir}/")
                migrated += 1
            else:
                shutil.move(str(item), str(dest))
                migrated += 1

        if migrated:
            if dry_run:
                Console.info(
                    f"Would migrate {migrated} item(s) from {legacy.relative_to(project_dir)}/ to {plans_dir}/"
                )
            else:
                Console.success(
                    f"Migrated {migrated} item(s) from {legacy.relative_to(project_dir)}/ to {plans_dir}/"
                )
        if skipped:
            Console.info(f"Skipped {skipped} item(s) already in {plans_dir}/")

        # Remove empty legacy directory
        if not dry_run:
            remaining = list(legacy.iterdir())
            if not remaining:
                legacy.rmdir()
                Console.info(f"Removed empty {legacy.relative_to(project_dir)}/")


def _make_safe_name(project_name: str) -> str:
    """Convert a project name to a safe filename component (lowercase, alphanumeric, hyphens)."""
    safe = project_name.lower()
    safe = re.sub(r"[^a-z0-9-]", "-", safe)
    safe = re.sub(r"-+", "-", safe)
    safe = safe.strip("-")
    return safe


def _generate_raycast_scripts(
    project_dir: Path,
    project_name: str,
    repo_root: Path,
    dry_run: bool = False,
) -> None:
    """Detect installed agents and generate Raycast launcher scripts.

    Only runs on macOS since Raycast is a macOS application.
    """
    if not IS_MACOS:
        Console.info("Raycast is macOS only - skipping script generation on this platform.")
        return

    detected = detect_agents()

    if not detected:
        Console.warning("No supported agents detected on this machine.")
        Console.print("  Supported agents: claude, cursor, gemini, qwen, codex")
        Console.print("  Install an agent and re-run setup to generate Raycast scripts.")
        return

    Console.subheader("Detected agents:")
    for agent_name in detected:
        Console.success(agent_name)

    if dry_run:
        # Skip prompt, report what would happen
        raycast_dir = repo_root / "raycast_scripts"
        safe_name = _make_safe_name(project_name)
        script_count = 0

        for agent_name, agent_config in detected.items():
            script_path = raycast_dir / f"{agent_name}-{safe_name}.sh"
            Console.info(f"Would create script: {script_path}")
            script_count += 1

            if agent_config.get("has_resume", False):
                resume_path = raycast_dir / f"{agent_name}-{safe_name}-resume.sh"
                Console.info(f"Would create script: {resume_path}")
                script_count += 1

        Console.info(f"Would create {script_count} Raycast script(s)")
        return

    Console.print()
    response = prompt(
        REPO_RAYCAST_GENERATE,
        "Generate Raycast scripts for these agents? [Y/n]: ",
        type="yes_no",
        default=True,
    ).strip().lower()

    if response == "n":
        Console.warning("Skipped Raycast script generation.")
        return

    raycast_dir = repo_root / "raycast_scripts"
    raycast_dir.mkdir(exist_ok=True)

    safe_name = _make_safe_name(project_name)
    abs_project_path = str(project_dir.resolve())
    script_count = 0

    for agent_name, agent_config in detected.items():
        # Generate main script
        content = generate_raycast_script(
            agent_name=agent_name,
            agent_config=agent_config,
            project_name=project_name,
            project_path=abs_project_path,
            is_resume=False,
        )
        script_path = raycast_dir / f"{agent_name}-{safe_name}.sh"
        script_path.write_text(content)
        script_path.chmod(script_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        script_count += 1

        # Generate resume variant if supported
        if agent_config.get("has_resume", False):
            resume_content = generate_raycast_script(
                agent_name=agent_name,
                agent_config=agent_config,
                project_name=project_name,
                project_path=abs_project_path,
                is_resume=True,
            )
            resume_path = raycast_dir / f"{agent_name}-{safe_name}-resume.sh"
            resume_path.write_text(resume_content)
            resume_path.chmod(resume_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            script_count += 1

    Console.success(f"Created {script_count} Raycast script(s) in {raycast_dir}")


def _update_gitignore(project_dir: Path, dry_run: bool = False) -> None:
    """Update .gitignore with agent file patterns."""
    Console.subheader("Updating .gitignore...")

    gitignore_path = project_dir / ".gitignore"

    # Read existing content
    existing_patterns: set[str] = set()
    if gitignore_path.exists():
        existing_patterns = set(gitignore_path.read_text().strip().split("\n"))

    # Add missing patterns (call at runtime, not module-level, so settings are fresh)
    gitignore_patterns = get_gitignore_patterns()
    added = []
    for pattern in gitignore_patterns:
        if pattern not in existing_patterns:
            existing_patterns.add(pattern)
            added.append(pattern)

    if not added:
        Console.info("All patterns already present")
        return

    if dry_run:
        for pattern in added:
            Console.info(f"Would add to .gitignore: {pattern}")
    else:
        with open(gitignore_path, "a") as f:
            for pattern in added:
                f.write(f"{pattern}\n")
                Console.success(f"Added {pattern}")


def _needs_migration(project_dir: Path) -> bool:
    """Check if project needs migration to ~/.agent-tools/ references."""
    for filename in get_migration_files():
        filepath = project_dir / filename
        if filepath.exists():
            content = filepath.read_text()
            # Old format: .cursor/rules/*.mdc
            if ".cursor/rules" in content and ".mdc" in content:
                return True
            # Intermediate format: .agent-rules/ (local, not home dir)
            if ".agent-rules/" in content and "~/.agent-tools/" not in content:
                return True
    return False


def _migrate_agent_files(project_dir: Path, dry_run: bool = False) -> int:
    """Migrate agent files to ~/.agent-tools/ references."""
    import re

    home_rules = "~/.agent-tools/rules/agents-environment-config"

    Console.subheader("Checking for path migrations...")
    changes = 0

    for filename in get_migration_files():
        filepath = project_dir / filename

        if not filepath.exists():
            continue
        unsafe = escapes(project_dir, [filepath])
        if unsafe:  # a linked file would send the edit outside the repo
            Console.warning(f"Skipping {filename}: {unsafe[0]}")
            continue

        content = filepath.read_text()
        needs_update = False

        # Check for old .cursor/rules/*.mdc format
        if ".cursor/rules" in content and ".mdc" in content:
            needs_update = True

        # Check for intermediate .agent-rules/ format (local, not home dir)
        if ".agent-rules/" in content and "~/.agent-tools/" not in content:
            needs_update = True

        if needs_update:
            if dry_run:
                Console.warning(f"Would update: {filename}")
                changes += 1
            else:
                new_content = content

                # Phase 1: .cursor/rules/*.mdc -> home dir paths
                new_content = re.sub(
                    r'\.cursor/rules/([^`]*?)\.mdc',
                    home_rules + r'/\1.md',
                    new_content
                )
                new_content = new_content.replace(
                    "Read relevant `.cursor/rules",
                    f"Read relevant `{home_rules}"
                )
                new_content = new_content.replace(
                    "Rules are organized in `.cursor/rules",
                    f"Rules are organized in `{home_rules}"
                )

                # Phase 2: .agent-rules/ -> home dir paths
                new_content = re.sub(
                    r'(?<!\~/)\.agent-rules/([^`]*?)\.md',
                    home_rules + r'/\1.md',
                    new_content
                )
                new_content = new_content.replace(
                    "Read relevant `.agent-rules",
                    f"Read relevant `{home_rules}"
                )
                new_content = new_content.replace(
                    "Rules are organized in `.agent-rules",
                    f"Rules are organized in `{home_rules}"
                )

                filepath.write_text(new_content)
                Console.success(f"Updated {filename}")
                changes += 1
        else:
            Console.success(f"{filename} already up to date")

    return changes


def _setup_lint_hooks(project_dir: Path, batch: bool = False) -> None:
    """Configure lint hooks for detected AI agents.

    Detects languages in the project, determines which agents support hooks,
    and writes hook configuration files for each qualifying agent.

    Args:
        project_dir: Path to the project root directory.
        batch: If True, skip interactive prompts and use all detected languages.
    """
    from ..lib.preferences import get_setting, set_setting
    from ..lib.hooks import (
        LANGUAGE_HOOKS,
        AGENT_HOOK_CONFIGS,
        detect_languages,
        write_hook_config,
    )

    Console.subheader("Setting up lint hooks...")

    # Step 1: Get or prompt for hook_mode
    hook_mode = get_setting("hook_mode")
    if hook_mode is None:
        if batch:
            hook_mode = "auto"
        else:
            Console.print("\nLint hook mode determines when hooks are installed:")
            Console.print("  1) auto     - Install hooks for all detected languages")
            Console.print("  2) per-repo - Ask which languages per project")
            Console.print("  3) never    - Never install lint hooks")
            Console.print()
            choice = prompt(
                REPO_HOOKS_MODE,
                "Choose hook mode [1]: ",
                default="1",
                choices=["1", "2", "3", ""],
            ).strip() or "1"

            mode_map = {"1": "auto", "2": "per-repo", "3": "never"}
            hook_mode = mode_map.get(choice, "auto")

        set_setting("hook_mode", hook_mode)
        Console.info(f"Saved hook_mode={hook_mode}")

    # Step 2: If never, bail out
    if hook_mode == "never":
        Console.skip("Lint hooks disabled (hook_mode=never)")
        return

    # Step 3: Detect languages
    languages = detect_languages(project_dir)
    if not languages:
        Console.info("No supported languages detected, skipping lint hooks")
        return

    # Step 4: Determine which languages to use
    if hook_mode == "auto" or batch:
        selected_languages = languages
    else:
        # per-repo mode: prompt user
        Console.print("\nDetected languages:")
        for i, lang in enumerate(languages, 1):
            display = LANGUAGE_HOOKS[lang]["display_name"]
            Console.print(f"  {i}) {display}")
        Console.print()

        choice = prompt(
            REPO_HOOKS_LANGUAGES,
            "Select languages for lint hooks (comma-separated numbers, 'all', or 'none') [all]: ",
            default="all",
            validator=selection_validator(len(languages)),
        )
        indices = parse_selection(choice, len(languages))
        if not indices:
            Console.skip("No languages selected, skipping lint hooks")
            return
        selected_languages = [languages[i - 1] for i in indices]

    # Step 5: Gather commands for selected languages
    commands = [LANGUAGE_HOOKS[lang]["command"] for lang in selected_languages]

    # Step 6: Detect agents and filter to those with hook support
    detected = detect_agents()
    qualifying_agents = {
        name: config
        for name, config in detected.items()
        if config.get("supports_hooks") and name in AGENT_HOOK_CONFIGS
    }

    if not qualifying_agents:
        Console.info("No agents with hook support detected")
        return

    # Step 7: Write hook configs for each qualifying agent
    for agent_key in qualifying_agents:
        agent_config_path = project_dir / AGENT_HOOK_CONFIGS[agent_key]["config_path"]

        if agent_config_path.exists() and hook_mode == "per-repo" and not batch:
            Console.print(f"\n{agent_key}: {agent_config_path.name} already exists")
            Console.print("  1) Skip")
            Console.print("  2) Merge hooks into existing config")
            Console.print("  3) Show config (don't write)")
            Console.print()
            action = prompt(
                item_prompt_id(REPO_HOOKS_EXISTING_CONFIG_PREFIX, agent_key),
                "Choice [1]: ",
                default="1",
                choices=["1", "2", "3", ""],
            ).strip() or "1"

            action_map = {"1": "skip", "2": "merge", "3": "show"}
            mode = action_map.get(action, "skip")
        else:
            mode = "auto"

        result = write_hook_config(project_dir, agent_key, commands, mode=mode)

        if result == "created":
            Console.success(f"Created {AGENT_HOOK_CONFIGS[agent_key]['config_path']}")
        elif result == "merged":
            Console.success(f"Merged hooks into {AGENT_HOOK_CONFIGS[agent_key]['config_path']}")
        elif result == "skipped":
            Console.skip(f"Skipped {agent_key} (config already exists)")
        elif result == "exists":
            Console.skip(f"Skipped {agent_key} (config already exists)")
        elif result == "show":
            from ..lib.hooks import generate_hook_config
            import json
            config = generate_hook_config(agent_key, commands)
            Console.print(f"\n{agent_key} hook config:")
            Console.print(json.dumps(config, indent=2))


def _create_or_update_aec_json(
    project_dir: Path,
    dry_run: bool = False,
) -> Optional[dict]:
    """Create or load .aec.json for the project.

    Args:
        project_dir: Path to the project root.
        dry_run: If True, report what would happen without making changes.

    Returns:
        The loaded or created aec_json data dict, or None if the existing file
        cannot be read and so must be left alone.
    """
    from ..lib.aec_json import read_aec_json, create_skeleton

    with Console.section("Project configuration (.aec.json)"):
        try:
            aec_data = read_aec_json(project_dir)
        except AecJsonError as exc:
            Console.warning(str(exc))
            Console.warning(
                "Leaving .aec.json unchanged: skipping test suite detection and port registration."
            )
            return None
        if aec_data is not None:
            Console.info("Found existing .aec.json")
        else:
            aec_data = create_skeleton(project_dir.name)
            if dry_run:
                Console.info("Would create .aec.json")
            else:
                Console.success("Created .aec.json")

    return aec_data


def _detect_and_prompt_test_suites(
    project_dir: Path,
    aec_data: dict,
    dry_run: bool = False,
    batch_mode: bool = False,
) -> dict:
    """Detect test frameworks and scripts, optionally prompt user to select.

    Args:
        project_dir: Path to the project root.
        aec_data: Current .aec.json data.
        dry_run: If True, report what would happen without making changes.
        batch_mode: If True, use all detected as defaults (no prompts).

    Returns:
        Updated aec_data dict.
    """
    from ..lib.test_detection import detect_test_frameworks, scan_test_scripts
    from ..lib.aec_json import update_test_section

    with Console.section("Test suite detection"):
        frameworks = detect_test_frameworks(project_dir)
        scripts = scan_test_scripts(project_dir)

        if not frameworks and not scripts:
            Console.info("No test frameworks or scripts detected")
            return aec_data

        # Display findings
        if frameworks:
            Console.subheader("Detected test frameworks:")
            for fw in frameworks:
                Console.success(f"{fw['display_name']} ({fw['detected_by']})")

        if scripts:
            Console.subheader("Found test scripts:")
            for script in scripts:
                Console.print(f"  \u2022 {script['name']} \u2192 {script['command']}")

        # Build candidate suites from scripts (these are the actionable items)
        candidates = [
            {"name": s["name"], "command": s["command"], "source": s["source"]}
            for s in scripts
        ]

        # In batch mode or dry_run, use all candidates
        if batch_mode or dry_run:
            selected = candidates
            if dry_run and candidates:
                Console.info(f"Would add {len(candidates)} test suite(s) to .aec.json")
        elif candidates:
            # Interactive selection
            Console.print()
            Console.print("Which should be included in .aec.json test suites?")
            for i, c in enumerate(candidates, 1):
                Console.print(f"  {i}) {c['name']} \u2192 {c['command']}")
            Console.print(f"  Type 'all' for all, 'none' to skip")
            Console.print()

            choice = prompt(
                REPO_TEST_SUITES_SELECTION,
                "Selection (comma-separated numbers, 'all', or 'none') [all]: ",
                default="all",
                validator=selection_validator(len(candidates)),
            )
            selected = [candidates[i - 1] for i in parse_selection(choice, len(candidates))]
        else:
            selected = []

        if selected:
            # Convert list of candidates to suites dict keyed by name
            suites_dict = {
                s["name"]: {"command": s["command"], "cleanup": None}
                for s in selected
            }
            aec_data = update_test_section(aec_data, suites=suites_dict)
            if not dry_run:
                Console.success(f"Added {len(selected)} test suite(s)")

    return aec_data


def _register_ports(
    project_dir: Path,
    aec_data: dict,
    dry_run: bool = False,
) -> None:
    """Register project ports in the central registry if enabled.

    Args:
        project_dir: Path to the project root.
        aec_data: Current .aec.json data.
        dry_run: If True, report what would happen without making changes.
    """
    from ..lib.preferences import get_preference
    from ..lib.ports import load_registry, save_registry, register_port, check_conflicts
    from ..lib.config import AEC_PORTS_REGISTRY

    port_enabled = get_preference("port_registry_enabled")
    if not port_enabled:
        return

    ports = aec_data.get("ports", {})
    if not ports:
        return

    with Console.section("Port registration"):
        if dry_run:
            Console.info(f"Would register {len(ports)} port(s)")
            return

        registry = load_registry(AEC_PORTS_REGISTRY)
        project_path = str(project_dir.resolve())

        # Check for conflicts first
        conflicts = check_conflicts(registry, ports, project_path)
        for conflict in conflicts:
            Console.warning(
                f"Port {conflict['port']} ({conflict['key']}) conflicts with "
                f"{conflict['existing_project']}"
            )

        # Register non-conflicting ports
        conflict_ports = {c["port"] for c in conflicts}
        project_name = project_dir.name
        registered = 0
        for key_name, spec in ports.items():
            port_num = spec.get("port") if isinstance(spec, dict) else spec
            if port_num and port_num not in conflict_ports:
                result = register_port(
                    registry, port_num, project_name, project_path, key_name,
                    protocol=spec.get("protocol", "") if isinstance(spec, dict) else "",
                    description=spec.get("description", "") if isinstance(spec, dict) else "",
                )
                if result == "registered":
                    registered += 1

        if registered:
            save_registry(registry, AEC_PORTS_REGISTRY)
            Console.success(f"Registered {registered} port(s)")


def _sync_installed_section(aec_data: dict) -> dict:
    """Sync the installed section from the manifest into aec_data.

    Args:
        aec_data: Current .aec.json data.

    Returns:
        Updated aec_data dict.
    """
    from ..lib.aec_json import update_installed_section

    try:
        from ..lib.manifest_v2 import load_manifest
        from ..lib.config import INSTALLED_MANIFEST_V2
        manifest = load_manifest(INSTALLED_MANIFEST_V2)
    except (ImportError, OSError, ValueError):
        return aec_data

    if not manifest:
        return aec_data

    installed = {
        "skills": manifest["global"]["skills"],
        "rules": manifest["global"]["rules"],
        "agents": manifest["global"]["agents"],
    }
    aec_data = update_installed_section(aec_data, installed)
    return aec_data


def _manage_aec_json_gitignore_step(
    project_dir: Path,
    dry_run: bool = False,
) -> None:
    """Add or remove .aec.json from .gitignore based on settings.

    Args:
        project_dir: Path to the project root.
        dry_run: If True, report what would happen without making changes.
    """
    from ..lib.preferences import get_setting
    from ..lib.aec_json import manage_aec_json_gitignore

    should_ignore = get_setting("aec_json_gitignored")
    if should_ignore is None:
        should_ignore = False  # Default: .aec.json is committed to git

    if dry_run:
        action = "gitignore" if should_ignore else "track"
        Console.info(f"Would {action} .aec.json")
        return

    manage_aec_json_gitignore(project_dir, should_ignore)


_PORT_SECTION_BODY = """## Port Registry

This project's ports are registered with AEC. Before assigning new ports,
check `aec ports list` to see all registered ports and avoid conflicts.

To register new ports:
1. Add them to `.aec.json` in the `ports` section
2. Run `aec ports register` to register them centrally

Port assignments use first-come-first-served. See `.aec.json` for this
project's current port assignments.
"""
_PORT_START = "<!-- aec-port-registry:start -->"
_PORT_END = "<!-- aec-port-registry:end -->"


def _inject_port_registry(
    project_dir: Path,
    dry_run: bool = False,
) -> None:
    """Keep the canonical instructions file's Port Registry section in step with the preference.

    The canonical file is AGENTINFO.md in legacy repos and AGENTS.md otherwise.

    The always-applied port-management rule only applies where this section
    exists, so it is added when the registry is enabled and removed when the
    user turns it off. Only the block AEC wrote is removed: the marked block,
    or the exact unmarked text older versions appended. A section the user
    wrote themselves is left alone.

    A repo with ``"port_registry": false`` in its .aec.json never gets the
    block added.

    Args:
        project_dir: Path to the project root.
        dry_run: If True, report what would happen without making changes.
    """
    from ..lib.aec_json import read_aec_json
    from ..lib.preferences import get_preference

    port_enabled = get_preference("port_registry_enabled")
    agentinfo_path = _canonical_instructions_file(project_dir)
    name = agentinfo_path.name
    if port_enabled is None or not agentinfo_path.exists():
        return
    unsafe = escapes(project_dir, [agentinfo_path])
    if unsafe:  # a linked file would send the edit outside the repo
        Console.warning(f"Skipping the Port Registry section in {name}: {unsafe[0]}")
        return

    content = agentinfo_path.read_text()
    if not port_enabled:
        stripped = re.sub(
            r"\n?" + re.escape(_PORT_START) + r".*?" + re.escape(_PORT_END) + r"\n?", "", content, flags=re.S
        ).replace("\n" + _PORT_SECTION_BODY, "")
        if stripped == content:
            return
        if dry_run:
            Console.info(f"Would remove Port Registry section from {name}")
            return
        agentinfo_path.write_text(stripped.rstrip("\n") + "\n")
        Console.success(f"Removed Port Registry section from {name} (registry disabled)")
        return

    # The rule gates on the marker, so a user-written section without it
    # still gets AEC's block, and an unmarked legacy block is migrated.
    if _PORT_START in content:
        return
    # A missing marker cannot tell "never added" from "declined"; the repo says which.
    try:
        opt = (read_aec_json(project_dir) or {}).get("port_registry")
    except AecJsonError as exc:
        Console.warning(f"Skipping the Port Registry section in {name}: {exc}")
        return
    if opt is False:
        return
    if opt is not None and not isinstance(opt, bool):
        Console.warning(f'Ignoring "port_registry" in .aec.json: use true or false, not {opt!r}')
    block = f"{_PORT_START}\n{_PORT_SECTION_BODY}{_PORT_END}\n"
    legacy = "\n" + _PORT_SECTION_BODY
    if dry_run:
        Console.info(f"Would add Port Registry section to {name}")
        return
    if legacy in content:
        agentinfo_path.write_text(content.replace(legacy, "\n" + block, 1))
    else:
        with open(agentinfo_path, "a") as f:
            f.write("\n" + block)
    Console.success(f"Added Port Registry section to {name}")


def _run_git_phase(project_dir: Path) -> dict:
    """Run early git detection and essentials checklist.

    Returns git_config dict with keys:
        git_enabled: bool
        provider: str | None
        items_to_create: list[str]
    """
    def _agent_name() -> str:
        agents = detect_agents()
        return next(iter(agents.keys()), "your AI agent") if agents else "your AI agent"

    provider = detect_git_provider(project_dir)

    if provider is None:
        # No git detected
        Console.print("\n  Git not detected in this project.")
        response = prompt(
            REPO_GIT_USE_GITHUB,
            "  Do you intend to use GitHub? [Y/n]: ",
            type="yes_no",
            default=True,
        ).strip().lower()

        if response in ("", "y", "yes"):
            use_init = prompt(
                REPO_GIT_RUN_INIT,
                "  Want AEC to run git init? [Y/n]: ",
                type="yes_no",
                default=True,
            ).strip().lower()

            if use_init in ("", "y", "yes"):
                result = subprocess.run(
                    ["git", "init"], cwd=project_dir, capture_output=True, text=True
                )
                if result.returncode == 0:
                    Console.success("git init completed.")
                    provider = "github"
                else:
                    Console.warning(f"git init failed: {result.stderr.strip()}")
                    Console.print(
                        "  Make sure git is installed: brew install git (macOS) / apt install git (Linux)"
                    )
                    Console.print(f"  Ask {_agent_name()} to help troubleshoot if this doesn't help.")
                    return {"git_enabled": False, "provider": None, "items_to_create": []}
        else:
            return {"git_enabled": False, "provider": None, "items_to_create": []}

    if provider == "unknown":
        Console.warning(
            "Git detected but provider not identified — skipping git essentials.\n"
            "  To add support for your provider, see:\n"
            "  docs/contributors/adding-git-provider-support.md"
        )
        return {"git_enabled": False, "provider": "unknown", "items_to_create": []}

    # Provider known — scan and show checklist
    Console.print(f"\n  Git detected: {GIT_PROVIDERS[provider]['display_name']}")
    scan = scan_git_essentials(project_dir, provider)

    found = [k for k, v in scan.items() if v == "found"]
    missing = [k for k, v in scan.items() if v == "missing"]

    if found:
        Console.print("\n  Already present:")
        for key in found:
            display = GIT_PROVIDERS[provider]["essentials"][key]["display"]
            Console.print(f"    ✓ {display}")

    if not missing:
        Console.success("All git essentials are present.")
        return {"git_enabled": True, "provider": provider, "items_to_create": []}

    Console.print("\n  Missing git essentials:")
    for i, key in enumerate(missing, 1):
        display = GIT_PROVIDERS[provider]["essentials"][key]["display"]
        Console.print(f"    [{i}] {display}")

    response = prompt(
        REPO_GIT_ESSENTIALS,
        "\n  Select items for AEC to create\n"
        "  (comma-separated numbers, 'all', or 'none') [all]: ",
        default="all",
        validator=selection_validator(len(missing)),
    )
    items_to_create = [missing[i - 1] for i in parse_selection(response, len(missing))]

    return {"git_enabled": True, "provider": provider, "items_to_create": items_to_create}


def _detect_gitignore_inputs(project_dir: Path) -> Tuple[List[str], List[str]]:
    """Return (languages, test framework keys) used to build the composite .gitignore.

    Framework keys match the ``frameworks`` section of gitignore_supported.json.
    """
    from ..lib import detect_languages
    from ..lib.test_detection import detect_test_frameworks

    languages = list(detect_languages(project_dir) or [])
    frameworks = [fw["key"] for fw in (detect_test_frameworks(project_dir) or [])]
    return languages, frameworks


def _git_essentials_context(project_dir: Path, items: List[str], test_commands: List[str]) -> dict:
    """Ask for the values only the user knows, then build the template context."""
    holder = codeowner = None
    license_kind = DEFAULT_LICENSE_KIND
    if "license" in items:
        license_kind = prompt(
            REPO_GIT_LICENSE_KIND,
            f"  LICENSE kind ({' or '.join(LICENSE_KINDS)}) [{DEFAULT_LICENSE_KIND}]: ",
            type="enum",
            default=DEFAULT_LICENSE_KIND,
            choices=list(LICENSE_KINDS),
        )
        guess = default_copyright_holder(project_dir)
        holder = prompt(
            REPO_GIT_LICENSE_HOLDER,
            f"  LICENSE copyright holder [{guess}]: ",
            default=guess,
            validator=_validate_single_line,
        ).strip() or guess
    if "codeowners" in items:
        owner = default_codeowner(project_dir)
        guess = f"@{owner}" if owner else "none"
        org = github_owner(project_dir)
        org = org if github_account_type(org) == "Organization" else ""
        answer = prompt(
            REPO_GIT_CODEOWNER,
            f"  Default code owner for CODEOWNERS ('@user', '@org/team', or 'none') [{guess}]: ",
            default=guess,
            validator=lambda v: _validate_codeowner(v, org=org),
        ).strip()
        codeowner = "" if answer.lower() == "none" else answer
    return default_git_context(
        project_dir,
        test_commands=test_commands,
        copyright_holder=holder,
        license_kind=license_kind,
        codeowner=codeowner,
        with_ci="ci_workflow" in items,
    )


def _validate_single_line(value: str) -> str:
    """The holder is written into LICENSE text, so it is one line of plain text."""
    # splitlines() also breaks on U+0085/U+2028/U+2029, which the regex alone would let through.
    if re.search(r"[\x00-\x1f\x7f]", value) or value != "".join(value.splitlines()):
        raise ValueError("must be a single line without control characters")
    return value


def _validate_codeowner(value: str, org: str = "") -> str:
    value = value.strip()
    if org and value.lower() == f"@{org}".lower():
        raise ValueError(
            f"@{org} is an organization, which CODEOWNERS ignores; use a user or @{org}/<team>"
        )
    if value.lower() == "none" or re.fullmatch(r"@[\w.-]+(/[\w.-]+)?", value):
        return value
    raise ValueError(f"{value!r} is not '@user', '@org/team', or 'none'")


def _git_essentials_review_notes(items: List[str], context: dict, test_commands: List[str]) -> List[str]:
    notes = []
    if "README.md" in items:
        notes.append("README.md: replace the placeholder description and usage sections")
    if "ci_workflow" in items:
        usable = ci_safe_commands(test_commands)
        dropped = list(dict.fromkeys(c for c in test_commands if c not in usable and c.strip()))
        if dropped:
            notes.append(
                ".github/workflows/ci.yml: left out test command(s) spanning multiple "
                f"lines: {', '.join(repr(c) for c in dropped)}"
            )
        if not usable:
            notes.append(
                ".github/workflows/ci.yml: no test suite detected; add your test command "
                "(the step currently only emits a warning)"
            )
    if "codeowners" in items and context["codeowners_rule"].startswith("#"):
        notes.append(".github/CODEOWNERS: no owner set; the rule is commented out")
    return notes


def _create_git_essentials(
    project_dir: Path,
    git_config: dict,
    detected_languages: List[str],
    detected_frameworks: List[str],
    dry_run: bool,
    test_commands: Optional[List[str]] = None,
) -> None:
    """Create selected git essentials and execute the commit strategy."""
    if not git_config.get("git_enabled") or not git_config.get("items_to_create"):
        return

    templates_dir = get_templates_root()
    provider = git_config["provider"]
    items = git_config["items_to_create"]
    agent_name = next(iter(detect_agents().keys()), "your AI agent")

    created_files: List[str] = []
    if ".gitignore" in items:
        if not dry_run:
            content = build_composite_gitignore(detected_languages, detected_frameworks, templates_dir)
            gitignore_path = project_dir / ".gitignore"
            if gitignore_path.exists():
                existing = gitignore_path.read_text()
                if "# AEC" not in existing:
                    gitignore_path.write_text(existing + "\n" + content)
                    Console.success(".gitignore updated with language patterns and AEC section")
                    created_files.append(".gitignore")
            else:
                gitignore_path.write_text(content)
                Console.success(".gitignore created")
                created_files.append(".gitignore")
        else:
            Console.info("Would create/update .gitignore with language-aware patterns")

    other_items = [i for i in items if i != ".gitignore"]
    context = None if dry_run else _git_essentials_context(project_dir, other_items, test_commands or [])
    for key in other_items:
        if dry_run:
            display = GIT_PROVIDERS[provider]["essentials"][key]["display"]
            Console.info(f"Would create: {display}")
            continue
        written = write_git_essential(project_dir, key, provider, templates_dir, context)
        if written:
            tpl = GIT_PROVIDERS[provider]["essentials"][key]["template"]
            rel = tpl[len(f"{provider}/"):] if tpl else key
            Console.success(f"Created: {rel}")
            created_files.append(rel)

    if dry_run or not created_files:
        return

    review = _git_essentials_review_notes(other_items, context, test_commands or [])
    if review:
        Console.print("\n  Review before committing (AEC can't fill these in for you):")
        for note in review:
            Console.print(f"    - {note}")

    Console.print("\n  How should AEC handle git commits for files it created?")
    Console.print("    1. One commit at the end [default]")
    Console.print("    2. Incremental commits per file")
    Console.print("    3. Stage only (git add, you commit)")
    Console.print("    4. No git operations")
    choice = prompt(
        REPO_GIT_COMMIT_STRATEGY,
        "  Choice [1]: ",
        default="1",
        choices=["1", "2", "3", "4", ""],
    ).strip()

    strategy_map = {"1": "one_commit", "2": "incremental", "3": "stage_only", "4": "none", "": "one_commit"}
    strategy = strategy_map.get(choice, "one_commit")
    execute_commit_strategy(project_dir, created_files, strategy, agent_name)


def setup(
    path: Optional[str] = None,
    skip_raycast: bool = False,
    batch: bool = False,
    dry_run: bool = False,
) -> None:
    """Setup a project with agent files.

    Args:
        path: Project name or path. If None, prompts interactively.
        skip_raycast: Skip Raycast script creation.
        batch: Batch mode (skip interactive prompts for already-setup projects).
        dry_run: If True, report what would happen without making changes.
    """
    Console.header("Repository Setup")

    # Load .env from repo root (matches bash script behavior)
    load_env_file()

    if path is None:
        path = prompt(
            REPO_SETUP_PROJECT_PATH,
            "Enter project name or path: ",
        ).strip()
        if not path:
            Console.error("No project specified")
            raise SystemExit(1)

    if dry_run:
        Console.warning("DRY RUN MODE - No changes will be made\n")

    repo_root = require_repo_root()

    Console.print(f"Template source: {Console.path(repo_root)}")

    # Check that aec install has been run (rules must exist in home dir)
    rules_install_dir = AGENT_TOOLS_DIR / "rules" / "agents-environment-config"
    if not rules_install_dir.exists():
        Console.error(
            "Agent rules not installed. "
            "Agent files reference rules in ~/.agent-tools/rules/agents-environment-config/ "
            "which does not exist."
        )
        Console.print(f"\nRun this first: {Console.cmd('aec install')}")
        raise SystemExit(1)

    # Resolve path
    project_dir = _resolve_project_path(path)
    project_name = project_dir.name

    Console.print(f"\nProject: {Console.path(project_name)}")
    Console.print(f"Directory: {Console.path(project_dir)}")

    # Check if already set up
    if is_logged(project_dir):
        old_version = get_version(project_dir) or "unknown"

        if dry_run:
            Console.info(f"Previously set up (version {old_version})")
            Console.info("Would check for updates")
            update(str(project_dir), dry_run=True, update_all=False)
            return

        if batch:
            # In batch mode, silently run update instead of showing interactive menu
            Console.info(f"  {project_dir.name}: updating (was {old_version})")
            update(str(project_dir), dry_run=False, update_all=False)
            return

        Console.info(f"Previously set up (version {old_version})")
        Console.print("\nOptions:")
        Console.print("  1) Check for updates (recommended)")
        Console.print("  2) Fresh setup (skip existing files)")
        Console.print("  3) Cancel")
        Console.print()

        choice = prompt(
            REPO_SETUP_EXISTING_ACTION,
            "Choice [1]: ",
            default="1",
            choices=["1", "2", "3", ""],
        ).strip() or "1"

        if choice == "1":
            update(str(project_dir), dry_run=False, update_all=False)
            return
        elif choice == "3":
            Console.warning("Cancelled")
            return

    # Check if directory exists
    if not project_dir.exists():
        if dry_run:
            Console.info(f"Directory does not exist: {project_dir}")
            Console.info("Would attempt to clone or create directory")
            return

        Console.warning("Directory does not exist.")

        # Try to clone from GitHub
        cloned = False
        for org in get_github_orgs():
            Console.info(f"Trying to clone from {org}/{project_name}...")
            success, message = clone_repo(org, project_name, project_dir)
            if success:
                Console.success(message)
                cloned = True
                break

        if not cloned:
            response = prompt(
                REPO_SETUP_CREATE_DIRECTORY,
                "Create new directory? [y/N]: ",
                type="yes_no",
                default=False,
            ).strip().lower()

            if response == "y":
                project_dir.mkdir(parents=True)
                Console.success("Created directory")
            else:
                Console.error("Aborted")
                return

    # Run git setup phase (early — gates all later git-aware behavior)
    git_config = _run_git_phase(project_dir)

    # Create directories
    _create_directories(project_dir, dry_run)

    # Migrate legacy plans directories
    _migrate_plans_dir(project_dir, dry_run)

    # Copy agent files
    _copy_agent_files(project_dir, repo_root, dry_run)

    # Copy optional rules based on user preferences
    _copy_optional_rules(project_dir, repo_root, dry_run)

    # Setup lint hooks
    if not dry_run:
        _setup_lint_hooks(project_dir, batch=batch)

    # Create or load .aec.json
    aec_data = _create_or_update_aec_json(project_dir, dry_run)

    if aec_data is not None:
        # Detect test suites
        aec_data = _detect_and_prompt_test_suites(project_dir, aec_data, dry_run, batch_mode=batch)

        # Register ports
        _register_ports(project_dir, aec_data, dry_run)

        # Sync installed section from manifest
        aec_data = _sync_installed_section(aec_data)

        # Save updated .aec.json (if we modified it)
        if not dry_run:
            from ..lib.aec_json import save_aec_json
            save_aec_json(project_dir, aec_data)

    # Git essentials creation (runs after test suite detection so language data is available)
    if not dry_run:
        _detected_languages, _detected_frameworks = _detect_gitignore_inputs(project_dir)
    else:
        _detected_languages = []
        _detected_frameworks = []
    _create_git_essentials(
        project_dir,
        git_config,
        detected_languages=_detected_languages,
        detected_frameworks=_detected_frameworks,
        dry_run=dry_run,
        test_commands=[
            suite["command"]
            for suite in (aec_data or {}).get("test", {}).get("suites", {}).values()
            if suite.get("command")
        ],
    )

    # Manage .aec.json gitignore
    _manage_aec_json_gitignore_step(project_dir, dry_run)

    # Inject port registry info into the canonical instructions file
    _inject_port_registry(project_dir, dry_run)

    # Log setup
    log_setup(project_dir, dry_run)
    if not dry_run:
        Console.success(f"Logged setup to tracking file")

    # Raycast scripts (macOS only)
    if not skip_raycast:
        if dry_run:
            repo_root_path = get_repo_root()
            if repo_root_path:
                _generate_raycast_scripts(project_dir, project_name, repo_root_path, dry_run=True)
        else:
            Console.print()
            raycast_response = prompt(
                REPO_RAYCAST_LAUNCHERS,
                "Create Raycast launcher scripts? [y/N]: ",
                type="yes_no",
                default=False,
            ).strip().lower()

            if raycast_response == "y":
                repo_root_path = get_repo_root()
                if repo_root_path:
                    _generate_raycast_scripts(project_dir, project_name, repo_root_path)
                else:
                    Console.error("Could not find repo root for Raycast script output directory.")

    # --- Discovery scan ---
    if not dry_run and not batch:
        resp = prompt(
            REPO_DISCOVER_SCAN,
            "\n  Scan for files that match items in the AEC catalog? [Y/n]: ",
            type="yes_no",
            default=True,
        ).strip().lower()

        if resp not in ("n", "no"):
            try:
                from .discover_catalog import _run_scan, _present_results
                from ..lib.scope import Scope
                from ..lib.sources import get_source_dirs, discover_available
                from ..lib.catalog_hashes import regenerate_if_missing
                from ..lib.config import AEC_HOME

                scope = Scope(is_global=False, repo_path=project_dir)
                source_dirs = get_source_dirs()
                catalog = {}
                for item_type, src_dir in source_dirs.items():
                    catalog[item_type] = discover_available(src_dir, item_type)

                catalog_path = AEC_HOME / "catalog-hashes.json"
                catalog_hashes = regenerate_if_missing(catalog_path, source_dirs)

                results = _run_scan(
                    scope, depth=2, catalog=catalog, catalog_hashes=catalog_hashes
                )
                if results:
                    _present_results(results, scope)
                else:
                    Console.info("No similar items found.")
            except ImportError:
                Console.warning(
                    "Discovery module not available. "
                    "Run `aec update` to get the latest version."
                )
            except Exception as e:
                Console.warning(f"Discovery scan failed: {e}")

    # Summary
    if not dry_run:
        Console.header("Setup Complete")
        Console.print(f"Project ready at: {Console.path(project_dir)}")
        Console.print("\nNext steps:")
        Console.print(f"  1. {Console.bold('Edit ' + _canonical_instructions_file(project_dir).name)} with your project-specific info")
        Console.print("  2. Review .cursor/rules/CURSOR.mdc for Cursor settings")
        Console.print("  3. Start coding with your AI assistant!")
        Console.print()
        Console.print(f"Future updates: {Console.cmd('aec repo update --all')}")


def list_repos() -> None:
    """List all tracked repositories."""
    Console.header("Tracked Repositories")

    repos = tracking_list_repos()

    if not repos:
        Console.print("No repositories have been set up yet.")
        Console.print(f"\nRun: {Console.cmd('aec repo setup <path>')}")
        return

    Console.print(f"{'Timestamp':<26} | {'Version':<7} | Path")
    Console.print("-" * 26 + "-+-" + "-" * 7 + "-+-" + "-" * 30)

    for repo in repos:
        status = Console._colorize(Console.GREEN, "✓") if repo.exists else Console._colorize(Console.RED, "✗")
        Console.print(f"{repo.timestamp} | {repo.version:<7} | {repo.path} {status}")

    Console.print()
    Console.print(f"Legend: {Console._colorize(Console.GREEN, '✓')} = exists, {Console._colorize(Console.RED, '✗')} = not found")


def prune(yes: bool = False, dry_run: bool = False) -> None:
    """Remove stale entries from the tracking file where the path no longer exists."""
    Console.header("Prune Stale Tracking Entries")

    stale = tracking_prune_stale(dry_run=True)

    if not stale:
        Console.success("No stale entries found. Tracking file is clean.")
        return

    Console.print(f"Found {len(stale)} stale entry(ies):\n")
    for repo in stale:
        Console.print(f"  {Console._colorize(Console.RED, '✗')} {repo.path}")

    if dry_run:
        Console.print(f"\nRun without --dry-run to remove these entries.")
        return

    if not yes:
        Console.print()
        try:
            answer = prompt(
                REPO_PRUNE_CONFIRM,
                "Remove these entries? [y/N]: ",
                type="yes_no",
                default=False,
            ).strip().lower()
        except KeyboardInterrupt:
            Console.print("\nAborted.")
            return
        if answer != "y":
            Console.print("Aborted.")
            return

    pruned = tracking_prune_stale()
    Console.success(f"Pruned {len(pruned)} stale entry(ies) from tracking file.")


def update(
    path: Optional[str] = None,
    dry_run: bool = False,
    update_all: bool = False,
) -> None:
    """Update tracked repositories."""
    if update_all or path is None:
        _update_all_repos(dry_run)
    else:
        _update_single_repo(_resolve_project_path(path), dry_run)


def _apply_configurable_instructions(project_dir: Path, dry_run: bool = False) -> None:
    """Apply configurable instruction preferences to agent files in a project.

    For each configured instruction, adds or removes it from agent files
    based on the user's per-agent preferences.
    """
    from ..lib.configurable_instructions import (
        CONFIGURABLE_INSTRUCTIONS,
        get_agent_project_file,
        get_agent_display_name,
        add_instruction_to_file,
        remove_instruction_from_file,
    )
    from ..lib.preferences import get_instruction_config

    for key in CONFIGURABLE_INSTRUCTIONS:
        agent_configs = get_instruction_config(key)
        if agent_configs is None:
            continue

        for agent_key, enabled in agent_configs.items():
            project_file = get_agent_project_file(agent_key, project_dir)
            if not project_file or not project_file.exists():
                continue

            display = get_agent_display_name(agent_key)

            if enabled:
                if add_instruction_to_file(project_file, key, dry_run):
                    if dry_run:
                        Console.info(
                            f"Would add session-separation to {project_file.name}"
                        )
                    else:
                        Console.success(
                            f"Added session-separation to {project_file.name}"
                        )
            else:
                if remove_instruction_from_file(project_file, key, dry_run):
                    if dry_run:
                        Console.info(
                            f"Would remove session-separation from {project_file.name}"
                        )
                    else:
                        Console.success(
                            f"Removed session-separation from {project_file.name}"
                        )


def _clean_agentinfo_redundancy(project_dir: Path, dry_run: bool = False) -> None:
    """Check for redundant rule references in AGENTINFO.md.

    AGENTINFO.md should contain project-specific info only. Rule locations
    belong in agent-specific files (CLAUDE.md, GEMINI.md, etc.).
    """
    filepath = project_dir / "AGENTINFO.md"
    if not filepath.exists():
        return

    content = filepath.read_text()
    if any(pattern in content for pattern in [".cursor/rules", ".agent-rules"]):
        if dry_run:
            Console.warning("Would clean: AGENTINFO.md (has redundant rule references)")
            Console.info("  Rule locations belong in agent-specific files (CLAUDE.md, etc.)")
        else:
            Console.warning("AGENTINFO.md may have redundant rule references")
            Console.info("  Manual review recommended:")
            Console.info("  Remove lines referencing .cursor/rules/ or .agent-rules/")
            Console.info("  These are defined in agent-specific files (CLAUDE.md, etc.)")


def _repair_hook_keys(project_dir: Path, dry_run: bool = False) -> None:
    """Fix camelCase hook keys in agent config files.

    Earlier versions of aec wrote 'postToolUse' instead of 'PostToolUse'
    in .claude/settings.json, which Claude Code rejects as invalid.
    """
    from ..lib.hooks import repair_hook_keys

    if dry_run:
        # Still check so we can report what would happen
        results = repair_hook_keys(project_dir)
        for agent_key, status in results.items():
            if status == "fixed":
                Console.warning(f"Would fix hook key casing in {agent_key} config")
        return

    results = repair_hook_keys(project_dir)
    for agent_key, status in results.items():
        if status == "fixed":
            from ..lib.hooks import AGENT_HOOK_CONFIGS
            config_path = AGENT_HOOK_CONFIGS[agent_key]["config_path"]
            Console.success(f"Fixed hook key casing in {config_path}")
        elif status.startswith("error:"):
            Console.warning(f"Could not check {agent_key} hooks: {status[6:]}")


def _repair_hook_structure(project_dir: Path, dry_run: bool = False) -> None:
    """Fix malformed Claude hook entry shapes.

    Some .claude/settings.json files have entries with a top-level
    'command' instead of a nested 'hooks' array. Claude Code refuses to
    load those files entirely. aec never produced this shape, but Claude
    (the assistant) has hand-authored it in the past — repairing it on
    update means users don't lose their hooks silently.
    """
    from ..lib.hooks import repair_hook_structure, AGENT_HOOK_CONFIGS

    if dry_run:
        results = repair_hook_structure(project_dir)
        for agent_key, status in results.items():
            if status == "fixed":
                config_path = AGENT_HOOK_CONFIGS[agent_key]["config_path"]
                Console.warning(
                    f"Would fix malformed hook entry shape in {config_path}"
                )
        return

    results = repair_hook_structure(project_dir)
    for agent_key, status in results.items():
        if status == "fixed":
            config_path = AGENT_HOOK_CONFIGS[agent_key]["config_path"]
            Console.success(
                f"Fixed malformed hook entry shape in {config_path}"
            )
        elif status.startswith("error:"):
            Console.warning(
                f"Could not check {agent_key} hook structure: {status[6:]}"
            )


def _update_single_repo(project_dir: Path, dry_run: bool = False) -> None:
    """Update a single repository."""
    if not project_dir.exists():
        Console.error(f"Directory not found: {project_dir}")
        return

    old_version = get_version(project_dir) or "unknown"
    Console.print(f"\nUpdating: {Console.path(project_dir)}")
    Console.print(f"  Logged version: {old_version} -> Current: {VERSION}")

    # Check for migrations
    if _needs_migration(project_dir):
        _migrate_agent_files(project_dir, dry_run)

    # Fix hook key casing (postToolUse -> PostToolUse)
    _repair_hook_keys(project_dir, dry_run)

    # Fix flat-shape hook entries (top-level command instead of nested hooks[])
    _repair_hook_structure(project_dir, dry_run)

    # Apply configurable instruction preferences
    _apply_configurable_instructions(project_dir, dry_run)

    # Check for redundant rule references in AGENTINFO.md
    _clean_agentinfo_redundancy(project_dir, dry_run)

    # Port Registry block (the port rule gates on its marker)
    _inject_port_registry(project_dir, dry_run)

    # Migrate legacy plans directories
    if not dry_run:
        _migrate_plans_dir(project_dir)

    # Update log
    if not dry_run:
        log_setup(project_dir)

    Console.success("Update complete")


def _update_all_repos(dry_run: bool = False) -> None:
    """Update all tracked repositories."""
    Console.header("Update All Tracked Repositories")

    repos = tracking_list_repos()

    if not repos:
        Console.print("No repositories have been set up yet.")
        return

    if dry_run:
        Console.warning("DRY RUN MODE - No changes will be made\n")

    total = len(repos)
    updated = 0
    skipped = 0

    for repo in repos:
        if repo.exists:
            _update_single_repo(repo.path, dry_run)
            updated += 1
        else:
            Console.warning(f"Skipping (not found): {repo.path}")
            skipped += 1

    # Auto-prune stale entries
    pruned = 0
    if skipped > 0 and not dry_run:
        pruned_entries = tracking_prune_stale()
        pruned = len(pruned_entries)

    Console.header("Update Summary")
    Console.print(f"Total tracked: {total}")
    Console.print(f"Updated: {Console._colorize(Console.GREEN, str(updated))}")
    Console.print(f"Skipped: {Console._colorize(Console.YELLOW, str(skipped))}")
    if pruned > 0:
        Console.print(f"Pruned: {Console._colorize(Console.YELLOW, str(pruned))} stale entry(ies)")

    if dry_run:
        Console.print("\nRun without --dry-run to apply changes.")


def setup_all(dry_run: bool = False) -> None:
    """Setup all projects in the configured projects directory."""
    from ..lib.preferences import get_setting
    from .install import _batch_project_setup

    projects_dir = get_setting("projects_dir")
    if not projects_dir:
        Console.error("No projects directory configured. Run 'aec install' first.")
        raise SystemExit(1)

    _batch_project_setup(dry_run)
