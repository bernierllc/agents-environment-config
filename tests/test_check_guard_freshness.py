"""Merge-time freshness: the latest guard attempt for the target PR must have its own App-published success."""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check-guard-freshness.py"
spec = importlib.util.spec_from_file_location("check_guard_freshness", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

GUARD = "PRs into main must come from staging"
APP = 6029937
SHA = "a" * 40
OTHER_SHA = "b" * 40
PR = 12


def run(run_id, attempt=1, started="2026-12-05T10:00:00Z", pr=PR, branch="staging", sha=SHA,
        path=".github/workflows/main-via-staging.yml", event="pull_request_target", nested_sha=None):
    """A workflow run object as GET /actions/runs returns it (its current attempt only)."""
    return {
        "id": run_id, "run_attempt": attempt, "run_started_at": started, "path": path, "event": event,
        "head_sha": sha, "head_branch": branch,
        "pull_requests": [{"number": pr, "head": {"ref": branch, "sha": nested_sha or sha}, "base": {"ref": "main"}}],
    }


def check(external_id, status="completed", conclusion="success", app=APP, sha=SHA, name=GUARD):
    return {"name": name, "head_sha": sha, "app": {"id": app}, "external_id": external_id,
            "status": status, "conclusion": conclusion}


def fresh(runs, checks, pr=PR, sha=SHA):
    return mod.freshness(pr, sha, checks, runs)


def test_the_fresh_case_passes():
    ok, why = fresh([run(100)], [check("100-1")])
    assert ok, why


def test_stale_success_then_failed_mint_is_refused():
    # Attempt 1 published a success; attempt 2 failed minting, so no App check carries 100-2.
    ok, why = fresh([run(100, attempt=2, started="2026-12-05T11:00:00Z")], [check("100-1")])
    assert not ok and "100-2" in why


def test_stale_success_then_cancelled_run_is_refused():
    # A newer distinct run was cancelled before (or while) opening its check.
    runs = [run(100), run(200, started="2026-12-05T11:00:00Z")]
    assert not fresh(runs, [check("100-1")])[0]
    assert not fresh(runs, [check("100-1"), check("200-1", conclusion="cancelled")])[0]


def test_a_stranded_in_progress_app_check_is_refused():
    assert not fresh([run(100)], [check("100-1", status="in_progress", conclusion=None)])[0]


@pytest.mark.parametrize("external_id", [None, "", "100", "100-1-x", 1001])
def test_a_missing_or_malformed_external_id_is_not_fresh(external_id):
    assert not fresh([run(100)], [check(external_id)])[0]


def test_a_matching_check_by_another_app_is_refused():
    assert not fresh([run(100)], [check("100-1", app=15368)])[0]


def test_a_failed_duplicate_beside_the_success_is_refused():
    # Two App checks for one attempt should not exist; when they do, every one of them must be a success.
    assert not fresh([run(100)], [check("100-1"), check("100-1", conclusion="failure")])[0]


def test_two_prs_sharing_one_head_sha_bind_to_their_own_runs():
    # PR 12 (feat/x, rejected) and PR 13 (staging, authorized) share SHA; PR 13's fresh success must not admit PR 12.
    runs = [run(100, pr=12, branch="feat/x"), run(200, pr=13, branch="staging", started="2026-12-05T11:00:00Z")]
    checks = [check("100-1", conclusion="failure"), check("200-1")]
    assert not fresh(runs, checks, pr=12)[0]
    assert fresh(runs, checks, pr=13)[0]


def test_a_run_listing_both_prs_binds_by_its_own_head_branch():
    # If GitHub lists both PRs on one run, the target's entry must name the run's own head_branch.
    shared = run(200, branch="staging", started="2026-12-05T11:00:00Z")
    shared["pull_requests"].append({"number": 13, "head": {"ref": "feat/x", "sha": SHA}, "base": {"ref": "main"}})
    ok, why = fresh([run(100, pr=13, branch="feat/x"), shared], [check("100-1", conclusion="failure"), check("200-1")],
                    pr=13)
    assert not ok, why


def test_a_same_named_workflow_at_another_path_is_ignored():
    runs = [run(100), run(200, started="2026-12-05T11:00:00Z", path=".github/workflows/copy.yml")]
    assert fresh(runs, [check("100-1"), check("200-1")])[0]  # the decoy is not the guard's latest attempt
    assert not fresh([runs[1]], [check("200-1")])[0]  # and alone it never counts


def test_the_trusted_path_on_another_event_is_ignored():
    assert not fresh([run(100, event="pull_request")], [check("100-1")])[0]


def test_a_rerun_of_an_older_run_outranks_a_newer_distinct_run():
    # Run A succeeded, newer run B succeeded, then A was rerun and failed minting: A attempt 2 is the latest attempt.
    runs = [run(100, attempt=2, started="2026-12-05T12:00:00Z"), run(200, started="2026-12-05T11:00:00Z")]
    ok, why = fresh(runs, [check("100-1"), check("200-1")])
    assert not ok and "100-2" in why


@pytest.mark.parametrize("a,b", [("2026-12-05T11:00:00Z", "2026-12-05T11:00:00Z"), (None, "2026-12-05T11:00:00Z"),
                                 ("not a time", "2026-12-05T11:00:00Z"), ("2026-12-05T11:00:00", "2026-12-05T10:00:00Z")])
def test_equal_or_missing_attempt_timestamps_are_refused(a, b):
    runs = [run(100, started=a), run(200, started=b)]
    ok, why = fresh(runs, [check("100-1"), check("200-1")])
    assert not ok and "ambiguous" in why


def test_runs_bind_to_the_run_head_sha_not_the_moved_nested_pr_head():
    # The PR head moved after this run started: the nested head sha changed, the run's head_sha did not.
    assert fresh([run(100, nested_sha=OTHER_SHA)], [check("100-1")])[0]
    # A run at another sha whose nested PR head now reads as the target sha is not a run for this head.
    assert not fresh([run(100, sha=OTHER_SHA, nested_sha=SHA)], [check("100-1")])[0]


def test_a_check_at_another_sha_is_ignored():
    assert not fresh([run(100)], [check("100-1", sha=OTHER_SHA)])[0]


def test_no_guard_run_for_the_pr_is_refused():
    assert not fresh([run(100, pr=99)], [check("100-1")])[0]


# ---- input loading and the CLI


def _pages(key, items, total=None):
    return json.dumps({"total_count": len(items) if total is None else total, key: items})


def _cli(tmp_path, checks_text, runs_text, *extra, env_extra=None):
    c, r = tmp_path / "checks.json", tmp_path / "runs.json"
    c.write_text(checks_text)
    r.write_text(runs_text)
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--pr", str(PR), "--head-sha", SHA, "--check-runs", str(c),
         "--workflow-runs", str(r), *extra],
        capture_output=True, text=True, env={**os.environ, **(env_extra or {})},
    )


def test_cli_fresh_exits_0(tmp_path):
    proc = _cli(tmp_path, _pages("check_runs", [check("100-1")]), _pages("workflow_runs", [run(100)]))
    assert proc.returncode == 0, proc.stderr


def test_cli_not_fresh_exits_1_with_the_reason(tmp_path):
    proc = _cli(tmp_path, _pages("check_runs", [check("100-1")]),
                _pages("workflow_runs", [run(100, attempt=2, started="2026-12-05T11:00:00Z")]))
    assert proc.returncode == 1
    assert "not fresh" in proc.stderr


def test_cli_reads_paginated_listings(tmp_path):
    checks = _pages("check_runs", [check("x-1")], 2) + "\n" + _pages("check_runs", [check("100-1")], 2)
    assert _cli(tmp_path, checks, _pages("workflow_runs", [run(100)])).returncode == 0


@pytest.mark.parametrize("checks,runs", [
    ("", _pages("workflow_runs", [run(100)])),
    (" \n", _pages("workflow_runs", [run(100)])),
    ("not json", _pages("workflow_runs", [run(100)])),
    (_pages("check_runs", []), _pages("workflow_runs", [run(100)])),  # a head always has check runs by merge time
    (_pages("check_runs", [check("100-1")]), ""),
    (_pages("check_runs", [check("100-1")]), "[]"),
    (_pages("check_runs", [check("100-1")], 2), _pages("workflow_runs", [run(100)])),  # truncated listing
    (_pages("check_runs", [check("100-1")]), _pages("workflow_runs", [run(100)], 3)),
    (_pages("check_runs", [check("100-1")]), _pages("workflow_runs", ["x"])),
    (_pages("check_runs", ["x"]), _pages("workflow_runs", [run(100)])),
    (json.dumps({"check_runs": [check("100-1")]}), _pages("workflow_runs", [run(100)])),  # no total_count
])
def test_cli_fails_closed_on_empty_or_unreadable_input(tmp_path, checks, runs):
    proc = _cli(tmp_path, checks, runs)
    assert proc.returncode == 2
    assert "failing closed" in proc.stderr


def test_cli_fails_closed_on_an_unreadable_file(tmp_path):
    proc = subprocess.run([sys.executable, str(SCRIPT), "--pr", "1", "--head-sha", SHA, "--check-runs",
                           str(tmp_path / "missing"), "--workflow-runs", str(tmp_path / "missing")],
                          capture_output=True, text=True)
    assert proc.returncode == 2


@pytest.mark.parametrize("args", [["--pr", "0", "--head-sha", SHA], ["--pr", "x", "--head-sha", SHA],
                                  ["--pr", "1", "--head-sha", "HEAD"], ["--pr", "1", "--head-sha", "abc"]])
def test_cli_rejects_a_bad_pr_number_or_sha(args):
    proc = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                          env={**os.environ, "REPO": "my-org/my-repo"})
    assert proc.returncode == 2


def test_cli_app_id_comes_from_the_environment_when_set(tmp_path):
    checks, runs = _pages("check_runs", [check("100-1", app=4242)]), _pages("workflow_runs", [run(100)])
    assert _cli(tmp_path, checks, runs).returncode == 1
    assert _cli(tmp_path, checks, runs, env_extra={"CHECKS_APP_ID": "4242"}).returncode == 0
    assert _cli(tmp_path, checks, runs, env_extra={"CHECKS_APP_ID": "x"}).returncode == 2


def test_the_gh_loader_fetches_both_listings_paginated_and_never_writes(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "gh.log"
    (bin_dir / "gh").write_text(
        "#!/bin/bash\n"
        f'printf "%s\\n" "$*" >> {log}\n'
        'case "$*" in\n'
        '  *"-X "*) exit 99 ;;\n'
        f"  *check-runs*) printf '%s' '{_pages('check_runs', [check('100-1')])}' ;;\n"
        f"  *actions/runs*) printf '%s' '{_pages('workflow_runs', [run(100)])}' ;;\n"
        "  *) exit 98 ;;\n"
        "esac\n"
    )
    (bin_dir / "gh").chmod(0o755)
    proc = subprocess.run([sys.executable, str(SCRIPT), "--pr", str(PR), "--head-sha", SHA], capture_output=True,
                          text=True, env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}",
                                          "REPO": "my-org/my-repo"})
    assert proc.returncode == 0, proc.stderr
    calls = log.read_text().splitlines()
    assert any(f"repos/my-org/my-repo/commits/{SHA}/check-runs?per_page=100&filter=all" in c and "--paginate" in c
               for c in calls)
    assert any("repos/my-org/my-repo/actions/runs?" in c and "event=pull_request_target" in c
               and f"head_sha={SHA}" in c and "--paginate" in c for c in calls)


def test_a_failed_gh_listing_fails_closed(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text("#!/bin/bash\nexit 7\n")
    (bin_dir / "gh").chmod(0o755)
    proc = subprocess.run([sys.executable, str(SCRIPT), "--pr", str(PR), "--head-sha", SHA], capture_output=True,
                          text=True, env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}",
                                          "REPO": "my-org/my-repo"})
    assert proc.returncode == 2
    assert "failing closed" in proc.stderr
