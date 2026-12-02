"""The promotion guard: only a same-repo `staging` branch, or a promote slice whose trusted replay holds, may open a
PR into main (the replay itself: test_replay_promote_slice.py)."""
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check-main-source.sh"


def _run(head_ref, head_repo="my-org/my-repo", repo="my-org/my-repo"):
    env = {**os.environ, "HEAD_REF": head_ref, "HEAD_REPO": head_repo, "REPO": repo}
    return subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True).returncode


def test_staging_may_promote_to_main():
    assert _run("staging") == 0


@pytest.mark.parametrize("ref", ["feat/x", "hotfix/y", "revert-1", "main", "staging-2"])
def test_every_other_branch_is_refused(ref):
    assert _run(ref) == 1


def test_a_fork_named_staging_is_refused():
    assert _run("staging", head_repo="someone/my-repo") == 1


def test_a_deleted_fork_is_refused_not_skipped():
    assert _run("staging", head_repo="") != 0


WORKFLOW_PATH = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "main-via-staging.yml"
WORKFLOW = WORKFLOW_PATH.read_text()
DOC = yaml.safe_load(WORKFLOW)
CHECK_NAME = "PRs into main must come from staging"


def _job():
    """The guard job (the legacy Actions-published check and the one that decides)."""
    return DOC["jobs"]["guard"]


def _publish():
    return DOC["jobs"]["publish"]


def _begin():
    return DOC["jobs"]["begin"]


def _fake_gh(tmp_path, reply=""):
    """A `gh` that logs its argv and prints `reply`; returns (bin dir, log path)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "gh.log"
    gh = bin_dir / "gh"
    gh.write_text(f'#!/bin/bash\nprintf "%s\\n" "$*" >> {log}\nprintf "%s" "{reply}"\n')
    gh.chmod(0o755)
    return bin_dir, log


def test_the_workflow_has_exactly_the_guard_begin_and_publish_jobs():
    assert set(DOC["jobs"]) == {"guard", "begin", "publish"}


def test_the_job_itself_is_the_required_check():
    # Mirrors review-gate.yml's `Review Gate`: a pull_request_target job's check run lands on the PR head.
    assert _job()["name"] == CHECK_NAME


def test_no_concurrency_group_so_a_cancelled_run_cannot_strand_the_required_check():
    assert "concurrency" not in DOC
    assert "concurrency" not in _job()


def test_trigger_is_pull_request_target_on_main_only():
    on = DOC[True]  # PyYAML reads the bare key `on` as boolean True
    assert set(on) == {"pull_request_target"}
    assert on["pull_request_target"]["branches"] == ["main"]
    assert on["pull_request_target"]["types"] == ["opened", "edited", "synchronize", "reopened"]


def test_checkout_is_v7_pinned_to_the_event_sha_without_unsafe_pr_checkout():
    (checkout,) = [s for s in _job()["steps"] if str(s.get("uses", "")).startswith("actions/checkout")]
    assert checkout["uses"] == "actions/checkout@v7"
    assert checkout["with"]["ref"] == "${{ github.sha }}"
    assert "allow-unsafe-pr-checkout" not in checkout["with"]
    assert "Never add allow-unsafe-pr-checkout" in WORKFLOW


def test_only_the_publish_job_writes_a_check_run_and_the_guard_job_never_does():
    guard_text = json.dumps(_job())
    assert "-X POST" not in guard_text and "-X PATCH" not in guard_text and "check-runs\\\"" not in guard_text
    opener = [s for s in _begin()["steps"] if s.get("id") == "open"][0]["run"]
    assert opener.count("-X POST") == 1 and "-X PATCH" not in opener
    assert "status=in_progress" in opener and "conclusion" not in opener


def test_the_begin_job_opens_the_check_before_the_guard_and_the_guard_does_not_wait_on_it():
    begin = _begin()
    assert "needs" not in begin  # starts alongside guard, so the pending check exists while guard evaluates
    assert "needs" not in _job()  # a skipped guard (begin failed) would read as a pass of the legacy check
    assert begin["environment"] == "guard-checks" and begin["permissions"] == {}
    assert begin["name"] != CHECK_NAME
    assert not any(str(s.get("uses", "")).startswith("actions/checkout") for s in begin["steps"])
    assert begin["outputs"] == {"check_run_id": "${{ steps.open.outputs.check_run_id }}"}


def test_the_begin_step_creates_an_in_progress_check_and_exports_its_id(tmp_path):
    step = [s for s in _begin()["steps"] if s.get("id") == "open"][0]
    assert "${{" not in step["run"]
    bin_dir, log = _fake_gh(tmp_path, reply="4242")
    out = tmp_path / "out"
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "REPO": "my-org/my-repo",
           "HEAD_SHA": "deadbeef", "RUN_URL": "https://example.test/run/1", "GH_TOKEN": "unused",
           "GITHUB_OUTPUT": str(out)}
    proc = subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert out.read_text() == "check_run_id=4242\n"
    (call,) = log.read_text().splitlines()
    assert call.startswith("api -X POST repos/my-org/my-repo/check-runs")
    assert f"name={CHECK_NAME}" in call and "head_sha=deadbeef" in call and "status=in_progress" in call


def test_the_begin_step_fails_when_the_app_returns_no_id(tmp_path):
    step = [s for s in _begin()["steps"] if s.get("id") == "open"][0]
    bin_dir, _ = _fake_gh(tmp_path, reply="")
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "REPO": "r/r", "HEAD_SHA": "x",
           "RUN_URL": "u", "GH_TOKEN": "unused", "GITHUB_OUTPUT": str(tmp_path / "out")}
    proc = subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True, text=True)
    assert proc.returncode != 0


def test_the_publish_job_is_bound_to_the_environment_and_takes_nothing_from_the_pr():
    pub = _publish()
    assert pub["needs"] == ["begin", "guard"]
    assert pub["if"] == "${{ always() }}"  # a rejected promotion publishes red, never an absent check
    assert pub["environment"] == "guard-checks"
    assert pub["permissions"] == {}
    assert not any(str(s.get("uses", "")).startswith("actions/checkout") for s in pub["steps"])
    assert pub["name"] != CHECK_NAME  # the App publishes the required name; this job must not shadow it


@pytest.mark.parametrize("job", ["begin", "publish"])
def test_the_app_token_action_is_pinned_by_full_sha_and_reads_the_environment_credentials(job):
    (mint,) = [s for s in DOC["jobs"][job]["steps"] if "create-github-app-token" in str(s.get("uses", ""))]
    assert re.fullmatch(r"actions/create-github-app-token@[0-9a-f]{40}", mint["uses"])
    assert mint["with"]["app-id"] == "${{ vars.CHECKS_APP_ID }}"
    assert mint["with"]["private-key"] == "${{ secrets.CHECKS_APP_PRIVATE_KEY }}"
    assert mint["with"]["permission-checks"] == "write"
    assert not any(k.startswith("permission-") and k != "permission-checks" for k in mint["with"])


def test_the_publish_step_takes_pr_values_through_env_never_inline_in_the_script():
    post = [s for s in _publish()["steps"] if "run" in s][0]
    assert "${{" not in post["run"]
    assert post["env"]["HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"
    assert post["env"]["GUARD_RESULT"] == "${{ needs.guard.result }}"
    assert post["env"]["CHECK_RUN_ID"] == "${{ needs.begin.outputs.check_run_id }}"
    assert post["env"]["GH_TOKEN"] == "${{ steps.app.outputs.token }}"


def _run_publish(tmp_path, guard_result, check_run_id):
    post = [s for s in _publish()["steps"] if "run" in s][0]
    bin_dir, log = _fake_gh(tmp_path)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "REPO": "my-org/my-repo",
           "HEAD_SHA": "deadbeef", "GUARD_RESULT": guard_result, "CHECK_RUN_ID": check_run_id,
           "RUN_URL": "https://example.test/run/1", "GH_TOKEN": "unused"}
    proc = subprocess.run(["bash", "-c", post["run"]], env=env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    return log.read_text().splitlines()


@pytest.mark.parametrize("guard_result,conclusion", [("success", "success"), ("failure", "failure"),
                                                      ("cancelled", "cancelled"), ("skipped", "failure"), ("", "failure")])
def test_the_publish_step_closes_the_opened_check_with_the_mapped_conclusion(tmp_path, guard_result, conclusion):
    (call,) = _run_publish(tmp_path, guard_result, "4242")
    assert call.startswith("api -X PATCH repos/my-org/my-repo/check-runs/4242")
    assert "status=completed" in call and f"conclusion={conclusion}" in call
    assert "-X POST" not in call  # never a second check run beside the one begin opened


@pytest.mark.parametrize("guard_result", ["success", "failure", "cancelled"])
def test_when_begin_opened_nothing_publish_posts_a_red_check_whatever_the_guard_said(tmp_path, guard_result):
    # Prior App success at the same SHA must not survive a run whose check never opened.
    (call,) = _run_publish(tmp_path, guard_result, "")
    assert call.startswith("api -X POST repos/my-org/my-repo/check-runs")
    assert f"name={CHECK_NAME}" in call and "head_sha=deadbeef" in call
    assert "status=completed" in call and "conclusion=failure" in call


def test_permissions_are_minimal():
    # Setting `permissions:` zeroes every omitted scope. GET /actions/runs/{id} needs actions: read and
    # GET /commits/{sha}/check-runs needs checks: read in private repos; the step fails closed when the
    # listing is refused, so without checks: read every promotion in a private repo is rejected.
    assert DOC["permissions"] == {"contents": "read", "actions": "read", "checks": "read"}


GUARD_SCRIPTS = ("check-forged-gate-names.py", "check-main-source.sh", "check-slice-provenance.sh",
                 "replay-promote-slice.py")


def _pins():
    (step,) = [s for s in _job()["steps"] if "run" in s]
    body = step["run"].split("<<'PINS'\n", 1)[1].split("\nPINS\n", 1)[0]
    return {path: want for want, path in (line.split() for line in body.splitlines())}


def test_missing_guard_script_on_base_fails_with_a_clear_message_before_running_them():
    # Bootstrap artifact: workflow on the base branch before its scripts (was a silent exit 127).
    missing = WORKFLOW.index("guard script missing on base")
    assert missing < WORKFLOW.index("scripts/check-forged-gate-names.py 2>&1")


def test_the_workflow_pins_every_guard_script_it_runs_at_its_current_hash():
    # The pins are the released copy set's own hashes: editing a guard script without its pin fails here first.
    root = Path(__file__).resolve().parent.parent
    assert _pins() == {f"scripts/{n}": hashlib.sha256((root / "scripts" / n).read_bytes()).hexdigest()
                       for n in GUARD_SCRIPTS}


def test_the_job_passes_the_replay_its_event_shas_and_a_named_tool_version():
    env = [s for s in _job()["steps"] if "run" in s][0]["env"]
    assert env["HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"
    assert env["BASE_SHA"] == "${{ github.event.pull_request.base.sha }}"
    assert env["SLICE_REPLAY_TOOL_VERSION"] == "${{ github.sha }}"
    assert env["SLICE_FETCH_TOKEN"] == "${{ secrets.GITHUB_TOKEN }}"


def test_check_run_listing_uses_filter_all_so_an_earlier_same_name_run_is_not_hidden():
    assert "check-runs?per_page=100&filter=all" in WORKFLOW


# What the real listing holds at that point: the guard's own in-progress job check run.
OWN_JOB_ONLY = json.dumps({"total_count": 1, "check_runs": [{
    "name": CHECK_NAME,
    "details_url": "https://github.com/my-org/my-repo/actions/runs/42/job/7",
}]})


def _run_workflow_step(tmp_path, head_ref, list_fails=False, list_json=OWN_JOB_ONLY,
                       run_path_event=".github/workflows/main-via-staging.yml\tpull_request_target",
                       head_repo="my-org/my-repo", drop_script=None, stale_script=None):
    """Run the guard step's shell body with a fake `gh`; return (exit code, combined output)."""
    (step,) = [s for s in _job()["steps"] if "run" in s]
    root = Path(__file__).resolve().parent.parent
    work = tmp_path / "repo"
    (work / "scripts").mkdir(parents=True)
    for name in GUARD_SCRIPTS:
        if name != drop_script:
            data = (root / "scripts" / name).read_bytes()
            (work / "scripts" / name).write_bytes(data + b"\n# an older copy\n" if name == stale_script else data)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/bin/bash\n"
        'case "$*" in\n'
        '  *"-X "*) echo "unexpected write: $*" >&2; exit 99 ;;\n'
        '  *actions/runs/*) printf "%s\\n" "$RUN_PATH_EVENT" ;;\n'
        '  *) [ -n "$LIST_FAILS" ] && exit 7; echo "$LIST_JSON" ;;\n'
        "esac\n"
    )
    gh.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "LIST_FAILS": "1" if list_fails else "",
        "LIST_JSON": list_json,
        "RUN_PATH_EVENT": run_path_event,
        **{k: v for k, v in step["env"].items() if not v.startswith("${{")},
        "HEAD_REF": head_ref,
        "HEAD_REPO": head_repo,
        "REPO": "my-org/my-repo",
        "HEAD_SHA": "deadbeef",
        "GH_TOKEN": "unused",
    }
    proc = subprocess.run(["bash", "-c", step["run"]], cwd=work, env=env, capture_output=True, text=True)
    return proc.returncode, proc.stdout + proc.stderr


def test_staging_with_only_the_guards_own_job_passes(tmp_path):
    code, out = _run_workflow_step(tmp_path, "staging")
    assert code == 0, out
    assert "unexpected write" not in out


def test_a_disallowed_branch_fails_the_job_naming_the_head(tmp_path):
    code, out = _run_workflow_step(tmp_path, "feat/x")
    assert code == 1
    assert "feat/x" in out and "staging" in out


def test_a_promote_slice_whose_replay_cannot_run_fails_the_job(tmp_path):
    # HEAD_SHA is not a commit here, so the replay rejects before any fetch or API call.
    code, out = _run_workflow_step(tmp_path, "promote/2026-11-22-1")
    assert code == 1
    assert "trusted replay does not hold" in out and "or a promote slice whose trusted replay holds" in out


def test_a_fork_fails_the_job_naming_the_head_repo(tmp_path):
    code, out = _run_workflow_step(tmp_path, "staging", head_repo="someone/my-repo")
    assert code == 1
    assert "someone/my-repo" in out


def test_a_failed_check_run_listing_fails_the_job_closed(tmp_path):
    code, out = _run_workflow_step(tmp_path, "staging", list_fails=True)
    assert code == 1
    assert "failing closed" in out


def test_an_empty_listing_fails_the_job_closed(tmp_path):
    # The guard's own job is always in the listing, so an empty one means the listing is wrong.
    code, out = _run_workflow_step(tmp_path, "staging", list_json='{"total_count":0,"check_runs":[]}')
    assert code == 1


def test_a_forged_same_name_job_fails_the_job_even_from_staging(tmp_path):
    code, out = _run_workflow_step(tmp_path, "staging", run_path_event=".github/workflows/ci.yml\tpull_request")
    assert code == 1
    assert "forged check" in out


@pytest.mark.parametrize("script", GUARD_SCRIPTS)
def test_a_missing_guard_script_fails_the_job_with_a_message_not_127(tmp_path, script):
    code, out = _run_workflow_step(tmp_path, "staging", drop_script=script)
    assert code == 1
    assert f"guard script missing on base: scripts/{script}" in out


@pytest.mark.parametrize("script", GUARD_SCRIPTS)
def test_a_stale_guard_script_fails_the_job_until_the_copy_set_is_revendored(tmp_path, script):
    # An older replay beside this workflow must not judge slices; even staging is refused until the set matches.
    code, out = _run_workflow_step(tmp_path / "stale", "staging", stale_script=script)
    assert code == 1
    assert f"guard script stale on base: scripts/{script}" in out and "Re-vendor" in out
    code, out = _run_workflow_step(tmp_path / "revendored", "staging")
    assert code == 0, out
