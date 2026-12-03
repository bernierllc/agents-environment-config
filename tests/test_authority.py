"""Tests for aec authority compile / check."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aec.cli import app
from aec.commands import authority

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "authority" / "authority.example.yaml"
GATES = ["adversarial_review", "review_gate_green", "ci_green", "head_matches"]
runner = CliRunner()


def _entry(**kw):
    return {"level": "agent", "owner": "o", "source": "s", **kw}


@pytest.fixture
def compiled(tmp_path):
    return authority.compile_policy(EXAMPLE, tmp_path / "authority.json")


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """Unrelated cwd, empty HOME, no $AEC_AUTHORITY_FILE."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AEC_AUTHORITY_FILE", raising=False)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def check(*args):
    return runner.invoke(app, ["authority", "check", *args])


def gate_args(**override):
    out = []
    for g in GATES:
        state = override.get(g, "pass")
        if state is not None:
            out += ["--gate", f"{g}={state}"]
    return out


# --- precedence ---

def test_candidate_order():
    assert list(authority.candidates("merge.main.prod")) == [
        "merge.main.prod", "merge.main.*", "merge.*.prod", "*.main.prod",
        "merge.*.*", "*.main.*", "*.*.prod", "*.*.*",
    ]


def test_exact_beats_wildcard_and_right_wildcard_beats_left():
    policy = {
        "deploy.*.prod": _entry(level="matt"),
        "deploy.pipeline.prod": _entry(),
        "merge.main.*": _entry(source="right"),
        "*.main.prod": _entry(level="matt", source="left"),
    }
    assert authority.decide(policy, "deploy.pipeline.prod", "x", {})["matched"] == "deploy.pipeline.prod"
    assert authority.decide(policy, "deploy.manual.prod", "x", {})["matched"] == "deploy.*.prod"
    assert authority.decide(policy, "merge.main.prod", "x", {})["source"] == "right"


def test_unmatched_key_answers_matt():
    res = authority.decide({"a.b.c": _entry()}, "launch.rocket.prod", "x", {})
    assert res["level"] == "matt" and res["matched"] is None


def test_query_rejects_wildcards():
    with pytest.raises(authority.PolicyError):
        list(authority.candidates("merge.*.prod"))


# --- compile ---

def _compile_text(tmp_path, text):
    src = tmp_path / "p.yaml"
    src.write_text(text)
    return authority.compile_policy(src)


def test_compile_writes_json_next_to_yaml(tmp_path):
    out = _compile_text(tmp_path, '"*.*.*": {level: matt, owner: o, source: s}\n')
    assert out == tmp_path / "authority.json"
    assert json.loads(out.read_text())["*.*.*"]["level"] == "matt"


@pytest.mark.parametrize("text", [
    "a.b.c: {level: agent, owner: o, source: s}\na.b.c: {level: matt, owner: o, source: s}\n",
    "a.b.c: {level: sometimes, owner: o, source: s}\n",
    "a.b.c: {level: veto-window:0, owner: o, source: s}\n",
    "a.b.c: {level: agent, owner: o}\n",
    "a.b.c: {level: agent, source: s}\n",
    "a.b: {level: agent, owner: o, source: s}\n",
    "A.b.c: {level: agent, owner: o, source: s}\n",
    "a.b.c: {level: agent, owner: o, source: s, who: x}\n",
    "a.b.c: {level: agent, owner: o, source: s, actors: cop}\n",
    "a.b.c: {level: agent, owner: o, source: s, requires: [ci, '']}\n",
    '"*.*.*": {level: agent, owner: o, source: s}\n',
    "[]\n",
])
def test_compile_rejects(tmp_path, text):
    with pytest.raises(authority.PolicyError):
        _compile_text(tmp_path, text)


def test_compile_cli_failure_exit_1(tmp_path):
    src = tmp_path / "p.yaml"
    src.write_text("a.b.c: {level: nope, owner: o, source: s}\n")
    assert runner.invoke(app, ["authority", "compile", str(src)]).exit_code == 1


def test_example_policy_compiles(compiled):
    assert "merge.main.*" in json.loads(compiled.read_text())


# --- policy discovery (fail closed, no fallthrough) ---

def test_missing_policy_answers_matt(isolated):
    r = check("merge.main.prod", "--actor", "traffic_cop", *gate_args())
    assert r.exit_code == 1
    assert r.stdout.splitlines()[0] == "matt"


def test_env_pointing_at_missing_file_does_not_fall_through(isolated, compiled, monkeypatch):
    default = isolated / "home" / ".config" / "aec" / "authority.json"
    default.parent.mkdir(parents=True)
    default.write_text(compiled.read_text())
    monkeypatch.setenv("AEC_AUTHORITY_FILE", str(isolated / "missing.json"))
    r = check("merge.main.prod", "--actor", "traffic_cop", *gate_args())
    assert r.exit_code == 1


def test_default_path_used_when_nothing_named(isolated, compiled):
    default = isolated / "home" / ".config" / "aec" / "authority.json"
    default.parent.mkdir(parents=True)
    default.write_text(compiled.read_text())
    assert check("merge.main.prod", "--actor", "traffic_cop", *gate_args()).exit_code == 0


def test_env_honored(isolated, compiled, monkeypatch):
    monkeypatch.setenv("AEC_AUTHORITY_FILE", str(compiled))
    assert check("merge.main.prod", "--actor", "traffic_cop", *gate_args()).exit_code == 0


def test_invalid_policy_answers_matt(isolated):
    bad = isolated / "bad.json"
    bad.write_text('{"a.b.c": {"level": "agent"}}')
    assert check("a.b.c", "--actor", "x", "--policy", str(bad)).exit_code == 1


# --- golden cases on the example policy ---

def test_cop_with_all_gates_answers_agent(isolated, compiled):
    r = check("merge.main.prod", "--actor", "traffic_cop", "--policy", str(compiled), *gate_args(), "--json")
    assert r.exit_code == 0
    out = json.loads(r.stdout)
    assert out["level"] == "agent" and out["matched"] == "merge.main.*"
    assert out["source"].startswith("Team handbook > Merging")


def test_unlisted_actor_answers_matt(isolated, compiled):
    r = check("merge.main.prod", "--actor", "author", "--policy", str(compiled), *gate_args(), "--json")
    assert r.exit_code == 1
    assert "actor 'author' is not listed" in json.loads(r.stdout)["reason"]


@pytest.mark.parametrize("gate", GATES)
@pytest.mark.parametrize("state", ["fail", None])
def test_each_gate_failed_or_missing_answers_matt(isolated, compiled, gate, state):
    r = check("merge.main.prod", "--actor", "traffic_cop", "--policy", str(compiled),
              *gate_args(**{gate: state}), "--json")
    assert r.exit_code == 1
    assert gate in json.loads(r.stdout)["reason"]


def test_veto_window_exit_2_and_notify_exit_0(isolated, compiled):
    assert check("rule-edit.handbook.repo", "--actor", "x", "--policy", str(compiled)).exit_code == 2
    assert check("notify.chat.team", "--actor", "x", "--policy", str(compiled)).exit_code == 0


def test_unlisted_action_and_prod_deploy_answer_matt(isolated, compiled):
    assert check("launch.rocket.prod", "--actor", "traffic_cop", "--policy", str(compiled)).exit_code == 1
    assert check("deploy.railway.prod", "--actor", "traffic_cop", "--policy", str(compiled)).exit_code == 1


@pytest.mark.parametrize("bad", [["--gate", "ci_green"], ["--gate", "ci_green=maybe"]])
def test_malformed_gate_answers_matt(isolated, compiled, bad):
    assert check("push.feature.dev", "--actor", "x", "--policy", str(compiled), *bad).exit_code == 1


def test_wildcard_query_answers_matt(isolated, compiled):
    assert check("push.*.dev", "--actor", "x", "--policy", str(compiled)).exit_code == 1
