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
    """The guard job: the legacy Actions-published check, the one that decides, and the App check's lifecycle."""
    return DOC["jobs"]["guard"]


def _step(step_id):
    (step,) = [s for s in _job()["steps"] if s.get("id") == step_id]
    return step


def _close():
    (step,) = [s for s in _job()["steps"] if s.get("name", "").startswith("Close the App check")]
    return step


def _fake_gh(tmp_path, reply=""):
    """A `gh` that logs its argv and prints `reply`; returns (bin dir, log path)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "gh.log"
    gh = bin_dir / "gh"
    gh.write_text(f'#!/bin/bash\nprintf "%s\\n" "$*" >> {log}\nprintf "%s" "{reply}"\n')
    gh.chmod(0o755)
    return bin_dir, log


def test_the_workflow_has_exactly_the_guard_job():
    # One job, so every attempt (a selective rerun of it included) opens and closes its own App check.
    assert set(DOC["jobs"]) == {"guard"}


def test_the_job_itself_is_the_required_check():
    # Mirrors review-gate.yml's `Review Gate`: a pull_request_target job's check run lands on the PR head.
    assert _job()["name"] == CHECK_NAME
    assert "needs" not in _job()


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


def test_the_job_runs_in_the_guard_checks_environment():
    assert _job()["environment"] == "guard-checks"


def test_the_app_steps_wrap_the_decision_open_first_and_close_last_always():
    names = [s.get("id") or s["name"] for s in _job()["steps"]]
    assert names[:2] == ["app", "open"]  # mint then open, before anything can fail or hang
    assert names[-1] == _close()["name"]
    assert names.index("decide") > names.index("open")
    # gated on the token, not the open step's output: a cancel after the POST leaves no output but a live check
    assert _close()["if"] == "${{ always() && steps.app.outputs.token != '' }}"


def test_the_app_token_action_is_pinned_by_full_sha_and_reads_the_environment_credentials():
    (mint,) = [s for s in _job()["steps"] if "create-github-app-token" in str(s.get("uses", ""))]
    assert re.fullmatch(r"actions/create-github-app-token@[0-9a-f]{40}", mint["uses"])
    assert mint["with"]["app-id"] == "${{ vars.CHECKS_APP_ID }}"
    assert mint["with"]["private-key"] == "${{ secrets.CHECKS_APP_PRIVATE_KEY }}"
    assert mint["with"]["permission-checks"] == "write"
    assert not any(k.startswith("permission-") and k != "permission-checks" for k in mint["with"])


def test_only_the_mint_step_references_the_key_and_only_open_and_close_receive_the_token():
    holders = [s.get("id") or s["name"] for s in _job()["steps"] if "CHECKS_APP_PRIVATE_KEY" in json.dumps(s)]
    assert holders == ["app"]
    users = [s.get("id") or s["name"] for s in _job()["steps"] if "steps.app.outputs.token" in json.dumps(s)]
    assert users == ["open", _close()["name"]]


def test_the_decision_step_never_sees_the_app_token_or_writes_a_check_run():
    decide = json.dumps(_step("decide"))
    assert "steps.app" not in decide and "-X POST" not in decide and "-X PATCH" not in decide


def test_the_open_step_creates_an_in_progress_check_and_exports_its_id(tmp_path):
    step = _step("open")
    assert "${{" not in step["run"]
    assert step["env"]["APP_TOKEN"] == "${{ steps.app.outputs.token }}"
    bin_dir, log = _fake_gh(tmp_path, reply="4242")
    out = tmp_path / "out"
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "REPO": "my-org/my-repo",
           "HEAD_SHA": "deadbeef", "RUN_URL": "https://example.test/run/1", "APP_TOKEN": "unused",
           "RUN_ID": "777", "RUN_ATTEMPT": "3", "GITHUB_OUTPUT": str(out)}
    proc = subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert out.read_text() == "check_run_id=4242\n"
    (call,) = log.read_text().splitlines()
    assert call.startswith("api -X POST repos/my-org/my-repo/check-runs")
    assert f"name={CHECK_NAME}" in call and "head_sha=deadbeef" in call and "status=in_progress" in call
    assert "conclusion" not in call
    # the check names the run attempt that published it, so freshness is checkable at merge time
    assert "external_id=777-3" in call
    assert step["env"]["RUN_ID"] == "${{ github.run_id }}"
    assert step["env"]["RUN_ATTEMPT"] == "${{ github.run_attempt }}"


def test_the_open_step_fails_when_the_app_returns_no_id(tmp_path):
    bin_dir, _ = _fake_gh(tmp_path, reply="")
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "REPO": "r/r", "HEAD_SHA": "x",
           "RUN_URL": "u", "APP_TOKEN": "unused", "RUN_ID": "1", "RUN_ATTEMPT": "1",
           "GITHUB_OUTPUT": str(tmp_path / "out")}
    proc = subprocess.run(["bash", "-c", _step("open")["run"]], env=env, capture_output=True, text=True)
    assert proc.returncode != 0


def test_the_close_step_takes_its_inputs_through_env_never_inline_in_the_script():
    close = _close()
    assert "${{" not in close["run"]
    assert close["env"]["CHECK_RUN_ID"] == "${{ steps.open.outputs.check_run_id }}"
    assert close["env"]["JOB_STATUS"] == "${{ job.status }}"
    assert close["env"]["APP_TOKEN"] == "${{ steps.app.outputs.token }}"
    # what it needs to find this attempt's own checks without the open step's output
    assert close["env"]["APP_ID"] == "${{ vars.CHECKS_APP_ID }}"
    assert close["env"]["HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"
    assert close["env"]["RUN_ID"] == "${{ github.run_id }}"
    assert close["env"]["RUN_ATTEMPT"] == "${{ github.run_attempt }}"


def _close_gh(tmp_path, listed="", list_rc=0, patch_rc=0):
    """A `gh` for the close step: the listing prints `listed` (ids, one per line) and exits `list_rc`;
    a PATCH exits `patch_rc`. Every argv is logged."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "gh.log"
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/bin/bash\n"
        f'printf "%s\\n" "$*" >> {log}\n'
        'case "$*" in\n'
        f'  *"-X PATCH"*) exit {patch_rc} ;;\n'
        f"  *) printf '%s' '{listed}'; exit {list_rc} ;;\n"
        "esac\n"
    )
    gh.chmod(0o755)
    return bin_dir, log


def _run_close(tmp_path, job_status, check_run_id="4242", listed=None, list_rc=0, patch_rc=0, rc=0):
    listed = check_run_id if listed is None else listed
    bin_dir, log = _close_gh(tmp_path, listed, list_rc, patch_rc)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "REPO": "my-org/my-repo",
           "JOB_STATUS": job_status, "CHECK_RUN_ID": check_run_id, "RUN_URL": "https://example.test/run/1",
           "APP_TOKEN": "unused", "APP_ID": "6029937", "HEAD_SHA": "deadbeef", "RUN_ID": "777",
           "RUN_ATTEMPT": "3"}
    proc = subprocess.run(["bash", "-c", _close()["run"]], env=env, capture_output=True, text=True)
    assert (proc.returncode == 0) == (rc == 0), proc.stdout + proc.stderr
    lines = log.read_text().splitlines()
    return [c for c in lines if "-X PATCH" not in c], [c for c in lines if "-X PATCH" in c], proc


@pytest.mark.parametrize("job_status,conclusion", [("success", "success"), ("failure", "failure"),
                                                    ("cancelled", "cancelled"), ("", "failure")])
def test_the_close_step_closes_the_opened_check_with_the_mapped_conclusion(tmp_path, job_status, conclusion):
    _, (call,), _ = _run_close(tmp_path, job_status, "9001")
    assert call.startswith("api -X PATCH repos/my-org/my-repo/check-runs/9001")
    assert "status=completed" in call and f"conclusion={conclusion}" in call
    assert "-X POST" not in call  # never a second check run beside the one this attempt opened


def test_the_close_step_lists_only_this_attempts_app_checks_by_external_id(tmp_path):
    (listing,), _, _ = _run_close(tmp_path, "success", "9001")
    assert "-X " not in listing and "--paginate" in listing
    assert "repos/my-org/my-repo/commits/deadbeef/check-runs?" in listing
    assert "check_name=PRs%20into%20main%20must%20come%20from%20staging" in listing
    assert "app_id=6029937" in listing and "filter=all" in listing
    assert 'select(.external_id == "777-3")' in listing


def test_a_cancel_between_the_post_and_the_output_still_closes_the_check(tmp_path):
    # the open step's POST created check 5150 but the job was cancelled before check_run_id was written
    _, (call,), _ = _run_close(tmp_path, "cancelled", check_run_id="", listed="5150")
    assert call.startswith("api -X PATCH repos/my-org/my-repo/check-runs/5150")
    assert "conclusion=cancelled" in call


def test_a_failed_response_after_the_post_still_closes_the_check_as_failure(tmp_path):
    # the POST landed but its response was lost: the open step failed with no id, the check exists
    _, (call,), _ = _run_close(tmp_path, "failure", check_run_id="", listed="5150")
    assert call.startswith("api -X PATCH repos/my-org/my-repo/check-runs/5150")
    assert "conclusion=failure" in call


def test_a_recorded_id_and_listed_duplicates_are_each_closed_once(tmp_path):
    _, calls, _ = _run_close(tmp_path, "success", check_run_id="9001", listed="9001\n9002")
    assert sorted(c.split()[3] for c in calls) == ["repos/my-org/my-repo/check-runs/9001",
                                                   "repos/my-org/my-repo/check-runs/9002"]


def test_a_failed_listing_still_closes_the_recorded_check_and_fails_the_step(tmp_path):
    _, (call,), proc = _run_close(tmp_path, "success", check_run_id="9001", listed="", list_rc=1, rc=1)
    assert call.startswith("api -X PATCH repos/my-org/my-repo/check-runs/9001")
    assert "could not list" in proc.stdout


def test_ids_listed_before_a_later_page_fails_are_still_closed_and_the_step_fails(tmp_path):
    # page 1 printed 5150, page 2 failed, and a cancel kept the open step from recording an id
    _, (call,), proc = _run_close(tmp_path, "cancelled", check_run_id="", listed="5150", list_rc=1, rc=1)
    assert call.startswith("api -X PATCH repos/my-org/my-repo/check-runs/5150")
    assert "could not list" in proc.stdout


def test_a_failed_listing_with_no_recorded_id_fails_the_step(tmp_path):
    _, calls, _ = _run_close(tmp_path, "cancelled", check_run_id="", listed="", list_rc=1, rc=1)
    assert calls == []


def test_a_failed_patch_fails_the_step_and_still_tries_every_check(tmp_path):
    _, calls, proc = _run_close(tmp_path, "success", check_run_id="9001", listed="9002", patch_rc=1, rc=1)
    assert len(calls) == 2 and "stays in_progress" in proc.stdout


def test_no_check_of_this_attempt_closes_nothing_and_passes(tmp_path):
    _, calls, proc = _run_close(tmp_path, "failure", check_run_id="", listed="")
    assert calls == [] and "nothing to close" in proc.stdout


def test_listing_noise_is_never_patched(tmp_path):
    _, calls, _ = _run_close(tmp_path, "success", check_run_id="", listed="null\n../1")
    assert calls == []


def test_permissions_are_minimal():
    # Setting `permissions:` zeroes every omitted scope. GET /actions/runs/{id} needs actions: read and
    # GET /commits/{sha}/check-runs needs checks: read in private repos; the step fails closed when the
    # listing is refused, so without checks: read every promotion in a private repo is rejected.
    assert DOC["permissions"] == {"contents": "read", "actions": "read", "checks": "read"}


GUARD_SCRIPTS = ("check-forged-gate-names.py", "check-main-source.sh", "check-slice-provenance.sh",
                 "replay-promote-slice.py")


def _pins():
    step = _step("decide")
    body = step["run"].split("<<'PINS'\n", 1)[1].split("\nPINS\n", 1)[0]
    return {path: want for want, path in (line.split() for line in body.splitlines())}


def test_missing_guard_script_in_trusted_checkout_fails_with_a_clear_message_before_running_them():
    # Bootstrap artifact: workflow present before its scripts in the trusted checkout (was a silent exit 127).
    missing = WORKFLOW.index("guard script missing in trusted checkout")
    assert missing < WORKFLOW.index("scripts/check-forged-gate-names.py 2>&1")


def test_the_workflow_pins_every_guard_script_it_runs_at_its_current_hash():
    # The pins are the released copy set's own hashes: editing a guard script without its pin fails here first.
    root = Path(__file__).resolve().parent.parent
    assert _pins() == {f"scripts/{n}": hashlib.sha256((root / "scripts" / n).read_bytes()).hexdigest()
                       for n in GUARD_SCRIPTS}


def test_the_job_passes_the_replay_its_event_shas_and_a_named_tool_version():
    env = _step("decide")["env"]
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
                       head_repo="my-org/my-repo", drop_script=None, stale_script=None, guard_config=None):
    """Run the guard step's shell body with a fake `gh`; return (exit code, combined output)."""
    step = _step("decide")
    root = Path(__file__).resolve().parent.parent
    work = tmp_path / "repo"
    (work / "scripts").mkdir(parents=True)
    for name in GUARD_SCRIPTS:
        if name != drop_script:
            data = (root / "scripts" / name).read_bytes()
            (work / "scripts" / name).write_bytes(data + b"\n# an older copy\n" if name == stale_script else data)
    if guard_config is not None:
        (work / ".github").mkdir()
        (work / ".github" / "promotion-guard.json").write_text(guard_config)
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
    # Drop what changes how bash itself runs the step (startup file, options, exported functions)
    # and the detector override. Everything else stays: version-manager shims for python3 need it.
    bash_state = ("BASH_ENV", "ENV", "SHELLOPTS", "BASHOPTS", "PS4", "BASH_XTRACEFD", "EXTRA_PROTECTED_CHECKS")
    inherited = {k: v for k, v in os.environ.items() if k not in bash_state and not k.startswith("BASH_FUNC_")}
    env = {
        **inherited,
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


OPT_IN = '{"allow_promote_slices": true}'
SLICE = "promote/2026-11-22-1"


def _slice(tmp_path, config):
    """Run the script itself on a slice head from a checkout holding `config` (None: no file)."""
    if config is not None:
        (tmp_path / ".github").mkdir()
        (tmp_path / ".github" / "promotion-guard.json").write_text(config)
    env = {**os.environ, "HEAD_REF": SLICE, "HEAD_REPO": "o/r", "REPO": "o/r", "HEAD_SHA": "deadbeef"}
    p = subprocess.run(["bash", str(SCRIPT)], cwd=tmp_path, env=env, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def test_slice_admission_is_off_by_default_when_the_repo_has_no_config(tmp_path):
    code, out = _slice(tmp_path, None)
    assert code == 1 and "has not opted in" in out


@pytest.mark.parametrize("config", ["{}", '{"allow_promote_slices": false}'])
def test_slice_admission_stays_off_unless_the_flag_is_true(tmp_path, config):
    code, out = _slice(tmp_path, config)
    assert code == 1 and "has not opted in" in out


@pytest.mark.parametrize("config", ["", "not json", "[]", '{"allow_promote_slices": "true"}',
                                    '{"allow_promote_slices": 1}', '{"allow_promote_slices": true, "allow_promote_slices": true}'])
def test_a_malformed_config_fails_closed(tmp_path, config):
    code, out = _slice(tmp_path, config)
    assert code == 1 and "malformed, failing closed" in out


@pytest.mark.parametrize("target", ["real.json", "missing.json"])
def test_a_symlinked_config_fails_closed_not_off(tmp_path, target):
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "real.json").write_text(OPT_IN)
    (tmp_path / ".github" / "promotion-guard.json").symlink_to(target)
    env = {**os.environ, "HEAD_REF": SLICE, "HEAD_REPO": "o/r", "REPO": "o/r", "HEAD_SHA": "deadbeef"}
    p = subprocess.run(["bash", str(SCRIPT)], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert p.returncode == 1 and "malformed, failing closed" in p.stdout + p.stderr


def test_every_checkout_step_pins_ref_to_github_sha_never_the_pr_head():
    # The opt-in is read from the cwd, which is this checkout; every checkout ref must be github.sha (the default-branch commit recorded when the run was created), never the PR head.
    steps = [s for j in DOC["jobs"].values() for s in j["steps"] if str(s.get("uses", "")).startswith("actions/checkout@")]
    assert steps and all(s["with"]["ref"] == "${{ github.sha }}" for s in steps)


def test_an_opted_in_repo_reaches_the_trusted_replay(tmp_path):
    code, out = _slice(tmp_path, OPT_IN)
    assert code == 1 and "trusted replay does not hold" in out


def test_staging_needs_no_config(tmp_path):
    # Isolated work dir with no policy file: staging is admitted before any policy is read,
    # so the result cannot depend on the policy file in pytest's cwd.
    code, out = _run_workflow_step(tmp_path, "staging")
    assert code == 0, out


def test_this_repo_ships_slice_admission_off():
    cfg = json.loads((SCRIPT.parent.parent / ".github" / "promotion-guard.json").read_text())
    assert cfg == {"allow_promote_slices": False}


def test_a_promote_slice_whose_replay_cannot_run_fails_the_job(tmp_path):
    # HEAD_SHA is not a commit here, so the replay rejects before any fetch or API call.
    code, out = _run_workflow_step(tmp_path, "promote/2026-11-22-1", guard_config=OPT_IN)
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
    assert f"guard script missing in trusted checkout: scripts/{script}" in out


@pytest.mark.parametrize("script", GUARD_SCRIPTS)
def test_a_stale_guard_script_fails_the_job_until_the_copy_set_is_revendored(tmp_path, script):
    # An older replay beside this workflow must not judge slices; even staging is refused until the set matches.
    code, out = _run_workflow_step(tmp_path / "stale", "staging", stale_script=script)
    assert code == 1
    assert f"guard script stale in trusted checkout: scripts/{script}" in out and "Re-vendor" in out
    code, out = _run_workflow_step(tmp_path / "revendored", "staging")
    assert code == 0, out
