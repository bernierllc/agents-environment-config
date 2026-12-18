#!/usr/bin/env python3
"""First-pass repo inventory and capability map for the adoption-planner plugin.

    inventory.py <repo> [--catalog catalog.json] [--out plan.md]
    inventory.py --check <plan.md> [--catalog catalog.json]

Read-only on <repo>: symlinks are never followed, and --out must resolve outside <repo> and
must not exist yet. The catalog is a JSON list of {"capability": str, "service": str,
"status": str}; without one every capability row is `gap`. Signals are file-name and
dependency heuristics: they find candidates, the agent reads the code to confirm.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "dist", "build", ".next", "__pycache__"}
MAX_BYTES = 512_000
HEADER = ["capability", "evidence in repo", "catalog service", "status", "seam"]

def _w(words: str) -> str:
    """Path regex matching `words` only as a whole name part (AUTHORS.md is not auth, AGENTS.md is not an agent)."""
    return rf"(^|[/_.-])({words})s?([/_.-]|$)"


# capability -> (path regexes, content regexes)
SIGNALS = {
    "datastore": ([r"(^|/)migrations?/", r"schema\.prisma$", r"(^|/)supabase/"], [r"supabase", r"psycopg|sqlalchemy|prisma|knex|typeorm"]),
    "auth": ([_w("auth|authn|authentication|oauth|login")], [r"next-auth|supabase\.auth|passport|jsonwebtoken|clerk"]),
    "email": ([_w("email|mail")], [r"sendgrid|nodemailer|postmark|mailgun|resend|client-ses"]),
    "storage": ([_w("s3|storage|upload")], [r"aws-sdk|@aws-sdk/client-s3|boto3|cloudinary"]),
    "payments": ([_w("stripe|billing")], [r"stripe"]),
    "jobs": ([_w("cron|job|worker")], [r"bullmq|celery|node-cron|\"crons\""]),
    "ai-agent": ([_w("agent|chat").replace("s?", ""), r"(^|/)agents/"], [r"@ai-sdk/|openai|anthropic|langchain"]),
    # ai-agent paths take no plural: AGENTS.md is an instruction file, not an agent
    "deploy": ([r"vercel\.json$", r"Dockerfile$", r"railway\.(json|toml)$", r"\.github/workflows/"], []),
}


def _files(repo: Path):
    """Regular files under repo; prunes SKIP_DIRS before descending and skips every symlink."""
    for root, dirs, names in os.walk(repo, followlinks=False):
        # A subdirectory with its own .git is another checkout (a linked worktree or submodule), not this repo.
        dirs[:] = sorted(
            d for d in dirs
            if d not in SKIP_DIRS and not os.path.islink(os.path.join(root, d)) and not os.path.lexists(os.path.join(root, d, ".git"))
        )
        for name in sorted(names):
            if name == ".git":  # a linked-worktree pointer file, not repo content
                continue
            p = Path(root, name)
            if not p.is_symlink() and p.is_file():
                yield p


def _read(p: Path) -> str:
    """At most MAX_BYTES, read bounded; a larger file is treated as unreadable text."""
    with p.open("rb") as f:
        data = f.read(MAX_BYTES + 1)
    return "" if len(data) > MAX_BYTES else data.decode(errors="ignore")


def inventory(repo: Path) -> dict:
    found: dict = {}
    for p in _files(repo):
        rel = p.relative_to(repo).as_posix()
        try:
            text = _read(p)
        except OSError:
            continue
        for cap, (paths, contents) in SIGNALS.items():
            hit = any(re.search(r, rel, re.I) for r in paths) or any(re.search(r, text, re.I) for r in contents)
            if hit:
                found.setdefault(cap, []).append(rel)
    return {cap: sorted(set(v))[:5] for cap, v in sorted(found.items())}


def _plain(text: str) -> str:
    """Cell text with whitespace collapsed and `<` entity-escaped, so no cell can open an HTML comment."""
    return " ".join(text.split()).replace("<", "&lt;")


def _esc(text: str) -> str:
    """One table cell: _plain, with a literal pipe escaped so it stays inside its cell."""
    return _plain(text).replace("|", "\\|")


def capability_map(inv: dict, catalog: list) -> str:
    by_cap = {}
    for row in catalog:
        by_cap.setdefault(row["capability"], row)
    lines = ["| Capability | Evidence in repo | Catalog service | Status | Seam |", "|---|---|---|---|---|"]
    if not inv:  # the check requires at least one row, so an empty inventory says so in a gap row
        lines.append("| none detected | - | gap | gap | nothing to adapt |")
    for cap, evidence in inv.items():
        row = by_cap.get(cap)
        service, status = (row["service"], row["status"]) if row else ("gap", "gap")
        lines.append(f"| {_plain(cap)} | {_esc(', '.join(evidence))} | {_esc(service)} | {_esc(status)} | adapter for {cap} |")
    return "\n".join(lines)


def render_plan(repo: Path, inv: dict, catalog: list) -> str:
    steps = "\n".join(f"- Slice {i}: move {cap} behind one adapter; dual-run, cut over, keep rollback." for i, cap in enumerate(inv, 1))
    return (
        f"# Adoption plan: {_plain(repo.name)}\n\n## Capability map\n\n{capability_map(inv, catalog)}\n\n"
        f"## Slices\n\n{steps or '- none found'}\n\n## Not inspected\n\n"
        "Everything beyond file names and dependency strings; the agent reads call sites to confirm.\n"
    )


def _cells(line: str) -> list:
    s = line.strip()
    s = s[1:] if s.startswith("|") else s
    s = s[:-1] if s.endswith("|") and not s.endswith("\\|") else s  # drop exactly one edge pipe each side
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s)]


def load_catalog(path: str) -> list:
    rows = json.loads(Path(path).read_text())
    if not isinstance(rows, list):
        raise SystemExit("catalog must be a JSON list of {capability, service, status} objects")
    for i, r in enumerate(rows):
        if not isinstance(r, dict) or not all(isinstance(r.get(k), str) and r[k] for k in ("capability", "service", "status")):
            raise SystemExit(f"catalog entry {i} needs non-empty capability, service and status strings")
        for k in ("capability", "service", "status"):
            try:
                r[k].encode("utf-8")
            except UnicodeEncodeError:
                raise SystemExit(f"catalog entry {i} has a character that cannot be written as UTF-8")
        if any(r[k] != " ".join(r[k].split()) for k in ("capability", "service", "status")):
            raise SystemExit(f"catalog entry {i} has a newline, tab or repeated space; a table cell cannot hold it")
        if r["capability"] == "none detected":  # the empty-inventory placeholder row's name
            raise SystemExit(f"catalog entry {i}: 'none detected' is reserved for the empty-inventory row")
        if (r["service"] == "gap") != (r["status"] == "gap"):  # the same pairing rule `check` enforces on rows
            raise SystemExit(f"catalog entry {i}: gap must be in both the service and the status, or in neither")
    return rows


def check(plan: Path, catalog: list | None = None) -> list:
    """Lints the rows of the table that follows the first `## Capability map` line. It is not a
    Markdown validator: it reads that one table (header, delimiter, then rows up to the first blank
    line) and nothing else in the plan. Every row names `gap` or a service. With a catalog, a named
    service and status must equal one of the catalog's entries for that capability, and a `gap` row
    must be for a capability the catalog does not cover."""
    options = {}
    for r in catalog or []:
        options.setdefault(_plain(r["capability"]), set()).add((_plain(r["service"]), _plain(r["status"])))
    lines = plan.read_text().split("\n")
    if "## Capability map" not in lines:
        return ["no '## Capability map' heading found"]
    rows = []
    for raw in lines[lines.index("## Capability map") + 1:]:
        if rows and not raw.strip():
            break
        if raw.strip() or rows:
            rows.append(raw)
    if len(rows) < 2 or [c.lower() for c in _cells(rows[0])] != HEADER or rows[1] != "|" + "---|" * len(HEADER):
        return [f"the capability map must start with a table whose columns are {HEADER} and whose delimiter row is {'|' + '---|' * len(HEADER)}"]
    errors = [] if len(rows) > 2 else ["the capability map has a heading and header but no rows"]
    for n, raw in enumerate(rows[2:], 3):
        cells = _cells(raw)
        if len(cells) != len(HEADER) or not cells[0] or not cells[2] or not cells[3]:
            errors.append(f"table row {n}: row needs a capability, a service and a status (or gap in both)")
            continue
        cap, service, status = cells[0], cells[2], cells[3]
        if (service == "gap") != (status == "gap"):
            errors.append(f"table row {n}: gap must be in both the service and the status, or in neither")
            continue
        if catalog is None:
            continue
        want = options.get(cap)
        if want is None:
            if (service, status) != ("gap", "gap"):
                errors.append(f"table row {n}: '{cap}' is not in the catalog, so the row must be gap")
        elif (service, status) not in want:
            errors.append(f"table row {n}: '{cap}' must cite one of its catalog entries {sorted(want)}")
    return errors


def _safe_out(repo: Path, out: Path) -> Path:
    """Reject --out when it, or any parent of it, is the repo on disk (samefile: case-insensitive volumes)."""
    if os.path.lexists(out):  # includes a symlink, even a dangling one: open("x") would follow it
        raise SystemExit(f"--out {out} already exists; choose a new path")
    target = out.resolve()
    for q in (target, *target.parents):
        if q.exists() and os.path.samefile(q, repo):
            raise SystemExit(f"--out {out} is inside the target repo; write the plan elsewhere")
    return target


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("repo", nargs="?")
    ap.add_argument("--catalog")
    ap.add_argument("--out")
    ap.add_argument("--check")
    a = ap.parse_args(argv)
    catalog = load_catalog(a.catalog) if a.catalog else None
    if a.check:
        errs = check(Path(a.check), catalog)
        print("\n".join(errs) or "ok")
        return 1 if errs else 0
    if not a.repo or not Path(a.repo).is_dir():
        print("repo path required", file=sys.stderr)
        return 2
    repo = Path(a.repo)
    plan = render_plan(repo, inventory(repo), catalog or [])
    if a.out:
        target = _safe_out(repo, Path(a.out))
        data = plan.encode("utf-8", "replace")  # encode first: a bad character must not leave an empty file behind
        try:
            with target.open("xb") as f:  # never overwrite an existing file
                f.write(data)
        except (FileExistsError, FileNotFoundError) as e:
            # FileExistsError: another writer made it, so it is not ours to remove
            raise SystemExit(f"--out {a.out} cannot be created: {e.strerror}")
        except OSError:
            if target.is_file() and target.stat().st_size < len(data):
                target.unlink()  # a partial plan would block the retry with FileExistsError
            raise
    else:
        print(plan)
    return 0


if __name__ == "__main__":
    sys.exit(main())
