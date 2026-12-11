"""Tests for cross-org conflict detection."""

import pytest

from aec.lib.org_config.conflicts import detect_conflicts
from aec.lib.org_config.schema import ItemPolicy, OrgConfig, Stance


def _cfg(org_id, *, items=None, default_sources=None, preferences=None, install_mode=None):
    return OrgConfig(
        schema_version="1.0",
        org_id=org_id,
        org_name=org_id.title(),
        config_version="1.0.0",
        description=None,
        trust_mode="unsigned",
        default_sources=default_sources or {},
        custom_sources=[],
        items=items or {"skills": {}, "rules": {}, "agents": {}, "mcps": {}},
        install_preferences=preferences or {},
        install_prompts={},
        install_agents_enabled=[],
        install_agents_disabled=[],
        install_mode=install_mode,
    )


def _skill(name, stance, source="aec.default.skills", version=None):
    return {"skills": {name: ItemPolicy(source=source, stance=Stance(stance), version=version)}}


def test_no_conflicts_when_single_org():
    a = _cfg("acme", items=_skill("foo", "required"))
    assert detect_conflicts([a]) == []


def test_stance_conflict_required_vs_blocked():
    a = _cfg("acme", items=_skill("foo", "required"))
    b = _cfg("globex", items=_skill("foo", "blocked"))
    conflicts = detect_conflicts([a, b])
    kinds = [c.kind for c in conflicts]
    assert "stance" in kinds
    stance = next(c for c in conflicts if c.kind == "stance")
    assert stance.subject == "skills/foo"
    assert {p.org_id: p.value for p in stance.participants} == {
        "acme": "required",
        "globex": "blocked",
    }


def test_no_stance_conflict_when_both_install():
    a = _cfg("acme", items=_skill("foo", "required"))
    b = _cfg("globex", items=_skill("foo", "recommended"))
    assert [c for c in detect_conflicts([a, b]) if c.kind == "stance"] == []


def test_silent_stance_is_not_a_conflict():
    a = _cfg("acme", items=_skill("foo", "blocked"))
    b = _cfg("globex", items=_skill("foo", "silent"))
    assert [c for c in detect_conflicts([a, b]) if c.kind == "stance"] == []


def test_version_conflict_on_differing_pins():
    a = _cfg("acme", items=_skill("foo", "required", version=">=2.0.0"))
    b = _cfg("globex", items=_skill("foo", "pinned", version="1.0.0"))
    versions = [c for c in detect_conflicts([a, b]) if c.kind == "version"]
    assert len(versions) == 1
    assert versions[0].subject == "skills/foo"


def test_no_version_conflict_when_pins_match():
    a = _cfg("acme", items=_skill("foo", "required", version=">=2.0.0"))
    b = _cfg("globex", items=_skill("foo", "required", version=">=2.0.0"))
    assert [c for c in detect_conflicts([a, b]) if c.kind == "version"] == []


def test_stance_conflict_on_the_same_default_source():
    a = _cfg("acme", items=_skill("foo", "required", source="aec.default.skills"))
    b = _cfg("globex", items=_skill("foo", "blocked", source="aec.default.skills"))
    assert any(c.kind == "stance" for c in detect_conflicts([a, b]))


def _rule(name, stance, source, version=None):
    return {"rules": {name: ItemPolicy(source=source, stance=Stance(stance), version=version)}}


def test_same_name_from_different_custom_sources_is_a_source_conflict():
    a = _cfg("acme", items=_rule("foo", "required", "acme-catalog"))
    b = _cfg("globex", items=_rule("foo", "required", "globex-catalog"))
    (conflict,) = detect_conflicts([a, b])
    assert (conflict.kind, conflict.subject) == ("source", "rules/foo")
    assert {p.org_id: p.value for p in conflict.participants} == {
        "acme": "acme/acme-catalog",
        "globex": "globex/globex-catalog",
    }


def test_custom_source_ids_are_scoped_to_their_org():
    # Both orgs call their source "team-rules"; they are still two different sources.
    a = _cfg("acme", items=_rule("foo", "required", "team-rules"))
    b = _cfg("globex", items=_rule("foo", "recommended", "team-rules"))
    (conflict,) = detect_conflicts([a, b])
    assert conflict.kind == "source"


def test_default_source_versus_custom_source_is_a_source_conflict():
    a = _cfg("acme", items=_rule("foo", "required", "aec.default.rules"))
    b = _cfg("globex", items=_rule("foo", "required", "globex-catalog"))
    assert [c.kind for c in detect_conflicts([a, b])] == ["source"]


def test_same_default_source_is_not_a_source_conflict():
    a = _cfg("acme", items=_rule("foo", "required", "aec.default.rules"))
    b = _cfg("globex", items=_rule("foo", "required", "aec.default.rules"))
    assert detect_conflicts([a, b]) == []


def test_a_block_conflicts_with_a_requirement_from_any_source():
    a = _cfg("acme", items=_rule("foo", "blocked", "aec.default.rules"))
    b = _cfg("globex", items=_rule("foo", "required", "globex-catalog"))
    assert [c.kind for c in detect_conflicts([a, b])] == ["stance"]


def test_a_silent_org_does_not_make_a_source_conflict():
    a = _cfg("acme", items=_rule("foo", "silent", "acme-catalog"))
    b = _cfg("globex", items=_rule("foo", "required", "globex-catalog"))
    assert detect_conflicts([a, b]) == []


def test_versions_of_different_sources_are_not_compared():
    a = _cfg("acme", items=_rule("foo", "required", "acme-catalog", version="1.0.0"))
    b = _cfg("globex", items=_rule("foo", "required", "globex-catalog", version="2.0.0"))
    assert [c.kind for c in detect_conflicts([a, b])] == ["source"]


def test_a_blocker_with_installers_on_two_sources_is_one_conflict_naming_every_org():
    a = _cfg("acme", items=_rule("foo", "required", "acme-catalog"))
    b = _cfg("globex", items=_rule("foo", "blocked", "aec.default.rules"))
    c = _cfg("initech", items=_rule("foo", "required", "initech-catalog"))
    (conflict,) = detect_conflicts([a, b, c])
    assert conflict.kind == "stance"
    assert {p.org_id for p in conflict.participants} == {"acme", "globex", "initech"}


def test_a_third_org_on_another_source_is_one_conflict_naming_every_org():
    # The version difference between acme and globex is settled by whichever org is honored.
    a = _cfg("acme", items=_rule("foo", "required", "aec.default.rules", version="1.0.0"))
    b = _cfg("globex", items=_rule("foo", "pinned", "aec.default.rules", version="2.0.0"))
    c = _cfg("initech", items=_rule("foo", "required", "initech-catalog"))
    (conflict,) = detect_conflicts([a, b, c])
    assert conflict.kind == "source"
    assert {p.org_id for p in conflict.participants} == {"acme", "globex", "initech"}


def test_an_item_never_has_more_than_one_conflict():
    scenarios = [
        [("acme", "required", "acme-catalog", "1.0.0"), ("globex", "blocked", "aec.default.rules", None),
         ("initech", "required", "initech-catalog", "2.0.0")],
        [("acme", "required", "aec.default.rules", "1.0.0"), ("globex", "pinned", "aec.default.rules", "2.0.0"),
         ("initech", "required", "initech-catalog", None)],
        [("acme", "required", "aec.default.rules", "1.0.0"), ("globex", "pinned", "aec.default.rules", "2.0.0")],
    ]
    for scenario in scenarios:
        configs = [_cfg(oid, items=_rule("foo", st, src, version=v)) for oid, st, src, v in scenario]
        subjects = [c.subject for c in detect_conflicts(configs)]
        assert subjects == ["rules/foo"], scenario


def test_source_replacement_conflict():
    a = _cfg("acme", default_sources={"skills": "keep"})
    b = _cfg("globex", default_sources={"skills": "replace"})
    conflicts = [c for c in detect_conflicts([a, b]) if c.kind == "source_replacement"]
    assert len(conflicts) == 1
    assert conflicts[0].subject == "sources.default.skills"


def test_preference_conflict():
    a = _cfg("acme", preferences={"projects_dir": "~/work/acme"})
    b = _cfg("globex", preferences={"projects_dir": "~/code"})
    conflicts = [c for c in detect_conflicts([a, b]) if c.kind == "preference"]
    assert len(conflicts) == 1
    assert conflicts[0].subject == "preference.projects_dir"


def test_no_preference_conflict_when_values_match():
    a = _cfg("acme", preferences={"projects_dir": "~/work"})
    b = _cfg("globex", preferences={"projects_dir": "~/work"})
    assert [c for c in detect_conflicts([a, b]) if c.kind == "preference"] == []


def test_install_mode_conflict():
    a = _cfg("acme", install_mode="managed")
    b = _cfg("globex", install_mode="guided")
    conflicts = [c for c in detect_conflicts([a, b]) if c.kind == "install_mode"]
    assert len(conflicts) == 1
    assert conflicts[0].subject == "install.mode"


def test_conflict_id_is_stable_and_order_independent():
    a = _cfg("acme", items=_skill("foo", "required"))
    b = _cfg("globex", items=_skill("foo", "blocked"))
    id1 = detect_conflicts([a, b])[0].conflict_id
    id2 = detect_conflicts([b, a])[0].conflict_id
    assert id1 == id2
    assert id1.startswith("conf-")


@pytest.mark.xfail(
    strict=True,
    reason="plans/2026-12-11-org-precedence-version-cap.md: an unversioned installer is dropped from the version comparison",
)
def test_unversioned_installer_conflicts_with_ranged_installer():
    a = _cfg("acme", items=_skill("foo", "required"))
    b = _cfg("globex", items=_skill("foo", "required", version=">=1.6.5, <1.7.0"))
    versions = [c for c in detect_conflicts([a, b]) if c.kind == "version"]
    assert len(versions) == 1
