"""generate_frontmatter must emit YAML-safe quoted scalars (agents-environment-config#113)."""

import importlib.util
import json
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "sync_agents_skills",
    Path(__file__).resolve().parent.parent / "scripts" / "sync-agents-skills.py",
)
sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync)


def test_description_with_quotes_round_trips():
    desc = 'rejected with "commit-msg: subject must be" \\ and café'
    lines = sync.generate_frontmatter("x", desc, ["skill"]).splitlines()
    # A JSON string literal is a valid YAML double-quoted scalar.
    assert json.loads(lines[1].removeprefix("name: ")) == "x"
    assert json.loads(lines[2].removeprefix("description: ")) == desc


def test_existing_mirror_description_is_refreshed_from_source(tmp_path):
    """A revendored skill must not keep stale description text in its mirror."""
    source = tmp_path / "SKILL.md"
    source.write_text(
        '---\nname: demo\ndescription: Use when installing on a repo, say "hi" twice\n---\n\nBody.\n',
        encoding="utf-8",
    )
    target = tmp_path / "demo.md"
    target.write_text(
        '---\nname: "demo"\ndescription: "Use when installing on nevar* repos"\n'
        'tags: ["skill"]\n---\n\nOld body.\n',
        encoding="utf-8",
    )

    assert sync.generate_cursor_command(source, target, "skill")

    text = target.read_text(encoding="utf-8")
    assert "nevar*" not in text
    frontmatter_lines = text.split("---")[1].strip().splitlines()
    assert json.loads(frontmatter_lines[1].removeprefix("description: ")) == (
        'Use when installing on a repo, say "hi" twice'
    )
    # name and tags are still preserved from the existing mirror.
    assert frontmatter_lines[0] == 'name: "demo"'
    assert frontmatter_lines[2] == 'tags: ["skill"]'
    assert "Body." in text and "Old body." not in text


def test_preserved_description_survives_repeated_generation(tmp_path):
    """No source description: the preserved one must not gain escapes per run."""
    source = tmp_path / "agent.md"
    source.write_text("---\nname: demo\n---\n\nBody.\n", encoding="utf-8")
    target = tmp_path / "demo.md"
    desc = 'say "hi" and \\ back, "quoted"'
    target.write_text(
        f"---\nname: \"demo\"\ndescription: {json.dumps(desc)}\ntags: [\"agent\"]\n---\n\nOld.\n",
        encoding="utf-8",
    )

    for _ in range(3):
        assert sync.generate_cursor_command(source, target, "agent")

    parsed, _ = sync.parse_frontmatter(target.read_text(encoding="utf-8"))
    assert parsed["description"] == desc
