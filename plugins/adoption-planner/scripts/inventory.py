#!/usr/bin/env python3
"""First-pass repo inventory and capability map for the adoption-planner plugin.

    inventory.py <repo> [--catalog catalog.json] [--out plan.md]
    inventory.py --check <plan.md>

Read-only on <repo>. The catalog is a JSON list of {"capability": str, "service": str,
"status": str}; without one every capability row is `gap`. Signals are file-name and
dependency heuristics: they find candidates, the agent reads the code to confirm.
"""
import argparse
import json
import re
import sys
from pathlib import Path

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "dist", "build", ".next", "__pycache__"}
MAX_BYTES = 512_000

# capability -> (path regexes, content regexes)
SIGNALS = {
    "datastore": ([r"migrations?/", r"schema\.prisma$", r"supabase/"], [r"supabase", r"psycopg|sqlalchemy|prisma|knex|typeorm"]),
    "auth": ([r"auth"], [r"next-auth|supabase\.auth|passport|jsonwebtoken|clerk"]),
    "email": ([r"email|mail"], [r"sendgrid|nodemailer|postmark|mailgun|resend|ses\b"]),
    "storage": ([r"s3|storage|upload"], [r"aws-sdk|@aws-sdk/client-s3|boto3|cloudinary"]),
    "payments": ([r"stripe|billing"], [r"stripe"]),
    "jobs": ([r"cron|jobs?/|worker"], [r"bullmq|celery|node-cron|\"crons\""]),
    "ai-agent": ([r"agent|chat"], [r"@ai-sdk/|openai|anthropic|langchain"]),
    "deploy": ([r"vercel\.json$", r"Dockerfile$", r"railway\.(json|toml)$", r"\.github/workflows/"], []),
}


def _files(repo: Path):
    for p in sorted(repo.rglob("*")):
        if p.is_file() and not SKIP_DIRS.intersection(p.relative_to(repo).parts):
            yield p


def inventory(repo: Path) -> dict:
    found: dict = {}
    for p in _files(repo):
        rel = p.relative_to(repo).as_posix()
        try:
            text = p.read_text(errors="ignore") if p.stat().st_size <= MAX_BYTES else ""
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
        lines.append(f"| {cap} | {', '.join(evidence)} | {service} | {status} | adapter for {cap} |")
    return "\n".join(lines)


def render_plan(repo: Path, inv: dict, catalog: list) -> str:
    steps = "\n".join(f"- Slice {i}: move {cap} behind one adapter; dual-run, cut over, keep rollback." for i, cap in enumerate(inv, 1))
    return (
        f"# Adoption plan: {repo.name}\n\n## Capability map\n\n{capability_map(inv, catalog)}\n\n"
        f"## Slices\n\n{steps or '- none found'}\n\n## Not inspected\n\n"
        "Everything beyond file names and dependency strings; the agent reads call sites to confirm.\n"
    )


def check(plan: Path) -> list:
    """Every capability-map row must cite a catalog entry (any non-empty service) or `gap`."""
    errors = []
    in_map = False
    for n, line in enumerate(plan.read_text().splitlines(), 1):
        if line.startswith("## "):
            in_map = line.strip() == "## Capability map"
        if in_map and line.startswith("|") and not re.match(r"\|[-| ]+\|$", line) and "Capability" not in line:
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) < 5 or not cells[2]:
                errors.append(f"line {n}: row names no catalog service and does not say gap")
    return errors


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("repo", nargs="?")
    ap.add_argument("--catalog")
    ap.add_argument("--out")
    ap.add_argument("--check")
    a = ap.parse_args(argv)
    if a.check:
        errs = check(Path(a.check))
        print("\n".join(errs) or "ok")
        return 1 if errs else 0
    if not a.repo or not Path(a.repo).is_dir():
        print("repo path required", file=sys.stderr)
        return 2
    catalog = json.loads(Path(a.catalog).read_text()) if a.catalog else []
    repo = Path(a.repo)
    plan = render_plan(repo, inventory(repo), catalog)
    if a.out:
        Path(a.out).write_text(plan)
    else:
        print(plan)
    return 0


if __name__ == "__main__":
    sys.exit(main())
