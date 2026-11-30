# Local security gate with distinct scanner states, and prune holds

**Status:** approved plan work; every step proceeds (none is labeled Future or Backlog).
**Priority:** assigned by the project's planning process.
**Origin:** a weekly systems review concluded that (1) a hosted third-party scanner should be replaced by local skills and tools used as a *required* check, and (2) the worktree pruner must not remove a worktree that a scheduled task or watch still depends on.

## Incumbents (checked before any step builds anything)

| Need | Already provides it | Gap |
|---|---|---|
| Security review of a change | a read-only security-review skill (installed as `nevar-security-review`):, proves each finding source to sink, tries to refute it, reports P0/P1/P2 and an explicit not-covered list | not part of the PR review loop |
| PR review loop | the `adversarial-review` skill (lives in the `claude-skills` repo, vendored here) | no security pass; reviewer-shape change is owned there, not here |
| Dependency vulnerabilities | the package manager's own audit (`npm audit`, `pip-audit`, `cargo audit`) | not run as a required check; no distinct failure states |
| Review enforcement | the `review-gate` skill (`Review Gate` check) | re-fire on head move is owned by the `claude-skills` repo |
| Forged check names | `scripts/check-forged-gate-names.py`, `plans/2026-11-16-unforgeable-required-checks.md` | unchanged; a required security check relies on it |
| Worktree and branch pruning | `scripts/prune-merged-worktrees.sh` (merged-PR proof, pushed-tip proof, worktree-less branch pass, nested clone/submodule keep) | knows nothing about scheduled tasks or watches that depend on a worktree; does not scan worktrees of submodules |

## Step 1: the local security gate (replaces the hosted scanner)

1. **What runs:** the repo's package-manager audit in required CI, plus the security pass of `adversarial-review` (the security-review skill on the diff; the skill edit lands in `claude-skills`). `review-gate` stays the enforcement point.
2. **Three distinct states, each with an owner and a result that is never green:**

   | State | Meaning | Check result | Owner | Recovery |
   |---|---|---|---|---|
   | `finding` | the scanner ran and reported a vulnerability | fail | PR author | fix, or a written and reviewed exception |
   | `scanner-failed` | crash, timeout, unreadable or missing lockfile, audit database unreachable | fail | the repo's merge owner | rerun; if still failing, post a blocked line naming the tool |
   | `vendor-quota` | a hosted service refused for quota or billing | fail | whoever owns spend | named in the failure; no silent downgrade |

3. **Required, not advisory.** The check is required on `main` and `staging`. "Advisory plus logged" applies only to a check someone has explicitly made optional. Unavailable scanning is not a clean result.
4. **Where:** `scripts/security-gate.py` (stdlib only; detects the ecosystem from lockfiles; emits one of the three states as the exit code and a one-line reason) and a job in `.github/workflows/ci.yml`. A repo with no recognised lockfile reports `scanner-failed: no lockfile`, not clean, unless it declares `security_gate: none` with a reason in `.aec.json`.
5. **Tests (behavioural, real subprocess, no mocks of our own code):** one fixture project per state asserts exit code and message; a missing lockfile and an unreachable audit database are `scanner-failed`; the declared-none path passes only with a reason.
6. **Done when:** the script, job and tests are merged here, the job is a required check on `main` and `staging`, and `claude-skills` has merged the matching `adversarial-review` security pass.

## Step 2: prune holds and submodule worktrees

1. **Hold list.** `prune-merged-worktrees.sh` reads `PRUNE_HOLD_FILE` (one worktree path or branch name per line, `#` comments). A listed worktree or branch is kept and reported as `keep  <path>  (held: <reason>)`; an unreadable hold file fails closed (nothing removed, non-zero exit). The caller builds the file from whatever knows about live dependents (scheduled tasks, watches); the script does not guess.
2. **Submodule worktrees.** Extend the scan to worktrees whose repository is a submodule of a scanned checkout (for example `.claude/skills/.worktrees`), with the same merged-proof and clean-tree checks. Unreachable cases are reported, not skipped silently.
3. **Tests:** a held worktree and a held branch survive a run; a missing or unreadable hold file removes nothing and exits non-zero; a submodule worktree on a merged PR is pruned and a dirty one is kept (extend `tests/test_prune*.py`).
4. **Docs:** `CLAUDE.md`/`AGENTINFO.md` `## Scripts` entry gains the hold file and the submodule scan.
5. **Done when:** merged here with the tests above.

## Sequence

Step 1 touches `.github/workflows/ci.yml` and a new script; step 2 touches only the prune script and its tests. They share no file, so two authors can run in parallel. The `claude-skills` pieces (security pass, re-fire on head move, reviewer shape) are planned in that repo and tracked from here only as the dependency in step 1's done-when.
