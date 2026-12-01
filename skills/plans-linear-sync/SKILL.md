---
name: plans-linear-sync
description: "Use when synchronizing repository plans/ state with Linear project issues, previewing plan-to-Linear diffs across one or multiple repositories, or reconciling Linear issue statuses at plan, pull-request, or merge milestones."
---

# Plans to Linear Synchronization (`plans-linear-sync`)

## Overview

Synchronize canonical `plans/` state (`plan.md` or custom `plan_filenames`, root `plans/plan.md` bundles, `phase-NN-*.md` or `parent_only_plan_globs` rollups, and `origin/main` merge ancestry) one-way into Linear project issues across Git repositories and opt-in non-Git workspace folders using zero-dependency Python 3 stdlib scripts. **Core principle:** `plans/` owns delivery lifecycle state and a fenced `<!-- plans-linear:start --> ... <!-- plans-linear:end -->` description block, while Linear owns human triage metadata and unmapped issues.

Read [schema-and-mappings.md](references/schema-and-mappings.md) for `.agents/plans-linear.json` configuration (`plan_filenames`, `parent_only_plan_globs`, opt-in non-Git folders), 3-tier binding markers, workflow state tables, `--create-missing-projects`, and exact `mcp-plan` / `mcp-verify` JSON schemas.

## When to Use

```dot
digraph plans_linear_mode {
    rankdir=TB;
    "External Linear writes authorized (not --local-only)?" [shape=diamond];
    "LINEAR_API_KEY set in environment?" [shape=diamond];
    "Run read-only diff or mcp-plan preview" [shape=box];
    "Run CLI apply (GraphQL + readback)" [shape=box];
    "Run OAuth linear MCP workflow (mcp-plan -> save_issue -> mcp-verify)" [shape=box];

    "External Linear writes authorized (not --local-only)?" -> "Run read-only diff or mcp-plan preview" [label="no / preview"];
    "External Linear writes authorized (not --local-only)?" -> "LINEAR_API_KEY set in environment?" [label="yes"];
    "LINEAR_API_KEY set in environment?" -> "Run CLI apply (GraphQL + readback)" [label="yes"];
    "LINEAR_API_KEY set in environment?" -> "Run OAuth linear MCP workflow (mcp-plan -> save_issue -> mcp-verify)" [label="no (use linear MCP)"];
}
```

**Use when:**
- Reconciling single-target (`--root <repo-or-folder>`) or multi-target (`--workspace-dir $WORKSPACE_DIR --all`) Git repositories and opted-in non-Git `.agents/plans-linear.json` folders with Linear project boards.
- Previewing plan-to-Linear creates, missing-project creations (`"project_will_be_created": true`), state transitions, and preserved unmapped issues before operator approval.
- Provisioning missing Linear projects idempotently (`apply --create-missing-projects` or `mcp-plan` `save_project` when `"project_exists": false`) or updating a scoped plan (`--plan <plan-id>`) at delivery milestones.
- Installing or verifying `.agents/skills/plans-linear-sync/` via `install_skill.py`.

**Do NOT use when:**
- Expecting `Linear -> Git` reverse edits (dragging Linear cards or creating ad-hoc Linear bugs never rewrites or scaffolds `plans/**` in Git).
- Backfilling unbound historical `plans/archive/` directories by default (bound archived plans transition to `Done`; unbound archives stay excluded unless `--include-archive` is explicitly passed).
- Running one-way `Linear -> PostgreSQL` velocity analytics exports (`tools/linear-sync/`) or repository-specific offline plan lint checks (`scripts/plans-linear/*`).

## Authority & Safety Gates

1. **Monotonic Authority Ladder (`local-edit < commit < push+PR < merge < deploy`):**
   - `diff`, `mcp-plan`, and `install_skill.py --check` never mutate Linear.
   - `--local-only` **never** mutates Linear under any circumstance.
   - Live Linear mutations (`apply`, `--create-missing-projects`, `save_project`, `save_issue`, `save_comment`) require explicit user approval or active `push+PR` / `merge` publication authority in a target whose `.agents/plans-linear.json` sets `"enabled": true`. Without `--create-missing-projects`, `apply` fails closed (`exit 1`) if a target Linear project is missing.
   - In `min-delivery` and `ship-to-main` hooks, missing credentials/MCP or transient Linear failures log `LINEAR_SYNC_SKIPPED: <reason>` to `delivery-ledger.md` and never block CI, PR creation, or merge.
2. **Complete Archive-Inclusive Snapshot Gate (`includeArchived: true`):**
   - Every Linear snapshot MUST include archived issues (`includeArchived: true`) and paginate every page until `hasNextPage == false` (`"complete": true`).
   - Incomplete snapshots emit `CONFLICT_INCOMPLETE_SNAPSHOT` (`exit 1`) and refuse all issue creations so archived or later-page issues are never duplicated.
3. **Human Fields & Unmapped Issue Preservation:**
   - Preserve human prose outside `<!-- plans-linear:start --> ... <!-- plans-linear:end -->` byte-for-byte, along with `assignee`, `labels`, `cycle`, `estimate`, post-create `priority`, existing issue titles (unless `--sync-titles` is passed), human comments, and all unmapped Linear issues (ad-hoc bugs, Triage items, `Dev Deploy` checklists).
   - Never write Linear issue IDs back into `plan.md`; bindings live inside the Linear description fence (plus optional `.agents/plans-linear-seed.json` for legacy pre-fence issues).
4. **Fence-Scoped Path & Secret Redaction:**
   - Generated titles, fenced blocks, and transition comments strip workstation user-home/temp paths and credential tokens (`lin_api_*`, `ghp_*`, `github_pat_*`, `AKIA*`, `sk-*`, `Bearer`, URL userinfo, `*_API_KEY`/`*_SECRET`/`*_TOKEN`/`*_PASSWORD`). Never paste raw workstation paths or secrets into manual Linear fields.

## Quick Reference

| Operation | Command (`python3 -B`) | Notes / Exit Codes |
| --- | --- | --- |
| Install skill in repo | `python3 -B <source>/skills/plans-linear-sync/scripts/install_skill.py --project <repo-root> --apply` | Stages atomically; excludes `test-*.py` |
| Verify installed skill | `python3 -B .agents/skills/plans-linear-sync/scripts/install_skill.py --project <repo-root> --check` | Fails on missing, drifted, extra, or symlinked files |
| Single-repo diff preview | `python3 -B .agents/skills/plans-linear-sync/scripts/sync_plans_linear.py diff --root <repo-root> [--plan <plan-id>] [--json]` | Read-only diff; previews missing projects (`project_will_be_created`) |
| Multi-repo workspace diff | `python3 -B .agents/skills/plans-linear-sync/scripts/sync_plans_linear.py diff --workspace-dir ~/dev --all [--snapshot-dir <dir>] [--json]` | Deduplicates Git worktrees + includes opt-in non-Git folders |
| Direct GraphQL apply | `LINEAR_API_KEY=... python3 -B .agents/skills/plans-linear-sync/scripts/sync_plans_linear.py apply --root <repo-root> [--create-missing-projects] [--plan <plan-id>] [--json]` | Optional `projectCreate` -> parents -> children -> updates + readback |
| Multi-repo GraphQL apply | `LINEAR_API_KEY=... python3 -B .agents/skills/plans-linear-sync/scripts/sync_plans_linear.py apply --workspace-dir $WORKSPACE_DIR --all [--create-missing-projects] [--json]` | Skips `SKIPPED_DISABLED` and `SKIPPED_UNCONFIGURED` |
| Generate MCP action plan | `python3 -B .agents/skills/plans-linear-sync/scripts/sync_plans_linear.py mcp-plan --root <repo-root> --live-snapshot <snapshot.json> [--plan <plan-id>]` | Offline deterministic plan for OAuth `linear` MCP |
| Verify post-MCP readback | `python3 -B .agents/skills/plans-linear-sync/scripts/sync_plans_linear.py mcp-verify --root <repo-root> --expected-plan <mcp-plan.json> --live-snapshot <post-snapshot.json>` | Confirms `0` drift after MCP `save_issue` calls |

**Exit codes:** `0` = clean `diff` or `100%` verified readback with `0` conflicts; `1` = binding conflict, incomplete snapshot, failed mutation, or readback drift; `2` = invalid CLI arguments, malformed `.agents/plans-linear.json`, or missing `LINEAR_API_KEY` in `apply` mode.

## OAuth `linear` MCP Workflow (No `LINEAR_API_KEY` in Shell)

When running in Codex or Antigravity with an authenticated `linear` MCP server instead of `LINEAR_API_KEY`:

1. **Paginate complete live Linear snapshot (`includeArchived: true`) & hydrate truncated descriptions:**
   - Call `list_issue_statuses(team: "<team_key>")` (for example `"INA"`), and verify whether `<project>` exists via `get_project` / `list_projects`. If `<project>` does not exist yet, write `<snapshot.json>` with `"complete": true, "project_exists": false, "issues": []` and the team's `workflow_states`.
   - Otherwise call `list_issues(project: "<project>", includeArchived: true, limit: 250, fields: ["id", "uuid", "title", "description", "status", "statusType", "priority", "parentId"])`.
   - While `hasNextPage` is `true`, pass the returned `cursor` to `list_issues` until `hasNextPage` is `false`. For any issue whose `description` ends with `(truncated, use \`get_issue\` for full description)`, call `get_issue(id: "<issue-id>")` and replace its truncated preview with the full `description` before writing `<snapshot.json>` with `"complete": true` (see [schema-and-mappings.md](references/schema-and-mappings.md)).
2. **Build deterministic MCP action manifest (`mcp-plan`):**
   ```bash
   python3 -B .agents/skills/plans-linear-sync/scripts/sync_plans_linear.py mcp-plan \
     --root <repo-root> --live-snapshot <snapshot.json> [--plan <plan-id>] > <mcp-plan.json>
   ```
   - If `mcp-plan` exits `1` or reports non-empty `conflicts`, **STOP** and resolve the conflict before mutating Linear. For read-only previews, report the summary counts and stop here.
3. **Execute ordered `mcp_operations` (only when authorized):**
   - **Project creation first (`tool == "save_project"`, `kind == "create_project"`, emitted when `"project_exists": false`):** Call `save_project` with `op["arguments"]` (`{"name": "<project>", "addTeams": ["<team_key>"]}`).
   - **Parents next (`tool == "save_issue"`, `kind == "create_parent"`):** Call `save_issue` with `op["arguments"]` (`team`, `project`, `state`, `title`, `description`, `priority`; never pass `id` on create). Record the minted issue `uuid` returned for each parent `key`.
   - **Children second (`tool == "save_issue"`, `kind == "create_child"`):** Replace `"$PARENT_UUID:<key>"` in `op["arguments"]["parentId"]` with the minted UUID of `<key>` from the parent step (skip any child whose parent failed), then call `save_issue`.
   - **Updates & transition comments (`kind == "update"` and `tool == "save_comment"`):** Call `save_issue` with `op["arguments"]` (includes `id` and omits `priority` so human priority edits stay intact), and execute emitted `save_comment` operations (`issueId`, `body`).
4. **Re-fetch snapshot & verify convergence (`mcp-verify`):**
   - Re-run paginated `list_issues(project: "<project>", includeArchived: true, limit: 250, fields: ["id", "uuid", "title", "description", "status", "statusType", "priority", "parentId"])` across all pages (`hasNextPage == false`), hydrate any truncated `description` previews via `get_issue`, and write `<post-snapshot.json>`.
   - Run `mcp-verify --root <repo-root> --expected-plan <mcp-plan.json> --live-snapshot <post-snapshot.json>` and require exit code `0` before claiming synchronization complete.

## Common Mistakes

| Mistake | Fix |
| --- | --- |
| Calling `list_issues` without `includeArchived: true`, stopping after 50 issues, or leaving `… (truncated, use \`get_issue\` ...)` descriptions unhydrated | Always pass `includeArchived: true, limit: 250`, follow `cursor` until `hasNextPage == false` (`"complete": true`), and hydrate truncated descriptions via `get_issue`. |
| Dispatching `create_parent` and `create_child` `save_issue` calls in parallel | Execute all `create_parent` calls first, capture returned UUIDs, and substitute `$PARENT_UUID:<key>` in child `parentId` before calling child `save_issue`. |
| Adding extra metadata keys or passing `id` when creating an issue via `save_issue` | Linear MCP `save_issue` enforces `additionalProperties: false` and rejects `id` on create. Pass only the strict payload emitted by `mcp-plan`. |
| Stamping Linear issue identifiers into `plan.md` frontmatter | Never mutate `plan.md` for Linear IDs; Tier 1 `<!-- plans-linear-sync:v1 ... -->` inside Linear's description fence provides zero-Git-churn idempotency. |
| Promoting a `code_complete` plan on `branch: main` or with open `- [ ]` acceptance items to `Done` | `plan_scanner.py` promotes `code_complete` -> `completed` (`Done`) only when a feature branch/SHA is merged into `origin/main` with `0` blocked evidence rows and `0` unchecked acceptance items. |
| Mutating Linear during `--local-only` or failing code CI when Linear is unreachable | Skip live sync completely under `--local-only`; on missing auth or transient `429`/`5xx` in delivery hooks, log `LINEAR_SYNC_SKIPPED` in `delivery-ledger.md` and continue. |
