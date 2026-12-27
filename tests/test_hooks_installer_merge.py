"""Tests for pure merge helpers in aec.lib.hooks.installer."""

from aec.lib.hooks.fingerprint import fingerprint_hook


class TestMergeClaudeEntries:
    def test_empty_config_adds_entry(self):
        from aec.lib.hooks.installer import _merge_entries
        entry = {"event_key": "PostToolUse",
                 "payload": {"matcher": "Edit|Write", "hooks": [{"command": "c"}]}}
        result = _merge_entries({}, [entry])
        assert result["hooks"]["PostToolUse"][0]["matcher"] == "Edit|Write"

    def test_idempotent_same_fingerprint(self):
        from aec.lib.hooks.installer import _merge_entries
        entry = {"event_key": "PostToolUse",
                 "payload": {"matcher": "Edit|Write", "hooks": [{"command": "c"}]}}
        once = _merge_entries({}, [entry])
        twice = _merge_entries(once, [entry])
        assert len(twice["hooks"]["PostToolUse"]) == 1

    def test_multiple_entries_all_added_when_first_matches(self):
        from aec.lib.hooks.installer import _merge_entries
        entry1 = {"event_key": "PostToolUse", "payload": {"matcher": "A", "hooks": []}}
        entry2 = {"event_key": "PostToolUse", "payload": {"matcher": "B", "hooks": []}}
        first = _merge_entries({}, [entry1])
        combined = _merge_entries(first, [entry1, entry2])
        assert len(combined["hooks"]["PostToolUse"]) == 2
        matchers = [h["matcher"] for h in combined["hooks"]["PostToolUse"]]
        assert "A" in matchers and "B" in matchers

    def test_different_event_keys_independent_arrays(self):
        from aec.lib.hooks.installer import _merge_entries
        e1 = {"event_key": "PostToolUse", "payload": {"matcher": "A"}}
        e2 = {"event_key": "PreToolUse", "payload": {"matcher": "B"}}
        result = _merge_entries({}, [e1, e2])
        assert "PostToolUse" in result["hooks"]
        assert "PreToolUse" in result["hooks"]


class TestMergeGeminiEntries:
    def test_adds_to_gemini_hooks(self):
        from aec.lib.hooks.installer import _merge_entries
        entry = {"event_key": "AfterTool",
                 "payload": {"matcher": "write_file", "hooks": [{"command": "c"}]}}
        result = _merge_entries({}, [entry])
        assert result["hooks"]["AfterTool"][0]["matcher"] == "write_file"


class TestMergeCursorEntries:
    def test_cursor_shape(self):
        from aec.lib.hooks.installer import _merge_entries
        entry = {"event_key": "afterFileEdit", "payload": {"command": "c"}}
        result = _merge_entries({}, [entry])
        assert result["hooks"]["afterFileEdit"][0]["command"] == "c"


class TestRemoveFromConfig:
    def test_remove_by_fingerprint_leaves_others(self):
        from aec.lib.hooks.installer import _remove_from_claude
        existing = {"hooks": {"PostToolUse": [
            {"matcher": "A"}, {"matcher": "B"},
        ]}}
        fp_a = fingerprint_hook({"matcher": "A"})
        result = _remove_from_claude(existing, "PostToolUse", fp_a)
        assert result["hooks"]["PostToolUse"] == [{"matcher": "B"}]

    def test_remove_empty_array_cleans_up_key(self):
        from aec.lib.hooks.installer import _remove_from_claude
        existing = {"hooks": {"PostToolUse": [{"matcher": "A"}]}}
        fp_a = fingerprint_hook({"matcher": "A"})
        result = _remove_from_claude(existing, "PostToolUse", fp_a)
        assert "PostToolUse" not in result.get("hooks", {})


class TestMergeReplacesChangedSettings:
    def test_same_command_new_timeout_replaces_not_duplicates(self):
        """A committed entry from an older item version (timeout 20) whose install
        record is absent here is replaced by the new one (timeout 45), not doubled."""
        from aec.lib.hooks.installer import _merge_entries
        old = {"hooks": [{"type": "command", "command": "guard", "timeout": 20}]}
        new = {"hooks": [{"type": "command", "command": "guard", "timeout": 45}]}
        other = {"hooks": [{"type": "command", "command": "repo-own", "timeout": 5}]}
        cfg = {"hooks": {"PreToolUse": [other, old]}}
        result = _merge_entries(cfg, [{"event_key": "PreToolUse", "payload": new}])
        assert result["hooks"]["PreToolUse"] == [other, new]

    def test_different_matcher_is_a_different_hook(self):
        from aec.lib.hooks.installer import _merge_entries
        a = {"matcher": "Bash", "hooks": [{"command": "guard"}]}
        b = {"matcher": "Edit", "hooks": [{"command": "guard"}]}
        result = _merge_entries({"hooks": {"PreToolUse": [a]}}, [{"event_key": "PreToolUse", "payload": b}])
        assert result["hooks"]["PreToolUse"] == [a, b]

    def test_existing_duplicates_collapse_even_when_one_matches_exactly(self):
        """A checkout already holding the old and the new entry (the pr-guard doubling)
        ends with the new one only when the item's hooks are installed again."""
        from aec.lib.hooks.installer import _merge_entries
        old = {"hooks": [{"type": "command", "command": "guard", "timeout": 20}]}
        new = {"hooks": [{"type": "command", "command": "guard", "timeout": 45}]}
        result = _merge_entries({"hooks": {"PreToolUse": [old, new]}}, [{"event_key": "PreToolUse", "payload": new}])
        assert result["hooks"]["PreToolUse"] == [new]
