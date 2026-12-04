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

One repo has a guard for its own plans: a Node `check-plan-sync.mjs` that validates frontmatter, the ROADMAP
links and a tracker manifest. It works, but it:

- scans only top-level `plans/*.md`;
- uses its own status set (`draft, active, blocked, done, archived`);
- is not installable anywhere else.

Every other repo has no check. So each repo's plans drift until someone sweeps them by hand, then drift again.

## Incumbent

- **`check-plan-sync.mjs` (one repo).** Its frontmatter reader and its ROADMAP-link walk are what this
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

A **plan file** is any `*.md` under these directories:

- `plans/`, including `plans/completed/`;
- `docs/**/plans/`;
- `packages/*/plans/`.

It excludes:

- `ROADMAP.md` and `README.md` in those directories;
- anything under an `archive/` directory.

Each rule below fails the run and names the file, the rule and the fix:

1. **Status.** The file opens with a YAML frontmatter block whose `status:` is one of `approved`,
   `future`, `backlog`, `done`, `superseded`.
2. **Owner.** The frontmatter has a non-empty `owner:`. It names a role or team, not a person.
3. **Done means done.** With `status: done` or `superseded`, the body has no open checkbox (`- [ ]`) outside
   fenced code. `superseded` also needs a `superseded_by:` path that exists.
4. **Listed.** The plan is linked from a `ROADMAP.md`. The check uses the one in the plan's own
   `plans/` directory, or else the repo-root `plans/ROADMAP.md`. Every relative `.md` link in that ROADMAP
   must resolve.
5. **Label location** (the rule in the cop references, SRA-P43). The label lives in the plan file, in only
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
  - `--staged`: checks the index copies of the staged plan files plus the ROADMAPs they need. This is what
    the pre-commit block runs.
  - `--report`: prints counts per rule and exits 0. Sweeps use it to measure.
  - With no flag it checks the whole tree. CI runs that mode.
- **`hooks.json`**: a `git` override for `pre-commit`. It runs the committed copy at
  `.claude/skills/plan-labels/scripts/check-plan-labels.py --staged` when that file exists. Otherwise it
  runs `aec run-script skill:plan-labels --staged`. A commit with no staged plan or ROADMAP file returns
  at once.
- **`templates/plan-labels.yml`**:
  - triggers on `pull_request` and on `push` to the default branch;
  - `paths` limited to the scanned directories and the workflow itself, so unrelated PRs pay nothing;
  - one job on `ubuntu-latest` with `timeout-minutes: 5`, running the committed script.
- **`scripts/install-workflow.py`**: copies the template and vendors the skill directory, with the same
  symlink and confinement refusals as `review-gate`'s installer.
- **`tests/`** (pytest), covering:
  - one fixture repo per rule, red and green;
  - the `allow` comment with and without a reason;
  - `--staged` against a partially staged plan;
  - exit code 2 on an unreadable file;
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
   The cop of this repo ships it.
3. **Adopt it in each requesting repo.** A repo is wired only after its plans pass `--report` with
   zero violations; the sweep comes first. Turning CI red on every PR in a repo that has not been swept
   would block unrelated work. For each repo:
   1. Run `aec install skill plan-labels`.
   2. Run `install-workflow.py`.
   3. Commit the workflow and `.claude/skills/plan-labels`.
   4. Push a seeded-violation commit on a throwaway branch and record the red run.
   5. Close that branch's PR.
4. **Resolve the overlap in a repo with its own plan check.** That check drops the rules this skill owns
   (status set, ROADMAP membership) and keeps its repo-specific ones. Its status values migrate:
   - `active` and `blocked` become `approved`;
   - `archived` moves the file to `archive/`;
   - `draft` becomes `approved`, `future` or `backlog`, decided by the plan's owner.

   That migration is a step in that repo's own plan, not here.

## Done when

- `aec install skill plan-labels` installs the skill from a release.
- The check is wired in each repo that requested it.
- Each of those repos shows one red CI run on a seeded violation, linked from its adoption PR.
- The skill's tests run in the catalog's CI.
