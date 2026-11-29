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


def test_preserved_name_with_quotes_survives_repeated_generation(tmp_path):
    """Every preserved scalar is re-serialised, not only the description."""
    source = tmp_path / "agent.md"
    source.write_text("---\nname: demo\n---\n\nBody.\n", encoding="utf-8")
    target = tmp_path / "demo.md"
    name = 'say "hi"'
    target.write_text(
        f'---\nname: {json.dumps(name)}\ndescription: "d"\ntags: ["agent"]\n---\n\nOld.\n',
        encoding="utf-8",
    )

    for _ in range(3):
        assert sync.generate_cursor_command(source, target, "agent")

    parsed, _ = sync.parse_frontmatter(target.read_text(encoding="utf-8"))
    assert parsed["name"] == name


def test_empty_source_description_propagates_to_existing_mirror(tmp_path):
    source = tmp_path / "SKILL.md"
    source.write_text('---\nname: demo\ndescription: ""\n---\n\nBody.\n', encoding="utf-8")
    target = tmp_path / "demo.md"
    target.write_text(
        '---\nname: "demo"\ndescription: "stale"\ntags: ["skill"]\n---\n\nOld.\n',
        encoding="utf-8",
    )

    assert sync.generate_cursor_command(source, target, "skill")

    parsed, _ = sync.parse_frontmatter(target.read_text(encoding="utf-8"))
    assert parsed["description"] == ""


def test_legacy_quoted_list_tags_are_repaired_to_a_list(tmp_path):
    """Older runs wrote `tags: "["skill"]"` (a string); it must come back as a list."""
    source = tmp_path / "SKILL.md"
    source.write_text("---\nname: demo\ndescription: d\n---\n\nBody.\n", encoding="utf-8")
    target = tmp_path / "demo.md"
    target.write_text(
        '---\nname: "demo"\ndescription: "d"\ntags: "["skill", "demo"]"\n---\n\nOld.\n',
        encoding="utf-8",
    )

    for _ in range(2):
        assert sync.generate_cursor_command(source, target, "skill")

    parsed, _ = sync.parse_frontmatter(target.read_text(encoding="utf-8"))
    assert parsed["tags"] == ["skill", "demo"]
    assert 'tags: ["skill", "demo"]' in target.read_text(encoding="utf-8")


def test_bracketed_scalars_are_not_reinterpreted_as_lists():
    """Only the `tags` field is repaired to a list; other bracketed scalars stay strings."""
    for desc in ('"[demo]"', "'[demo]'", '"[WIP] fix "x" [done]"', '"[a]"x"[b]"'):
        fm, _ = sync.parse_frontmatter(f"---\ndescription: {desc}\n---\n")
        assert isinstance(fm["description"], str), desc
    fm, _ = sync.parse_frontmatter('---\ntags: "["a", "b"]"\n---\n')
    assert fm["tags"] == ["a", "b"]
