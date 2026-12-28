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
and in `aec org check`; the missing piece is evidence of which org revision each checkout actually applied.

## Incumbents checked

- `aec org check` (PR #291, on `staging`) already reads recorded org state and reports PASS/FAIL. The flag reuses
  its status reader instead of adding a second one.
- `aec update` already re-fetches enrolled orgs (`refresh_remote_orgs`) and stages a changed config as `pending`.
- `aec setup --all --dry-run` already discovers git repos without writing. Discovery reuses it; no second scanner.
- Nothing records which checkouts an org was applied to. That is the one new piece of state.

## Design

1. **What "apply" changes, per scope.** `aec org apply` today applies the combined policy of all enrolled orgs at
   global scope. The plan splits its effects: global effects (user-level skills, rules, hooks) run once per
   machine; checkout effects (repo files an org installs, the repo marker) run once per recorded checkout. The
   marker is written for a checkout only after that checkout's effects succeeded; a failed checkout is reported
   and gets no marker. "All repos" runs on each machine independently; it never reaches another machine.
2. **Applied revision.** The marker `<repo>/.aec/org-applied.json` records `org_id`, an `applied_revision` and
   `applied_at`. `applied_revision` is the config hash plus, for a git-sourced org, the approved catalog commit, so a
   catalog ref that moves while the YAML bytes stay the same still counts as a change.
3. **Stale predicate.** A checkout is stale when its recorded `applied_revision` differs from the org's current
   approved revision, or when the org has a pending change whose reason is "new revision awaiting approval".
   `pending` today also means fetch, trust and apply failures; the plan adds a pending reason so those failures
   are reported as errors, not as stale. Applying in one checkout updates the org's approved revision but not the
   other checkouts' markers, so untouched checkouts correctly show stale. Works without `.aec.json`; an older AEC
   ignores the file.
4. **Manual vs pushed.** The flag is for orgs a person updates by hand. `source_of_record` (`local`, `url`,
   `git`) cannot tell managed from manual, so the plan reads the actual install mode: an org installed through a
   managed channel (MDM or IT) is never flagged and never asks the question. The mode is added to org state at
   enroll or apply, with "unknown" treated as manual and flagged.
5. **Where it shows.** `aec org status` and `aec org check` list stale checkouts; a cheap SessionStart check prints
   one line ("org my-org is 1 version behind here; run aec org apply") from local state only (no network);
   `aec update` does the re-fetch.
6. **Apply asks the scope.** In an interactive `aec org apply` for a stale org: "Just this repo or all repos this
   aec org is installed to?" `--repo-only` / `--all-repos` answer it unattended; with neither and no tty, apply the
   current repo only and say so. "All repos" means recorded checkouts only. A recorded checkout that no longer
   exists is skipped and reported.
7. **Discovery is read-only and separate.** `aec org check` can list git repos under project roots the user names
   (default: the parent folder of the current repo) that have no `.aec.json` and no marker, using the `aec setup
   --all --dry-run` scanner. They are reported as "candidates, org membership unknown": neither stale nor
   unapplied, because a legacy checkout and an unrelated sibling look the same. `--all-repos` never modifies a
   candidate. A user adds a candidate only by naming it explicitly in a later `aec org apply`.
8. **Hook install on apply.** Apply installs or refreshes the SessionStart check for the user through the
   existing hook installer.
9. **Version boundaries.** `aec org check` is already on `staging`, so a promotion can ship it before the flag.
   Three states: AEC without `org check`, AEC with `org check` only, AEC with the flag. A machine gets the newer AEC
   the way AEC tells it to (pull the AEC checkout and reinstall; the version-check notice prints the exact
   command), not through `aec upgrade`, which upgrades installed items. After upgrading, a checkout that has no
   marker reports "no recorded check"; the first successful apply there writes its marker.
10. **First adopter.** Use an org already enrolled on two machines (for example `my-org`). Ship a config change to
    its catalog repo. Prove on each machine: the stale flag appears in a second clone, the scope question is asked,
    "all repos" updates every recorded clone on that machine, a managed org shows no flag, and a candidate clone is
    listed but left untouched.

## Tests (behaviour, real files)

Stale detection from revision difference, including a catalog commit that moves with unchanged YAML bytes; the
sequence apply, upstream change, refresh (config staged as pending, enrolled revision unchanged), local status
check reports every applied checkout stale before anyone approves the change; a fetch failure is reported as an
error, not stale; applying in one checkout leaves the others stale; a failed checkout gets no marker; first check on
an org with no marker reports "no recorded check"; discovery lists candidates and writes nothing; `--all-repos`
touches only recorded checkouts; managed org never flagged; no tty and no flag falls back to the current repo;
SessionStart line reads local state and makes no network call.

## Dates

Plan file: 2026-12-28 12:00Z (this file). Build:

- Effort: about 16 hours (marker and revision 3 h, per-scope apply split 4 h, pending reasons and install mode 2 h,
  scope question 2 h, SessionStart line and hook 1 h, tests 4 h).
- Wait: review rounds and CI, about 8 hours, named separately from effort. The remaining time in the open-to-merge
  window is queue behind earlier maintainer work.
- Blocker for an earlier date: the maintainer queue ahead of this build (PR #291, the former blocker, is merged).
- Dates: build PR open 2026-12-29 18:00Z, merged 2026-12-30 12:00Z. Earliest if the queue clears: PR open
  2026-12-29 12:00Z, merged 2026-12-29 22:00Z.

## Owner

agents-environment-config maintainers. Roadmap entry in `plans/ROADMAP.md`.
