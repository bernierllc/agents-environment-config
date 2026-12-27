---
status: proposed
owner: agents-environment-config maintainers
---

# Railway backup guard: stop parsing Bash, verify backups by a record the backup script writes

## Root cause

`railway-backup-guard` tried to decide from Bash text and from backup file contents whether a Railway delete is safe.
Four review rounds on the original PR each found new P1s of the same kind, and each fix opened the next gap:

1. Round 2: staged deletes, volume keyed by service name, corrupt archive.
2. Round 3: gzip CRC, omitted `staged`, GraphQL environment patch, volume format.
3. Round 4: `railway api` runs the same mutation without matching the backboard regex; a schema-only
   `pg_dump -Fc` has a readable, non-empty table of contents and zero rows; plain `.tar` is listed as valid and always rejected.

Cause: the guard recognized dangerous requests by pattern (a deny list over free-form shell and GraphQL) and judged
backups by inspecting file formats. Both are open-ended; neither can be made complete by adding cases.

## Status: shipped in claude-skills 1.2.1

The redesign merged as claude-skills PR 250 (merge `93c8ac2`, guard 1.2.1). It already contains:

- The Bash allow list for `railway` subcommands, and MCP delete tools (`delete-service`, `delete-volume`,
  `delete-bucket`) checked structurally by tool name.
- The backup record check: a verified record under the backup root, written by the backup script, with the sha256 and
  a non-zero count for data-bearing kinds.

## Remaining work

1. **Read-only text that merely names the CLI is still blocked.** Probe on 1.2.1: `grep -rn railway <dir>`,
   `echo "we railway rm the old service"` and `gh issue comment --body-file <file> # railway delete` all exit 2, while
   `git push origin --delete <branch>` passes. The fix is a behaviour test with those as fixtures: read-only and
   text-only commands pass; fail closed only when a command runs the CLI with a delete verb. Effort about 3 hours,
   one review round of about 2 hours.
2. **Unscoped bucket delete needs a record per environment** (P2 from round 3), settled in the same change or its own.
3. **Install.** Wiring is manual (copy the script to the hooks directory; PreToolUse matcher `Bash|mcp__railway__.*`,
   onFailure block). Verify with `--selftest`, then a harmless delete against a non-existent project must be refused.
   Install is gated on the hook-experiment template (hypothesis, baseline, metric, log, timer, rollback, stop rule,
   owner) being logged first.

## Affected surfaces

- `railway-backup-guard/scripts/railway-backup-guard.py` (text-matching in `check_bash`).
- Tests with real command fixtures, `SKILL.md`, `README.md`, `skills-manifest.json` (regenerate), version bump.
- The installed hook in the user's hooks directory (not installed by this plan).
