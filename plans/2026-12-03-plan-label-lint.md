---
status: approved
owner: agents-environment-config maintainers
---

# Plan-label lint, installed by `aec install`

## Root cause

A repo's plan files are the only place that says which work is approved. A plan step counts as approved
unless the plan file labels it Future or Backlog. Nothing enforces that convention, so plans drift:

- Draft plans carry no label at all.
- Plans marked done still have open checkboxes.
- Plans sit outside the repo's ROADMAP, so no reader finds them.
- Plans are "labeled" with words that mean nothing to a reader or a tool ("Later", "Tier 3",
  "scheduling pending", "Ready to begin").
- Some plans put the label in a ROADMAP note or a tracker status instead of the plan file.

Several repos have a guard for their own plans. The most complete is a Node `check-plan-sync.mjs` that
validates frontmatter, the ROADMAP links and a tracker manifest; others are smaller validators, some run
from the repo's package checks. They work, but each:

- scans only the layout of its own repo (often only top-level `plans/*.md`);
- uses its own status set (typically `draft, active, blocked, done, archived`);
- is not installable anywhere else.

The remaining repos have no check. So each repo's plans drift until someone sweeps them by hand, then drift
again.

## Incumbent

- **`check-plan-sync.mjs` and the other per-repo validators.** The Node check's frontmatter reader and its ROADMAP-link walk are what this
  check generalizes. Its tracker-manifest, feature-map and phase rules are specific to that repo and stay
  there.
- **AEC's git hook installer** (`hooks.json` `git` overrides, `aec/lib/hooks/`) already writes delimited
  `pre-commit` blocks into a repo's active hooks directory. `git-conventions` uses it for `commit-msg`.
  No new AEC code is needed for the pre-commit half.
- **`review-gate`'s `install-workflow.py`** already vendors a skill's scripts and a CI workflow template
  into a repo. This plan reuses that pattern for the CI half: the repo commits the skill directory, and
  CI runs the committed copy.

What is new is one skill, `plan-labels`, in the skills catalog. AEC itself does not change; the
catalog entry is what makes it installable.

## The rules (one owner: this check)

The **scan roots** are `plans/` and `.plans/` (recursively, including `completed/`), `docs/**/plans/` and
`packages/*/plans/`. `.plans/` is the layout `aec install` recommends for its `plans_dir` setting. Anything under an `archive/` directory is out of scope.

Not every `*.md` there is a plan. Multi-file plan directories also hold specs, inventories and reference
documents (a `*-spec.md` beside its `*-plan.md`, a `database-schema.md`). A **plan file** is a `*.md` file
under a scan root that is none of these:

- `ROADMAP.md` or `README.md`;
- a file whose frontmatter has `kind: reference`;
- a file whose name ends in `-spec.md`, `-inventory.md` or `-notes.md`.

A reference document still has to be reachable: it must be linked from a plan or a ROADMAP, the same as a
plan. A file with no frontmatter that is not a reference by name counts as a plan, so an unlabeled plan
fails rule 1 instead of escaping as a "reference". The fixtures include the multi-file layouts found in the
adopting repos.

Each rule below fails the run and names the file, the rule and the fix:

1. **Status.** The file opens with a YAML frontmatter block whose `status:` is one of `approved`,
   `future`, `backlog`, `done`, `superseded`.
2. **Owner.** The frontmatter has a non-empty `owner:`. It names a role or team, not a person.
3. **Done means done.** With `status: done` or `superseded`, the body has no open task-list item outside
   fenced code. That means any line matching `^\s*([-*+]|\d+[.)])\s+\[ \]`: every bullet marker, numbered
   items and any indentation. `superseded` also needs a `superseded_by:` path that exists.
4. **Listed.** The plan is linked from a `ROADMAP.md`. The check uses the one in the plan's own
   plans directory (any scan root: `plans/`, `.plans/`, `docs/**/plans/`, `packages/*/plans/`), or else
   the repo-root `plans/ROADMAP.md` or `.plans/ROADMAP.md`. Every relative `.md` link in that ROADMAP
   must resolve.
5. **Label location.** The label lives in the plan file, in only
   two places:
   - `status: future` or `status: backlog` in the frontmatter parks the whole plan;
   - a `(Future)` or `(Backlog)` suffix at the end of a step heading parks that step.

   Failures:
   - a Future or Backlog label in any other spot of a plan file: a `Status:` body line, a bold
     `**Backlog**` prefix, a suffix mid-heading;
   - a ROADMAP section headed Future or Backlog that lists a plan whose frontmatter says otherwise. The
     ROADMAP follows the plan file, never the reverse.
6. **No pseudo-labels.** These phrases fail wherever a label would sit:
   - `Later`, `Tier 3` (or any `Tier <n>`), `scheduling pending`, `Ready to begin`;
   - "wherever a label would sit" means a heading, a frontmatter value, a `Status:` or `Priority:` line,
     or the lead text of a ROADMAP list item.

   Prose elsewhere ("we revisit this later") is not checked. A line can carry
   `<!-- plan-labels: allow <reason> -->` to exempt itself; the reason is required and printed in the run
   summary.

The frontmatter reader is the same deliberately small subset the incumbent uses: `key: scalar` and
`key: [a, b]`, with no YAML library. That keeps the script stdlib-only.

## Shape

**Skill `plan-labels`**, in the skills catalog:

- **`scripts/check-plan-labels.py`**
  - Python 3.9+, stdlib only; it runs in repos with no `package.json`.
  - Exit codes: 0 when clean, 1 on violations, 2 on its own error (an unreadable file, a bad flag), so a
    crash never reads as clean.
  - `--staged`: checks the tree the commit will produce, read from the index (`git ls-files`, plus
    `git show :<path>` for contents), never the working tree. This is what the pre-commit block runs.
    - Every rule runs against the index, so a deleted or renamed plan, or a link to one, is judged by
      whether the path exists in the index.
    - The scope is every plan touched by the commit, plus every plan listed in a ROADMAP the commit
      touches. A ROADMAP-only commit that drops an unchanged plan's only link therefore fails rule 4.
    - Mid-merge, the same index-tree rule applies; nothing is skipped as "checked on the other branch".
    - With nothing staged under a scan root, it exits 0 at once.
  - `--report`: prints counts per rule and exits 0. Sweeps use it to measure.
  - With no flag it checks the whole tree. CI runs that mode.
- **`hooks.json`**: a `git` override for `pre-commit`.
  - An adopting repo commits `.claude/skills/plan-labels` (CI needs it), so every worktree has the copy.
    The block runs `.claude/skills/plan-labels/scripts/check-plan-labels.py --staged` from the repo root.
  - When that file is absent, the block runs
    `aec run-script skill:plan-labels check-plan-labels.py -- --staged`. That command needs both the item
    and the script name, and the `--` separator so `--staged` reaches the script instead of being parsed
    as a `run-script` option. It resolves the current repo's copy first, then the global one.
  - When neither exists, the commit fails, naming the install command. It never passes unchecked.
  - Like `git-conventions`, the block runs in a subshell ending in `|| exit 1`. A failing check therefore
    fails the whole hook file, even when a later block (husky lines, other aec blocks) would succeed.
- **`templates/plan-labels.yml`**:
  - triggers on `pull_request` and on `push` to the default branch;
  - `paths` covers every scan root, any `ROADMAP.md`, the workflow itself and
    `.claude/skills/plan-labels/**`, so a change to the vendored checker is checked by itself;
  - one job on `ubuntu-latest` with `timeout-minutes: 5`, running the committed script on the whole tree.
- **`scripts/install-workflow.py`**: copies the template and vendors the skill directory, with the same
  symlink and confinement refusals as `review-gate`'s installer. It also reads the repo's plan layout
  and refuses to install, naming the reason, in two cases where the check would silently see nothing:
  - plans live in a directory that is not a scan root (for example an `aec` `plans_dir` setting with
    a custom name). The fix is a change to this skill's scan roots, not a per-repo setting;
  - the plans directory is gitignored, so neither the index nor CI ever holds the plans.
- **`tests/`** (pytest), covering:
  - one fixture repo per rule, red and green;
  - the plan-file classification: reference documents by name and by `kind: reference`, an unlabeled plan
    with no frontmatter, and the multi-file layouts;
  - the `allow` comment with and without a reason;
  - `--staged`: a partially staged plan; a ROADMAP-only commit that removes a link; a deleted plan still
    linked; a renamed plan; a move into and out of `archive/`; a merge commit;
  - task-list items with `-`, `*`, `+` and numbered markers, indented, and inside a fence (ignored);
  - exit code 2 on an unreadable file;
  - a `.plans/` layout with its ROADMAP at `.plans/ROADMAP.md` and no `plans/` directory; `install-workflow.py` refusing a non-scan-root plans directory and a gitignored one;
  - the hook block: a failing check followed by a succeeding block still fails the commit; a linked
    worktree with neither a committed nor an installed copy fails the commit;
  - the label-location cases from rule 5.
- **`SKILL.md`**: the rules above, install and verify steps, and how a repo that already has its own
  plan check retires the overlapping rules.

The plan does not include:

- a tracker or Notion sync;
- feature-map or phase rules;
- auto-fix (the fixes are judgment calls);
- a config file per repo.

A repo whose layout needs a different scan root files a change to this skill instead of configuring
around it.

## Steps

1. **Write the skill**, in the skills catalog repo, with tests first. Port the frontmatter subset and the
   ROADMAP link walk from the incumbent; do not import them.
2. **Release it** through the catalog's normal release, so `aec install skill plan-labels` installs it.
   This repo's maintainers ship it.
3. **Adopt it in each requesting repo.** A repo is wired only after its plans pass `--report` with
   zero violations; the sweep comes first. Turning CI red on every PR in a repo that has not been swept
   would block unrelated work. For each repo:
   1. Run `aec install skill plan-labels`.
   2. Run `install-workflow.py`.
   3. Commit the workflow and `.claude/skills/plan-labels`.
   4. Push a seeded-violation commit on a throwaway branch and record the red run.
   5. Close that branch's PR.
4. **Resolve the overlap in every adopting repo that has its own plan check.** That check drops the rules this skill owns
   (status set, ROADMAP membership) and keeps its repo-specific ones. Its status values migrate:
   - `active` and `blocked` become `approved`;
   - `archived` moves the file to `archive/`;
   - `draft` becomes `approved`, `future` or `backlog`, decided by the plan's owner.

   Before migrating, the repo inventories every reader of the old status values, then moves each one to
   the new values in the same change, with tests. Readers include its own check's freshness rule and any
   generator that keys on `draft`, `active` or `blocked`. Otherwise a retained check silently stops
   covering approved plans, or a retained validator that still requires the old values fails every plan
   the sweep moved to `approved`. That repo is not counted as adopted until this is done. The migration is a
   step in that repo's own plan, not here.

## Done when

- `aec install skill plan-labels` installs the skill from a release.
- The check is wired in at least four distinct repos, and in every other repo that requested it.
- Each of those repos records three pieces of evidence, linked from its adoption PR:
  - the install;
  - the committed workflow and skill directory;
  - one red CI run on a seeded violation.
- The skill's tests run in the catalog's CI.
