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

# capability -> (path regexes, content regexes)
SIGNALS = {
    "datastore": ([r"migrations?/", r"schema\.prisma$", r"supabase/"], [r"supabase", r"psycopg|sqlalchemy|prisma|knex|typeorm"]),
    "auth": ([r"auth"], [r"next-auth|supabase\.auth|passport|jsonwebtoken|clerk"]),
    "email": ([r"email|mail"], [r"sendgrid|nodemailer|postmark|mailgun|resend|client-ses"]),
    "storage": ([r"s3|storage|upload"], [r"aws-sdk|@aws-sdk/client-s3|boto3|cloudinary"]),
    "payments": ([r"stripe|billing"], [r"stripe"]),
    "jobs": ([r"cron|jobs?/|worker"], [r"bullmq|celery|node-cron|\"crons\""]),
    "ai-agent": ([r"agent|chat"], [r"@ai-sdk/|openai|anthropic|langchain"]),
    "deploy": ([r"vercel\.json$", r"Dockerfile$", r"railway\.(json|toml)$", r"\.github/workflows/"], []),
}


def _files(repo: Path):
    """Regular files under repo; prunes SKIP_DIRS before descending and skips every symlink."""
    for root, dirs, names in os.walk(repo, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not os.path.islink(os.path.join(root, d)))
        for name in sorted(names):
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


def capability_map(inv: dict, catalog: list) -> str:
    by_cap = {}
    for row in catalog:
        by_cap.setdefault(row["capability"], row)
    lines = ["| Capability | Evidence in repo | Catalog service | Status | Seam |", "|---|---|---|---|---|"]
    for cap, evidence in inv.items():
        row = by_cap.get(cap)
        service, status = (row["service"], row["status"]) if row else ("gap", "gap")
        ev = ", ".join(evidence).replace("|", "\\|")
        lines.append(f"| {cap} | {ev} | {service} | {status} | adapter for {cap} |")
    return "\n".join(lines)


def render_plan(repo: Path, inv: dict, catalog: list) -> str:
    steps = "\n".join(f"- Slice {i}: move {cap} behind one adapter; dual-run, cut over, keep rollback." for i, cap in enumerate(inv, 1))
    return (
        f"# Adoption plan: {repo.name}\n\n## Capability map\n\n{capability_map(inv, catalog)}\n\n"
        f"## Slices\n\n{steps or '- none found'}\n\n## Not inspected\n\n"
        "Everything beyond file names and dependency strings; the agent reads call sites to confirm.\n"
    )


def _cells(line: str) -> list:
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def load_catalog(path: str) -> list:
    rows = json.loads(Path(path).read_text())
    for i, r in enumerate(rows):
        if not isinstance(r, dict) or not all(isinstance(r.get(k), str) and r[k] for k in ("capability", "service", "status")):
            raise SystemExit(f"catalog entry {i} needs non-empty capability, service and status strings")
    return rows


def check(plan: Path, catalog: list | None = None) -> list:
    """The capability map must be a real table (fenced examples do not count) with the HEADER
    columns and a delimiter row. Every row names `gap` or a service. With a catalog, a named
    service and status must equal one of the catalog's entries for that capability, and a `gap`
    row must be for a capability the catalog does not cover."""
    options = {}
    for r in catalog or []:
        options.setdefault(r["capability"], set()).add((r["service"], r["status"]))
    errors, header, rows, in_map, fence, delim = [], None, 0, False, None, False
    for n, raw in enumerate(plan.read_text().splitlines(), 1):
        line = raw.strip()
        marker = re.match(r"(`{3,}|~{3,})", line)
        if fence:
            if marker and marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence) and line == marker.group(1):
                fence = None
            continue
        if marker:
            fence = marker.group(1)
            continue
        if line.startswith("## "):
            in_map = line == "## Capability map"
            continue
        if not (in_map and line.startswith("|")):
            continue
        cells = _cells(line)
        if header is None:
            header = [c.lower() for c in cells]
            if header != HEADER:
                return errors + [f"line {n}: capability map columns must be {HEADER}"]
            continue
        if not delim:
            if not re.fullmatch(r"\|[-: |]+\|", line) or len(_cells(line)) != len(HEADER):
                return errors + [f"line {n}: capability map header needs a delimiter row"]
            delim = True
            continue
        rows += 1
        if len(cells) != len(HEADER) or not cells[2]:
            errors.append(f"line {n}: row names no catalog service and does not say gap")
            continue
        cap, service, status = cells[0], cells[2], cells[3]
        if catalog is None:
            continue
        want = options.get(cap)
        if want is None:
            if (service, status) != ("gap", "gap"):
                errors.append(f"line {n}: '{cap}' is not in the catalog, so the row must be gap")
        elif (service, status) not in want:
            errors.append(f"line {n}: '{cap}' must cite one of its catalog entries {sorted(want)}")
    if header is None or not delim:
        errors.append("no capability map found")
    return errors


def _safe_out(repo: Path, out: Path) -> Path:
    """Reject --out when it, or any parent of it, is the repo on disk (samefile: case-insensitive volumes)."""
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
        with target.open("x") as f:  # never overwrite an existing file
            f.write(plan)
    else:
        print(plan)
    return 0


if __name__ == "__main__":
    sys.exit(main())
