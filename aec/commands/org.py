"""`aec org` command group: manage organization configuration overlays.

Orgs enroll from a local file, an https URL, or a git repo
(``git+<url>#<ref>:<path>``), under unsigned, pinned_key, or dns_anchor trust.
"""
from __future__ import annotations

import dataclasses
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Optional

import typer

from ..lib.scope import get_all_tracked_repos
from ..lib.org_config import (
    OrgConfigCryptoUnavailable,
    OrgConfigError,
    OrgConfigFetchError,
    OrgConfigParseError,
    OrgConfigTrustError,
    OrgConfigUnknownSchemaError,
    OrgConfigValidationError,
    OrgPaths,
    discover_enrolled_orgs,
)
from ..lib.org_config import checkouts, git_source
from ..lib.atomic_write import atomic_write_text
from ..lib.org_config.apply import apply_org_policy, revoke_approved_prompts
from ..lib.org_config.errors import OrgApplyCommittedError
from ..lib.org_config.crypto import decode_pubkey, fingerprint
from ..lib.org_config.discovery import migrate_state
from ..lib.org_config.fetch import fetch_bytes
from ..lib.org_config.hashing import hash_config_bytes
from ..lib.org_config.parser import parse_org_config_text
from ..lib.org_config.reconcile import open_conflicts
from ..lib.org_config.resolutions import Resolution, save_resolution
from ..lib.org_config.rotation import rotation_status
from ..lib.org_config.schema import ITEM_TYPES
from ..lib.org_config.state import OrgBusyError, OrgState, StateSnapshot, org_operation, org_operation_shared, read_state, update_pending, write_state
from ..lib.org_config.trust import UnsignedConsent, UnsignedConsentDeclined, verify_trust
from ..lib.org_config.validator import validate_org_config


app = typer.Typer(help="Manage organization configurations")


EXIT_TRUST = 10
EXIT_VALIDATION = 13
EXIT_PENDING = 14  # aec update: an org has a pending review, trust change, or failed refresh


def _now_iso_utc() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _looks_like_url(s: str) -> bool:
    return s.startswith("http://") or s.startswith("https://")


def _paths() -> OrgPaths:
    return OrgPaths.default()


def _pubkey_fetcher(url: str) -> bytes:
    """Fetch a well-known pubkey. Indirection point so tests can monkeypatch."""
    return fetch_bytes(url)


def _url_fetcher(url: str) -> bytes:
    """Fetch a remote config / signature / pubkey_url. Monkeypatched in tests."""
    return fetch_bytes(url)


def _fetch_config_bytes(url: str) -> bytes:
    try:
        return _url_fetcher(url)
    except OrgConfigFetchError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=EXIT_VALIDATION) from exc


def _signature_for_url(config, url: str, signature_opt: Optional[str]) -> Optional[bytes]:
    """Acquire a detached signature for a url-fetched config.

    Precedence: explicit ``--signature`` local file, then the config's
    ``trust.signature_url``, then a ``<url>.sig`` sibling.
    """
    if signature_opt:
        sp = Path(signature_opt)
        return sp.read_bytes() if sp.exists() else None
    if config.trust_signature_url:
        return _url_fetcher(config.trust_signature_url)
    try:
        return _url_fetcher(url + ".sig")
    except OrgConfigFetchError:
        return None


def _load_signature(src_path: Path, signature_opt: Optional[str]) -> Optional[bytes]:
    """Locate a detached signature: explicit ``--signature`` or sidecar ``<config>.sig``."""
    if signature_opt:
        sp = Path(signature_opt)
        if not sp.exists():
            return None
        return sp.read_bytes()
    sidecar = src_path.with_name(src_path.name + ".sig")
    if sidecar.exists():
        return sidecar.read_bytes()
    return None


def _git_signature(dest: Path, src: "git_source.GitSource", signature_opt: Optional[str]):
    """Detached signature for a git-sourced config: ``--signature`` or ``<path>.sig`` in the checkout."""
    if signature_opt:
        sp = Path(signature_opt)
        return sp.read_bytes() if sp.exists() else None
    return git_source.read_file(dest, src.path + ".sig")


def _resolve_pubkey(config) -> Optional[str]:
    """The pinned_key public key: inline, or fetched once from ``trust.pubkey_url``."""
    if config.trust_pubkey or not config.trust_pubkey_url:
        return config.trust_pubkey
    return _url_fetcher(config.trust_pubkey_url).decode("utf-8").strip()


def _fingerprint_of(pubkey_b64: Optional[str]) -> Optional[str]:
    if not pubkey_b64:
        return None
    try:
        return fingerprint(decode_pubkey(pubkey_b64))
    except OrgConfigError:
        return None


def _anchor_of(trust_mode: str, pubkey_fingerprint: Optional[str], dns_domain: Optional[str]) -> dict:
    """The trust anchor: what a push must never change without a person consenting.

    A DNS key rotation is not part of it: that has its own path
    (``key_rotation_pending`` → ``aec org trust-rotate``).
    """
    anchor = {"trust_mode": trust_mode}
    if trust_mode == "pinned_key":
        anchor["pubkey_fingerprint"] = pubkey_fingerprint
    elif trust_mode == "dns_anchor":
        anchor["trust_dns_domain"] = dns_domain
    return anchor


def _recorded_anchor(st: OrgState) -> dict:
    return _anchor_of(st.trust_mode, st.pubkey_fingerprint, st.trust_dns_domain)


def _verify_signed_enroll(config, raw_bytes, sig_bytes, pubkey_b64, pinned_fp, confirm_fp):
    """Verify a pinned_key / dns_anchor config. Returns (fingerprint, pubkey_source).

    ``confirm_fp`` asks the person to confirm the fingerprint (first enroll or
    a trust-anchor change). Raises ``typer.Exit`` on any failure.
    """
    mode = config.trust_mode
    if sig_bytes is None:
        typer.echo(
            f"trust error: {mode} config needs a detached signature "
            "(<config>.sig sidecar, signature_url, or --signature)",
            err=True,
        )
        raise typer.Exit(code=EXIT_TRUST)
    try:
        result = verify_trust(
            trust_mode=mode,
            config_bytes=raw_bytes,
            consent=UnsignedConsent(acknowledged=True),
            pubkey_b64=pubkey_b64,
            signature=sig_bytes,
            dns_domain=config.trust_dns_domain,
            pinned_fingerprint=pinned_fp,
            pubkey_fetcher=_pubkey_fetcher,
        )
    except OrgConfigCryptoUnavailable as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=EXIT_VALIDATION) from exc
    except OrgConfigError as exc:  # trust, fetch, malformed signature
        typer.echo(f"trust error: {exc}", err=True)
        raise typer.Exit(code=EXIT_TRUST) from exc

    fp = result.pubkey_fingerprint
    if confirm_fp:
        typer.echo(f"public key fingerprint: {fp}")
        if mode == "dns_anchor":
            typer.echo(f"fetched from https://{config.trust_dns_domain}/.well-known/aec-pubkey")
        else:
            typer.echo("you should have received this fingerprint from your IT/security team.")
        if not typer.confirm("does this fingerprint match?", default=False):
            typer.echo("trust error: fingerprint not confirmed; enrollment aborted", err=True)
            raise typer.Exit(code=EXIT_TRUST)
    return fp, ("inline" if mode == "pinned_key" else "dns_anchor")


@app.command("enroll")
def enroll_cmd(
    source: str = typer.Argument(
        ..., help="Local path, https URL, or git+<url>#<ref>:<path> to an org config YAML"
    ),
    allow_unsigned: bool = typer.Option(False, "--allow-unsigned", help="Bypass the unsigned-config consent prompt"),
    signature: Optional[str] = typer.Option(None, "--signature", help="Path to a detached signature file (signed modes)"),
    trust_fingerprint: bool = typer.Option(False, "--trust-fingerprint", help="Accept the pubkey fingerprint without prompting (signed modes)"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip interactive prompts"),
    replace: Annotated[Optional[str], typer.Option(
        "--replace", metavar="ORG_ID",
        help="Swap an enrolled org's source, keeping its conflict resolutions",
    )] = None,
    delivery: Annotated[str, typer.Option(
        "--delivery",
        help="Who delivers this enrollment: self, or managed (IT/MDM; never flagged as behind)",
    )] = "self",
):
    """Enroll an org configuration from a local file, an https URL, or a git repo."""
    if delivery not in ("self", "managed"):
        typer.echo("error: --delivery must be 'self' or 'managed'", err=True)
        raise typer.Exit(code=EXIT_VALIDATION)
    perform_enroll(
        source,
        allow_unsigned=allow_unsigned,
        signature=signature,
        trust_fingerprint=trust_fingerprint,
        yes=yes,
        replace=replace,
        delivery=delivery,
    )


def _read_source(source: str, signature: Optional[str], tmp_dir: Path):
    """Read a config from its source. Returns (raw_bytes, sig_loader, source_fields, clone).

    ``sig_loader(config)`` returns the detached signature, or None. ``clone`` is
    the temporary git checkout to keep, or None.
    """
    if git_source.is_git_source(source):
        try:
            src = git_source.parse_git_source(source)
            clone = tmp_dir / "repo"
            commit = git_source.clone(src, clone)
            raw = git_source.read_file(clone, src.path)
        except (OrgConfigValidationError, OrgConfigFetchError) as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(code=EXIT_VALIDATION) from exc
        if raw is None:
            typer.echo(f"error: {src.path} not found in {src.url}@{src.ref}", err=True)
            raise typer.Exit(code=EXIT_VALIDATION)
        fields = dict(
            source_of_record="git", source_repo=src.url, source_ref=src.ref,
            source_path=src.path, resolved_commit=commit,
        )
        return raw, lambda _cfg: _git_signature(clone, src, signature), fields, clone
    if _looks_like_url(source):
        if not source.startswith("https://"):
            typer.echo("error: only https:// URLs are supported for org configs", err=True)
            raise typer.Exit(code=EXIT_VALIDATION)
        raw = _fetch_config_bytes(source)
        sig_loader = lambda cfg: _signature_for_url(cfg, source, signature)  # noqa: E731
        return raw, sig_loader, dict(source_of_record="url", source_url=source), None
    src_path = Path(source)
    if not src_path.is_file():
        typer.echo(f"error: file not found: {source}", err=True)
        raise typer.Exit(code=EXIT_VALIDATION)
    try:
        raw = src_path.read_bytes()
    except OSError as exc:
        typer.echo(f"error: could not read {source}: {exc}", err=True)
        raise typer.Exit(code=EXIT_VALIDATION) from exc
    return raw, lambda _cfg: _load_signature(src_path, signature), dict(source_of_record="local"), None


def perform_enroll(
    source: str,
    *,
    allow_unsigned: bool = False,
    signature: Optional[str] = None,
    trust_fingerprint: bool = False,
    yes: bool = False,
    replace: Optional[str] = None,
    delivery: str = "self",
    named_orgs: frozenset = frozenset(),
) -> str:
    """Read, verify, and persist an org config. Returns the org_id.

    Shared by ``aec org enroll`` and ``aec install --org-config``. Re-enrolling
    an org re-verifies trust from scratch; a trust-anchor change (mode, pinned
    key, dns domain) needs a person at a prompt, so ``--yes`` refuses it.
    """
    paths = _paths()
    # Enroll takes only the per-org state lock, not the org-operation lock: it can wait on a consent
    # prompt, which must not block checks and refreshes of every other org. Callers that enroll and
    # then apply (`org apply --enroll`, `install --org-config`) hold org_operation around both.
    if replace is not None:
        if read_state(paths, replace) is None and not paths.config_for(replace).exists():
            typer.echo(f"error: org '{replace}' is not enrolled; --replace needs an enrolled org", err=True)
            raise typer.Exit(code=EXIT_VALIDATION)
        # Persist any legacy-state migration before the source is read.
        migrate_state(paths, replace)

    paths.orgs_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix=".tmp-enroll-", dir=paths.orgs_dir))
    try:
        return _enroll_from(
            paths, source, tmp_dir, allow_unsigned, signature, trust_fingerprint, yes, replace, delivery,
            named_orgs,
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _enroll_from(
    paths, source, tmp_dir, allow_unsigned, signature, trust_fingerprint, yes, replace, delivery,
    named_orgs,
) -> str:
    raw_bytes, sig_loader, source_fields, clone = _read_source(source, signature, tmp_dir)

    try:
        frontmatter, body = parse_org_config_text(raw_bytes.decode("utf-8"))
        config = validate_org_config(frontmatter, body)
    except (OrgConfigParseError, OrgConfigValidationError, OrgConfigUnknownSchemaError, UnicodeDecodeError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=EXIT_VALIDATION) from exc
    if replace is not None and config.org_id != replace:
        typer.echo(
            f"error: {source} is org '{config.org_id}', not '{replace}'; --replace refuses a different org",
            err=True,
        )
        raise typer.Exit(code=EXIT_VALIDATION)
    # Before anything is written: a mistyped `apply --org` must not leave a new enrollment behind.
    _require_enrolled(paths, named_orgs - {config.org_id})

    prior = migrate_state(paths, config.org_id)
    pubkey_b64 = None
    if config.trust_mode == "pinned_key":
        try:
            pubkey_b64 = _resolve_pubkey(config)
        except OrgConfigFetchError as exc:
            typer.echo(f"trust error: {exc}", err=True)
            raise typer.Exit(code=EXIT_TRUST) from exc

    anchor_changed = prior is not None and (
        _recorded_anchor(prior)
        != _anchor_of(config.trust_mode, _fingerprint_of(pubkey_b64), config.trust_dns_domain)
        or bool(prior.pending and prior.pending.get("kind") == "trust_change")
    )
    if anchor_changed:
        if yes:
            typer.echo(
                f"trust error: the trust anchor of '{config.org_id}' changed "
                f"({_recorded_anchor(prior)} -> {config.trust_mode}); "
                "re-run without --yes to confirm it at the prompt",
                err=True,
            )
            raise typer.Exit(code=EXIT_TRUST)
        typer.echo(f"the trust anchor of '{config.org_id}' changed; confirm it as on a first enroll.")
        allow_unsigned = trust_fingerprint = False
    first_trust = prior is None or anchor_changed

    pubkey_fingerprint: Optional[str] = None
    pubkey_source: Optional[str] = None
    if config.trust_mode == "unsigned":
        acknowledged = allow_unsigned or yes
        if not acknowledged:
            typer.echo(
                "WARNING: this org config is unsigned. An attacker who controls the "
                "config file can change which skills, rules, agents, and MCPs are "
                "applied to your environment.",
                err=True,
            )
            acknowledged = typer.confirm("acknowledge unsigned-config risk and continue?", default=False)
        try:
            verify_trust(
                trust_mode="unsigned",
                config_bytes=raw_bytes,
                consent=UnsignedConsent(acknowledged=acknowledged),
            )
        except (OrgConfigTrustError, UnsignedConsentDeclined) as exc:
            typer.echo(f"trust error: {exc}", err=True)
            raise typer.Exit(code=EXIT_TRUST) from exc
    else:  # pinned_key or dns_anchor
        try:
            sig_bytes = sig_loader(config)
        except (OrgConfigFetchError, OrgConfigValidationError) as exc:
            typer.echo(f"trust error: {exc}", err=True)
            raise typer.Exit(code=EXIT_TRUST) from exc
        pubkey_fingerprint, pubkey_source = _verify_signed_enroll(
            config, raw_bytes, sig_bytes, pubkey_b64,
            pinned_fp=None if first_trust else prior.pubkey_fingerprint,
            confirm_fp=first_trust and not (trust_fingerprint or yes),
        )

    org_dir = paths.org_dir_for(config.org_id)
    repo_dir = org_dir / "repo"
    if repo_dir.exists():
        shutil.rmtree(repo_dir)
    if clone is not None:
        org_dir.mkdir(parents=True, exist_ok=True)
        clone.rename(repo_dir)
    (org_dir / STAGED_NAME).unlink(missing_ok=True)
    paths.config_for(config.org_id).write_bytes(raw_bytes)

    now = _now_iso_utc()
    write_state(paths, OrgState(
        org_id=config.org_id,
        config_version=config.config_version,
        config_hash=hash_config_bytes(raw_bytes),
        trust_mode=config.trust_mode,
        pubkey_fingerprint=pubkey_fingerprint,
        pubkey_source=pubkey_source,
        last_verified_at=now,
        last_applied_at=prior.last_applied_at if prior else None,
        last_applied_config_hash=(
            prior.last_applied_config_hash
            if prior and prior.config_hash == hash_config_bytes(raw_bytes) else None
        ),
        # Identical bytes keep an interrupted-apply marker: the enrollment does not finish the apply.
        pending=(
            prior.pending
            if prior and prior.config_hash == hash_config_bytes(raw_bytes)
            and (prior.pending or {}).get("kind") == "apply_failed"
            else None
        ),
        unsigned_warning_acknowledged_at=now if config.trust_mode == "unsigned" else None,
        key_rotation_pending=None,
        delivery=delivery,
        trust_dns_domain=config.trust_dns_domain if config.trust_mode == "dns_anchor" else None,
        **source_fields,
    ))

    if delivery == "managed":
        # A managed org is never flagged, so markers from an earlier self delivery are removed.
        _forget_markers(paths, config.org_id)
    typer.echo(f"enrolled org '{config.org_id}'")
    return config.org_id


def _forget_markers(paths: OrgPaths, org_id: str) -> None:
    """Remove the org's repo markers. A failure is reported; the caller's change stands."""
    try:
        with org_operation(paths):
            # shortcut: if the list of applied repos is lost, only tracked repos and this one are found.
            current = checkouts.repo_root(Path.cwd())
            others = [*get_all_tracked_repos(), *([current] if current else [])]
            for root in checkouts.forget(paths, org_id, others):
                typer.echo(f"warning: could not remove the org marker in {root}", err=True)
    except (OrgBusyError, OrgConfigError, OSError) as exc:
        typer.echo(f"warning: could not remove this org's repo markers: {exc}", err=True)


def _require_enrolled(paths: OrgPaths, names) -> None:
    if not names:
        return
    unknown = set(names) - {e.config.org_id for e in discover_enrolled_orgs(paths)}
    if unknown:
        typer.echo(f"error: not enrolled: {', '.join(sorted(unknown))}", err=True)
        raise typer.Exit(code=EXIT_VALIDATION)


# --------------------------------------------------------------------------- #
#  Refresh (aec update): fetch, evaluate against recorded trust, then        #
#  promote (signed + managed), stage for review, or record a pending.       #
# --------------------------------------------------------------------------- #

STAGED_NAME = "staged.yaml"


def _staged_path(paths: OrgPaths, org_id: str) -> Path:
    return paths.org_dir_for(org_id) / STAGED_NAME


def _set_pending(paths: OrgPaths, st: OrgState, pending: dict) -> OrgState:
    """Record ``pending``. A ``trust_change`` is never downgraded to a lesser kind."""
    def decide(current):
        return not ((current or {}).get("kind") == "trust_change" and pending["kind"] != "trust_change"), pending

    # ``st`` was read before a fetch: decide and write under the state lock from what is on disk now.
    return update_pending(paths, st.org_id, decide) or st


def _fetch_remote(paths: OrgPaths, st: OrgState):
    """Fetch a url / git org's config. Returns (raw_bytes, sig_loader, commit)."""
    if st.source_of_record == "url":
        raw = _url_fetcher(st.source_url)
        return raw, (lambda cfg: _signature_for_url(cfg, st.source_url, None)), hash_config_bytes(raw)
    src = git_source.validate_git_source(st.source_repo, st.source_ref, st.source_path)
    dest = paths.org_dir_for(st.org_id) / "repo"
    try:
        commit = git_source.refresh(src, dest) if dest.exists() else git_source.clone(src, dest)
    except OrgConfigFetchError:
        if not dest.exists():
            raise
        # A clone killed mid-way (timeout) or otherwise broken: start over.
        shutil.rmtree(dest, ignore_errors=True)
        commit = git_source.clone(src, dest)
    raw = git_source.read_file(dest, src.path)
    if raw is None:
        raise OrgConfigFetchError(f"{src.path} not found at {src.url}@{src.ref} ({commit[:12]})")
    return raw, (lambda _cfg: _git_signature(dest, src, None)), commit


def _review_summary(paths: OrgPaths, org_id: str, new_cfg) -> str:
    """One line for the pending record; prints the full policy diff."""
    from ..lib.org_config.propagation import policy_diff

    old_cfg = next((e.config for e in discover_enrolled_orgs(paths) if e.config.org_id == org_id), None)
    if old_cfg is None:
        return f"config_version {new_cfg.config_version}"
    diff = policy_diff(old_cfg, new_cfg)
    for label, values in (
        ("added", diff.items_added), ("removed", diff.items_removed),
        ("changed", diff.items_changed), ("sources", diff.source_changes),
        ("preferences", diff.preference_changes),
    ):
        for v in values:
            typer.echo(f"    {label}: {v}")
    if diff.install_mode_change:
        typer.echo(f"    install_mode: {diff.install_mode_change}")
    return (
        f"config_version {old_cfg.config_version}->{new_cfg.config_version}: "
        f"+{len(diff.items_added)} -{len(diff.items_removed)} ~{len(diff.items_changed)} items"
    )


def _refresh_one(paths: OrgPaths, st: OrgState) -> tuple[str, bool]:
    """Refresh one remote org. Returns (status, promoted)."""
    try:
        raw, sig_loader, commit = _fetch_remote(paths, st)
    except (OrgConfigFetchError, OrgConfigValidationError) as exc:
        _set_pending(paths, st, {"kind": "verify_failed", "reason": f"fetch failed: {exc}"})
        return f"verify_failed: fetch failed: {exc}", False

    def failed(reason: str) -> tuple[str, bool]:
        _set_pending(paths, st, {"kind": "verify_failed", "commit": commit, "reason": reason})
        return f"verify_failed: {reason}", False

    has_trust_change = bool(st.pending and st.pending.get("kind") == "trust_change")
    if hash_config_bytes(raw) == st.config_hash and not has_trust_change:
        _staged_path(paths, st.org_id).unlink(missing_ok=True)
        try:
            tips = _ref_only_tips(validate_org_config(*parse_org_config_text(raw.decode("utf-8"))))
        except OrgConfigError as exc:
            return failed(str(exc))
        approved = st.source_commits or {}
        # A source never approved counts too, once the org has been applied.
        moved = {
            sid: sha for sid, sha in tips.items()
            if sha != approved.get(sid) and (sid in approved or st.last_applied_at)
        }
        changes = [
            f"source {sid} moved {approved.get(sid, 'new')[:12]} -> {sha[:12]}"
            for sid, sha in sorted(moved.items())
        ]
        if st.source_of_record == "git" and commit != st.resolved_commit:
            changes.append(f"catalog moved {str(st.resolved_commit)[:12]} -> {commit[:12]}")
        if changes:
            summary = "; ".join(changes)
            typer.echo(f"org '{st.org_id}': {summary}; review it, then run `aec org apply --org {st.org_id}`")
            _set_pending(
                paths, st, {"kind": "review", "commit": commit, "summary": summary, "sources": moved}
            )
            return "pending review", False
        # Back to the applied content: a stale review or verify failure no longer applies.
        # apply_failed stays: the enrolled config is right but still unapplied.
        # Clear only the marker this refresh read: a newer one (trust_change, a later apply's) stays.
        update_pending(
            paths, st.org_id,
            lambda cur: (bool(cur) and cur == st.pending and cur.get("kind") != "apply_failed", None),
        )
        return "unchanged", False

    try:
        frontmatter, body = parse_org_config_text(raw.decode("utf-8"))
        cfg = validate_org_config(frontmatter, body)
    except (OrgConfigParseError, OrgConfigValidationError, OrgConfigUnknownSchemaError, UnicodeDecodeError) as exc:
        return failed(str(exc))
    if cfg.org_id != st.org_id:
        return failed(f"fetched config is org '{cfg.org_id}', not '{st.org_id}'")

    pubkey_b64 = None
    if cfg.trust_mode == "pinned_key":
        try:
            pubkey_b64 = _resolve_pubkey(cfg)
        except OrgConfigFetchError as exc:
            return failed(f"pubkey fetch failed: {exc}")
    new_anchor = _anchor_of(cfg.trust_mode, _fingerprint_of(pubkey_b64), cfg.trust_dns_domain)
    if has_trust_change or new_anchor != _recorded_anchor(st):
        previous = st.pending["from"] if has_trust_change else _recorded_anchor(st)
        _set_pending(paths, st, {"kind": "trust_change", "from": previous, "to": new_anchor})
        return "trust_change", False

    # The anchor matches the recorded one, so "signed" is the recorded trust_mode.
    if st.trust_mode != "unsigned":
        try:
            verify_trust(
                trust_mode=st.trust_mode,
                config_bytes=raw,
                consent=UnsignedConsent(acknowledged=True),
                pubkey_b64=pubkey_b64,
                signature=sig_loader(cfg),
                dns_domain=st.trust_dns_domain,
                pinned_fingerprint=st.pubkey_fingerprint,
                pubkey_fetcher=_pubkey_fetcher,
            )
        except OrgConfigError as exc:  # trust, fetch, malformed signature, crypto missing
            return failed(str(exc))

    now = _now_iso_utc()
    if st.trust_mode != "unsigned" and cfg.install_mode == "managed":
        _promote(paths, st, raw, cfg, commit, now)
        _staged_path(paths, st.org_id).unlink(missing_ok=True)
        return "updated", True

    try:
        tips = _ref_only_tips(cfg)
    except OrgConfigError as exc:
        return failed(str(exc))
    staged = _staged_path(paths, st.org_id)
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_bytes(raw)
    typer.echo(f"org '{st.org_id}' changed upstream; review it, then run `aec org apply --org {st.org_id}`:")
    summary = _review_summary(paths, st.org_id, cfg)
    pending = {"kind": "review", "commit": commit, "summary": summary}
    if tips:
        # Approving the review approves these source commits too.
        pending["sources"] = tips
    _set_pending(paths, st, pending)
    return "pending review", False


def _ref_only_tips(cfg) -> dict:
    """``{source_id: commit}`` each ref-only custom source's ref points at now.

    Sources pinned by ``commit`` cannot move, so they are not asked about.
    """
    from ..lib.org_config.git_source import remote_commit

    return {
        cs.id: remote_commit(cs.url, cs.ref)
        for cs in (cfg.custom_sources if cfg else ())
        if cs.commit is None
    }


def _promote(paths: OrgPaths, st: OrgState, raw: bytes, cfg, commit: str, now: str) -> OrgState:
    """Make verified bytes the enrolled config and clear any pending."""
    # By rename, never in place, so a StateSnapshot of the old file stays intact.
    atomic_write_text(paths.config_for(st.org_id), raw.decode("utf-8"))
    st = dataclasses.replace(
        st,
        config_version=cfg.config_version,
        config_hash=hash_config_bytes(raw),
        last_verified_at=now,
        resolved_commit=commit if st.source_of_record == "git" else st.resolved_commit,
        pending=None,
    )
    write_state(paths, st)
    return st


def refresh_remote_orgs(paths: OrgPaths) -> list[tuple[str, str]]:
    """Refresh url- and git-sourced orgs (used by ``aec update``; never prompts).

    Returns ``(org_id, status)`` pairs. Local orgs are never fetched. Signed +
    managed + verified changes are applied; everything else lands in
    ``pending`` for a person.
    """
    try:
        # One lock across discovery, fetch, promote, apply and the apply_failed marker, so no other
        # command can enroll, remove or write state between a promotion and its apply result.
        with org_operation(paths):
            enrolled_ids = [e.config.org_id for e in discover_enrolled_orgs(paths)]
            return _refresh_remote_orgs_locked(paths, enrolled_ids)
    except OrgBusyError:  # another aec process is working on the orgs: it will see the result
        return [("(all orgs)", "skipped: another aec process is working on the enrolled orgs")]


def _refresh_remote_orgs_locked(paths: OrgPaths, enrolled_ids: list[str]) -> list[tuple[str, str]]:
    results: list[tuple[str, str]] = []
    promoted = False
    for org_id in enrolled_ids:
        try:
            st = read_state(paths, org_id)
            if st is None or st.source_of_record not in ("url", "git"):
                continue
            st = migrate_state(paths, org_id)
            status, did_promote = _refresh_one(paths, st)
        except OrgConfigError as exc:  # e.g. corrupt state: report it, refresh the rest
            results.append((org_id, f"error: {exc}"))
            continue
        results.append((org_id, status))
        promoted = promoted or did_promote
    if promoted:
        outcome = apply_org_policy(paths, mode_override="managed")
        if outcome.skipped_reason == "locked":
            # A key rotation blocked the apply: the promoted config is enrolled but not applied.
            for i, (org_id, status) in enumerate(results):
                if status == "updated":
                    results[i] = (org_id, "skipped: apply blocked by a key rotation; run aec org apply")
        elif outcome.skipped_reason in ("source_failed", "install_failed"):
            # The new config is enrolled but not applied; keep saying so until an apply succeeds.
            reason = outcome.skipped_reason.replace("_", " ")
            for i, (org_id, status) in enumerate(results):
                st = read_state(paths, org_id) if status == "updated" else None
                if st is not None:
                    _set_pending(paths, st, {"kind": "apply_failed", "reason": reason})
                    results[i] = (org_id, f"apply_failed: {reason}")
        elif outcome.item_errors:
            # Applied, but some items failed afterwards; apply_org_policy recorded them per org.
            for i, (org_id, status) in enumerate(results):
                st = read_state(paths, org_id)
                if st is not None and (st.pending or {}).get("kind") == "apply_failed":
                    results[i] = (org_id, f"apply_failed: {st.pending.get('reason')}")
        applied = {org_id for org_id, status in results if status == "updated"}
        if applied and outcome.skipped_reason is None:
            # The policy is machine-wide, so every listed checkout now has it.
            record_checkouts(paths, applied, None, "all")
    return results


def pending_orgs(paths: OrgPaths) -> list[OrgState]:
    """Enrolled orgs whose state records a ``pending`` for a person."""
    out = []
    for enrolled in discover_enrolled_orgs(paths):
        st = read_state(paths, enrolled.config.org_id)
        if st is not None and st.pending:
            out.append(st)
    return out


def pending_fix(st: OrgState) -> str:
    """One line naming an org's pending item and the command that clears it."""
    kind = st.pending.get("kind")
    if kind == "review":
        return (
            f"org '{st.org_id}' has an unreviewed change ({st.pending.get('summary')}): "
            f"run `aec org apply --org {st.org_id}`, or `aec org apply --decline {_bare_commit(st.pending.get('commit'))[:12]}`"
        )
    if kind == "trust_change":
        return (
            f"org '{st.org_id}' trust anchor changed: run `aec org enroll --replace {st.org_id} <source>`"
        )
    if kind == "apply_failed":
        return (
            f"org '{st.org_id}' was updated but not applied ({st.pending.get('reason')}): "
            "run `aec org apply` to see why and retry"
        )
    return f"org '{st.org_id}' refresh failed ({st.pending.get('reason')}): fix the source, then `aec update`"


@app.command("list")
def list_cmd():
    """List enrolled organizations."""
    paths = _paths()
    orgs = discover_enrolled_orgs(paths)

    if not orgs:
        typer.echo("no orgs enrolled")
        return

    for enrolled in orgs:
        cfg = enrolled.config
        state = read_state(paths, cfg.org_id)
        last_applied = (state.last_applied_at if state else None) or "never applied"
        trust_mode = state.trust_mode if state else cfg.trust_mode
        pending = f"\tpending={state.pending.get('kind')}" if state and state.pending else ""
        typer.echo(
            f"{cfg.org_id}\tconfig_version={cfg.config_version}\t"
            f"trust_mode={trust_mode}\tlast_applied_at={last_applied}{pending}"
        )


def _print_status_for(paths: OrgPaths, enrolled) -> None:
    cfg = enrolled.config
    state = read_state(paths, cfg.org_id)
    typer.echo(f"org_id: {cfg.org_id}")
    typer.echo(f"  org_name: {cfg.org_name}")
    typer.echo(f"  schema_version: {cfg.schema_version}")
    typer.echo(f"  config_version: {cfg.config_version}")
    typer.echo(f"  trust_mode: {cfg.trust_mode}")
    if cfg.trust_mode == "unsigned":
        typer.echo("  WARNING: unsigned config — integrity is not cryptographically verified")
    typer.echo(f"  config_hash: {enrolled.content_hash}")
    typer.echo(f"  source_path: {enrolled.source_path}")
    if state is not None:
        typer.echo(f"  last_verified_at: {state.last_verified_at}")
        typer.echo(f"  last_applied_at: {state.last_applied_at or 'never applied'}")
        typer.echo(f"  source_of_record: {state.source_of_record}")
        if state.source_of_record == "git":
            typer.echo(f"  source: git+{state.source_repo}#{state.source_ref}:{state.source_path}")
            typer.echo(f"  resolved_commit: {state.resolved_commit}")
        if state.pubkey_fingerprint:
            typer.echo(f"  pubkey_fingerprint: {state.pubkey_fingerprint}")
        if state.trust_mode == "dns_anchor":
            typer.echo(f"  trust_dns_domain: {state.trust_dns_domain or 'not recorded'}")
        if state.pending:
            typer.echo(f"  pending: {pending_fix(state)}")
        rs = rotation_status(
            pending=state.key_rotation_pending, now=_now_iso_utc(), org_id=cfg.org_id
        )
        if rs.state == "warn":
            typer.echo(f"  key_rotation: PENDING ({rs.days_remaining} days remaining) — {rs.message}")
        elif rs.state == "locked":
            typer.echo(f"  key_rotation: LOCKED — {rs.message}")
        _print_checkouts(paths, state)
    else:
        typer.echo("  state: (no state file)")


def _print_checkouts(paths: OrgPaths, st: OrgState) -> None:
    if st.delivery == "managed":
        typer.echo("  delivery: managed")
        return
    current = checkouts.repo_root(Path.cwd())
    try:
        surveyed = checkouts.survey(paths, st, current)
    except OrgConfigError as exc:
        typer.echo(f"  repos: {exc}")
        return
    labels = {
        "stale": "behind", "no-record": "no recorded check", "missing": "missing, skipped",
        "unreadable": "unreadable marker",
    }
    for root, state in surveyed:
        if state in labels:
            typer.echo(f"  repo {labels[state]}: {root}")


@app.command("status")
def status_cmd(
    org_id: Optional[str] = typer.Argument(None, help="Limit to a single org id"),
):
    """Show detailed status for enrolled organizations."""
    paths = _paths()
    orgs = discover_enrolled_orgs(paths)

    if org_id is not None:
        matches = [e for e in orgs if e.config.org_id == org_id]
        if not matches:
            typer.echo(f"error: org '{org_id}' is not enrolled", err=True)
            raise typer.Exit(code=EXIT_VALIDATION)
        _print_status_for(paths, matches[0])
        return

    if not orgs:
        typer.echo("no orgs enrolled")
        return

    for enrolled in orgs:
        _print_status_for(paths, enrolled)


def _one_line(text: object) -> str:
    # backslashreplace: a lone surrogate in recorded text must not make the echo itself fail.
    return " ".join(str(text).split()).encode("utf-8", "backslashreplace").decode("utf-8")


def _repo_is_tracked(repo: Path, find_tracked_repo) -> bool:
    """True when ``repo`` exists and its own checkout is tracked: an untracked git
    checkout nested inside a tracked one does not inherit the parent's tracking."""
    path = repo.resolve()
    if not path.is_dir():
        return False
    root = find_tracked_repo(path)
    if root is None:
        return False
    d = path
    while d != root:  # root is path or one of its parents
        if (d / ".git").exists():
            return False
        d = d.parent
    return True


def _org_check_failures(paths: OrgPaths, repo: Optional[Path]) -> tuple[list[str], list[str]]:
    """Return (pass lines, failure reasons) for ``aec org check``. Writes no org state.

    Holds the org operation locks while it reads, so it never mixes the files of two
    versions; if an apply or refresh is running it FAILs (fail-safe) instead of guessing."""
    try:
        with org_operation_shared(paths):
            return _org_check_failures_locked(paths, repo)
    except OrgBusyError as exc:
        return [], [f"{_one_line(exc)}: rerun `aec org check` once it finishes"]
    except OSError as exc:  # the lock file cannot be created (read-only org directory): FAIL, not a traceback
        return [], [f"cannot take the org lock ({type(exc).__name__}: {_one_line(exc)})"]


def _org_check_failures_locked(paths: OrgPaths, repo: Optional[Path]) -> tuple[list[str], list[str]]:
    from ..lib.org_config.state import read_state_readonly
    from ..lib.scope import find_tracked_repo

    passed: list[str] = []
    failed: list[str] = []
    try:
        orgs = discover_enrolled_orgs(paths)
    except Exception as exc:  # noqa: BLE001 - a check reports any unreadable enrollment as a FAIL line, never a traceback
        orgs = []
        failed.append(f"enrolled org config unreadable ({type(exc).__name__}: {_one_line(exc)}): run `aec org list`")
    else:
        if not orgs:
            failed.append("no org enrolled: run `aec org enroll <source>`")
    for enrolled in orgs:
        org_id = enrolled.config.org_id
        try:
            state = read_state_readonly(paths, org_id)
        except OrgConfigError as exc:
            failed.append(
                f"org '{org_id}' state unreadable ({_one_line(exc)}): restore or delete "
                f"{paths.state_for(org_id)}, then run `aec org enroll --replace {org_id} <source>`"
            )
            continue
        try:
            rec = state.key_rotation_pending if state is not None else None
            if rec is not None and not (isinstance(rec, dict) and rec.get("detected_at")):
                raise ValueError("key_rotation_pending is not a record with detected_at")
            locked = state is not None and rotation_status(
                pending=state.key_rotation_pending, now=_now_iso_utc(), org_id=org_id
            ).state == "locked"
        except Exception as exc:  # noqa: BLE001 - a malformed rotation record is a FAIL line, never a traceback
            failed.append(
                f"org '{org_id}' key rotation record unreadable ({type(exc).__name__}: {_one_line(exc)}): "
                f"run `aec org enroll --replace {org_id} <source>`"
            )
            continue
        if locked and not (state.pending and state.pending.get("kind") == "trust_change"):
            # apply refuses while locked, so this outranks a pending item whose fix is `aec org apply`;
            # a trust_change is recovered by enroll --replace, which trust-rotate itself points to
            failed.append(f"org '{org_id}' is locked by an unacknowledged signing-key change: run `aec org trust-rotate {org_id}`")
        elif state is not None and state.pending:
            failed.append(_one_line(pending_fix(state)))
        elif state is None or not state.last_applied_at:
            failed.append(f"org '{org_id}' never applied: run `aec org apply`")
        elif state.last_applied_config_hash != enrolled.content_hash:
            failed.append(f"org '{org_id}' config_version {enrolled.config.config_version} is enrolled but not applied: run `aec org apply`")
        else:
            passed.append(
                f"org={org_id} config_version={enrolled.config.config_version} "
                f"applied={state.last_applied_at}"
            )
    if repo is not None:
        try:
            tracked = _repo_is_tracked(repo, find_tracked_repo)
        except Exception as exc:  # noqa: BLE001 - a corrupt tracked-repos registry is a FAIL line, never a traceback
            failed.append(f"tracked-repos registry unreadable ({type(exc).__name__}: {_one_line(exc)}): run `aec doctor`")
        else:
            if not tracked:
                failed.append(f"repo {repo.resolve()} is not tracked by aec: run `aec setup` in it")
    return passed, failed


@app.command("check")
def check_cmd(
    repo: Annotated[
        Optional[Path],
        typer.Option("--repo", help="Also require this repo to be tracked by aec"),
    ] = None,
    stale: bool = typer.Option(False, "--stale", help="Also list repos behind their org; exit 14 if any"),
    discover: bool = typer.Option(False, "--discover", help="Also list repos with no aec record"),
    root: Optional[list[Path]] = typer.Option(
        None, "--root", help="Folder of repos for --discover (repeatable; default: this repo's parent)"
    ),
    session_start: bool = typer.Option(False, "--session-start", help="One line per org this repo is behind"),
):
    """Read-only: print one PASS line per org, or FAIL lines and exit non-zero."""
    paths = _paths()
    if session_start:
        _session_start_lines(paths)
        return
    passed, failed = _org_check_failures(paths, repo)
    current = checkouts.repo_root(repo or Path.cwd())
    notes: list[str] = []
    behind = False
    if stale:
        for st in _readable_states(paths):
            try:
                for path, state in checkouts.survey(paths, st, current):
                    if state == "stale":
                        behind = True
                        notes.append(f"STALE org={st.org_id} repo={path}")
                    elif state == "unreadable":
                        failed.append(f"org={st.org_id} repo={path} unreadable {checkouts.MARKER}")
                    elif state in ("no-record", "missing"):
                        why = "no recorded check" if state == "no-record" else "recorded repo missing, skipped"
                        notes.append(f"NOTE org={st.org_id} repo={path} {why}")
            except OrgConfigError as exc:
                failed.append(str(exc))
    if failed:
        for reason in failed:
            typer.echo(f"aec-org-check: FAIL {_one_line(reason)}")
    else:
        where = f" repo={repo.resolve()} tracked=yes" if repo is not None else ""
        for line in passed:
            typer.echo(_one_line(f"aec-org-check: PASS {line}{where}"))
    if discover:
        roots = root or ([current.parent] if current is not None else [])
        found, problems = checkouts.candidates(roots)
        if not roots:
            problems = ["not in a git repository: name a folder with --root"]
        notes += [f"CANDIDATE repo={path} org membership unknown" for path in found]
        notes += [f"NOTE {problem}" for problem in problems]
    for note in notes:
        typer.echo(_one_line(f"aec-org-check: {note}"))
    if failed or behind:
        raise typer.Exit(code=EXIT_PENDING)


def _readable_states(paths: OrgPaths) -> list[OrgState]:
    from ..lib.org_config.state import read_state_readonly

    states = []
    try:
        enrolled_orgs = discover_enrolled_orgs(paths)
    except Exception as exc:  # noqa: BLE001 - reported, never a traceback in a check
        typer.echo(f"aec-org-check: NOTE org configs unreadable ({_one_line(exc)})", err=True)
        return []
    for enrolled in enrolled_orgs:
        org_id = enrolled.config.org_id
        try:
            states.append(read_state_readonly(paths, org_id))
        except Exception as exc:  # noqa: BLE001 - one bad state file must not hide the others
            typer.echo(f"aec-org-check: NOTE org '{org_id}' state unreadable ({_one_line(exc)})", err=True)
    return [st for st in states if st is not None]


def _session_start_lines(paths: OrgPaths) -> None:
    """Local files only, and always exit 0: a session start is never blocked."""
    current = checkouts.repo_root(Path.cwd())
    if current is None:
        return
    for st in _readable_states(paths):
        if st.delivery == "managed":
            continue
        try:
            if checkouts.status(current, st) == "stale":
                typer.echo(f"org {st.org_id} is behind here; run aec org apply --org {st.org_id}")
        except OrgConfigError as exc:
            typer.echo(f"aec org check: {_one_line(exc)}", err=True)


@app.command("show")
def show_cmd(
    org_id: str = typer.Argument(..., help="Org id to show"),
    raw: bool = typer.Option(False, "--raw", help="Print the on-disk config file verbatim"),
):
    """Print the resolved (or raw) config for an enrolled org."""
    paths = _paths()
    cfg_path = paths.config_for(org_id)
    if not cfg_path.exists():
        typer.echo(f"error: org '{org_id}' is not enrolled (no file at {cfg_path})", err=True)
        raise typer.Exit(code=EXIT_VALIDATION)

    raw_bytes = cfg_path.read_bytes()

    if raw:
        typer.echo(raw_bytes.decode("utf-8"))
        return

    try:
        frontmatter, body = parse_org_config_text(raw_bytes.decode("utf-8"))
        config = validate_org_config(frontmatter, body)
    except (OrgConfigParseError, OrgConfigValidationError, OrgConfigUnknownSchemaError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=EXIT_VALIDATION) from exc

    typer.echo(f"schema_version: {config.schema_version}")
    typer.echo(f"org_id: {config.org_id}")
    typer.echo(f"org_name: {config.org_name}")
    typer.echo(f"config_version: {config.config_version}")
    if config.description:
        typer.echo(f"description: {config.description}")
    typer.echo(f"trust_mode: {config.trust_mode}")
    typer.echo("default_sources:")
    for k, v in sorted(config.default_sources.items()):
        typer.echo(f"  {k}: {v}")
    typer.echo(f"custom_sources: {len(config.custom_sources)}")
    typer.echo("items:")
    for item_type in ITEM_TYPES:
        count = len(config.items.get(item_type, {}))
        typer.echo(f"  {item_type}: {count}")


@app.command("remove")
def remove_cmd(
    org_id: str = typer.Argument(..., help="Org id to remove"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt"),
):
    """Remove an enrolled org's config and state."""
    paths = _paths()
    cfg_path = paths.config_for(org_id)
    state_path = paths.state_for(org_id)

    if not cfg_path.exists() and not state_path.exists():
        typer.echo(f"error: org '{org_id}' is not enrolled", err=True)
        raise typer.Exit(code=EXIT_VALIDATION)

    if not yes:
        confirmed = typer.confirm(f"remove org '{org_id}' (config + state)?", default=False)
        if not confirmed:
            typer.echo("aborted")
            raise typer.Exit(code=1)

    try:
        # Same operation lock as apply, refresh and trust-rotate, so a rotation cannot recreate
        # the state of an org that is being removed. Lock files stay: other processes may hold them.
        with org_operation(paths):
            # Revoke first: if it fails the org stays enrolled, so `aec org remove` can be retried.
            revoke_approved_prompts(paths, org_id)
            _forget_markers(paths, org_id)
            for p in (cfg_path, state_path):
                try:
                    if p.exists():
                        p.unlink()
                except OSError as exc:
                    typer.echo(f"warning: could not remove {p}: {exc}", err=True)
            shutil.rmtree(paths.org_dir_for(org_id), ignore_errors=True)  # git clone + staged review
    except OrgBusyError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=EXIT_VALIDATION)

    typer.echo(f"removed org '{org_id}'")


@app.command("trust-rotate")
def trust_rotate_cmd(
    org_id: str = typer.Argument(..., help="Org id whose signing key to rotate"),
    signature: Optional[str] = typer.Option(None, "--signature", help="Detached signature for the current config"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the fingerprint confirmation prompt"),
):
    """Acknowledge a rotated public key for a signed org (pinned_key or dns_anchor)."""
    paths = _paths()
    try:
        # Held from the first state read to the write, including the confirmation prompt.
        with org_operation(paths):
            _trust_rotate_locked(paths, org_id, signature, yes)
    except OrgBusyError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=EXIT_VALIDATION)


def _trust_rotate_locked(paths: OrgPaths, org_id: str, signature: Optional[str], yes: bool) -> None:
    cfg_path = paths.config_for(org_id)
    if not cfg_path.exists():
        typer.echo(f"error: org '{org_id}' is not enrolled", err=True)
        raise typer.Exit(code=EXIT_VALIDATION)
    prior = migrate_state(paths, org_id)
    if prior is not None and prior.pending and prior.pending.get("kind") == "trust_change":
        typer.echo(
            f"trust error: '{org_id}' has a pending trust-anchor change; a key rotation "
            f"cannot confirm it. Run `aec org enroll --replace {org_id} <source>`.",
            err=True,
        )
        raise typer.Exit(code=EXIT_TRUST)

    raw_bytes = cfg_path.read_bytes()
    try:
        frontmatter, body = parse_org_config_text(raw_bytes.decode("utf-8"))
        config = validate_org_config(frontmatter, body)
    except (OrgConfigParseError, OrgConfigValidationError, OrgConfigUnknownSchemaError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=EXIT_VALIDATION) from exc

    if config.trust_mode not in ("pinned_key", "dns_anchor"):
        typer.echo(
            f"error: org '{org_id}' is not a signed org (trust_mode={config.trust_mode})",
            err=True,
        )
        raise typer.Exit(code=EXIT_VALIDATION)

    sig_bytes = _load_signature(cfg_path, signature)
    if sig_bytes is None:
        typer.echo(
            "error: need a detached signature for the current config "
            "(<config>.sig sidecar or --signature)",
            err=True,
        )
        raise typer.Exit(code=EXIT_VALIDATION)

    # Verify the config against its new key (no pinned comparison — that is the
    # whole point of a rotation), then require explicit acknowledgment.
    try:
        if config.trust_mode == "pinned_key":
            result = verify_trust(
                trust_mode="pinned_key",
                config_bytes=raw_bytes,
                consent=UnsignedConsent(acknowledged=True),
                pubkey_b64=config.trust_pubkey,
                signature=sig_bytes,
                pinned_fingerprint=None,
            )
            pubkey_source = "inline"
        else:  # dns_anchor
            result = verify_trust(
                trust_mode="dns_anchor",
                config_bytes=raw_bytes,
                consent=UnsignedConsent(acknowledged=True),
                signature=sig_bytes,
                # The recorded domain, never the on-disk yaml's: a rotation
                # changes the key, not where the key comes from.
                dns_domain=prior.trust_dns_domain if prior else config.trust_dns_domain,
                pinned_fingerprint=None,
                pubkey_fetcher=_pubkey_fetcher,
            )
            pubkey_source = "dns_anchor"
    except OrgConfigCryptoUnavailable as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=EXIT_VALIDATION) from exc
    except (OrgConfigTrustError, OrgConfigFetchError) as exc:
        typer.echo(f"trust error: {exc}", err=True)
        raise typer.Exit(code=EXIT_TRUST) from exc

    new_fp = result.pubkey_fingerprint
    old_fp = prior.pubkey_fingerprint if prior else None
    if old_fp == new_fp:
        typer.echo(f"no rotation needed: key fingerprint unchanged ({new_fp})")
        return

    if not yes:
        typer.echo(f"old fingerprint: {old_fp}")
        typer.echo(f"new fingerprint: {new_fp}")
        if not typer.confirm("acknowledge the rotated key?", default=False):
            typer.echo("aborted")
            raise typer.Exit(code=1)

    now = _now_iso_utc()
    if prior is not None:
        new_state = dataclasses.replace(
            prior,
            config_version=config.config_version,
            config_hash=hash_config_bytes(raw_bytes),
            pubkey_fingerprint=new_fp,
            pubkey_source=pubkey_source,
            last_verified_at=now,
            key_rotation_pending=None,
        )
    else:
        new_state = OrgState(
            org_id=org_id,
            config_version=config.config_version,
            config_hash=hash_config_bytes(raw_bytes),
            trust_mode=config.trust_mode,
            pubkey_fingerprint=new_fp,
            pubkey_source=pubkey_source,
            last_verified_at=now,
            last_applied_at=None,
            source_of_record="local",
            unsigned_warning_acknowledged_at=None,
            key_rotation_pending=None,
            trust_dns_domain=config.trust_dns_domain if config.trust_mode == "dns_anchor" else None,
        )
    write_state(paths, new_state)
    typer.echo(f"rotated pinned key for '{org_id}' to {new_fp}")


def _format_conflict(conflict) -> str:
    parts = ", ".join(f"{p.org_id}={p.value}" for p in conflict.participants)
    return f"[{conflict.conflict_id}] {conflict.kind} on {conflict.subject}: {parts}"


def _resolve_one(paths: OrgPaths, oc) -> None:
    conflict = oc.conflict
    typer.echo("")
    typer.echo(f"Conflict ({conflict.kind}) on {conflict.subject}:")
    options: list[tuple[str, str]] = [
        (f"honor:{p.org_id}", f"honor {p.org_id} ({p.value})") for p in conflict.participants
    ]
    options.append(("skip", "skip — apply nobody's choice for this item"))
    options.append(("defer", "defer — ask me again next time"))
    for i, (_, label) in enumerate(options, start=1):
        typer.echo(f"  {i}. {label}")

    choice = typer.prompt(f"Choice [1-{len(options)}]", default=str(len(options)))
    try:
        decision = options[int(choice) - 1][0]
    except (ValueError, IndexError):
        typer.echo("invalid choice; deferring", err=True)
        return

    if decision == "defer":
        typer.echo(f"deferred {conflict.subject}")
        return

    save_resolution(
        paths,
        Resolution(
            conflict_id=conflict.conflict_id,
            decision=decision,
            input_hash=oc.input_hash,
            decided_at=_now_iso_utc(),
        ),
    )
    typer.echo(f"resolved {conflict.subject}: {decision}")


@app.command("resolve")
def resolve_cmd(
    conflict_id: Optional[str] = typer.Argument(None, help="Resolve a single conflict by id"),
    list_only: bool = typer.Option(False, "--list", help="List open conflicts without prompting"),
):
    """Resolve conflicts between multiple enrolled org configs."""
    paths = _paths()
    opens = open_conflicts(paths)

    if not opens:
        typer.echo("no unresolved org conflicts")
        return

    if list_only:
        for oc in opens:
            typer.echo(_format_conflict(oc.conflict))
        return

    if conflict_id is not None:
        targets = [oc for oc in opens if oc.conflict.conflict_id == conflict_id]
        if not targets:
            typer.echo(f"error: no open conflict with id '{conflict_id}'", err=True)
            raise typer.Exit(code=EXIT_VALIDATION)
    else:
        targets = opens

    for oc in targets:
        _resolve_one(paths, oc)


@app.command("apply")
def apply_cmd(
    enroll: Optional[str] = typer.Option(
        None, "--enroll", help="Enroll a config (local path or https url) before applying"
    ),
    allow_unsigned: bool = typer.Option(False, "--allow-unsigned", help="Allow an unsigned --enroll source"),
    managed: bool = typer.Option(False, "--managed", help="Force silent (managed) apply"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show the plan without applying"),
    yes: bool = typer.Option(
        False, "--yes", "-y",
        help="Apply without confirmation (guided mode). Does not answer the repo scope question: "
        "use --repo-only or --all-repos",
    ),
    decline: Optional[str] = typer.Option(
        None, "--decline", metavar="COMMIT",
        help="Discard a pending upstream change (commit prefix, 7+ chars) instead of applying it",
    ),
    repo_only: bool = typer.Option(False, "--repo-only", help="Record the update for this repo only"),
    all_repos: bool = typer.Option(
        False, "--all-repos", help="Record the update for every repo this org was applied to on this machine"
    ),
    org: Optional[list[str]] = typer.Option(
        None, "--org", help="Limit approval and repo records to this org (repeatable)"
    ),
    repo: Optional[Path] = typer.Option(None, "--repo", help="Apply to this repo instead of the current one"),
):
    """Apply enrolled org policy to this environment (preferences, prompts, items).

    A change ``aec update`` staged for review is part of what this applies;
    ``--decline <commit>`` discards it instead. Without a terminal (or with
    ``--non-interactive``) a staged change is approved only for orgs named with
    ``--org``; if one is left unapproved and no org was named, nothing is applied
    and the exit code is 14.
    """
    paths = _paths()
    if repo_only and all_repos:
        typer.echo("error: --repo-only and --all-repos are opposites", err=True)
        raise typer.Exit(code=EXIT_VALIDATION)
    current = checkouts.repo_root(repo or Path.cwd())
    if repo is not None and current is None:
        typer.echo(f"error: {repo} is not in a git repository", err=True)
        raise typer.Exit(code=EXIT_VALIDATION)
    scope = "this" if repo_only else "all" if all_repos else None
    # One operation lock for the whole command (enroll, promotion, apply, decline), so a refresh from
    # `aec update`, a removal or a second apply cannot interleave with it.
    try:
        with org_operation(paths):
            if decline is None and enroll:
                perform_enroll(
                    enroll, allow_unsigned=allow_unsigned, yes=yes, named_orgs=frozenset(org or ())
                )
            # After --enroll, so the org it just added can be named.
            _require_enrolled(paths, org or ())
            _apply_cmd_locked(paths, decline, managed, dry_run, yes, set(org or ()), current, scope)
    except OrgBusyError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=EXIT_VALIDATION) from exc


def _apply_cmd_locked(paths: OrgPaths, decline, managed, dry_run, yes, only, current, scope) -> None:
    if decline is not None:
        _decline_review(paths, decline)
        return

    # Promote staged reviews first so the propagation gate sees them as the
    # enrolled content; roll back unless apply_org_policy reached its commit point
    # (publish + stamp). It says so itself by calling ``on_commit``, which releases the
    # snapshots; a failure after that surfaces as OrgApplyCommittedError. Anything else
    # (declined, dry-run, locked, a pre-commit failure, Ctrl-C) restores.
    backups: dict = {}

    def release_backups() -> None:
        # Called at the commit point, not after: a process killed between the stamp and
        # here would leave snapshots that the next reader rolls back over the stamp.
        while backups:  # pop first: a failure here must never leave a snapshot to restore
            org_id, snapshot = backups.popitem()
            snapshot.drop()
            _staged_path(paths, org_id).unlink(missing_ok=True)

    try:
        if _promote_staged_reviews(paths, backups, only, dry_run):
            # A script must not read "left untouched" as success, so nothing is applied or stamped.
            typer.echo("Nothing was applied: name each pending org with --org, or run this at a terminal.")
            raise typer.Exit(code=EXIT_PENDING)
        outcome = apply_org_policy(
            paths,
            mode_override="managed" if managed else None,
            dry_run=dry_run,
            confirm=(lambda _policy: True) if yes else None,
            on_commit=release_backups,
        )
    except OrgApplyCommittedError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=EXIT_VALIDATION) from exc
    finally:
        for snapshot in backups.values():  # empty once committed
            snapshot.restore()
    recorded = outcome.skipped_reason is not None or record_checkouts(paths, only, current, scope)
    exit_for_outcome(outcome)
    if not recorded:
        raise typer.Exit(code=EXIT_VALIDATION)


def _attended() -> bool:
    from ..lib.prompts import is_non_interactive

    return sys.stdin.isatty() and not is_non_interactive()


def _ask_scope(org_id: str, behind: int) -> str:
    from ..lib.prompt_catalog.lifecycle_area import ORG_APPLY_SCOPE
    from ..lib.prompts import prompt

    return prompt(
        ORG_APPLY_SCOPE,
        f"org '{org_id}' ({behind} other repo(s) behind): Just this repo or all repos "
        "this aec org is installed to? [THIS/all]: ",
        type="enum",
        default="this",
        choices=["this", "all"],
    ).strip()


def record_checkouts(paths: OrgPaths, only: set, current: Optional[Path], scope: Optional[str]) -> bool:
    """Mark the checkouts that now have each applied org's revision. False if any failed."""
    ok, wrote = True, False
    for enrolled in discover_enrolled_orgs(paths):
        org_id = enrolled.config.org_id
        if only and org_id not in only:
            continue
        st = read_state(paths, org_id)
        if st is None or st.delivery == "managed":
            continue
        if st.pending or st.last_applied_config_hash != st.config_hash:
            typer.echo(f"org '{org_id}' not recorded for any repo: it is not fully applied")
            continue
        try:
            behind = []
            for root, state in checkouts.survey(paths, st, current):
                if state == "missing":
                    typer.echo(f"org '{org_id}': recorded repo {root} is gone; dropped")
                    checkouts.drop(paths, org_id, root)
                elif root != current and state != "current":
                    behind.append(root)
            chosen = scope
            if behind and chosen is None and _attended():
                chosen = _ask_scope(org_id, len(behind))
            targets = [current] if current is not None else []
            if chosen == "all":
                targets += behind
                if current is not None and not checkouts.recorded(paths, org_id):
                    typer.echo(f"org '{org_id}': no list of other repos on this machine; current repo only")
            elif behind:
                typer.echo(
                    f"org '{org_id}': this repo only; {len(behind)} other repo(s) still behind (use --all-repos)"
                )
        except OrgConfigError as exc:
            typer.echo(f"error: org '{org_id}': {exc}", err=True)
            ok = False
            continue
        for root in targets:
            try:
                checkouts.record(paths, root, st, _now_iso_utc())
                wrote = True
                typer.echo(f"org '{org_id}': recorded as applied in {root}")
            except (OSError, OrgConfigError) as exc:
                typer.echo(f"error: org '{org_id}': could not record {root}: {exc}", err=True)
                ok = False
    if wrote:
        try:
            checkouts.install_session_check(paths)
        except (OSError, ValueError) as exc:  # the apply stands; only the reminder is missing
            typer.echo(f"warning: could not install the session-start check: {exc}", err=True)
    return ok


def exit_for_outcome(outcome) -> None:
    """The one mapping from an ApplyOutcome to an exit code, for every command that
    applies org policy (`aec org apply`, `aec install --org-config`): raises
    ``typer.Exit`` for a locked or failed apply, returns for a clean or skipped one."""
    if outcome.skipped_reason == "locked":
        raise typer.Exit(code=EXIT_TRUST)
    if outcome.skipped_reason in ("source_failed", "install_failed") or outcome.item_errors:
        raise typer.Exit(code=EXIT_VALIDATION)


def _promote_staged_reviews(paths: OrgPaths, backups: dict, only: set, dry_run: bool) -> bool:
    """Promote every staged review, recording ``{org_id: StateSnapshot}`` in
    ``backups`` before each one so a failure part-way can still roll back.

    True if an unattended run naming no org left a review unapproved. A dry run
    previews every review, since its changes are always rolled back."""
    unapproved = False
    for st in pending_orgs(paths):
        staged = _staged_path(paths, st.org_id)
        sources = st.pending.get("sources") or {}
        commit = st.pending.get("commit")
        catalog_moved = st.source_of_record == "git" and commit not in (None, st.resolved_commit)
        if st.pending.get("kind") != "review" or not (staged.exists() or sources or catalog_moved):
            continue
        if st.org_id not in only and (only or not (dry_run or _attended())):
            unapproved = unapproved or not only
            typer.echo(
                f"org '{st.org_id}' has a pending change, left untouched: "
                f"run `aec org apply --org {st.org_id}` to approve it"
            )
            continue
        backups[st.org_id] = StateSnapshot(paths, [st.org_id], config=True)
        if sources:
            # The reviewed source commits become the approved ones the apply checks out.
            # Approved but not yet checked out: not applied until apply stamps it again.
            st = dataclasses.replace(
                st, source_commits={**(st.source_commits or {}), **sources}, last_applied_config_hash=None,
            )
        if not staged.exists():
            if catalog_moved:
                st = dataclasses.replace(st, resolved_commit=commit, last_applied_config_hash=None)
            write_state(paths, dataclasses.replace(st, pending=None))
            continue
        raw = staged.read_bytes()
        frontmatter, body = parse_org_config_text(raw.decode("utf-8"))
        cfg = validate_org_config(frontmatter, body)
        _promote(paths, st, raw, cfg, commit, _now_iso_utc())
    return unapproved


def _bare_commit(commit) -> str:
    """A pending commit without the ``sha256:`` a url config hash carries."""
    return str(commit or "").removeprefix("sha256:")


def _decline_review(paths: OrgPaths, commit_prefix: str) -> None:
    commit_prefix = _bare_commit(commit_prefix)
    if len(commit_prefix) < 7:
        typer.echo("error: --decline needs at least 7 characters of the commit", err=True)
        raise typer.Exit(code=EXIT_VALIDATION)
    pending = pending_orgs(paths)
    matches = [st for st in pending if _bare_commit(st.pending.get("commit")).startswith(commit_prefix)]
    if not matches:
        # A trust_change has no commit to name; say what clears it instead.
        trust = [st for st in pending if st.pending.get("kind") == "trust_change"]
        typer.echo(f"error: no pending review matches '{commit_prefix}'", err=True)
        for st in trust:
            typer.echo(f"  {pending_fix(st)}", err=True)
        raise typer.Exit(code=EXIT_TRUST if trust else EXIT_VALIDATION)
    for st in matches:
        if st.pending.get("kind") != "review":
            typer.echo(
                f"error: '{st.org_id}' pending is {st.pending.get('kind')}, not a review; "
                f"{pending_fix(st)}",
                err=True,
            )
            raise typer.Exit(code=EXIT_TRUST if st.pending.get("kind") == "trust_change" else EXIT_VALIDATION)
        _staged_path(paths, st.org_id).unlink(missing_ok=True)
        write_state(paths, dataclasses.replace(st, pending=None))
        typer.echo(f"declined {st.pending.get('commit')} for org '{st.org_id}'")


# Public alias matching the registration convention used elsewhere in cli.py.
org_app = app
