# Hook timeouts: an explicit 5000 ms is indistinguishable from "no timeout set"

**Status:** planned. Scheduling pending.
**Priority:** not rated here; the PM agent assigns it. A hook author who writes `timeout_ms: 5000` gets the agent's own default (60 s) instead of 5 s, which is silent and low-impact.

**Incumbent (checked 2026-11-28):** `aec/lib/hooks/translator.py` (`_translate_generic`) already owns per-agent timeout rendering, and `aec/lib/hooks/schema.py` owns the default (`timeout_ms: int = 5000`, parsed with `int(data.get("timeout_ms", 5000))`). PR #203 fixed the unit (Gemini keeps milliseconds, Claude gets seconds). This plan covers the semantics the unit fix left alone; nothing else provides it.

## Problem

`_translate_generic` emits `timeout` only when `h.timeout_ms and h.timeout_ms != 5000`. The schema default is also 5000, so the translator cannot tell "the author wrote 5000" from "the author wrote nothing". Both omit the field, and the agent applies its own default (Claude 60 s, Gemini 60000 ms). The generated hook is never capped at the 5 s the author asked for.

Found by the Codex review of #203 (P2: "Gemini's 5000 ms timeout is still discarded").

## Root cause

One integer carries two meanings, "unset" and "5 seconds", and the schema default is a real value rather than an absence.

## Correct fix

Make absence explicit, then emit every explicit value:

1. `GenericHook.timeout_ms` becomes `Optional[int] = None`; the parser stops injecting 5000 (`data.get("timeout_ms")`).
2. The translator emits `timeout` whenever `timeout_ms is not None`: milliseconds for Gemini, `(ms + 999) // 1000` for Claude (round up so 1-999 ms does not become `0`, which Claude reads as no timeout); boundary tests at 1, 999, 1000 and 1001 ms.
3. Decide, with a test either way, what an unset hook gets: keep omitting (each agent's own default) or emit one AEC-wide default. Omitting is the current behavior and the recommended choice, so existing installed settings do not change.
4. Reject non-positive values in schema validation.

## Affected surfaces

Every reader and writer of `timeout_ms` (grep before writing code, per the contract-change rule):

- `aec/lib/hooks/schema.py` (field, parser) and `aec/lib/hooks/validator.py` (the non-positive check)
- `aec/lib/hooks/translator.py` (claude, gemini; cursor and git carry no timeout)
- `aec/lib/hooks/installer.py` and the drift/fingerprint code, which compare rendered entries: a hook whose author wrote 5000 renders differently after the fix, so installed settings go STALE once and repair on the next install
- hook files in this repo and in shipped skills that set `timeout_ms: 5000` explicitly (checked 2026-11-28: none do; shipped skills use 10000, 20000, 25000 and 60000, and the Playwright template's `timeout_ms` is a separate test-runner timeout)
- `tests/test_hooks_translator.py` (`TestHookTimeoutUnit`), `tests/test_catalog_hooks.py` (lines 24, 248) and `tests/test_install_cmd.py` (line 171) as writers, the schema tests, and the installer drift tests; add a regression test for installed legacy entry, STALE, repair, then retract
- docs that describe `timeout_ms` (default and units), including `docs/superpowers/specs/2026-04-21-aec-hook-management-design.md` (line 141 documents the current 5000 default)

## Sequencing

Independent of every other plan. Lands after #203.
