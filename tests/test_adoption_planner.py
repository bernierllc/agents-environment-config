"""adoption-planner plugin: manifest wiring and the dry run on a tiny synthetic repo."""

import pytest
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
    errs = inventory.check(_plan(tmp_path, "| auth | a.ts |  | x | y |"))
    assert errs and "needs a capability, a service and a status" in errs[0]


def test_detects_exact_capabilities(tmp_path):
    inv = inventory.inventory(_tiny_repo(tmp_path))
    assert {"datastore", "email", "payments"} <= set(inv)
    assert "ai-agent" not in inv and "auth" not in inv


def test_prose_does_not_trigger_email(tmp_path):
    repo = tmp_path / "my-app"
    repo.mkdir()
    (repo / "notes.txt").write_text("This class uses rules for handling cases.")
    assert "email" not in inventory.inventory(repo)


def test_symlinks_and_skipped_dirs_are_not_inventoried(tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "package.json").write_text('{"dependencies": {"stripe": "1"}}')
    repo = tmp_path / "my-app"
    (repo / "node_modules" / "x").mkdir(parents=True)
    (repo / "node_modules" / "x" / "p.json").write_text("stripe")
    (repo / "link.json").symlink_to(outside / "package.json")
    (repo / "linked").symlink_to(outside, target_is_directory=True)
    assert inventory.inventory(repo) == {}


def test_out_never_overwrites_or_lands_in_repo(tmp_path):
    repo = _tiny_repo(tmp_path)
    keep = repo / "README.md"
    keep.write_text("keep me")
    try:
        inventory.main([str(repo), "--out", str(keep)])
        raise AssertionError("expected SystemExit")
    except SystemExit:
        pass
    assert keep.read_text() == "keep me"
    existing = tmp_path / "plan.md"
    existing.write_text("old")
    try:
        inventory.main([str(repo), "--out", str(existing)])
        raise AssertionError("expected SystemExit")
    except SystemExit:
        pass
    assert existing.read_text() == "old"


def _plan(tmp_path, row, header="| Capability | Evidence in repo | Catalog service | Status | Seam |"):
    p = tmp_path / "p.md"
    p.write_text(f"## Capability map\n\n{header}\n|---|---|---|---|---|\n{row}\n")
    return p


def test_check_rejects_invented_service_blank_indented_and_missing_map(tmp_path):
    catalog = [{"capability": "email", "service": "mail-service", "status": "staging"}]
    assert inventory.check(_plan(tmp_path, "| email | a | made-up | x | y |"), catalog)
    assert inventory.check(_plan(tmp_path, "  | email | a |  | x | y |"))
    assert inventory.check(_plan(tmp_path, "| email | a | mail-service | staging | y |"), catalog) == []
    assert inventory.check(_plan(tmp_path, "| email | a | gap | gap | y |"), catalog)  # covered capability cannot be gap
    none = tmp_path / "none.md"
    none.write_text("# plan\n")
    assert inventory.check(none)


def test_check_rejects_swapped_columns_with_valid_names(tmp_path):
    swapped = "| Capability | Catalog service | Evidence in repo | Status | Seam |"
    errs = inventory.check(_plan(tmp_path, "| email | mail-service | a | staging | y |", swapped))
    assert errs and "must start with a table" in errs[0]


def test_check_rejects_wrong_status_and_uncovered_capability(tmp_path):
    catalog = [{"capability": "email", "service": "mail-service", "status": "staging"}]
    assert inventory.check(_plan(tmp_path, "| email | a | mail-service | prod | y |"), catalog)
    assert inventory.check(_plan(tmp_path, "| payments | a | mail-service | staging | y |"), catalog)
    assert inventory.check(_plan(tmp_path, "| payments | a | gap | gap | y |"), catalog) == []


def test_check_ignores_fenced_map_and_requires_delimiter(tmp_path):
    fenced = tmp_path / "f.md"
    fenced.write_text("## Capability map\n\n```\n| Capability | Evidence in repo | Catalog service | Status | Seam |\n|---|---|---|---|---|\n| email | a | gap | gap | y |\n```\n")
    assert inventory.check(fenced)
    nodelim = tmp_path / "n.md"
    nodelim.write_text("## Capability map\n\n| Capability | Evidence in repo | Catalog service | Status | Seam |\n| email | a | gap | gap | y |\n")
    assert inventory.check(nodelim)


def test_check_rejects_short_delimiter_and_mismatched_fence(tmp_path):
    short = tmp_path / "s.md"
    short.write_text("## Capability map\n\n| Capability | Evidence in repo | Catalog service | Status | Seam |\n|---|\n| email | a | gap | gap | y |\n")
    assert inventory.check(short)
    mixed = tmp_path / "m.md"
    mixed.write_text("## Capability map\n\n~~~\n```\n| Capability | Evidence in repo | Catalog service | Status | Seam |\n|---|---|---|---|---|\n| email | a | gap | gap | y |\n~~~\n")
    assert inventory.check(mixed)


def test_any_catalog_entry_for_a_capability_is_a_valid_pick(tmp_path):
    catalog = [
        {"capability": "email", "service": "planned-mail", "status": "planned"},
        {"capability": "email", "service": "live-mail", "status": "live"},
    ]
    assert inventory.check(_plan(tmp_path, "| email | a | live-mail | live | y |"), catalog) == []
    assert inventory.check(_plan(tmp_path, "| email | a | live-mail | planned | y |"), catalog)


def test_empty_repo_plan_passes_its_own_check(tmp_path):
    repo = tmp_path / "my-app"
    repo.mkdir()
    out = tmp_path / "plan.md"
    assert inventory.main([str(repo), "--out", str(out)]) == 0
    assert inventory.check(out) == []


def test_pipe_in_evidence_path_round_trips(tmp_path):
    repo = tmp_path / "my-app"
    repo.mkdir()
    (repo / "mail|worker.py").write_text("import nodemailer")
    out = tmp_path / "plan.md"
    assert inventory.main([str(repo), "--out", str(out)]) == 0
    assert inventory.check(out) == []


def test_bad_catalog_entry_exits_with_message(tmp_path):
    cat = tmp_path / "c.json"
    cat.write_text('[{"capability": "email"}]')
    try:
        inventory.load_catalog(str(cat))
        raise AssertionError("expected SystemExit")
    except SystemExit as e:
        assert "catalog entry 0" in str(e)


def test_out_containment_uses_samefile_on_parents(tmp_path):
    repo = _tiny_repo(tmp_path)
    try:
        inventory._safe_out(repo, repo / "sub" / "plan.md")
        raise AssertionError("expected SystemExit")
    except SystemExit:
        pass
    assert inventory._safe_out(repo, tmp_path / "plan.md") == (tmp_path / "plan.md").resolve()


def test_script_imports_on_python39_syntax():
    src = (PLUGIN / "scripts" / "inventory.py").read_text()
    assert "from __future__ import annotations" in src.split('"""')[2]


def test_plugin_is_wired_into_marketplace():
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    entry = next(p for p in market["plugins"] if p["name"] == "adoption-planner")
    assert (ROOT / entry["source"]).is_dir()
    manifest = json.loads((PLUGIN / "plugin.json").read_text())
    assert manifest["install"]["plugin"] == f"adoption-planner@{market['name']}"
    assert (PLUGIN / ".claude-plugin" / "plugin.json").is_file()
    assert (PLUGIN / "skills" / "adoption-planner" / "SKILL.md").is_file()
    assert (PLUGIN / "agents" / "adoption-planner.md").is_file()


H = "| Capability | Evidence in repo | Catalog service | Status | Seam |"
CAT = [{"capability": "email", "service": "mail-service", "status": "staging"}]


def _raw(tmp_path, body):
    p = tmp_path / "r.md"
    p.write_text("## Capability map\n" + body)
    return p


def test_check_rejects_non_generated_table_shapes(tmp_path):
    ok = "| email | a | mail-service | staging | y |"
    assert inventory.check(_raw(tmp_path, f"{H}\n|---|---|---|---|---|\n{ok}\n"), CAT) == []
    assert inventory.check(_raw(tmp_path, f"{H}\n|:|---|---|---|---|\n{ok}\n"), CAT)
    assert inventory.check(_raw(tmp_path, f"{H}\n\n|---|---|---|---|---|\n{ok}\n"), CAT)
    assert inventory.check(_raw(tmp_path, f"    {H}\n    |---|---|---|---|---|\n    {ok}\n"), CAT)
    pipeless = "email | a | invented | live | y"
    assert inventory.check(_raw(tmp_path, f"{H}\n|---|---|---|---|---|\n{pipeless}\n"), CAT)


def test_capability_map_escapes_pipes_and_newlines(tmp_path):
    rows = [{"capability": "email", "evidence": ["a\nb.py"], "service": "Mail | Relay", "status": "staging"}]
    cat = [{"capability": "email", "service": "Mail | Relay", "status": "staging"}]
    text = inventory._esc("Mail | Relay")
    assert text == "Mail \\| Relay" and "\n" not in inventory._esc("a\nb")


def test_check_rejects_fence_and_indented_delimiter_in_map(tmp_path):
    ok = "| email | a | mail-service | staging | y |"
    assert inventory.check(_raw(tmp_path, f"{H}\n```\n```\n|---|---|---|---|---|\n{ok}\n"), CAT)
    assert inventory.check(_raw(tmp_path, f"{H}\n    |---|---|---|---|---|\n{ok}\n"), CAT)


def test_load_catalog_rejects_newline_in_service(tmp_path):
    c = tmp_path / "c.json"
    c.write_text('[{"capability": "email", "service": "Mail\\nRelay", "status": "staging"}]')
    with pytest.raises(SystemExit):
        inventory.load_catalog(str(c))




def test_generated_plan_with_comment_opener_passes_check(tmp_path):
    cat = [{"capability": "email", "service": "mail<!--relay", "status": "staging"}]
    table = inventory.capability_map({"email": ["email<!--relay.txt"]}, cat)
    plan = tmp_path / "g.md"
    plan.write_text("## Capability map\n" + table + "\n")
    assert inventory.check(plan, cat) == []



def test_generated_plan_with_odd_directory_name_passes_check(tmp_path):
    repo = tmp_path / "my<!--app\u2028x"
    repo.mkdir()
    text = inventory.render_plan(repo, {"email": ["mail.txt"]}, CAT)
    plan = tmp_path / "o.md"
    plan.write_text(text)
    assert inventory.check(plan, CAT) == []


def test_check_reads_only_the_first_table_and_generated_plans_pass(tmp_path):
    # Scope: check lints the rows of the table under the first '## Capability map' line, not Markdown.
    ok = "| email | a | mail-service | staging | y |"
    assert inventory.check(_raw(tmp_path, f"{H}\n|---|---|---|---|---|\n{ok}\n\nfit notes\n"), CAT) == []
    for name in ("Capability Map", "my<!--app\u2028x"):
        repo = tmp_path / name
        repo.mkdir()
        (repo / "email capability map.md").write_text("x")
        plan = tmp_path / "g.md"
        plan.write_text(inventory.render_plan(repo, inventory.inventory(repo), CAT))
        assert inventory.check(plan, CAT) == []


def test_row_without_status_fails_and_nested_checkouts_are_not_inventoried(tmp_path):
    assert inventory.check(_raw(tmp_path, f"{H}\n|---|---|---|---|---|\n| email | a | mail-service |  | y |\n")) 
    (tmp_path / "repo" / "wt").mkdir(parents=True)
    (tmp_path / "repo" / "wt" / ".git").write_text("gitdir: elsewhere")
    (tmp_path / "repo" / "wt" / "package.json").write_text('{"dependencies": {"stripe": "1"}}')
    assert inventory.inventory(tmp_path / "repo") == {}


def test_heading_without_rows_or_without_heading_fails(tmp_path):
    assert inventory.check(_raw(tmp_path, f"{H}\n|---|---|---|---|---|\n"), CAT)
    assert inventory.check(_raw(tmp_path, ""), CAT)
    none = tmp_path / "n.md"
    none.write_text(f"{H}\n|---|---|---|---|---|\n| email | a | mail-service | staging | y |\n")
    assert inventory.check(none, CAT)


def test_worktree_pointer_and_lookalike_names_are_not_evidence(tmp_path):
    repo = tmp_path / "my-app"
    repo.mkdir()
    (repo / "README.md").write_text("hi")
    (repo / ".git").write_text("gitdir: /work/openai-tools/.git/worktrees/sandbox\n")
    (repo / "AUTHORS.md").write_text("people")
    (repo / "AGENTS.md").write_text("notes")
    assert inventory.inventory(repo) == {}
    (repo / "src").mkdir()
    (repo / "src" / "auth.ts").write_text("x")
    assert list(inventory.inventory(repo)) == ["auth"]


def test_unencodable_catalog_is_rejected_and_out_is_never_left_empty(tmp_path):
    cat = tmp_path / "cat.json"
    cat.write_text(json.dumps([{"capability": "email", "service": "mail\ud800", "status": "live"}]))
    repo = _tiny_repo(tmp_path)
    out = tmp_path / "plan.md"
    with pytest.raises(SystemExit):
        inventory.main([str(repo), "--catalog", str(cat), "--out", str(out)])
    assert not out.exists()


def test_round12_rows_out_paths_catalog_shape_and_signals(tmp_path):
    def errs(row):
        p = tmp_path / "p.md"
        p.write_text("## Capability map\n\n" + H + "\n|---|---|---|---|---|\n" + row + "\n")
        return inventory.check(p)

    assert errs("| email | a | gap | live | y |")  # gap in one field only
    assert errs("| email | a | gap | gap | y ||")  # extra empty cell
    assert not errs("| email | a | gap | gap | y |")

    repo = _tiny_repo(tmp_path)
    (tmp_path / "plan.md").symlink_to(tmp_path / "missing.md")
    with pytest.raises(SystemExit):
        inventory.main([str(repo), "--out", str(tmp_path / "plan.md")])
    assert not (tmp_path / "missing.md").exists()

    for bad in ("{}", "null"):
        cat = tmp_path / "c.json"
        cat.write_text(bad)
        with pytest.raises(SystemExit):
            inventory.load_catalog(str(cat))

    r2 = tmp_path / "r2"
    (r2 / "docs" / "immigration").mkdir(parents=True)
    (r2 / "docs" / "immigration" / "overview.md").write_text("x")
    (r2 / "src" / "agents").mkdir(parents=True)
    (r2 / "src" / "agents" / "researcher.py").write_text("x")
    assert list(inventory.inventory(r2)) == ["ai-agent"]


def test_catalog_with_a_lone_gap_is_rejected_so_generated_plans_always_pass_check(tmp_path):
    for entry in (
        {"capability": "auth", "service": "auth-service", "status": "gap"},
        {"capability": "payments", "service": "gap", "status": "planned"},
    ):
        cat = tmp_path / "cat.json"
        cat.write_text(json.dumps([entry]))
        with pytest.raises(SystemExit, match="gap must be in both"):
            inventory.load_catalog(str(cat))
    cat.write_text(json.dumps([{"capability": "auth", "service": "gap", "status": "gap"}]))
    assert inventory.load_catalog(str(cat))


def test_reserved_catalog_name_and_missing_out_parent_exit_cleanly(tmp_path):
    cat = tmp_path / "cat.json"
    cat.write_text(json.dumps([{"capability": "none detected", "service": "svc", "status": "live"}]))
    with pytest.raises(SystemExit, match="reserved"):
        inventory.load_catalog(str(cat))
    repo = _tiny_repo(tmp_path)
    with pytest.raises(SystemExit, match="cannot be created"):
        inventory.main([str(repo), "--out", str(tmp_path / "no-such-dir" / "plan.md")])
