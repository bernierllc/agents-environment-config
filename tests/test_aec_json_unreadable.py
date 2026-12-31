"""An .aec.json that cannot be read is never overwritten (#313)."""

import re

import pytest

from aec.lib.errors import AecJsonError

# Each of these still holds user content that a skeleton write would destroy.
UNREADABLE = [
    '{"ports": {}}'.encode("utf-16"),
    '{"project": {"name": "caf\u00e9"}}'.encode("latin-1"),
    b'["my-app"]',
    b'{"port_registry": false,}',
]


class _RepoScope:
    is_global = False

    def __init__(self, path):
        self.repo_path = path


def _dismiss(repo):
    from aec.lib.dismissals import save_dismissal

    save_dismissal("skill", _RepoScope(repo), "my-skill", {})


def _detect(repo):
    from aec.commands.test_detect_impl import run_test_detect

    run_test_detect()


def _schedule(repo):
    from aec.lib.test_schedule_repo import run_repo_schedule_batch

    run_repo_schedule_batch(repo, ["n unit :: npm test"])


def _discover(repo):
    from aec.commands.discover_catalog import run_discover

    run_discover(yes=True, depth=1)


def _save(repo):
    from aec.lib.aec_json import save_aec_json

    save_aec_json(repo, {})


@pytest.mark.parametrize("raw", UNREADABLE, ids=["utf-16", "latin-1", "array", "bad-json"])
@pytest.mark.parametrize("writer", [_save, _dismiss, _detect, _schedule, _discover])
def test_writer_refuses_and_keeps_the_bytes(tmp_path, monkeypatch, writer, raw):
    monkeypatch.setattr("aec.lib.scope.find_tracked_repo", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("prompted before refusing"))
    (tmp_path / "package.json").write_text('{"scripts": {"test": "jest"}}')
    (tmp_path / ".aec.json").write_bytes(raw)

    with pytest.raises(AecJsonError, match="cannot read .aec.json"):
        writer(tmp_path)

    assert (tmp_path / ".aec.json").read_bytes() == raw


def test_cli_reports_the_refusal_without_a_crash(tmp_path, monkeypatch, capsys):
    from aec import cli

    (tmp_path / ".aec.json").write_bytes(b"[1]")
    monkeypatch.setattr(cli, "app", lambda: _save(tmp_path))

    with pytest.raises(SystemExit) as stop:
        cli._run()

    assert stop.value.code == 1
    out = capsys.readouterr().out
    assert "cannot read .aec.json" in out
    assert "To fix:" in out
