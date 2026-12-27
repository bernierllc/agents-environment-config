---
status: proposed
owner: agents-environment-config maintainers
---

# Railway backup guard: stop parsing Bash, verify backups by a record the backup script writes

## Root cause

`railway-backup-guard` (claude-skills PR 250) tries to decide from Bash text and from backup file contents whether a
Railway delete is safe. Four Codex rounds on PR 250 each found new P1s of the same kind, and each fix opened the next gap:

1. Round 2: staged deletes, volume keyed by service name, corrupt archive.
2. Round 3: gzip CRC, omitted `staged`, GraphQL environment patch, volume format.
3. Round 4 (head a454d14): `railway api` runs the same mutation without matching the backboard regex; a schema-only
   `pg_dump -Fc` has a readable, non-empty table of contents and zero rows; plain `.tar` is listed as valid and always rejected.

Cause: the guard recognizes dangerous requests by pattern (a deny list over free-form shell and GraphQL) and judges
backups by inspecting file formats. Both are open-ended; neither can be made complete by adding cases.

## Correct fix

1. **Allow list, not deny list, for Bash.** From Bash, permit only `railway` subcommands on a short read-only list and
   `railway api` with inline query text that contains no `mutation` (no file or stdin input). Everything else that reaches
   Railway from Bash (`railway api` with a file, stdin or mutation, direct backboard calls) is blocked with a message
   naming the MCP route. Deletes go through the Railway MCP tools only, which the guard checks structurally
   (tool name and `staged: false`), not by text.
2. **Backups verified by a record, not by file inspection.** A small backup script (`railway-backup.py`, in the skill)
   writes `<backup>.json` next to each backup: kind (postgres, redis, bucket, generic), source ids, row or object counts
   taken at dump time, byte size, sha256, created time. The guard checks the record, the sha256 against the file, and
   that data-bearing kinds have a non-zero count. Empty sources record `empty: true` with the count query that proved it.
   Hand-made backups are not accepted by the guard until a record exists. This removes the schema-only, plain-tar and
   CRC cases together because the script is the one place that knows what it dumped.
3. Known limit to settle in the same change: an unscoped bucket delete needs a record per environment (P2 from round 3).

## Affected surfaces

- `railway-backup-guard/scripts/railway-backup-guard.py` (replace `check_bash` deny regexes and `verify_file`).
- New `railway-backup-guard/scripts/railway-backup.py` plus tests (real files, `--selftest`).
- `SKILL.md`, `hooks.json`, `README.md` line 56, `skills-manifest.json` (regenerate), version bump.
- The installed hook in `~/.claude/hooks/` (Matt's by ASK with the diff; not installed by this plan).
- Platform Ops: the ask#513 teardown of `eea-scratch-hello` stays blocked on the member-token refusal (ask#220 admin
  login route); this plan only removes the false block.

## Interim for PR 250

PR 250 stays open, not merged: it carries two known P1s (`railway api` mutations, schema-only dump). Its content is
still an improvement on the installed hook (reads through `railway api`, no token in the hook), so it is the base for
slice 1 below. It is not a gate to hand to Matt in this state.

## Slices and dates

1. Bash allow list (item 1) plus the plain `.tar` suffix fix, on PR 250: effort 1.5 h, then one Codex round.
2. Backup script and record check (item 2): effort 3 h, one more round.
3. Install runbook (due 17:45Z regardless of merge) and the hook install ASK to Matt with the diff after merge.

Dates are posted on the ACK log with the four-line rule.
