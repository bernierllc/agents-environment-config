#!/usr/bin/env python3
"""Merge-time freshness of the App-published guard check (plan step S2b, `plans/2026-11-16-unforgeable-required-checks.md` in the aec repo).

Gap it closes: an earlier guard attempt at a head SHA published an App success, a later attempt failed while minting
its token or opening its check, and no newer App check supersedes the old success. A required check pinned to the App
would still read that stale success as green. The workflow cannot fix this itself (it fails exactly where it has no
credential), so whoever merges runs this script immediately before the merge, on the exact head it merges.

Fresh means: among the trusted guard runs for the target PR (pinned path `.github/workflows/main-via-staging.yml`,
event `pull_request_target`, bound to the run's immutable `head_sha` and to the PR through the run's own
`pull_requests` entry whose head ref equals the run's `head_branch`), take the latest attempt by `run_started_at`.
GitHub reports each run at its current attempt, and a run's current attempt starts after its earlier ones, so the
latest attempt overall is the run with the greatest `run_started_at`; a rerun of an older run therefore outranks a
newer distinct run. Run id and creation time are never used. A missing, unparsable or tied-at-the-top timestamp is
ambiguous and refused. That attempt must have an App check (app id CHECKS_APP_ID, default 6029937) named for the guard,
on the same SHA, whose external_id is `<run_id>-<run_attempt>`, and every such check must be completed with
conclusion success. Failed, cancelled and still pending attempts all count as the latest attempt.

Not closed here (plan S2b step 4): the check is not atomic with the merge, and two open PRs on one head SHA share
their check suites. The merging path refuses a shared head separately; the ruleset keeps the guard's Actions job as a
required liveness context.

Usage (the gh loader; REPO is owner/name):
  REPO=$REPO python3 scripts/check-guard-freshness.py --pr <number> --head-sha <40-hex sha>
or with saved `gh api --paginate` listings:
  python3 scripts/check-guard-freshness.py --pr <n> --head-sha <sha> --check-runs <file> --workflow-runs <file>
Exit 0: fresh. Exit 1: not fresh (reason on stderr). Exit 2: could not evaluate (fails closed).
"""
import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime

GUARD = "PRs into main must come from staging"
WORKFLOW = (".github/workflows/main-via-staging.yml", "pull_request_target")
DEFAULT_APP_ID = 6029937
_EXTERNAL_ID = re.compile(r"(\d+)-(\d+)")
_SHA = re.compile(r"[0-9a-f]{40}")


def _started(run):
    """Timezone-aware start time of the run's current attempt, or None when missing or unparsable."""
    raw = run.get("run_started_at")
    if not isinstance(raw, str):
        return None
    try:
        when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else None


def _for_pr(run, pr, head_sha):
    """A trusted guard run at this head SHA whose own PR entry is the target PR on the run's own head branch."""
    if (run.get("path") or "").split("@", 1)[0] != WORKFLOW[0] or run.get("event") != WORKFLOW[1]:
        return False
    if run.get("head_sha") != head_sha:
        return False
    return any(
        isinstance(entry, dict) and entry.get("number") == pr
        and (entry.get("head") or {}).get("ref") == run.get("head_branch")
        for entry in run.get("pull_requests") or []
    )


def freshness(pr, head_sha, check_runs, workflow_runs, app_id=DEFAULT_APP_ID):
    """(fresh, reason). Pure: decides from the two listings only."""
    runs = [run for run in workflow_runs if _for_pr(run, pr, head_sha)]
    if not runs:
        return False, f"no trusted guard run for PR #{pr} at {head_sha}"
    times = [_started(run) for run in runs]
    if None in times:
        return False, "ambiguous: a guard attempt has a missing or unparsable run_started_at"
    latest_time = max(times)
    latest = [run for run, when in zip(runs, times) if when == latest_time]
    if len(latest) > 1:
        return False, f"ambiguous: {len(latest)} guard attempts share the latest run_started_at {latest_time}"
    (run,) = latest
    want = f"{run.get('id')}-{run.get('run_attempt')}"
    if not _EXTERNAL_ID.fullmatch(want):
        return False, f"latest guard run has no usable id/attempt ({want!r})"
    mine = [
        c for c in check_runs
        if c.get("name") == GUARD and c.get("head_sha") == head_sha
        and (c.get("app") or {}).get("id") == app_id and c.get("external_id") == want
    ]
    if not mine:
        return False, f"latest guard attempt {want} has no App check of its own (an older success does not count)"
    bad = [c for c in mine if (c.get("status"), c.get("conclusion")) != ("completed", "success")]
    if bad:
        states = sorted({f"{c.get('status')}/{c.get('conclusion')}" for c in bad})
        return False, f"latest guard attempt {want} App check is {', '.join(states)}"
    return True, f"latest guard attempt {want} has a completed App success"


def _load_pages(text, key):
    """`gh api --paginate` concatenates one JSON object per page; every page must be a complete, typed listing."""
    decoder, index, items, totals = json.JSONDecoder(), 0, [], set()
    while index < len(text):
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text):
            break
        page, index = decoder.raw_decode(text, index)
        page_items = page[key]
        if not isinstance(page_items, list) or not all(isinstance(item, dict) for item in page_items):
            raise ValueError(f"{key} holds an entry that is not an object")
        items.extend(page_items)
        total = page.get("total_count")
        if type(total) is not int or total < 0:
            raise ValueError(f"page total_count is not a nonnegative integer: {total!r}")
        totals.add(total)
    if not totals:
        raise ValueError(f"input holds no {key} listing")
    if totals != {len(items)}:
        raise ValueError(f"listing holds {len(items)} {key} but total_count says {sorted(totals)}")
    return items


def _gh(path):
    return subprocess.run(["gh", "api", path, "--paginate"], capture_output=True, text=True, check=True).stdout


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pr", required=True)
    parser.add_argument("--head-sha", required=True)
    parser.add_argument("--check-runs", help="file with the head's check runs (gh api --paginate output)")
    parser.add_argument("--workflow-runs", help="file with the head's workflow runs (gh api --paginate output)")
    args = parser.parse_args(argv)
    try:
        if not args.pr.isdigit() or int(args.pr) < 1:
            raise ValueError(f"--pr must be a positive PR number, got {args.pr!r}")
        if not _SHA.fullmatch(args.head_sha):
            raise ValueError("--head-sha must be a full 40-hex commit SHA")
        app_id = os.environ.get("CHECKS_APP_ID", str(DEFAULT_APP_ID))
        if not app_id.isdigit():
            raise ValueError(f"CHECKS_APP_ID must be a numeric App id, got {app_id!r}")
        if bool(args.check_runs) != bool(args.workflow_runs):
            raise ValueError("pass both --check-runs and --workflow-runs, or neither")
        if args.check_runs:
            with open(args.check_runs, encoding="utf-8") as f:
                checks_text = f.read()
            with open(args.workflow_runs, encoding="utf-8") as f:
                runs_text = f.read()
        else:
            repo = os.environ.get("REPO")
            if not repo:
                raise ValueError("REPO is required when no listing files are given")
            # filter=all: the default lists only the latest run per name and can hide this attempt's own check.
            checks_text = _gh(f"repos/{repo}/commits/{args.head_sha}/check-runs?per_page=100&filter=all")
            runs_text = _gh(f"repos/{repo}/actions/runs?event=pull_request_target&head_sha={args.head_sha}&per_page=100")
        check_runs = _load_pages(checks_text, "check_runs")
        # A head always has check runs by merge time (the guard's own, at least); none is not an evaluated listing.
        if not check_runs:
            raise ValueError("input contains no check runs")
        ok, why = freshness(int(args.pr), args.head_sha, check_runs, _load_pages(runs_text, "workflow_runs"),
                            int(app_id))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError,
            subprocess.CalledProcessError) as exc:
        print(f"::error::could not evaluate guard freshness, failing closed: {exc}", file=sys.stderr)
        return 2
    if not ok:
        print(f"::error::guard check not fresh for PR #{args.pr} at {args.head_sha}: {why}", file=sys.stderr)
        return 1
    print(f"guard check fresh for PR #{args.pr} at {args.head_sha}: {why}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
