---
status: proposed
owner: agents-environment-config maintainers
---

# Org update flag: tell a repo its applied org config is out of date

Work slug: `work:aec-org-update-flag`. Ask: an AEC org that a person updates by hand (not pushed by an MDM
system or an IT department) needs a built-in flag that says "the org config applied here is behind", so the
update can be pulled. When the update is applied, AEC asks "Just this repo or all repos this aec org is
installed to?". First adopter: the shared org catalog repo (`my-org-catalog` in examples).

## Interpretation (one line)

A status flag plus a scope question on apply, not a new sync service: the data already exists in org state
(`last_applied_config_hash`, `pending`) and in `aec org check`.

## Incumbents checked

- `aec org check` (PR #291) already reads recorded org state and reports PASS/FAIL. The flag reuses its status
  reader instead of adding a second one.
- `aec update` already re-fetches enrolled orgs (`refresh_remote_orgs`) and stages a changed config as `pending`.
  A pending change IS "out of date, not yet applied"; the flag surfaces it where a person will see it.
- Nothing records which repos an org was applied to. That is the one new piece of state.

## Design

1. **Where the flag lives.**
   - Per org: org state gains no new field; "stale" = `pending` is set, or the enrolled config hash differs from
     `last_applied_config_hash`.
   - Per repo: apply writes `<repo>/.aec/org-applied.json` with `org_id`, the applied `config_hash` and
     `applied_at`. A repo is stale when its recorded hash differs from the org's enrolled hash, or when the org has
     a pending change (a refresh stages the new config as `pending` and leaves the enrolled hash unchanged, so a
     hash comparison alone calls every repo current exactly when the update is announced). Works without
     `.aec.json` and on older AEC versions (an older AEC ignores the file).
   - Per machine: a list of repos an org was applied to, kept in the org's state directory, so "all repos" has a
     target list. A repo that no longer exists is skipped and reported.
2. **Where it shows.** `aec org status` and `aec org check` list stale repos; a cheap SessionStart check prints one
   line ("org my-org is 1 version behind here; run aec org apply") using local state only (no network); `aec update`
   does the re-fetch.
3. **Apply asks the scope.** In an interactive `aec org apply` for a stale org: "Just this repo or all repos this
   aec org is installed to?" `--repo-only` / `--all-repos` answer it unattended; with neither and no tty, apply
   the current repo only and say so.
4. **Manual vs pushed.** An org whose config is pushed by MDM or IT (managed source) is never flagged and never
   asks the question; the flag is for orgs a person updates by hand. The mode is already on the org's state
   (`source_of_record`).
5. **Hook install on apply.** Apply installs or refreshes the SessionStart check for the repo and the user, as an
   ordinary AEC hook through the existing hook installer.
6. **Older AEC versions.** `aec org check` and the flag ship in one release. A machine on an older AEC gets both
   through `aec upgrade`; until then it has neither. The first check on a newer AEC reports "no recorded check" for
   an org applied before the marker existed, not stale. The release notes carry the exact version number.
7. **Clones that never had the org applied.** `aec org check` gets a read-only discovery pass over project roots
   the user names (default: the parent folder of the current repo). It lists git repos with no `.aec.json` and no
   org marker as "unapplied", separate from "stale". "All repos" means the recorded applied repos plus any
   unapplied ones the user confirms with one prompt. Discovery never writes.
8. **First adopter.** Use an org that is already enrolled on two machines (for example `my-org` on both). Ship a
   config change to its catalog repo and prove: the stale flag appears in a second clone, the scope question is
   asked, "all repos" updates every applied clone, and an MDM-style managed org shows no flag.

## Tests (behaviour, real files)

Stale detection from hash difference; the sequence apply, upstream change, refresh (config staged as pending, enrolled
hash unchanged), local status check reports every applied repo stale before anyone approves the change; first check on an org with no marker reports "no recorded check", not stale; discovery lists unapplied clones and writes nothing; apply writes the repo marker; "all repos" applies to every recorded repo and
skips a missing one with a report; managed org never flagged; no tty and no flag falls back to current repo;
SessionStart line reads local state and makes no network call.

## Dates

Plan file: 2026-12-28 12:00Z (this file). Build:

- Effort: about 13 hours (marker file and repo list 3 h, scope question 2 h, SessionStart line and hook 2 h, unapplied-clone discovery 3 h, tests 3 h).
- Wait: about 8 hours of review rounds, named separately from effort.
- Blocker for an earlier date: PR #291 (`aec org check`) merged as ff6069c4; that blocker is gone. What remains is the maintainer queue ahead of this build.
- Dates: build PR open 2026-12-29 18:00Z, merged 2026-12-30 12:00Z. Earliest if the queue clears: PR open 2026-12-29 12:00Z.

## Owner

agents-environment-config maintainers. Roadmap entry in `plans/ROADMAP.md`.
