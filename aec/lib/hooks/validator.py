"""hooks.json validator — implements spec §1.6 rules.

Returns (errors, warnings) tuples of lightweight message objects. Keeps rules
pure: no filesystem access beyond what the caller provides (script existence
is deferred to install time per plan P1).
"""

import re
from dataclasses import dataclass
from typing import List, Tuple

from .schema import AgentOverride, GenericHook, HooksFile, GENERIC_EVENTS


RECOGNIZED_GIT_HOOKS = frozenset({
    "pre-commit",
    "pre-push",
    "commit-msg",
    "post-commit",
    "post-merge",
    "post-checkout",
    "pre-rebase",
    "prepare-commit-msg",
})

# Tool-name fragments that suggest a per-agent override is mirroring what a
# generic hook could express. Warning-only — still allowed (spec §1.6 / P1).
_CLAUDE_GENERIC_MATCHER_TOKENS = ("Edit", "Write", "Read")
_GEMINI_GENERIC_TOOL_TOKENS = ("write_file", "read_file", "replace")
_CURSOR_GENERIC_EVENT_TOKENS = ("afterFileEdit", "beforeShellExecution")


@dataclass
class ValidationError:
    message: str
    hook_id: str = ""


@dataclass
class ValidationWarning:
    message: str
    hook_id: str = ""


def _collect_ids(hf: HooksFile) -> List[Tuple[str, str]]:
    out: List[Tuple[str, str]] = []
    for h in hf.hooks:
        out.append((h.id, "hooks"))
    for section in ("claude", "cursor", "gemini", "git"):
        for ov in getattr(hf, section):
            if ov.id:
                out.append((ov.id, section))
    return out


def _check_override_mirror(ov: AgentOverride) -> bool:
    """Return True if this override looks like it mirrors a generic hook."""
    payload = ov.payload or {}
    if ov.agent == "claude":
        matcher = str(payload.get("matcher", ""))
        return any(t in matcher for t in _CLAUDE_GENERIC_MATCHER_TOKENS)
    if ov.agent == "gemini":
        tool = str(payload.get("tool", "")) + " " + str(payload.get("matcher", ""))
        return any(t in tool for t in _GEMINI_GENERIC_TOOL_TOKENS)
    if ov.agent == "cursor":
        event = str(payload.get("event", "")) + " " + str(payload.get("type", ""))
        return any(t in event for t in _CURSOR_GENERIC_EVENT_TOKENS)
    return False


def _ends_in_backslash(command: str) -> bool:
    """A trailing backslash (line continuation or escaped space) swallows the
    ` # aec:<key>` comment aec appends, so the marker would change the command."""
    return bool(re.search(r"\\[ \t]*$", command))


def _unmarkable(payload: dict) -> str:
    """Why an override's hook cannot carry the marker, or "" if it can."""
    if isinstance(payload.get("hooks"), list):
        if not payload["hooks"]:
            return "its `hooks` list is empty, so there is no command to mark"
        leaves = payload["hooks"]
    else:
        leaves = [payload]
    for leaf in leaves:
        if not isinstance(leaf, dict):
            return "it has an entry in `hooks` that is not an object"
        if "args" in leaf:
            return "it uses exec form (`args`)"
        if not (isinstance(leaf.get("command"), str) and leaf["command"].strip()):
            return "it has no `command` (a prompt or other non-command hook)"
        if _ends_in_backslash(leaf["command"]):
            return "its command ends in a backslash, which would swallow the marker comment"
    return ""


def validate_hooks_file(
    hf: HooksFile, expected_version: str
) -> Tuple[List[ValidationError], List[ValidationWarning]]:
    errors: List[ValidationError] = []
    warnings: List[ValidationWarning] = []

    for hook in hf.hooks:
        for name in re.findall(r"\{directory:([^}]+)\}", hook.command):
            if name not in hf.directories:
                errors.append(ValidationError(f"undeclared directory: {name}", hook.id))

    # Rule 1: version match
    if hf.version != expected_version:
        errors.append(ValidationError(
            message=(
                f"hooks.json version {hf.version!r} does not match "
                f"expected version {expected_version!r}"
            ),
        ))

    # Rule 2: unique id across hooks + overrides
    seen: dict = {}
    for hid, section in _collect_ids(hf):
        if hid in seen:
            errors.append(ValidationError(
                message=(
                    f"duplicate id {hid!r} (in {seen[hid]} and {section})"
                ),
                hook_id=hid,
            ))
        else:
            seen[hid] = section

    # Rules 3-5: per-generic-hook checks
    for h in hf.hooks:
        # Rule 3: event must be recognized
        if h.event not in GENERIC_EVENTS:
            errors.append(ValidationError(
                message=(
                    f"hook {h.id!r} uses unknown event {h.event!r}; "
                    f"expected one of {sorted(GENERIC_EVENTS)}"
                ),
                hook_id=h.id,
            ))
        # Rule 4: command must be non-empty
        if not (h.command or "").strip():
            errors.append(ValidationError(
                message=f"hook {h.id!r} has empty command",
                hook_id=h.id,
            ))
        # Rule 5: when.custom_check must be a single line
        if h.when and h.when.custom_check is not None:
            if "\n" in h.when.custom_check or "\r" in h.when.custom_check:
                errors.append(ValidationError(
                    message=(
                        f"hook {h.id!r} when.custom_check contains a newline; "
                        "must be a single-line shell expression"
                    ),
                    hook_id=h.id,
                ))

    # Rule 6: override mirroring generic — warning only
    for section in ("claude", "cursor", "gemini"):
        for ov in getattr(hf, section):
            if _check_override_mirror(ov):
                warnings.append(ValidationWarning(
                    message=(
                        f"{section} override {ov.id or '<unnamed>'!r} appears "
                        f"to mirror a generic hook; prefer expressing it "
                        f"under `hooks[]` so it installs to every agent"
                    ),
                    hook_id=ov.id or "",
                ))

    # Rule 7: git hook_name must be recognized
    for ov in hf.git:
        payload = ov.payload or {}
        name = payload.get("hook_name")
        if name is None:
            errors.append(ValidationError(
                message=(
                    f"git hook {ov.id or '<unnamed>'!r} missing required "
                    "'hook_name' field"
                ),
                hook_id=ov.id or "",
            ))
        elif name not in RECOGNIZED_GIT_HOOKS:
            errors.append(ValidationError(
                message=(
                    f"git hook {ov.id or '<unnamed>'!r} has unrecognized "
                    f"hook_name {name!r}; expected one of "
                    f"{sorted(RECOGNIZED_GIT_HOOKS)}"
                ),
                hook_id=ov.id or "",
            ))

    # Rule 7b: a git override needs an id — it keys the delimited block, so
    # two id-less overrides on one hook would overwrite each other's block.
    for ov in hf.git:
        if not ov.id:
            errors.append(ValidationError(
                message="git hook override missing required 'id' field",
            ))

    # Rule 7c: a user-scope hook runs for the user, not in a repo, so nothing
    # repo-relative (when, directories, git hooks or git events) can apply.
    if hf.scope == "user":
        repo_relative = (
            [("when", h.id) for h in hf.hooks if h.when]
            + [("git override", ov.id or "") for ov in hf.git]
            + [(f"git event {h.event!r}", h.id) for h in hf.hooks
               if h.event in ("pre_commit", "pre_push")]
        )
        if hf.directories:
            repo_relative.append(("directories", ""))
        for what, hook_id in repo_relative:
            errors.append(ValidationError(
                message=f"scope 'user' hooks cannot use {what}: it is repo-relative",
                hook_id=hook_id,
            ))

    # Rule 7d: every entry aec writes into claude, gemini and cursor settings ends
    # its command with an ownership marker (installer.item_marker). A hook with no
    # shell `command` string (a prompt hook) or in exec form (`args`, where `command`
    # is an executable path) cannot carry one, so it is refused, never skipped.
    for section in ("claude", "cursor", "gemini"):
        for ov in getattr(hf, section):
            reason = _unmarkable(ov.payload or {})
            if reason:
                errors.append(ValidationError(
                    message=(
                        f"{section} override {ov.id or '<unnamed>'!r} is not supported: "
                        f"{reason}. Prompt and exec-form hooks cannot carry aec's "
                        "ownership marker; use a shell `command`."
                    ),
                    hook_id=ov.id or "",
                ))

    for h in hf.hooks:
        if _ends_in_backslash(h.command or ""):
            errors.append(ValidationError(
                message=(f"hook {h.id!r} is not supported: its command ends in a backslash, "
                         "which would swallow aec's ownership marker comment."),
                hook_id=h.id,
            ))

    # Rule 8: script existence is NOT checked here (deferred to install time)

    return errors, warnings
