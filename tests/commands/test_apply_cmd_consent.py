"""`aec apply` consents to custom_check hooks only with --yes (like `aec install --yes`)."""

import pytest

from aec.commands import apply_cmd
from aec.lib.apply_core import DesiredItem


@pytest.mark.parametrize("yes", [False, True])
def test_run_apply_forwards_yes_as_custom_check_consent(tmp_path, monkeypatch, yes):
    manifest_file = tmp_path / "m.aec.json"
    manifest_file.write_text("{}")
    item = DesiredItem(item_type="skill", name="s", scope="global")
    seen = {}

    monkeypatch.setattr(apply_cmd, "load_portable_manifest", lambda text: object())
    monkeypatch.setattr(apply_cmd, "require_repo_root", lambda: tmp_path)
    monkeypatch.setattr(apply_cmd, "get_source_dirs", lambda: {})
    monkeypatch.setattr(apply_cmd, "get_all_tracked_repos", lambda: [])
    monkeypatch.setattr(apply_cmd, "compile_desired_items", lambda *a, **k: [item])
    monkeypatch.setattr(apply_cmd, "_collect_plugins", lambda *a, **k: [])
    monkeypatch.setattr(apply_cmd, "load_manifest", lambda p: {})
    monkeypatch.setattr(apply_cmd, "plan_apply", lambda *a, **k: ["entry"])
    monkeypatch.setattr(apply_cmd, "_print_plan", lambda plan: None)
    monkeypatch.setattr(apply_cmd, "_print_result", lambda result: False)
    monkeypatch.setattr(apply_cmd, "execute_apply", lambda plan, **k: seen.update(k))

    apply_cmd.run_apply(file=str(manifest_file), yes=yes)

    assert seen["allow_custom_check"] is yes
