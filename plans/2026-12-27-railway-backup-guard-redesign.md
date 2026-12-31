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
  a non-zero count for data-bearing kinds (a zero count is accepted only when the record proves the source was empty).
- An unscoped bucket delete requires a record for every environment.

Known limit, inherited from the upstream skill: the record attests to the source the backup script was given. It does
not establish that this source belongs to the target. A writer can certify an unrelated empty directory under a
populated bucket's ids, so a record is not proof that the target itself is empty.

Railway parity is pinned at `93c8ac2`. The Railway source's owner is the claude-skills repo, and the null-token fix is
already part of 1.2.1, so it is not scheduled again. Adopting that release in the shared classifier belongs to the R1
slice of `plans/2026-12-26-guard-false-positive-classification.md`.

## Remaining work

1. **Read-only text that merely names the CLI is still blocked.** Probe on 1.2.1: `grep -rn railway <dir>`,
   `echo "we railway rm the old service"` and `gh issue comment --body-file <file> # railway delete` all exit 2, while
   `git push origin --delete <branch>` passes. The fix keeps the shipped policy (non-allow-listed subcommands and
   `railway api` mutations stay blocked) and only exempts commands that do not run the CLI: it is a behaviour test with
   those probes as fixtures, plus a regression test that every shipped denial (non-allow-listed subcommand, API
   mutation, file or stdin API input, delete tools without a record) is still refused after the change. Read-only and
   text-only commands pass. Effort about 3 hours, one review round of about 2 hours. Single owner and path: command
   classification belongs to the shared reader in `plans/2026-12-26-guard-false-positive-classification.md`, with its
   policy-parity fixtures. This item delivers no standalone `check_bash` change; it contributes the probe fixtures and
   the shipped-denial regression test to that plan and ships after, or with, that plan's shared reader.
2. **Install.** Wiring is manual: copy the whole skill directory (the script and its companion `railway-backup.py`,
   which `--selftest` imports) to the hooks directory; PreToolUse matcher `Bash|mcp__railway__.*`, timeout 600 seconds,
   onFailure block, as in the upstream install settings. Verify with `--selftest` from that directory, then require a
   denial that names `railway-backup-guard` on both the Bash path and the MCP path (a refusal by the provider or by
   another guard does not count, since it would pass with the hook unwired). Also confirm the live hook entry points at
   the newly copied script path, and compare a checksum of the installed script and its companion with the release
   being installed (the script has no version output, and the release number changes with later fixes, so neither is
   hard-coded here), so an older copy cannot answer the probes. Assert the expected policy reason in each denial so a
   malformed-event denial does not pass.
   Installing a hook is the user's own decision, made with the logged baseline and rollback of their choice.

## Affected surfaces

- `railway-backup-guard/scripts/railway-backup-guard.py` (text-matching in `check_bash`).
- Tests with real command fixtures, `SKILL.md`, `README.md`, `skills-manifest.json` (regenerate), version bump.
- The installed hook in the user's hooks directory (not installed by this plan).
