---
name: "adversarial-review"
description: "Run the adversarial PR review loop with Codex-first spend and inline line-item PR comments. Use whenever you open or push a PR, say a PR is ready, hand work to a traffic cop, need a code review, or fall through reviewers after Codex/Cursor quota failures. Prefer this skill over remembering review order from AGENTS.md prose."
tags: ["skill"]
---

# Adversarial review

Durable form of `~/.claude/references/pr-review-loop.md`. Agents forget prose; install this skill per repo so the loop is loadable and enforceable alongside `review-gate`.

## Spend posture (Matt, 2026-11-07)

| Role | Model | Notes |
|------|--------|------|
| Coding | Claude Opus → Cursor Auto | Not this skill |
| Traffic cops | Codex mid (`gpt-6-astra`) | See `traffic-cop.md` |
| **Adversarial review (this skill)** | **Codex high first** | Burn OpenAI review budget here |
| Fallthrough | Cursor → Claude Sonnet last | Record which ran. Never Antigravity (`agy`) |

## When to run

After opening a PR or pushing commits to one. Never declare "ready" in the same breath as the push. Run reviewers and CI **in parallel**.

## Reviewer order (fall through only when unavailable)

**One primary independent reviewer per round.** The primary is the first available reviewer in the order below; the fallback chain is how the primary is chosen when the preferred one is unavailable. A second reviewer never runs in the same round as a tie-break or an extra pair of eyes. Required specialists (see "Required specialists and the security pass") run concurrently with the primary and are not second primaries.

Two places in this skill can look like more than one reviewer; neither is:

- **Codex on GitHub and the T3 local Codex high reviewer** are one reviewer family at two points. The local Codex high reviewer is the primary of a round. The GitHub bot's first-head review fires on open, outside the author's control, so it cannot be held: its threads join the first round's batch (merged into the author's one list, answered by the one push). It is never counted as the primary of a later round and never re-requested.
- **Plan / spec PRs** are an explicit exception: a local pass first, then the bot's first-head review, as two sequential rounds (see "Plan / spec PRs").

Pick primary with `python3 <skill dir>/scripts/review-rung.py next`; log refusals with `out <rung>` (`--help`).

1. **Codex first** (attest as `codex` when the GitHub Codex bot did not review this head)
   - **GitHub:** Codex reviews the PR's first head on open. **Never post a comment that mentions the Codex bot** (the at-sign followed by `codex`, e.g. asking it to review): each one starts a review on Matt's Codex quota (Program Cop, 2026-11-19). Every later head gets a fallback review (below) and the `Fallback review:` attestation line in `## Review` (see PR body). Only Matt's explicit ask overrides; then the command carries a `# codex-review-ok: <reason>` shell comment (colon optional), which `pr-merge-flow`'s guard requires.
   - **T3 parallel local:** `delegate_task` with `modelSelection` `{ "instanceId": "codex", "model": "gpt-6.1-sol" }` against the PR diff.
   - Unavailable: quota exhausted, not started within ~15 min of first request, or absent from the repo. A primary declared unavailable because it has not started is cancelled or conclusively terminated (in a delegate setup, `task_cancel`) before the next reviewer in the chain starts, so a late start can never make two primaries on one head or post findings after the batch closed.
2. **Cursor** (attest as `cursor`) — outside Claude tokens: in T3, `delegate_task` on a Cursor provider against the PR diff. Unavailable: out of tokens or quota, or not started within ~15 min (cancel it before moving on, as for Codex).
3. **Claude Sonnet / `superpowers:requesting-code-review`** (attest as `claude-sonnet`) — when Codex and Cursor are both unavailable. Fall through to it automatically; do not wait for a non-Claude reviewer to come back.

**Never use Antigravity (`agy`) as a reviewer (Matt, 2026-12-02):** using it this way risks the Google account. It is not in the chain, and an `agy` or `antigravity` attestation is not a valid fallback review.

Standing consent: switch providers on unavailability without asking Matt again. No new subscriptions or weaker merge gates.

## Inline comments (required)

Every P0/P1 finding must become a **GitHub review thread on the relevant line**, not only a summary comment.

- Prefer `gh api graphql` / `POST /repos/{owner}/{repo}/pulls/{n}/comments` with `commit_id`, `path`, `line` (or `subject_type` + multi-line fields as appropriate).
- Summary sticky comment is fine **in addition** for the round overview; it does not replace line threads.
- P2: one-line each; fix now in this PR, no defer. A Tracker row only when the fix is a separate planned unit (a plan file exists), with a PR reply linking it.

Every review brief opens with the redundancy question: *does this reimplement something the framework, a dependency, or this repo already provides?*

## Severity and convergence

- **P0/P1 (blocking) must name a violated requirement or a concrete failure.** Requirement: a plan step, a skill rule, an interface contract or a test that the diff breaks, cited by path. Failure: an input or state and the wrong output, crash or exposure it produces. A finding with neither is a P2 or a nit and does not block.
- **P0/P1:** fix at root before merge.
- **P2:** fix now, no defer (Matt's standing rule); a Tracker row only when the fix is a separate planned unit (a plan file exists).
- **Nit:** answer or ignore; never a new round.
- Done when a round has **no new P0/P1**.
- One push per round.

## PR body

Maintain a `## Review` section naming which reviewer ran and the round count. When the GitHub Codex bot (`chatgpt-codex-connector`) did not review the current head, add this explicit attestation only after the review that did run completes, including a local Codex high review (replace the example SHA with the head actually reviewed):

```text
## Review

Fallback review: claude-sonnet on 89cda0610123456789abcdef0123456789abcdef — verdict: clean
```

The exact format is `Fallback review: <reviewer> on <sha> — verdict: <verdict>` on one plain-text line. Allowed reviewers: `codex` (local Codex, e.g. T3 Codex high), `cursor`, `superpowers`, `claude-sonnet`. Antigravity is retired (2.7.0) and review-gate 4.0.0 rejects its attestations. Allowed verdicts: `clean`, `findings fixed`. The SHA must be the full 40-hex current head OID (`gh pr view <n> --json headRefOid`); a prefix does not count. Lines containing `pending`, `running` or `TODO` are rejected, as are keyword-only prose, URLs and generated footers. After every push, rerun review before updating the attestation; never just copy the new SHA. See [review-gate](../review-gate/SKILL.md) for enforcement.

## After the loop

In T3: hand the PR to `Project Manager · <repo>` (canonical) or an older `Traffic Cop · <repo>` thread; search both (`project-manager.md`). Do not self-merge around a missing cop.

Install **`review-gate`** in the same repos so merge/CI enforcement matches this loop (conversation resolution + trusted `Review Gate` check).

## References (read when the trigger fires)

These bind as fully as the rules above.

- `references/probe-isolation.md`: read when you write any reviewer brief or run a review yourself (its rules and env line are copied into the brief verbatim), and before any reviewer runs any command.
- `references/specialists-and-security.md`: read when starting every round, before choosing its reviewers, and whenever the PR's `Security Scan` is not green.
- `references/batched-findings.md`: read when starting every round, before collecting or posting any findings.
- `references/design-reset.md`: read when a round is the third to raise P0/P1 in the same area, and until that design reset has ended.
- `references/plan-and-interim-prs.md`: read when the PR is a plan or spec PR (before it is opened) or an interim build standing in for a service that has not shipped (handovers), or the repo runs `check-handovers`.
- `references/review-gate-refresh.md`: read when Codex has completed and required check `Review Gate` is still red.
- `references/feedback.md`: read when the `feedback-loop` skill is installed and this skill or the project's own process (CI, tests, plans, review, deploy, dev) causes friction during this skill's work, and at the end of every run.

## Related

- Full detail / CLI examples: `~/.claude/references/pr-review-loop.md`
- Merge discipline: skill `pr-merge-flow`
- Server + hook enforcement: skill `review-gate`
- Credit failover for stuck threads: `~/.claude/references/credit-failover.md`
