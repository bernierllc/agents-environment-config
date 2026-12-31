# Authoring an Org Config

This guide is for the IT/admin authoring an org config for distribution to your team. It covers the Phase 1 schema plus the Phase 2 trust, delivery, and multi-org capabilities. Fields that are still deferred to later phases are listed at the end so you don't ship a config that depends on un-shipped functionality.

## File shape

An org config is a single YAML file with a frontmatter/body split:

```yaml
---
# frontmatter: identity + trust
schema_version: "1.0"
org_id: "acme"
org_name: "Acme Corp"
config_version: "3.2.0"
description: "Standard AEC configuration for Acme engineering"
trust:
  mode: "unsigned"
---

# body: sources, items, install
sources:
  default: { skills: keep, rules: keep, agents: replace, mcps: keep }
  custom: []
items:
  skills: {}
  rules: {}
  agents: {}
  mcps: {}
```

The frontmatter is delimited by `---` lines. Both blocks must be valid YAML.

## Frontmatter fields

| Field | Required | Notes |
|---|---|---|
| `schema_version` | yes | Must be `"1.0"` for Phase 1. |
| `org_id` | yes | Stable identifier; lowercase letters, digits, hyphens. Used as the on-disk filename. |
| `org_name` | yes | Human-readable name shown in `aec org status` and `aec doctor`. |
| `config_version` | yes | Semver; bumped each time the config changes. Surfaced to users. |
| `description` | no | One-line summary. |
| `trust.mode` | yes | One of `unsigned`, `pinned_key`, `dns_anchor` (see [Trust modes](#trust-modes)). |

## Trust modes

| Mode | Guarantee | Required fields |
|---|---|---|
| `unsigned` | None — anyone who can edit the file can change your environment. Enrolling requires `--allow-unsigned` or an interactive acknowledgment. | — |
| `pinned_key` | ed25519 signature verified against an inline public key, with TOFU fingerprint pinning. | `trust.pubkey` (base64) **or** `trust.pubkey_url` (https) + a detached signature |
| `dns_anchor` | ed25519 signature verified against a key published at `https://<dns_domain>/.well-known/aec-pubkey`. | `trust.dns_domain` + a detached signature |

```yaml
trust:
  mode: "pinned_key"
  pubkey: "BASE64_ED25519_PUBLIC_KEY"          # or: pubkey_url: "https://acme.example/aec.pub"
  signature_url: "https://acme.example/aec.yaml.sig"   # optional; see signatures below
```

```yaml
trust:
  mode: "dns_anchor"
  dns_domain: "acme.example"                    # key served at /.well-known/aec-pubkey
```

**Signatures.** Signed configs need a detached ed25519 signature over the exact config bytes. AEC looks for it in this order: an explicit `--signature <file>`, then `trust.signature_url` (https), then a `<config>.sig` sibling (for local files: a `<config>.yaml.sig` sidecar; for URLs: `<url>.sig`). On first enrollment AEC shows the key fingerprint for you to confirm out-of-band; it then pins it. If the key later changes, AEC halts and the operator must run `aec org trust-rotate <org-id>` to acknowledge the new key (see [Key rotation](#key-rotation)).

## Sources

`sources.default` controls how AEC's built-in catalog interacts with your org's choices, per item type:

- `keep` — your org's `items` block is additive on top of the built-in catalog.
- `replace` — your org's `items` block is the only source for that type; the built-in catalog is hidden.
- `deny` — the built-in catalog is hidden and no items of that type may be added.

Reserved source IDs (always available, do not declare):

- `aec.default.skills`
- `aec.default.rules`
- `aec.default.agents`
- `aec.default.mcps`
- `aec.default.plugins`

`sources.custom[]` lets you pull from your own Git repos:

```yaml
custom:
  - id: "acme-skills"
    url: "https://github.com/acme-corp/aec-skills.git"
    commit: "0123456789abcdef0123456789abcdef01234567"
    ref: "main"            # optional when commit is set
    contributes: ["skills", "rules"]
```

- `id`: lowercase letters, digits, `.`, `_`, `-`; unique; not a reserved ID.
- `url`: `https://` or `git@host:path`, with no credentials in the URL. AEC uses your own git credentials.
- `commit`: a full 40-character SHA. AEC installs exactly this commit and fails if the server will not serve it; it never falls back to the ref. **Signed orgs (`pinned_key`, `dns_anchor`) must set `commit` on every custom source**, so a signature covers exactly what gets installed.
- `ref`: a branch or tag. Allowed without `commit` in unsigned orgs only.
- `contributes`: a non-empty subset of `["skills", "rules", "agents", "mcps"]`. An item may only name a source that contributes its type. Plugins install only from `aec.default.plugins`.

**Repo layout.** A source repo uses the same layout as the AEC catalog: `.claude/skills/<name>/`, `.agent-rules/<group>/<name>.md`, `.claude/agents/<name>.md`, `mcp-servers/<name>/mcp.json`. Each item carries `name` and `version` (frontmatter for skills, rules and agents; JSON for MCPs). Rules use one format: Markdown under `.agent-rules/`.

**How sources are applied.** `aec org apply` clones each source to `~/.aec/orgs/<org_id>.d/sources/<id>/` and checks out the chosen commit. Every source is fetched and verified before anything is installed; if any source fails, nothing is applied and the command exits non-zero. Installed items record their source (`<org_id>/<id>`), so `aec outdated` and `aec upgrade` compare each item against the repo it came from.

**When a ref-only source moves.** AEC records the commit it applied. On `aec update`, if a ref-only source's ref now points somewhere else, the org goes to `pending review` (exit 14), the same as a config change. Nothing new installs until `aec org apply` approves it. A source pinned by `commit` only changes when the config changes.

## Items

`items.<type>.<name>` is a per-item policy:

```yaml
items:
  skills:
    "secure-coding-v2":
      source: "aec.default.skills"
      stance: required
      version: ">=2.0.0"
```

Required fields: `source` (must be a reserved or declared custom ID) and `stance`.

### Stance vocabulary (closed)

| Stance | Meaning |
|---|---|
| `required` | Item must be installed; AEC will install or warn loudly if missing. |
| `recommended` | Suggested at install time; user can decline. |
| `blocked` | Item must not be installed; AEC removes/refuses it. |
| `pinned` | Item must be installed at exactly the declared `version` (one exact version such as `"2.1.0"`, never a range). |
| `silent` | No prompts about this item; useful for org-internal experiments. |

`version` is optional except when stance is `pinned` (then required). Quote it (`"2.10"`, not `2.10`, which YAML reads as the number 2.1).

### Version constraints

A `version` is checked the same way for every source, the built-in catalog and custom sources alike. It is one of:

| Form | Meaning |
|---|---|
| `"latest"` or no `version` | No constraint. |
| `"2.1.0"` or `"==2.1.0"` | Exactly that version. |
| `">=2.0.0"`, `">2.0.0"`, `"<=2.0.0"`, `"<2.0.0"` | Comparison. |
| `"~=2.2"`, `"~=1.4.5"` | Compatible release: `~=2.2` is `>=2.2, <3`; `~=1.4.5` is `>=1.4.5, <1.5`. Needs at least two parts. |
| `">=2.0.0, <3.0.0"` | Comma-joined clauses; all must hold. |

Versions are dotted integers and compare as if padded with zeros (`2.1` equals `2.1.0`). Nothing else is understood: no pre-release tags (`2.0.0-rc1`), wildcards (`2.x`, `*`), `!=`, or npm-style `^`/`~`. A `version` AEC cannot parse is rejected when the config is enrolled, with an error that names the field and the supported forms.

**A constraint gates; it does not select.** Every source offers exactly one version of each item: the built-in catalog ships one version per AEC release, and a custom source offers what is at its applied commit. `aec org apply` checks that version against the constraint. If it satisfies, the item installs (an installed copy outside the constraint is replaced with it). If it does not, the item is unsatisfiable, whatever its stance: `aec org apply` stops before anything is published or approved, and the error names the item, the constraint and the version the source has. AEC never searches for an older version that would satisfy the constraint.

**Rolling an item back.** Because a constraint only gates, editing `version` to an older release cannot install that older release: the source no longer has it, so the apply fails. To roll back, install the item from an immutable source that contains the version you want:

1. Put the item, at the version you want, in a repo with the custom-source layout above (for example, copy `.claude/skills/my-skill/` from the release you trust).
2. Declare that repo under `sources.custom` with `commit` set to the full SHA of that content. A commit never moves, so the item cannot change under you.
3. Point the item at that source and pin it: `source: "my-pinned-skills"`, `stance: pinned`, `version: "1.4.0"`.

AEC has no setting that pins the built-in catalog itself to an older AEC release; the built-in catalog is always the one that ships with the installed AEC version.

An item whose source has it at a version outside its constraint, or a `required` or `pinned` item its source does not have at all, stops `aec org apply` before anything is published or approved: the command exits non-zero and names the item. A `recommended` item that is missing is skipped.

### Plugins

`items.plugins.<name>` uses the catalog plugin name (for example `my-plugin`). `required` and `recommended` install it, `blocked` uninstalls it, `silent` only records it. Installs run through the same loadout engine as `aec apply`, so a user's `plugins.execution=instructions-only` setting still prints the commands instead of running them. In managed mode there is no per-plugin confirmation; the policy is the approval.

Plugin versions belong to the agent's plugin manager (for example Claude Code), so `pinned` and `version` are rejected for plugins. Use `required`.

## install.preferences (closed allow-list)

Use this block to set AEC-wide defaults for users in your org. **Only the keys in the closed allow-list are accepted** — any other key is rejected at enrollment.

The runtime list of accepted keys lives in [`aec/lib/org_config/allow_lists.py`](../../aec/lib/org_config/allow_lists.py) (`PREFERENCES_ALLOW_LIST`). At time of writing it includes: `leave-it-better`, `update_check`, `port_registry_enabled`, `scheduled_tests_enabled`, `discovery_recompare`, `projects_dir`, `plans_dir`, `plans_gitignored`, `plans_completion`, `hook_mode`, `aec_json_gitignored`, `report_viewer`, `report_retention_mode`, `report_retention_days`, `global_install_multi_repo_threshold`. Plus the dynamic `configurable_instructions.<key>.<agent>` namespace.

## install.prompts (closed allow-list)

Pre-answer interactive prompts. Same closed-allow-list pattern; see `PROMPTS_ALLOW_LIST` in [`allow_lists.py`](../../aec/lib/org_config/allow_lists.py).

### LICENSE kind and holder

`aec repo setup` generates a `LICENSE` file. By default it writes the MIT license, with the git user as holder. An org that keeps its code proprietary can pre-answer both prompts so every repo set up on an enrolled machine gets all-rights-reserved text instead:

```yaml
install:
  prompts:
    repo.git.license_kind: proprietary   # mit (default) | proprietary
    repo.git.license_holder: "My Company, Inc."
```

`proprietary` writes `Copyright (c) <year> <holder>. All rights reserved.` followed by a paragraph granting no license except by written agreement. Existing `LICENSE*` files are never replaced.

Prompt answers take effect only after the user approves the org policy with `aec org apply`, which records exactly those answers in `~/.aec/approved-prompts.json`. Enrolling, refreshing or re-enrolling a config never changes them, and `aec org remove` of a contributing org revokes them until the next `aec org apply`.

Overlay answers apply to every repo set up on the machine, not per owner, so use this only when every repo your users set up with AEC belongs to the org.

## install.agents

```yaml
install:
  agents:
    enabled:  ["claude", "cursor"]
    disabled: ["qwen", "gemini", "codex"]
```

Restricts which agent surfaces AEC will configure for users in your org.

## install.mode

```yaml
install:
  mode: "managed"   # or "guided"
```

`managed` applies your policy without prompting; `guided` presents changes for the user to confirm. When two enrolled orgs disagree on the mode, it's surfaced as a conflict (see below).

Users apply your policy with `aec org apply` (or `aec org apply --enroll <url>` to enroll and apply in one step). Applying writes the allow-listed preferences, pre-answers the mapped install prompts, installs `required`/`pinned` items, and removes `blocked` ones. Items waiting on a conflict decision are held until the user runs `aec org resolve`, and apply is refused while a signing key is in rotation lockout.

## Delivery & refresh

Configs can be enrolled from a local file, an `https://` URL, or a file in a git repo:

```bash
aec org enroll https://my-org.example/aec.yaml
aec org enroll 'git+https://git.example.com/my-org/aec-catalog.git#main:org/my-org.yaml'
```

For a git source, commit the signature next to the config as `<path>.sig` (signed modes). Users clone with their own git credentials, so a private repo works for anyone who can already read it.

AEC records the source and re-fetches + re-verifies it on `aec update`. What a user's machine does with your change depends on how you ship it:

- **Signed + `install.mode: managed`:** applied on the user's next `aec update`.
- **Unsigned, or signed and guided/unset:** staged for the user to review with `aec org apply`. At a terminal that approves it; without one (scripts, CI) or with `--non-interactive`, it is approved only by `aec org apply --org <org_id>`, and an apply that names no org applies nothing and exits 14.
- **A trust-anchor change** (trust mode, pinned key, key URL, DNS domain): never applied automatically. Each user must re-enroll interactively with `aec org enroll --replace <org_id> <source>`. Plan a key or mode change as a coordinated rollout. To also auto-refetch on ordinary invocations once the local copy ages out, set a TTL:

```yaml
refresh:
  ttl_hours: 24    # positive integer; omit to refresh only on `aec update`
```

For `dns_anchor` orgs, AEC re-checks the published key when its cache is older than 24h and flags a rotation if the fingerprint changed.

## Multi-org & conflicts

Users may enroll more than one org at once. AEC never silently picks a winner: when orgs disagree on the same item stance, version, default-source stance, preference, or install mode, or when they require the same item name from different sources (an item name has one install target, and a custom source id belongs to the org that declares it), the conflict is surfaced in `aec doctor` / `aec org status` and resolved with `aec org resolve`. Unaffected items still apply (only the conflicting subjects wait for a decision). Resolutions are remembered and automatically re-opened if any contributing config changes.

## Key rotation

For signed orgs, a changed signing key is detected (inline pubkey for `pinned_key`; the well-known key for `dns_anchor`). AEC warns immediately with a day countdown and, after a 30-day grace, locks org-config operations until the operator runs `aec org trust-rotate <org-id>`.

## What's deferred to later phases

Do **not** ship configs that depend on the following — they will be rejected (or silently ignored) by today's validator:

- `projects[]` per-project overlays → **Phase 4**
- `enrollment_script` execution → **Phase 4**
- `branding` block (`display_name`, `welcome_message`, `doctor_footer`) → **Phase 5**
- `aec daemon-check` periodic refresh → **Phase 5**

If you author with these fields today, the file may parse but the behaviors won't fire. Bump `config_version` when later phases let you add more.

## Distribution

AEC never hosts org configs. Distribute the YAML through a channel your team trusts: an internal Git repo, an https URL, or your IT package channel. For integrity, sign your config (`pinned_key` or `dns_anchor`) so users can verify it cryptographically rather than relying on transport trust alone.

## Example

See the [`examples/`](examples/) directory for complete, working starting points:

- [`minimal-phase1.yaml`](examples/minimal-phase1.yaml) — smallest unsigned config.
- [`dns-anchor.yaml`](examples/dns-anchor.yaml) — `dns_anchor` trust + `refresh.ttl_hours` + managed mode, with `required`/`pinned`/`blocked` stances.
- [`multi-org-a-acme.yaml`](examples/multi-org-a-acme.yaml) + [`multi-org-b-globex.yaml`](examples/multi-org-b-globex.yaml) — two orgs whose stances clash on the same skill, to demonstrate conflict handling.

## End-to-end walkthrough

**As an author** — publish the YAML through a channel your team trusts (internal Git, an https URL, or your IT package channel). To let users verify integrity, sign it and use `pinned_key` or `dns_anchor` trust (see [Trust modes](#trust-modes)).

**As a user** — enroll and apply:

```bash
# Enroll from a local path or an https URL (signed configs verify on enroll):
aec org enroll https://acme.example.com/aec.yaml
# ...or enroll and apply in one step:
aec install --org-config https://acme.example.com/aec.yaml

# Apply (or re-apply) enrolled policy. --dry-run previews the plan first:
aec org apply --dry-run
aec org apply
```

Managed-mode configs apply silently on every `aec` invocation; guided-mode configs show the plan and prompt first.

**Multiple orgs** — if two enrolled orgs disagree on the same subject (e.g. Acme `required` vs Globex `blocked` for `secure-coding-v2`), that item is *held* while every non-conflicting item still applies (P7). Resolve it once:

```bash
aec org resolve            # list open conflicts
aec org resolve <id>       # pick the winning org (honor:<org-id>) or skip
```

The decision is keyed to both configs' hashes, so it survives unchanged configs but re-opens if either side changes. `aec doctor` surfaces unresolved conflicts and any pending key rotation.
