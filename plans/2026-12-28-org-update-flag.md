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
2. **Applied revision and ownership.** The marker `<repo>/.aec/org-applied.json` is one file per checkout holding a
   map `org_id -> {applied_revision, applied_at}`, so a checkout covered by two orgs records both. An org is
   recorded for a checkout only when that org's policy was applied to it. `applied_revision` is a hash over the
   config bytes, the approved catalog commit, and every approved custom-source tip. Refresh today returns
   `unchanged` when only a commit moves while the YAML bytes and source tips match, and can miss a custom-source
   tip move; the build changes `_refresh_one` to compare the full revision and to stage any difference as the
   existing `pending.kind == "review"`, so a catalog-only move is still a staged review. The existing signed `install.mode: managed` branch is
   unchanged: it still promotes and applies automatically on any revision change, and its checkouts go stale
   only until that auto-apply finishes. Approval stays per org:
   approving Org A's review applies A's policy to A's recorded checkouts only; Org B's staged review is untouched.
   If some checkouts fail, the org's approved revision advances, the failed checkouts get no new marker and stay
   stale, and a retry targets only the stale ones.
3. **Stale predicate.** A checkout is stale when its recorded `applied_revision` differs from the org's current
   approved revision, or when the org has a pending change whose reason is "new revision awaiting approval".
   `pending` today also means fetch, trust and apply failures; the plan adds a pending reason so those failures
   are reported as errors, not as stale. Applying in one checkout updates the org's approved revision but not the
   other checkouts' markers, so untouched checkouts correctly show stale. Works without `.aec.json`; an older AEC
   ignores the file.
4. **Manual vs pushed.** The flag is for orgs a person updates by hand. `source_of_record` (`local`, `url`,
   `git`) cannot tell managed from manual. `install.mode` keeps its current meaning (apply prompting, refresh
   auto-apply) and is not the signal, since a user can self-enroll a signed config that says `managed`. The signal
   is a new org-state field `delivery` (`self` or `managed`) recording who delivered the enrollment. `aec org
   enroll` writes `self` unless the delivery channel passes the new `--delivery managed` option, which an IT
   script or MDM job adds to its enroll call. AEC has no system-managed org directory, so nothing infers
   `managed` from where the YAML sits. An existing install with no field is `self` and is flagged; an IT team
   re-runs its enroll once with `--delivery managed` (or `aec org enroll --delivery managed` on that org) to
   silence it. A `managed` org is never flagged and never asks the question. The build PR documents this one-time
   step for IT.
5. **Where it shows.** `aec org status` lists stale checkouts. `aec org check` keeps its published contract (one
   PASS line per org, or FAIL lines with exit 14) for existing automation. Staleness appears there only with an
   opt-in `--stale` flag, which adds a STALE line per checkout; exit 14 happens when an existing failure or a stale
   checkout is present (a fetch failure with zero stale checkouts still exits 14); candidate discovery
   only with `--discover`, whose output never changes the exit code. A cheap SessionStart check prints
   one line ("org my-org is 1 version behind here; run aec org apply") from local state only (no network);
   `aec update` does the re-fetch.
6. **Apply asks the scope.** In an interactive `aec org apply` for a stale org: "Just this repo or all repos this
   aec org is installed to?" `--repo-only` / `--all-repos` answer it unattended; with neither and no tty, apply the
   current repo only and say so. The question and the approval are per org: with several orgs pending, apply asks
   about each in turn, and `--org <id>` (repeatable) limits the run to the named orgs. Unattended, an org with a
   staged review is applied only when named with `--org`. A run that names no org while one is staged lists the
   pending orgs, applies nothing and exits 14.
   "All repos" means recorded checkouts only. The durable list is a per-machine index, `org-checkouts.json` in the
   org state directory, mapping `org_id` to checkout paths; apply adds a path there in the same step that writes
   the checkout's marker, so a clone outside any discovery root is found from any other clone on that machine.
   The marker stays the source of truth for a checkout's applied revision; the index only says where to look. A
   recorded path that no longer exists is skipped, reported, and dropped from the index. A lost index falls back to
   the current repo only and says so.
7. **Discovery is read-only and separate.** `aec org check` can list git repos under project roots the user names
   (default: the parent folder of the current repo) that have no `.aec.json` and no marker, by calling the
   scanner helper behind `aec setup --all --dry-run` directly for the requested roots (not the CLI command, which
   runs startup processing and can write a version cache). Coverage is the immediate children of each named root
   that have a `.git` directory, plus the linked worktrees each found repo lists (`git worktree list`, passed to the
   repo's `git_dirs()` helper), including ones under `.worktrees/`. They are reported as "candidates, org membership unknown": neither stale nor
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
SessionStart line reads local state and makes no network call; a catalog-only commit move and a custom-source tip
move each stage a review; two orgs recorded in different checkouts apply only to their own; a partial apply leaves
failed checkouts stale and a retry targets only them; `org check` output and exit code are unchanged without
`--stale` and `--discover`; a managed-delivery org is never flagged, and a self-enrolled org whose YAML says `install.mode: managed` is still
flagged; `--stale` exits 14 for a fetch failure with zero stale checkouts and for stale checkouts with no failure;
discovery counts a linked worktree under `.worktrees/`.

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

## Known limit

Switching to managed delivery, or removing an org, finds markers through the list of applied repos, tracked repos
and the current repo. If the list is lost, any other applied repo keeps a stale marker, which is read again if the
org returns to self delivery.
