"""Tests for aec authority compile / check."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aec.cli import app
from aec.commands import authority

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "authority" / "authority.example.yaml"
GATES = ["adversarial_review", "review_gate_green", "ci_green", "head_matches"]
try:  # click < 8.2 (the newest on Python 3.9) mixes stderr into stdout unless told not to
    runner = CliRunner(mix_stderr=False)
except TypeError:  # click >= 8.2 keeps them apart and dropped the argument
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


@pytest.mark.parametrize("key", ["merge.main.prod", "merge.staging.prod"])
@pytest.mark.parametrize("actor", ["project_manager", "traffic_cop"])
def test_example_accepts_canonical_and_legacy_role_name(compiled, actor, key):
    assert check(key, "--actor", actor, "--policy", str(compiled), *gate_args()).exit_code == 0


@pytest.mark.parametrize("key", ["merge.main.prod", "merge.staging.prod"])
def test_example_rejects_unlisted_role_name(compiled, key):
    assert check(key, "--actor", "intern", "--policy", str(compiled), *gate_args()).exit_code == 1


# --- precedence ---

def test_candidate_order():
    assert list(authority.candidates("merge.main.prod")) == [
        "merge.main.prod", "merge.main.*", "merge.*.prod", "*.main.prod",
        "merge.*.*", "*.main.*", "*.*.prod", "*.*.*",
    ]


def test_exact_beats_wildcard_and_right_wildcard_beats_left():
    policy = {
        "deploy.*.prod": _entry(level="human"),
        "deploy.pipeline.prod": _entry(),
        "merge.main.*": _entry(source="right"),
        "*.main.prod": _entry(level="human", source="left"),
    }
    assert authority.decide(policy, "deploy.pipeline.prod", "x", {})["matched"] == "deploy.pipeline.prod"
    assert authority.decide(policy, "deploy.manual.prod", "x", {})["matched"] == "deploy.*.prod"
    assert authority.decide(policy, "merge.main.prod", "x", {})["source"] == "right"


def test_unmatched_key_answers_human():
    res = authority.decide({"a.b.c": _entry()}, "launch.rocket.prod", "x", {})
    assert res["level"] == "human" and res["matched"] is None


def test_query_rejects_wildcards():
    with pytest.raises(authority.PolicyError):
        list(authority.candidates("merge.*.prod"))


# --- compile ---

def _compile_text(tmp_path, text):
    src = tmp_path / "p.yaml"
    src.write_text(text)
    return authority.compile_policy(src)


def test_compile_writes_json_next_to_yaml(tmp_path):
    out = _compile_text(tmp_path, '"*.*.*": {level: human, owner: o, source: s}\n')
    assert out == tmp_path / "authority.json"
    assert json.loads(out.read_text())["*.*.*"]["level"] == "human"


@pytest.mark.parametrize("text", [
    "a.b.c: {level: agent, owner: o, source: s}\na.b.c: {level: human, owner: o, source: s}\n",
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
    '"a.b.c\\n": {level: agent, owner: o, source: s}\n',
    "a.b.c: {level: \"agent\\n\", owner: o, source: s}\n",
    "? [a, b]\n: {level: agent, owner: o, source: s}\n",
    "a.b.c: {level: agent, owner: o, source: s, {x: 1}: y}\n",
    "1: {level: agent, owner: o, source: s}\n",
    "2026-99-99: {level: agent, owner: o, source: s}\n",  # PyYAML raises ValueError, not YAMLError
    "!!int " + "9" * 5000 + ": {level: agent, owner: o, source: s}\n",
    "a.b.c: " + "[" * 600 + "]" * 600 + "\n",  # RecursionError
    "a.b.c: {level: agent, owner: o, source: !!timestamp garbage}\n",  # AttributeError from the constructor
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

def test_missing_policy_answers_human(isolated):
    r = check("merge.main.prod", "--actor", "traffic_cop", *gate_args())
    assert r.exit_code == 1
    assert r.stdout.splitlines()[0] == "human"


def test_env_pointing_at_missing_file_does_not_fall_through(isolated, compiled, monkeypatch):
    default = isolated / "home" / ".config" / "aec" / "authority.json"
    default.parent.mkdir(parents=True)
    default.write_text(compiled.read_text())
    monkeypatch.setenv("AEC_AUTHORITY_FILE", str(isolated / "missing.json"))
    r = check("merge.main.prod", "--actor", "traffic_cop", *gate_args())
    assert r.exit_code == 1


def test_empty_policy_flag_does_not_fall_through_to_env(isolated, compiled, monkeypatch):
    monkeypatch.setenv("AEC_AUTHORITY_FILE", str(compiled))
    r = check("merge.main.prod", "--actor", "traffic_cop", *gate_args(), "--policy", "")
    assert (r.exit_code, r.stdout.splitlines()[0]) == (1, "human")


def test_empty_env_does_not_fall_through_to_default(isolated, compiled, monkeypatch):
    default = isolated / "home" / ".config" / "aec" / "authority.json"
    default.parent.mkdir(parents=True)
    default.write_text(compiled.read_text())
    monkeypatch.setenv("AEC_AUTHORITY_FILE", "")
    r = check("merge.main.prod", "--actor", "traffic_cop", *gate_args())
    assert (r.exit_code, r.stdout.splitlines()[0]) == (1, "human")


def test_unknown_tilde_user_answers_human(isolated):
    r = check("a.b.c", "--actor", "x", "--policy", "~aec-no-such-user-xyz/p.json")
    assert (r.exit_code, r.stdout.splitlines()[0]) == (1, "human")


def test_oversized_int_in_policy_answers_human(isolated):
    bad = isolated / "big.json"
    bad.write_text('{"a.b.c": ' + "9" * 5000 + "}")
    r = check("a.b.c", "--actor", "x", "--policy", str(bad))
    assert (r.exit_code, r.stdout.splitlines()[0]) == (1, "human")


def test_oversized_policy_answers_human_without_reading_it_all(isolated):
    big = isolated / "huge.json"
    with open(big, "wb") as f:  # sparse: 1 PiB apparent size, no disk used
        f.truncate(1 << 50)
    r = check("a.b.c", "--actor", "x", "--policy", str(big))
    assert (r.exit_code, r.stdout.splitlines()[0]) == (1, "human")
    assert "larger than" in r.stdout


@pytest.mark.parametrize("args", [
    ["a.b.c"],                                    # no --actor
    ["a.b.c", "--actor", "x", "--gate"],          # --gate with no value
    ["a.b.c", "--actor"],                         # --actor with no value
    ["--actor", "x"],                             # no key
    ["a.b.c", "extra", "--actor", "x"],           # stray positional
    ["a.b.c", "--actor", "x", "--bogus"],         # unknown option
    ["a.b.c", "--act", "x"],                      # abbreviations are not accepted
    ["--help"],                                   # help never answers agent or veto
])
def test_usage_errors_answer_human_not_veto(isolated, compiled, args):
    r = check(*args, "--policy", str(compiled))
    assert (r.exit_code, r.stdout.splitlines()[0]) == (1, "human")


def test_usage_error_with_json_prints_json(isolated, compiled):
    r = check("a.b.c", "--json", "--bogus", "--policy", str(compiled))
    assert r.exit_code == 1
    assert json.loads(r.stdout)["level"] == "human"


def test_default_path_used_when_nothing_named(isolated, compiled):
    default = isolated / "home" / ".config" / "aec" / "authority.json"
    default.parent.mkdir(parents=True)
    default.write_text(compiled.read_text())
    assert check("merge.main.prod", "--actor", "traffic_cop", *gate_args()).exit_code == 0


def test_env_honored(isolated, compiled, monkeypatch):
    monkeypatch.setenv("AEC_AUTHORITY_FILE", str(compiled))
    assert check("merge.main.prod", "--actor", "traffic_cop", *gate_args()).exit_code == 0


def test_invalid_policy_answers_human(isolated):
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


def test_unlisted_actor_answers_human(isolated, compiled):
    r = check("merge.main.prod", "--actor", "author", "--policy", str(compiled), *gate_args(), "--json")
    assert r.exit_code == 1
    assert "actor 'author' is not listed" in json.loads(r.stdout)["reason"]


@pytest.mark.parametrize("gate", GATES)
@pytest.mark.parametrize("state", ["fail", None])
def test_each_gate_failed_or_missing_answers_human(isolated, compiled, gate, state):
    r = check("merge.main.prod", "--actor", "traffic_cop", "--policy", str(compiled),
              *gate_args(**{gate: state}), "--json")
    assert r.exit_code == 1
    assert gate in json.loads(r.stdout)["reason"]


def test_veto_window_exit_2_and_notify_exit_0(isolated, compiled):
    assert check("rule-edit.handbook.repo", "--actor", "x", "--policy", str(compiled)).exit_code == 2
    assert check("notify.chat.team", "--actor", "x", "--policy", str(compiled)).exit_code == 0


def test_unlisted_action_and_prod_deploy_answer_human(isolated, compiled):
    assert check("launch.rocket.prod", "--actor", "traffic_cop", "--policy", str(compiled)).exit_code == 1
    assert check("deploy.railway.prod", "--actor", "traffic_cop", "--policy", str(compiled)).exit_code == 1


@pytest.mark.parametrize("bad", [["--gate", "ci_green"], ["--gate", "ci_green=maybe"]])
def test_malformed_gate_answers_human(isolated, compiled, bad):
    assert check("push.feature.dev", "--actor", "x", "--policy", str(compiled), *bad).exit_code == 1


def test_wildcard_query_answers_human(isolated, compiled):
    assert check("push.*.dev", "--actor", "x", "--policy", str(compiled)).exit_code == 1


# --- review round 1 (Codex) ---

def test_duplicate_gate_answers_human(isolated, compiled):
    for order in (["head_matches=fail", "head_matches=pass"], ["head_matches=pass", "head_matches=fail"]):
        extra = gate_args(head_matches=None) + ["--gate", order[0], "--gate", order[1]]
        r = check("merge.main.prod", "--actor", "traffic_cop", "--policy", str(compiled), *extra)
        assert r.exit_code == 1, r.output
        assert "given twice" in r.output


def test_json_duplicate_keys_rejected_at_check(isolated):
    bad = isolated / "dup.json"
    bad.write_text('{"a.b.c": {"level": "agent", "owner": "o", "source": "s", '
                   '"requires": ["ci"], "requires": []}}')
    r = check("a.b.c", "--actor", "x", "--policy", str(bad))
    assert r.exit_code == 1
    assert "duplicate key 'requires'" in r.output


def test_trailing_newline_key_in_json_rejected(isolated):
    bad = isolated / "nl.json"
    bad.write_text(json.dumps({"a.b.c\n": _entry()}))
    assert check("a.b.c", "--actor", "x", "--policy", str(bad)).exit_code == 1


def test_non_utf8_policy_answers_human(isolated):
    bad = isolated / "bin.json"
    bad.write_bytes(b"\xff\xfe")
    r = check("a.b.c", "--actor", "x", "--policy", str(bad), "--json")
    assert r.exit_code == 1
    assert '"level": "human"' in r.output


def test_compile_refuses_to_overwrite_source(tmp_path):
    src = tmp_path / "authority.json"  # a YAML source with the default output name
    src.write_text("a.b.c: {level: agent, owner: o, source: s}\n")
    with pytest.raises(authority.PolicyError):
        authority.compile_policy(src)
    other = tmp_path / "p.yaml"
    other.write_text("a.b.c: {level: agent, owner: o, source: s}\n")
    link = tmp_path / "link.yaml"
    link.symlink_to(other)
    with pytest.raises(authority.PolicyError):
        authority.compile_policy(other, link)
    assert other.read_text().startswith("a.b.c")


def test_check_runs_no_ambient_hooks(isolated, compiled, monkeypatch):
    """No prompts, org gate or exit-time update check (network) for authority."""
    import atexit

    from aec import cli

    registered = []
    monkeypatch.setattr(atexit, "register", lambda fn, *a, **k: registered.append(fn))

    def boom(*a, **k):
        raise AssertionError("ambient hook ran")

    monkeypatch.setattr(cli, "_run_org_config_gate", boom)
    monkeypatch.setattr(cli, "_load_org_prompt_answers", boom)
    r = check("merge.main.prod", "--actor", "traffic_cop", "--policy", str(compiled), *gate_args())
    assert r.exit_code == 0, r.output
    assert registered == []


# --- the real entry point (aec.cli.main), ahead of Click ---

def main_check(monkeypatch, capsys, *argv):
    from aec import cli
    monkeypatch.setattr("sys.argv", ["aec", *argv])
    with pytest.raises(SystemExit) as e:
        cli.main()
    return e.value.code, capsys.readouterr().out


AGENT_POLICY = {"a.b.c": _entry(actors=["cop"]), "-a.b.c": _entry(actors=["cop"])}


@pytest.fixture
def agent_policy(isolated):
    p = isolated / "agent.json"
    p.write_text(json.dumps(AGENT_POLICY))
    return p


def test_main_answers_agent(monkeypatch, capsys, agent_policy):
    code, out = main_check(monkeypatch, capsys, "authority", "check", "a.b.c", "--actor", "cop", "--policy", str(agent_policy))
    assert (code, out.splitlines()[0]) == (0, "agent")


@pytest.mark.parametrize("as_json", [[], ["--json"]])
def test_unprintable_policy_text_answers_human(monkeypatch, capsys, isolated, as_json):
    p = isolated / "surrogate.json"
    p.write_text('{"a.b.c": {"level": "agent", "owner": "o", "source": "\\ud800", "actors": ["cop"]}}')
    code, out = main_check(monkeypatch, capsys, "authority", "check", "a.b.c", "--actor", "cop", "--policy", str(p), *as_json)
    assert code == 1
    assert ('"level": "human"' in out) if as_json else out.splitlines()[0] == "human"


@pytest.mark.parametrize("stream", ["closed", "none"])
@pytest.mark.parametrize("args", [("--gate", "g=pass", "--gate", "g=pass"), ("--actor", "c\udcffp")])
def test_closed_stderr_still_answers_human(monkeypatch, capsys, agent_policy, args, stream):
    # Both diagnostics (parse error, unprintable answer) run before stdout: a stderr closed later must not stop the
    # answer, and one closed before start (sys.stderr is None, so print would go to stdout) must not prefix it.
    import io
    import sys

    closed = io.StringIO()
    closed.close()
    monkeypatch.setattr(sys, "stderr", closed if stream == "closed" else None)
    code, out = main_check(monkeypatch, capsys, "authority", "check", "a.b.c", "--actor", "cop",
                           "--policy", str(agent_policy), *args)
    assert code == 1
    assert out.splitlines()[0] == "human"


@pytest.mark.parametrize("argv", [
    ["--version", "authority", "check"], ["--json", "authority", "check"], ["-V", "authority", "check"],
    ["--answers", "x", "authority", "check"], ["--answers=x", "authority", "check"],
    ["--help", "authority", "check"], ["--", "authority", "check"],
    ["authority", "--help", "check"], ["authority", "--bogus", "check"], ["authority", "--", "check"],
    ["--", "authority", "--help", "check"], ["--", "authority", "--bogus", "check"],
    ["--", "authority", "--", "check"], ["--", "--debug", "authority", "check"], ["--bogus", "authority", "check"],
    ["--bogus", "authority", "--", "check"], ["--bogus", "authority", "--help", "check"],
    ["--bogus", "info", "authority", "check"],
    ["bogus", "authority", "check"], ["authority", "bogus", "check"],
    # accepted tradeoff: any other command whose argv names authority before check answers human
    ["--help", "info", "authority", "check"], ["info", "authority", "check"],
    ["--answers", "authority", "check"], ["authority", "compile", "check"],
])
def test_options_before_check_answer_human(monkeypatch, capsys, agent_policy, argv):
    code, out = main_check(monkeypatch, capsys, *argv, "a.b.c", "--actor", "cop", "--policy", str(agent_policy))
    assert code == 1
    assert "human" in out


@pytest.mark.parametrize("argv", [
    ["info"], ["authority", "compile"], ["check", "authority"], ["info", "check", "--answers", "authority"],
])
def test_other_commands_are_not_checks(argv):
    from aec.commands.authority import check_shortcut
    assert check_shortcut(["aec", *argv]) is None


def test_debug_before_canonical_check_still_answers(monkeypatch, capsys, agent_policy):
    code, out = main_check(monkeypatch, capsys, "--debug", "authority", "check", "a.b.c", "--actor", "cop",
                           "--policy", str(agent_policy))
    assert (code, out.splitlines()[0]) == (0, "agent")


@pytest.mark.parametrize("as_json", [[], ["--json"]])
def test_unprintable_error_text_still_answers_human(monkeypatch, capsys, agent_policy, as_json):
    # A duplicated --gate name with a surrogate-escaped byte (undecodable argv) puts unencodable text in the
    # parse error: the stderr diagnostic must not raise before the human answer is printed (#228 Codex P2).
    gate = "g\udcff=pass"
    code, out = main_check(monkeypatch, capsys, "authority", "check", "a.b.c", "--actor", "cop",
                           "--policy", str(agent_policy), "--gate", gate, "--gate", gate, *as_json)
    assert code == 1
    assert ('"level": "human"' in out) if as_json else out.splitlines()[0] == "human"
