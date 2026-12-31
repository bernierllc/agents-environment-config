"""Doctor command: aec doctor - Check installation health."""

from typing import List, Tuple

from ..lib import (
    Console,
    get_repo_root,
    VERSION,
    IS_WINDOWS,
    IS_MACOS,
    IS_LINUX,
    AEC_HOME,
    AEC_SETUP_LOG,
    AGENT_TOOLS_DIR,
    CLAUDE_DIR,
    CURSOR_DIR,
    is_symlink,
    get_symlink_target,
    list_repos,
)


def _check(name: str, condition: bool, success_msg: str, failure_msg: str) -> bool:
    """Run a check and print result."""
    if condition:
        Console.success(f"{name}: {success_msg}")
        return True
    else:
        Console.error(f"{name}: {failure_msg}")
        return False


GUARD_HOOK_NAME = "gh-api-write-guard"
GUARD_INSTALL_KEYS = ("doppler_project", "doppler_config", "owner", "ask_repository", "authority_key")


def _account_home():
    """The account's home directory from the user database, as the guard resolves it (never $HOME)."""
    import os
    from pathlib import Path

    try:
        import pwd
    except ImportError:  # no user database (Windows): the guard cannot run there either, so use Path.home()
        return Path.home()
    try:
        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:  # a UID with no account record: same fallback as no user database
        return Path.home()


def _is_regular_file(path) -> bool:
    """True for a regular file; a FIFO or device would block a read, so it is never opened."""
    import stat

    try:
        return stat.S_ISREG(path.stat().st_mode)
    except OSError:
        return False


_GUARD_TOKEN = r"(?:(?:~|\$HOME)/)?[A-Za-z0-9_./-]+"  # a plain path word: no quotes, no shell syntax
# The guard's own value rules (its load_config), so a value it would refuse is never reported as fine.
_NAME = r"[A-Za-z0-9][A-Za-z0-9._-]*"
_INSTALL_RULES = {
    "doppler_project": _NAME,
    "doppler_config": _NAME,
    "owner": _NAME,
    "ask_repository": rf"{_NAME}/{_NAME}",
    "authority_key": r"[A-Za-z0-9][A-Za-z0-9._:-]*",
}


def _valid_timeout(value) -> bool:
    """A hook timeout Claude Code accepts: a finite number above zero (never a bool or a string)."""
    import math

    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value) and value > 0
    except OverflowError:  # an integer too large for a float
        return False


def _settings_hook_shape_ok(data) -> bool:
    """True when every hook setting has a shape Claude Code accepts.

    Claude Code validates the settings file as one unit and loads no hooks from a file with
    an invalid part, so a guard entry is only live when the rest of the hook settings are valid too.
    """
    if not isinstance(data, dict):
        return False
    if "disableAllHooks" in data and not isinstance(data["disableAllHooks"], bool):
        return False
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict):
        return False
    for entries in hooks.values():
        if not isinstance(entries, list):
            continue  # Claude Code skips an unknown event; a non-list value of a known one is not checked here
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("matcher", ""), str):
                return False
            if not isinstance(entry.get("hooks"), list):
                return False
            for hook in entry["hooks"]:
                if not isinstance(hook, dict) or not isinstance(hook.get("type"), str):
                    return False
                if hook["type"] == "command" and not isinstance(hook.get("command"), str):
                    return False
                if "timeout" in hook and not _valid_timeout(hook["timeout"]):
                    return False
                if "async" in hook and not isinstance(hook["async"], bool):
                    return False
    return True


def _wired_guard_argv(settings_path):
    """-> (argv list per supported wiring, count of unsupported wirings, disableAllHooks is true,
    some hook setting has a shape Claude Code rejects).

    Only a `command` hook whose matcher lists `Bash` counts. The command must be the script
    alone or an interpreter plus the script, as plain path words, with the script named
    gh-api-write-guard.py; a leading `~/` or `$HOME/` is the user's home. A command naming the
    script in any other form (quotes, shell syntax) is counted as unsupported, because doctor
    cannot say what the shell would run.
    """
    import json
    import os
    import re
    from pathlib import Path

    data = json.loads(settings_path.read_text())
    disabled = isinstance(data, dict) and data.get("disableAllHooks") is True
    invalid = not _settings_hook_shape_ok(data)
    hooks = data.get("hooks") if isinstance(data, dict) else None
    entries = hooks.get("PreToolUse") if isinstance(hooks, dict) else None
    found, unsupported = [], 0
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        matcher = entry.get("matcher")
        if isinstance(matcher, str) and "Bash" not in matcher.split("|"):
            continue
        for hook in entry.get("hooks") if isinstance(entry.get("hooks"), list) else []:
            command = hook.get("command") if isinstance(hook, dict) and hook.get("type") == "command" else None
            if not isinstance(command, str) or f"{GUARD_HOOK_NAME}.py" not in command:
                continue
            # Only type, command and a numeric timeout are known to leave the hook blocking (an `async`
            # option would not), and Claude Code rejects a non-string matcher or non-numeric timeout.
            timeout = hook.get("timeout", 0)
            if (
                set(hook) - {"type", "command", "timeout"}
                or not isinstance(matcher, str)
                or ("timeout" in hook and not _valid_timeout(timeout))
            ):
                unsupported += 1
                continue
            # The whole string, single spaces only: a newline or tab is a shell separator.
            if not re.fullmatch(rf"(?:{_GUARD_TOKEN} )?{_GUARD_TOKEN}", command):
                unsupported += 1
                continue
            words = command.split(" ")
            # Bash splits and globs an unquoted $HOME; a home path that is not a plain word would run
            # something other than what doctor probes, so such a command is not verifiable.
            # Bash reads the HOME variable (not the user database), so an unset HOME is also not verifiable.
            shell_home = os.environ.get("HOME", "")
            if any(w.startswith("$HOME") for w in words) and not re.fullmatch(r"[A-Za-z0-9_./-]+", shell_home):
                unsupported += 1
                continue
            argv = [
                shell_home + w[5:] if w.startswith("$HOME") else os.path.expanduser(w) if w.startswith("~") else w
                for w in words
            ]
            # A user-wide hook runs from any directory: the script and any path-like interpreter must be absolute.
            if any("/" in w and not os.path.isabs(w) for w in argv) or not os.path.isabs(argv[-1]):
                unsupported += 1
                continue
            # A bare interpreter is looked up on PATH: allow only python/python3, and only when no PATH
            # entry is relative (an empty or relative entry resolves against the working directory).
            bare = [w for w in argv[:-1] if "/" not in w]
            if bare and (
                bare[0] not in ("python", "python3")
                or any(not os.path.isabs(p) for p in os.environ.get("PATH", "").split(os.pathsep))
            ):
                unsupported += 1
                continue
            if Path(argv[-1]).name == f"{GUARD_HOOK_NAME}.py":
                found.append(argv)
            else:
                unsupported += 1
    return found, unsupported, disabled, invalid


def _installation_problems(values) -> list:
    """Field names that are missing or malformed, never their values."""
    import os
    import re

    if not isinstance(values, dict):
        return ["the file is not a JSON object"]
    problems = [
        key
        for key in GUARD_INSTALL_KEYS
        if not (isinstance(values.get(key), str) and re.fullmatch(_INSTALL_RULES[key], values[key]))
    ]
    for key in ("gh_path", "aec_path"):
        if key in values and not (isinstance(values[key], str) and os.path.isabs(values[key])):
            problems.append(key)
    return problems


def _check_gh_api_write_guard() -> list:
    """Report the version of the hand-wired gh-api-write-guard hook.

    The version is what the executable the user settings call prints for --version,
    never a manifest or a skill directory. Nothing is reported when no settings entry
    wires the hook (the hook is opt-in). Messages are fixed text: a command line or the
    child's output is never echoed, only a validated version string.
    """
    import json
    import re
    import subprocess
    from pathlib import Path

    Console.subheader("gh-api-write-guard hook")
    settings_path = Path.home() / ".claude" / "settings.json"
    issues = []

    def fail(message: str) -> None:
        message = f"gh-api-write-guard: {message}"
        Console.error(message)
        issues.append(message)

    def presence(path) -> str:
        """'present', 'absent' or 'unreadable' (Path.exists raises PermissionError on Python 3.9)."""
        try:
            path.lstat()
        except FileNotFoundError:
            return "absent"
        except OSError:
            return "unreadable"
        return "present"

    state = presence(settings_path)
    if state == "absent":
        Console.info("No user settings file; hook not wired")
        return []
    if state == "unreadable":
        fail("user settings cannot be accessed")
        return issues

    if not _is_regular_file(settings_path):
        fail("user settings is not a regular file")
        return issues
    try:
        wired, unsupported, disabled, invalid = _wired_guard_argv(settings_path)
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        fail("cannot read user settings as JSON")
        return issues
    if (wired or unsupported) and disabled:
        fail('user settings set "disableAllHooks": Claude Code runs no hooks, so the guard is not active')
    if (wired or unsupported) and invalid:
        fail("user settings have a hook setting Claude Code rejects, and it loads no hooks from a rejected file")
    if unsupported:
        fail(f"{unsupported} wired hook(s) use a command form doctor cannot verify (see the docs for the supported form)")
    if not wired and not unsupported:
        Console.info("Not wired in user settings (optional; see the gh-api-write-guard skill)")
        return []

    for number, argv in enumerate(wired, 1):
        label = f"wired hook {number}"
        try:
            result = subprocess.run(
                argv + ["--version"], capture_output=True, timeout=10, stdin=subprocess.DEVNULL
            )
        except subprocess.TimeoutExpired:
            fail(f"{label} timed out reporting its version")
            continue
        except OSError:
            fail(f"{label} cannot run")
            continue
        version = result.stdout.decode("utf-8", "replace").strip()
        if result.returncode != 0 or not re.fullmatch(r"\d+\.\d+\.\d+", version):
            fail(f"{label} did not report a version")
        else:
            Console.success(f"hook version {version} ({label})")

    install_path = _account_home() / ".config" / GUARD_HOOK_NAME / "install.json"
    if wired:
        # Claude Code rejects the whole settings file for a bad value in any setting, not only in hooks.
        Console.info("Settings outside the hook entries are not checked: run `claude doctor` for Claude Code's own validation")

    install_state = presence(install_path)
    if install_state == "absent":
        Console.info("No installation file: the one allowed ruleset create is off")
        return issues
    if install_state == "unreadable":
        fail("installation file is not a regular file or cannot be accessed")
        return issues
    if not _is_regular_file(install_path):
        fail("installation file is not a regular file or cannot be accessed")
        return issues
    try:
        problems = _installation_problems(json.loads(install_path.read_text()))
    except (OSError, ValueError, UnicodeDecodeError, RecursionError):
        fail("installation file cannot be read as JSON")
        return issues
    if problems:
        fail(f"installation file has missing or malformed: {', '.join(problems)}")
    else:
        Console.success("Installation file has all five values")
    return issues


def _check_required_mcp_servers() -> list:
    """Fail loudly when a required MCP server is missing from an installed agent client."""
    from pathlib import Path

    from ..lib.preferences import get_setting
    from ..lib.required_mcp import (
        REQUIRED_MCP_SETTING,
        check_required_mcp_servers,
        required_servers,
    )

    Console.subheader("Required MCP servers")
    try:
        required = required_servers(get_setting(REQUIRED_MCP_SETTING))
    except ValueError as exc:
        message = f"Required MCP servers: settings.{REQUIRED_MCP_SETTING} {exc}"
        Console.error(message)
        return [message]
    if not required:
        Console.info(f"None required (set preferences settings.{REQUIRED_MCP_SETTING} to a list of server names)")
        return []
    problems = check_required_mcp_servers(required, Path.home())
    if not problems:
        Console.success(f"{', '.join(required)} registered in every installed agent client")
        return []
    for problem in problems:
        Console.error(problem)
    return [f"Required MCP servers: {p}" for p in problems]


def _check_org_configurations() -> list:
    """Render the 'Org configurations' section. Returns issues for the summary.

    An org with a ``pending`` item (unreviewed change, trust-anchor change,
    failed refresh) is an issue: it fails doctor and names its fix. Errors
    discovering enrolled orgs surface as a red line but do not fail doctor.
    The section is omitted entirely when no orgs are enrolled, to avoid
    padding output with empty noise.
    """
    try:
        from ..lib.org_config import (
            OrgConfigError,
            OrgPaths,
            discover_enrolled_orgs,
        )
        from ..lib.org_config.rotation import rotation_status
        from ..lib.org_config.state import read_state
        from .org import pending_fix
    except ImportError:
        # PyYAML extra not installed — silently skip.
        return []

    paths = OrgPaths.default()
    try:
        orgs = discover_enrolled_orgs(paths)
    except OrgConfigError as exc:
        Console.header("Org configurations")
        Console.error(f"Failed to load enrolled org: {exc}")
        return []

    if not orgs:
        return []

    issues = []

    Console.header("Org configurations")
    for enrolled in orgs:
        cfg = enrolled.config
        Console.print(f"  org_id: {cfg.org_id}")
        Console.print(f"  config_version: {cfg.config_version}")
        if cfg.trust_mode == "unsigned":
            Console.warning(f"  trust_mode: {cfg.trust_mode} (no cryptographic verification)")
        else:
            Console.print(f"  trust_mode: {cfg.trust_mode}")
        state = read_state(paths, cfg.org_id)
        if state is not None:
            Console.print(f"  last_verified_at: {state.last_verified_at}")
            Console.print(f"  last_applied_at: {state.last_applied_at or 'never applied'}")
            if state.pubkey_fingerprint:
                Console.print(f"  pubkey_fingerprint: {state.pubkey_fingerprint}")
            if state.trust_mode == "dns_anchor":
                Console.print(f"  trust_dns_domain: {state.trust_dns_domain or 'not recorded'}")
            if state.pending:
                Console.error(f"  pending: {pending_fix(state)}")
                issues.append(pending_fix(state))
            from datetime import datetime, timezone

            now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            rs = rotation_status(
                pending=state.key_rotation_pending, now=now_iso, org_id=cfg.org_id
            )
            if rs.state == "warn":
                Console.warning(
                    f"  key rotation pending — {rs.days_remaining} days remaining "
                    f"(run: aec org trust-rotate {cfg.org_id})"
                )
            elif rs.state == "locked":
                Console.error(
                    f"  key rotation LOCKED (run: aec org trust-rotate {cfg.org_id})"
                )

    if len(orgs) > 1:
        from ..lib.org_config.reconcile import open_conflicts

        opens = open_conflicts(paths, prune=False)
        if opens:
            Console.subheader("Org conflicts")
            for oc in opens:
                c = oc.conflict
                participants = ", ".join(f"{p.org_id}={p.value}" for p in c.participants)
                Console.error(f"  {c.kind} on {c.subject}: {participants}")
            Console.print("  Run `aec org resolve` to decide.")
    return issues


def _check_agent_blurb_drift(repo_root) -> None:
    """Report agent-blurb drift in the current project, if configured.

    Informational only — never flips the overall pass/fail state. Section is
    omitted entirely when the blurb feature is not configured for the project.
    """
    if repo_root is None:
        return
    try:
        from ..lib.agent_blurb.config import load_config
        from ..lib.agent_blurb.drift import compute_drift, DriftState
        from ..lib.agent_blurb.render import shipped_template_hash
    except ImportError:
        return

    cfg = load_config(scope="project", root=repo_root)
    if cfg is None:
        return

    Console.subheader("Agent Blurb")
    shipped = shipped_template_hash()
    any_drift = False
    for t in cfg.get("targets", []):
        target_path = repo_root / t["path"]
        if not target_path.exists():
            Console.warning(f"Target missing: {target_path}")
            any_drift = True
            continue
        state = compute_drift(
            on_disk_content=target_path.read_text(encoding="utf-8"),
            stored_template_hash=t["template_hash"],
            stored_content_hash=t["content_hash"],
            shipped_template_hash=shipped,
        )
        if state == DriftState.CLEAN:
            Console.success(f"{target_path}: clean")
        elif state == DriftState.UPSTREAM_UPDATE:
            Console.info(
                f"{target_path}: newer template available "
                f"(run: aec configure-agent --refresh)"
            )
            any_drift = True
        elif state == DriftState.MANUAL_EDIT:
            Console.warning(f"{target_path}: hand-edited")
            any_drift = True
        elif state == DriftState.CONFLICT:
            Console.warning(f"{target_path}: conflict (upstream + local edits)")
            any_drift = True
        else:  # NOT_INSTALLED
            Console.info(f"{target_path}: not installed")
    if not any_drift:
        Console.info("All blurbs up to date")


def run_doctor() -> Tuple[bool, List[str]]:
    """
    Check installation health.

    Returns:
        Tuple of (all_passed, list of issues)
    """
    Console.header("AEC Health Check")

    issues: List[str] = []
    checks_passed = 0
    checks_total = 0

    # Platform info
    Console.print(f"Platform: ", end="")
    if IS_MACOS:
        Console.print("macOS")
    elif IS_WINDOWS:
        Console.print("Windows")
    elif IS_LINUX:
        Console.print("Linux")
    else:
        Console.print("Unknown")
    Console.print(f"Version: {VERSION}")
    Console.print()

    # Check 1: Repository found
    Console.subheader("Repository")
    checks_total += 1
    repo_root = get_repo_root()
    if repo_root:
        Console.success(f"Repository found: {repo_root}")
        checks_passed += 1
    else:
        Console.error("Repository not found")
        issues.append("agents-environment-config repository not found")

    # Check 2: AEC Home directory
    Console.subheader("Configuration Directory")
    checks_total += 1
    if AEC_HOME.exists():
        Console.success(f"~/.agents-environment-config/ exists")
        checks_passed += 1

        # Check setup log
        checks_total += 1
        if AEC_SETUP_LOG.exists():
            repos = list_repos()
            Console.success(f"Setup log exists ({len(repos)} tracked repos)")
            checks_passed += 1
        else:
            Console.warning("Setup log not found (will be created on first repo setup)")
            checks_passed += 1  # This is OK
    else:
        Console.warning("~/.agents-environment-config/ not found (will be created on first use)")
        checks_passed += 1  # This is OK for first run

    # Check 3: Agent Tools directory
    Console.subheader("Agent Tools Directory")
    checks_total += 1
    if AGENT_TOOLS_DIR.exists():
        Console.success("~/.agent-tools/ exists")
        checks_passed += 1

        # Check marker
        marker = AGENT_TOOLS_DIR / ".aec-managed"
        checks_total += 1
        if marker.exists():
            Console.success(".aec-managed marker present")
            checks_passed += 1
        else:
            Console.warning(".aec-managed marker not found")
            issues.append("~/.agent-tools/ exists but isn't marked as AEC-managed")

        # Check subdirectories
        for subdir in ["rules", "agents", "skills", "commands"]:
            subdir_path = AGENT_TOOLS_DIR / subdir
            checks_total += 1
            if subdir_path.exists():
                Console.success(f"~/.agent-tools/{subdir}/ exists")
                checks_passed += 1

                # Check for our symlink
                our_link = subdir_path / "agents-environment-config"
                if is_symlink(our_link):
                    target = get_symlink_target(our_link)
                    Console.success(f"  └─ agents-environment-config -> {target}")
                else:
                    Console.info(f"  └─ agents-environment-config not linked")
            else:
                Console.warning(f"~/.agent-tools/{subdir}/ not found")
                issues.append(f"~/.agent-tools/{subdir}/ directory missing")
    else:
        Console.warning("~/.agent-tools/ not found")
        Console.info(f"  Run: {Console.cmd('aec agent-tools setup')}")
        issues.append("~/.agent-tools/ directory not set up")

    # Check 4: Agent-specific directories
    Console.subheader("Agent Directories")

    # Claude
    checks_total += 1
    if CLAUDE_DIR.exists():
        Console.success("~/.claude/ exists")
        checks_passed += 1

        # AEC no longer links the whole agent catalog here (every agent in it lands in every prompt)
        agents_link = CLAUDE_DIR / "agents" / "agents-environment-config"
        from .install import is_aec_agents_catalog_link, resolves_to_aec_agents_catalog

        if is_aec_agents_catalog_link(agents_link):
            Console.warning("  └─ agents/agents-environment-config links the whole agent catalog")
            Console.info(f"     Run: {Console.cmd('aec install')} to remove it; add agents with {Console.cmd('aec install agent <name> -g')}")
            issues.append("legacy whole-catalog link at ~/.claude/agents/agents-environment-config")
        elif resolves_to_aec_agents_catalog(agents_link):
            Console.warning(f"  └─ agents/agents-environment-config -> {get_symlink_target(agents_link)} reaches the whole agent catalog through another path")
            Console.info("     aec does not remove it automatically; if you did not make it, delete that link (only the link, not the catalog)")
            issues.append("whole-catalog link at ~/.claude/agents/agents-environment-config (other spelling; remove by hand)")
        elif is_symlink(agents_link):
            Console.info(f"  └─ agents/agents-environment-config -> {get_symlink_target(agents_link)} (not AEC's; left alone)")
        else:
            Console.success("  └─ agent catalog not linked (agents install one at a time)")

        # Check for extensionless agent files (Claude Code ignores them)
        agents_dir = CLAUDE_DIR / "agents"
        if agents_dir.exists():
            bare_agents = [
                f.name
                for f in agents_dir.iterdir()
                if f.is_file() and f.suffix != ".md"
            ]
            if bare_agents:
                Console.error(
                    f"  └─ {len(bare_agents)} agent file(s) missing .md extension "
                    f"(Claude Code will not load them)"
                )
                for ba in bare_agents:
                    Console.info(f"       {ba}")
                Console.info(f"       Fix with: aec upgrade")
                issues.append(
                    f"{len(bare_agents)} agent file(s) in ~/.claude/agents/ lack .md extension "
                    f"(run: aec upgrade)"
                )

        # Check skills (now managed by aec skills, not symlinks)
        skills_link = CLAUDE_DIR / "skills" / "agents-environment-config"
        if skills_link.is_symlink():
            Console.warning(f"  └─ skills/agents-environment-config (legacy symlink, run: aec install)")
        else:
            Console.success(f"  └─ skills/ (managed by: aec skills)")
    else:
        Console.info("~/.claude/ not found (Claude Code may not be installed)")
        checks_passed += 1  # OK if not installed

    # Cursor
    checks_total += 1
    if CURSOR_DIR.exists():
        Console.success("~/.cursor/ exists")
        checks_passed += 1

        # Only check rules - global commands are broken in Cursor
        # See: https://forum.cursor.com/t/commands-are-not-detected-in-the-global-cursor-directory/150967
        link_path = CURSOR_DIR / "rules" / "agents-environment-config"
        if is_symlink(link_path):
            target = get_symlink_target(link_path)
            Console.success(f"  └─ rules/agents-environment-config -> {target}")
        else:
            Console.info(f"  └─ rules/agents-environment-config not linked")
    else:
        Console.info("~/.cursor/ not found (Cursor may not be installed)")
        checks_passed += 1  # OK if not installed

    # Check: Skills installation
    Console.subheader("Skills")

    from ..lib.manifest_v2 import load_manifest
    from ..lib.config import INSTALLED_MANIFEST_V2

    checks_total += 1
    if INSTALLED_MANIFEST_V2.exists():
        try:
            manifest = load_manifest(INSTALLED_MANIFEST_V2)
            global_skills = manifest["global"]["skills"]
            skill_count = len(global_skills)
            Console.success(f"installed-manifest.json valid ({skill_count} skills tracked)")
            checks_passed += 1

            # Verify each tracked skill exists on disk
            for name, info in global_skills.items():
                skill_dir = CLAUDE_DIR / "skills" / name
                checks_total += 1
                if skill_dir.exists():
                    Console.success(f"  {name} ({info.get('version', '?')})")
                    checks_passed += 1
                else:
                    Console.error(f"  {name} tracked but directory missing")
                    issues.append(f"Skill '{name}' in manifest but missing from ~/.claude/skills/")
        except Exception as e:
            Console.error(f"installed-manifest.json: {e}")
            issues.append("installed-manifest.json is corrupt")
    else:
        Console.info("installed-manifest.json not found (run: aec install)")
        checks_passed += 1  # OK on first run

    # Check for stale AEC symlinks
    checks_total += 1
    stale_link = CLAUDE_DIR / "skills" / "agents-environment-config"
    if stale_link.is_symlink():
        Console.error("Legacy symlink found: ~/.claude/skills/agents-environment-config")
        issues.append("Legacy skills symlink still exists (fix with: aec install)")
    else:
        Console.success("No legacy skills symlinks")
        checks_passed += 1

    # Check 5: Hook key casing in tracked repos
    Console.subheader("Hook Configuration")
    repos_with_bad_hooks = []
    tracked = list_repos()
    if tracked:
        from ..lib.hooks import HOOK_KEY_FIXES
        import json
        from ..lib.hooks import AGENT_HOOK_CONFIGS

        for repo in tracked:
            if not repo.exists:
                continue
            for agent_key, fixes in HOOK_KEY_FIXES.items():
                if agent_key not in AGENT_HOOK_CONFIGS:
                    continue
                config_path = repo.path / AGENT_HOOK_CONFIGS[agent_key]["config_path"]
                if not config_path.exists():
                    continue
                try:
                    data = json.loads(config_path.read_text())
                    hooks = data.get("hooks", {})
                    if isinstance(hooks, dict):
                        bad_keys = [k for k in fixes if k in hooks]
                        if bad_keys:
                            repos_with_bad_hooks.append((repo.path, agent_key, bad_keys))
                except (json.JSONDecodeError, OSError):
                    pass

        checks_total += 1
        if repos_with_bad_hooks:
            for path, agent, keys in repos_with_bad_hooks:
                Console.error(f"Bad hook keys in {path}: {', '.join(keys)}")
            issues.append(
                f"{len(repos_with_bad_hooks)} repo(s) have camelCase hook keys "
                f"(fix with: aec repo update --all)"
            )
        else:
            Console.success("All hook configs use correct PascalCase keys")
            checks_passed += 1

        # Check 5b: malformed hook entry structure (flat shape)
        from ..lib.hooks import detect_hook_structure_issues

        repos_with_bad_structure: list = []
        for repo in tracked:
            if not repo.exists:
                continue
            structure_issues = detect_hook_structure_issues(repo.path)
            for agent_key, problems in structure_issues.items():
                repos_with_bad_structure.append((repo.path, agent_key, problems))

        checks_total += 1
        if repos_with_bad_structure:
            for path, agent, problems in repos_with_bad_structure:
                for problem in problems:
                    Console.error(f"Malformed hook in {path} ({agent}): {problem}")
            issues.append(
                f"{len(repos_with_bad_structure)} repo(s) have malformed hook "
                f"entry shapes (fix with: aec repo update --all)"
            )
        else:
            Console.success("All hook entries use correct nested structure")
            checks_passed += 1

        # Check 5c: agent config path occupied by a file (blocks hook install)
        from ..lib.hooks.installer import config_dir_blocked, _AGENT_CONFIG_DIR

        blocked_dirs: list = []
        for repo in tracked:
            if not repo.exists:
                continue
            for agent_key in _AGENT_CONFIG_DIR:
                conflict = config_dir_blocked(repo.path, agent_key)
                if conflict is not None:
                    blocked_dirs.append((conflict, agent_key))

        checks_total += 1
        if blocked_dirs:
            for path, agent in blocked_dirs:
                Console.error(
                    f"{path} is a file, not the {agent} config directory "
                    f"(blocks {agent} hooks; move it aside, e.g. mv {path} {path}.bak)"
                )
            issues.append(
                f"{len(blocked_dirs)} agent config path(s) are files, not "
                f"directories (hooks for those agents are skipped)"
            )
        else:
            Console.success("All agent config paths are directories")
            checks_passed += 1

        # Check 5d: recorded hooks that have drifted out of the settings files
        from ..lib.hooks.drift import Drift, verify_repo

        total_drift = 0
        for repo in tracked:
            if not repo.exists:
                continue
            drifted = [s for s in verify_repo(repo.path) if s.status is not Drift.OK]
            if drifted:
                total_drift += len(drifted)
                Console.error(f"{len(drifted)} drifted hook(s) in {repo.path}")

        checks_total += 1
        if total_drift:
            Console.info(f"  Restore with: {Console.cmd('aec hooks verify --repair')}")
            issues.append(
                f"{total_drift} recorded hook(s) drifted from settings "
                f"(fix with: aec hooks verify --repair)"
            )
        else:
            Console.success("All recorded hooks present in settings")
            checks_passed += 1
    else:
        Console.info("No tracked repos to check")

    # User-global hooks against the shipped guards (read-only)
    Console.subheader("User-Global Hooks")
    from pathlib import Path
    from ..lib.hooks.user_drift import verify_user_hooks
    from ..lib.sources import get_source_dirs

    skills_dir = get_source_dirs().get("skills")
    checks_total += 1
    if skills_dir is None:
        Console.warning("Skipped: AEC repository not found")
    else:
        user_drift = [
            h for h in verify_user_hooks(Path.home(), skills_dir) if h.drifted
        ]
        if user_drift:
            for h in user_drift:
                Console.error(f"{h.status.value}: {h.path} {h.detail}".rstrip())
            Console.info(f"  Details: {Console.cmd('aec hooks verify --user')}")
            issues.append(f"{len(user_drift)} user-global hook(s) drifted (see: aec hooks verify --user)")
        else:
            Console.success("No user-global hook drift")
            checks_passed += 1

    # Check 6: .agent-rules/ directory (if in repo)
    if repo_root:
        Console.subheader("Rule Files")
        agent_rules_dir = repo_root / ".agent-rules"
        cursor_rules_dir = repo_root / ".cursor" / "rules"

        checks_total += 1
        if agent_rules_dir.exists():
            md_files = list(agent_rules_dir.rglob("*.md"))
            Console.success(f".agent-rules/ exists ({len(md_files)} rule files)")
            checks_passed += 1

            # Check parity
            if cursor_rules_dir.exists():
                mdc_files = [f for f in cursor_rules_dir.rglob("*.mdc") if f.name != "README.mdc"]
                if len(md_files) == len(mdc_files):
                    Console.success(f"Rule count matches .cursor/rules/ ({len(mdc_files)} files)")
                else:
                    Console.warning(f"Rule count mismatch: {len(md_files)} vs {len(mdc_files)}")
                    Console.info(f"  Run: {Console.cmd('aec rules generate')}")
        else:
            Console.warning(".agent-rules/ not found")
            Console.info(f"  Run: {Console.cmd('aec rules generate')}")
            issues.append(".agent-rules/ directory not generated")

    # Check 7: Version check status
    Console.subheader("Update Check")
    from ..lib.preferences import get_preference
    update_pref = get_preference("update_check")
    if update_pref is False:
        Console.info("Automatic update checking is disabled")
        Console.print(f"    Enable with: {Console.cmd('aec preferences set update_check on')}")
    else:
        Console.success("Automatic update checking is enabled")
        from ..lib.version_check import VERSION_CACHE_FILE
        if VERSION_CACHE_FILE.exists():
            try:
                import json as _json
                cache_data = _json.loads(VERSION_CACHE_FILE.read_text())
                Console.info(f"Last checked: {cache_data.get('last_check', 'unknown')}")
                Console.info(f"Latest known: v{cache_data.get('latest_version', 'unknown')}")
            except Exception:
                pass

    # Required MCP servers (opt-in: settings.required_mcp_servers; empty means no check)
    issues.extend(_check_required_mcp_servers())

    issues.extend(_check_gh_api_write_guard())

    # Org configurations (Phase 1: 0 or 1 enrolled org)
    issues.extend(_check_org_configurations())

    # Agent blurb drift (informational; never gates pass/fail)
    _check_agent_blurb_drift(repo_root)

    # Summary
    Console.header("Summary")
    all_passed = len(issues) == 0

    if all_passed:
        Console.success(f"All checks passed! ({checks_passed}/{checks_total})")
    else:
        Console.warning(f"{checks_passed}/{checks_total} checks passed")
        Console.print()
        Console.print("Issues found:")
        for issue in issues:
            Console.print(f"  - {issue}")
        Console.print()
        Console.print(f"To fix most issues, run: {Console.cmd('aec install')}")

    return all_passed, issues
