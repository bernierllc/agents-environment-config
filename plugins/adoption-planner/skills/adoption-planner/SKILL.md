---
name: adoption-planner
description: Use when a user gives a repository (or an idea with no repo) and a goal, and wants a reviewed plan that moves it from its current code onto a service platform. Inventories the repo, maps each capability to a catalog service or a stated gap, cuts slices that each sit behind one seam, and writes the plan to the plan store the user names.
---

# Adoption planner

Plan only. This skill never changes the target repo; it writes plan output where the user says.

## Inputs

1. **Target repo** path (or "none": a new idea).
2. **Goal prompt**: what the user wants the project to become.
3. **Catalog source**: the service registry or docs the user's platform publishes (an MCP server, a JSON file, or a docs URL). Ask once if missing. Never answer from memory of what services exist.
4. **Plan store**: where the plan is written (a plan service, or a plan-file directory). Never the target repo itself: if the user names none, ask once. The read-only `adoption-planner` agent writes plan files only; a plan service is written by the calling session from the agent's file. When only a plan service is named, the calling session gives the agent a new file path in the system temp directory, outside the target repo.

## Method

1. **Ground in the live catalog.** Read each service's name, status (live, staging, planned, gap), relationships and docs from the catalog source at run time.
2. **Inventory the repo.** Run `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/inventory.py" <repo>` for the first pass (stack, datastore, auth, email, storage, jobs, deploy, secrets), then read the code to find every call site of each capability, not only the config. Add what the script cannot see.
3. **Take the prompt as the goal.** Separate **Track A, re-platform** (same product on the platform) from **Track B, productize** (new tenancy, onboarding, surfaces). Label each slice.
4. **Capability map.** One table with exactly the columns Capability, Evidence in repo, Catalog service, Status, Seam (put fit notes in the Seam cell, or after a blank line below the table). List alternatives when more than one service fits and give the pick with a reason. Every row cites a catalog entry or says `gap`.
5. **Slices.** Each slice moves one capability behind one seam: adapter, dual-run, cutover, rollback. A service that is not ready becomes a temporary stand-in behind that same seam, with a recorded follow-up to replace it, never a silent local substitute.
6. **Data and risk.** Migration approach per datastore, what breaks for current users, what needs notice.
7. **Output.** A plan with steps, dependencies, gaps and one dispatchable unit per slice. List each gap as a request for whoever maintains that service or the catalog, not as a task for the user.

## Rules

- Make no availability claim for a service the catalog marks planned or waitlist.
- Do not create a second catalog, planner or plan store. Read the catalog; write to the user's plan store.
- Say what you did not inspect.

## Output check

`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/inventory.py" --check <plan-file> [--catalog <catalog.json>]` lints the table under the first `## Capability map` line (it is not a Markdown validator, so it does not look for tables or headings elsewhere in the plan). It fails when the capability map is missing, its columns are not Capability, Evidence in repo, Catalog service, Status, Seam, or a row names no service and does not say `gap`. A catalog entry that is a gap carries `gap` as both its service and its status (a lone `gap` is rejected when the catalog loads). With `--catalog`, a named service and status must be one of the catalog's entries for that capability, and a capability the catalog lacks must be `gap`.
