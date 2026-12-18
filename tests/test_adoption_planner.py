"""adoption-planner plugin: manifest wiring and the dry run on a tiny synthetic repo."""

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugins" / "adoption-planner"

spec = importlib.util.spec_from_file_location("inventory", PLUGIN / "scripts" / "inventory.py")
inventory = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inventory)


def _tiny_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "my-app"
    (repo / "migrations").mkdir(parents=True)
    (repo / "migrations" / "001.sql").write_text("create table t(id int);")
    (repo / "package.json").write_text('{"dependencies": {"nodemailer": "1", "stripe": "1"}}')
    return repo


def test_dry_run_returns_map_and_plan_file(tmp_path):
    repo = _tiny_repo(tmp_path)
    out = tmp_path / "plan.md"
    assert inventory.main([str(repo), "--out", str(out)]) == 0
    text = out.read_text()
    assert "## Capability map" in text and "datastore" in text and "email" in text
    assert "| gap | gap |" in text  # no catalog given: every row is a gap
    assert inventory.check(out) == []


def test_catalog_row_is_cited(tmp_path):
    repo = _tiny_repo(tmp_path)
    catalog = [{"capability": "email", "service": "mail-service", "status": "staging"}]
    plan = inventory.render_plan(repo, inventory.inventory(repo), catalog)
    assert "| mail-service | staging |" in plan


def test_check_fails_on_row_without_service(tmp_path):
    bad = tmp_path / "bad.md"
    bad.write_text("## Capability map\n\n| Capability | Evidence | Catalog service | Status | Seam |\n|---|---|---|---|---|\n| auth | a.ts |  | x | y |\n")
    assert inventory.check(bad)


def test_plugin_is_wired_into_marketplace():
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    entry = next(p for p in market["plugins"] if p["name"] == "adoption-planner")
    assert (ROOT / entry["source"]).is_dir()
    manifest = json.loads((PLUGIN / "plugin.json").read_text())
    assert manifest["install"]["plugin"] == f"adoption-planner@{market['name']}"
    assert (PLUGIN / ".claude-plugin" / "plugin.json").is_file()
    assert (PLUGIN / "skills" / "adoption-planner" / "SKILL.md").is_file()
    assert (PLUGIN / "agents" / "adoption-planner.md").is_file()
