# Configuration, Fence Markers, State Mappings & MCP Contract

Reference specification for `skills/plans-linear-sync/`. All runtime modules (`discovery.py`, `plan_scanner.py`, `reconciler.py`, `linear_graphql.py`, `sync_plans_linear.py`, `install_skill.py`) use Python 3.11+ standard library only (`python3 -B`).

---

## 1. Per-Repository Configuration (`.agents/plans-linear.json`)

```json
{
  "schema_version": 1,
  "enabled": true,
  "repo_key": "quan25211ot0433/monorepoInailsokit",
  "team_key": "INA",
  "project": "inailso",
  "plan_dirs": ["plans/active", "plans/proposals", "plans"],
  "archive_dir": "plans/archive",
  "legacy_seed_path": ".agents/plans-linear-seed.json",
  "plan_filenames": ["plan.md"],
  "parent_only_plan_globs": []
}
```

### Validation & Discovery Rules (`discovery.py`)

- **Allowed keys (`schema_version == 1`):** `schema_version`, `enabled`, `repo_key`, `team_key`, `project`, `plan_dirs`, `archive_dir`, `legacy_seed_path`, `plan_filenames`, `parent_only_plan_globs`. Unknown keys, duplicate JSON keys, symlinked config files, absolute paths, or `..` path traversal raise `ConfigError` (`exit 2`).
- **Defaults when omitted:**
  - `repo_key`: derived from `git remote get-url origin` (`<owner>/<repo>`), falling back to directory name.
  - `plan_dirs`: `["plans/active", "plans/proposals", "plans"]` (when scanning root `plans/`, reserved container subdirectories `active`, `proposals`, `reports`, `journals`, `archive`, `templates` are not treated as plan IDs).
  - `archive_dir`: `"plans/archive"`.
  - `legacy_seed_path`: `null`.
  - `plan_filenames`: `["plan.md"]` (non-empty list of clean `.md` basenames checked in order per plan folder, e.g. `["plan.md", "roadmap.md"]`).
  - `parent_only_plan_globs`: `[]` (`fnmatchcase` basename globs matched against `plan_id`, e.g. `["*-s[0-9][0-9][0-9]-*"]`).
- **Opt-in non-Git folders & nested Git repositories:**
  - A non-Git directory (`is_git_repo = false`) is discovered in `--root` and `--workspace-dir ... --all` modes **only** when `.agents/plans-linear.json` exists as a regular file and no enclosing Git repository wraps the directory (subdirectories inside a Git repository are rejected).
  - Workspace scans continue descending (`depth 1..3`) so an opted-in non-Git parent folder (e.g. `supermarket`) coexists cleanly with nested Git repositories inside it (e.g. `supermarket/hqposvb6`). Non-Git targets skip `git` and `gh` subprocess probes (`effective_status == declared_status`).
- **Opt-out & unconfigured repositories (`--workspace-dir $WORKSPACE_DIR --all`):**
  - `"enabled": false` -> `skipped_reason = "SKIPPED_DISABLED"`.
  - Missing `.agents/plans-linear.json`: auto-matches if the Git directory name or `origin` remote basename matches an existing Linear project in `known_linear_projects`; otherwise emits `skipped_reason = "SKIPPED_UNCONFIGURED"` unless `--create-missing-project` is explicitly passed (`apply --create-missing-projects` provisions missing Linear projects only for configured/matched targets and still skips unconfigured repositories).
- **Linked-worktree deduplication:** Workspace scans (`depth 1..3`) resolve `realpath(git rev-parse --git-common-dir)` and collapse multiple checkouts of the same repository to one `RepoTarget`, preferring checkouts with `.agents/plans-linear.json` > checkouts on `main`/`master` > lexicographically first path.
- **Git tracking requirement:** Opted-in Git repositories must un-ignore `.agents/plans-linear.json` (plus `.agents/plans-linear-seed.json` and `.agents/skills/plans-linear-sync/**` where `.agents/*` is ignored) in `.gitignore` so `worktree-preflight.py` observes zero unknown ignored files.

---

## 2. Legacy Seed Map & Pruned Plans (`.agents/plans-linear-seed.json`)

Used for one-time adoption of pre-existing Linear issues created before fenced markers existed, and for closing bound issues whose completed plan directories were later pruned from Git:

```json
{
  "schema_version": 1,
  "bindings": {
    "261011-0730-linear-portfolio-delivery#root": "INA-1410",
    "261011-0730-linear-portfolio-delivery#phase-01-foundation": "INA-1411"
  },
  "pruned_plans": [
    {
      "plan_id": "261002-1641-separate-service-subscriptions",
      "title": "Separate Service Subscriptions",
      "rel_path": "plans/archive/261002-1641-separate-service-subscriptions/plan.md",
      "effective_status": "completed",
      "priority_code": "P1",
      "pr_number": 113,
      "summary_line": "Completed and pruned from Git plans tree.",
      "phases": [
        {
          "phase_id": "phase-01-schema",
          "phase_num": "01",
          "title": "Schema & Entitlements",
          "effective_status": "completed"
        }
      ]
    }
  ]
}
```

- Seed bindings map `"<plan_id>#root"` or `"<plan_id>#<phase_id>"` to a Linear issue identifier (`"INA-1410"`) or UUID. On first update, `reconciler.py` writes the Tier 1 fence into the issue description so future runs bind directly via Tier 1.

---

## 3. Lifecycle Normalization & Merge Promotion (`plan_scanner.py`)

### Status Token Normalization

Fenced code blocks (` ``` ` / `~~~`) are stripped before parsing headings, checkboxes, `## Phases`, or `## Evidence` tables.

| Canonical `effective_status` | Accepted Frontmatter / Inline / Table Tokens |
| --- | --- |
| `pending` | `pending`, `todo`, `backlog`, `planned`, `draft` |
| `blocked` | `blocked`, `hold`, `on_hold`, `on-hold`, `on hold` |
| `in_progress` | `in_progress`, `in-progress`, `in progress`, `active`, `partial`, `scout`, `source-verified-live-unobserved`, `wip` |
| `code_complete` | `code_complete`, `code-complete`, `code complete`, `in_review`, `in-review`, `in review`, `review` |
| `completed` | `completed`, `complete`, `done`, `merged`, `retained` |
| `cancelled` | `cancelled`, `canceled`, `superseded`, `retired`, `abandoned`, `deleted` |

- **Precedence:** Explicit `delivery_state: code_complete` overrides `status: in_progress` or `status: completed` when live runtime verification remains open. Frontmatter-less `plan.md` files fall back to inline `Status:` / `Delivery State:` lines (first 30 lines), then checkbox counts (`0/N` -> `pending`, `1..N-1/N` -> `in_progress`, `N/N` -> `code_complete`).
- **Strict 4-Condition Merge Promotion (`code_complete` -> `completed`):**
  1. `branch` is a non-default feature branch (`not in {"", "-", "main", "master", "HEAD"}`) or `head_sha` is set.
  2. Branch ref, `head_sha`, or merged PR `mergeCommit.oid` is an un-reverted ancestor of `origin/main` (or default base ref).
  3. `## Evidence` table contains zero `blocked` state rows.
  4. `## Acceptance` / `## Acceptance Criteria` contains zero unchecked `- [ ]` items (`criteria_total == 0 or criteria_checked == criteria_total`).
- **Root-Level Plan Bundles (`plans/plan.md`):** When a configured `plan_dir` directly contains a file matching `plan_filenames` (for example `plans/plan.md` alongside `plans/phase-*.md`), `plan_scanner.py` emits a canonical bundle with `plan_id = "<project-slug>-master-plan"` and attaches sibling `phase-*.md` files.
- **Phase Sub-Issues (`phase-NN-*.md`) & `parent_only_plan_globs`:** Synced when `phase-*.md` files exist in the plan folder. Status resolves in priority order: (a) phase frontmatter `delivery_state` / `status`, (b) parent `## Phases` table status cell, (c) phase checkbox ratio + parent terminal (`completed` / `cancelled`) inheritance. When `plan_id` matches any pattern in `parent_only_plan_globs`, `reconciler.py` skips child sub-issue emission (`0` child issues) and rolls up `* **Phases:** \`<done>/<total> completed\`` inside the parent description fence immediately after `* **Lifecycle:**`.
- **Archive Closure:** Prior to archive scanning, `extract_bound_plan_ids(repo_key, live_issues, seed_map)` collects all Tier 1–3 bound `plan_id`s so bound plans moved into `plans/archive/` scan and transition to `Done`, while unbound historical archives remain excluded unless `--include-archive` or `--plan <plan-id>` is passed.

---

## 4. Linear Workflow State & Priority Mapping (`reconciler.py`)

| Effective Git State | Preferred Linear State Name | Linear State `type` Fallback | Initial Create `priority` | Update `priority` |
| --- | --- | --- | --- | --- |
| `pending` | `Backlog` | `backlog` | `P0`->`1`, `P1`->`2`, `P2`->`3`, `P3`->`4`, unset->`0` | Unchanged (`None`) |
| `blocked` | `Todo` | `unstarted` | Same initial mapping (`0..4`) | Unchanged (`None`) |
| `in_progress` | `In Progress` | `started` | Same initial mapping (`0..4`) | Unchanged (`None`) |
| `code_complete` | `In Review` (then `In Progress`) | `started` | Same initial mapping (`0..4`) | Unchanged (`None`) |
| `completed` | `Done` | `completed` | Same initial mapping (`0..4`) | Unchanged (`None`) |
| `cancelled` | `Canceled` / `Cancelled` | `canceled` | Same initial mapping (`0..4`) | Unchanged (`None`) |

---

## 5. Three-Tier Binding, Description Fence & Conflict Codes

Each synchronizable item uses canonical key `<plan_id>#root` (parent `plan.md`) or `<plan_id>#<phase_id>` (`phase-NN-*.md`).

1. **Tier 1 — Embedded Fence Marker (Primary):** Matches `repo`, `plan`, and `phase` inside `<!-- plans-linear-sync:v1 {...} -->` within `<!-- plans-linear:start --> ... <!-- plans-linear:end -->`.
2. **Tier 2 — Legacy Seed Map:** Matches `seed_map["<plan_id>#<phase_id>"]` by Linear issue `identifier` (e.g. `INA-1410`) or `id` UUID when no foreign Tier 1 marker is present.
3. **Tier 3 — Crash-Recovery Title Token:** Matches unambiguous `(<plan_id>)` on root issues (excluding `[Phase ` titles) and `[Phase <NN>]`, `[<NN>.`, or `(<phase_id>)` on child issues whose `parentId` matches the bound parent issue.

### Conflict Codes (`exit 1`)

- `CONFLICT_AMBIGUOUS_BINDING:<key>` — More than one live Linear issue matches `<key>` (or two keys contend for the same issue); `reconciler.py` skips mutating that plan/children until disambiguated.
- `CONFLICT_INCOMPLETE_SNAPSHOT:<key>` — An unbound item requires `create_parent` / `create_child` while `snapshot_complete` is `false`; all creates are refused to prevent duplicate issues.

### Managed Description Fence & Receipt Comment Format

New issue titles default to `[Plan] <Plan Title> (<plan_id>)` and `[Phase <NN>] <Phase Title> (<plan_id>)`. Existing bound issues keep human-edited titles unless `--sync-titles` is supplied. `merge_description_fence` replaces **only** the `<!-- plans-linear:start --> ... <!-- plans-linear:end -->` span (or appends `\n\n<fence>` on first adoption), preserving surrounding human Markdown byte-for-byte:

```markdown
<!-- plans-linear:start -->
<!-- plans-linear-sync:v1 {"digest":"8f3a19c24b10","phase":"root","plan":"261106-1554-upstream-security-migration","repo":"quan25211ot0433/monorepoInailsokit"} -->
### Canonical Plan Sync
- **Source:** `plans/active/261106-1554-upstream-security-migration/plan.md`
- **Lifecycle:** `in_progress` | **Tasks:** `14/18` | **Acceptance:** `2/3`
- **Branch / PR:** `feat/security-checkpoint` | PR `#209`
- **Summary / Next:** Complete Checkpoint 3 retirement onto React Navigation v7
<!-- plans-linear:end -->
```

When an update changes workflow state (or changes `digest` with `--comment-checkpoints`), `reconciler.py` emits a deduplicated transition comment carrying `<!-- plans-linear-receipt:v1 {"digest":"...","to_state":"..."} -->`. If that receipt marker already exists on the issue's comments, `comment_body` is `null` (`0` duplicate comments on retry).

---

## 6. Live Snapshot JSON, Project Provisioning & `mcp-plan` / `mcp-verify` Contract

### Missing-Project `diff` Preview & GraphQL `apply --create-missing-projects`

- **Read-only `diff` preview:** When a configured `project` does not yet exist in `fetch_team_context(team_key)`, `diff` synthesizes an empty complete snapshot using the team's `workflow_states` and reports `"project_will_be_created": true` (`false` when the project already exists) without failing or mutating Linear.
- **GraphQL `apply`:** Without `--create-missing-projects`, `apply` fails closed (`exit 1`) when a configured project is absent from Linear. With `--create-missing-projects`, `LinearGraphQLClient.ensure_project(team_key, project_name)` matches existing projects case-insensitively and executes `projectCreate(input: { name: $name, teamIds: [$teamId] })` once when missing, recording `"project_created": true` (`false` when reused) in the repository receipt before creating issues and running readback verification.

### Input `<snapshot.json>` Shape (Normalized from `linear` MCP or GraphQL)

```json
{
  "complete": true,
  "hasNextPage": false,
  "project_exists": true,
  "team": {"id": "team-ina-uuid", "key": "INA", "name": "InailsoSysTeam"},
  "project": {"id": "proj-inailso-uuid", "name": "inailso"},
  "workflow_states": [
    {"id": "state-uuid-1", "name": "Backlog", "type": "backlog"},
    {"id": "state-uuid-2", "name": "Todo", "type": "unstarted"},
    {"id": "state-uuid-3", "name": "In Progress", "type": "started"},
    {"id": "state-uuid-4", "name": "In Review", "type": "started"},
    {"id": "state-uuid-5", "name": "Done", "type": "completed"},
    {"id": "state-uuid-6", "name": "Canceled", "type": "canceled"}
  ],
  "issues": [
    {
      "id": "INA-1410",
      "uuid": "00000000-0000-4000-8000-000000001410",
      "title": "[Plan] Portfolio Delivery (261011-0730-linear-portfolio-delivery)",
      "description": "Human notes stay intact.",
      "status": "In Progress",
      "statusType": "started",
      "priority": 2,
      "parentId": null,
      "comments": []
    }
  ]
}
```

- When collecting `issues` via OAuth `linear` MCP `list_issues`, always pass `includeArchived: true`, `limit: 250`, and `fields: ["id", "uuid", "title", "description", "status", "statusType", "priority", "parentId"]`, paginating `cursor` until `hasNextPage == false` before setting `"complete": true` / `"hasNextPage": false`.
- `list_issues` truncates descriptions longer than ~300 characters with `… (truncated, use \`get_issue\` for full description)`. Always hydrate truncated issue descriptions via `get_issue` before writing `<snapshot.json>`; `normalize_snapshot_dict` rejects truncated previews (exit code `2`) to prevent stripping `<!-- plans-linear:end -->` fences or human prose.
- For offline multi-repository `diff --workspace-dir $WORKSPACE_DIR --all --snapshot-dir <dir> --json`, store per-project snapshots at `<dir>/linear-snapshot-<project>.json`.

### `mcp-plan` Action Envelope (`mcp_operations`)

- When the input `<snapshot.json>` sets `"project_exists": false` (meaning the target Linear project does not yet exist; defaults to `true` when omitted), `mcp-plan` prepends `{"tool": "save_project", "action_key": "<project>#project", "kind": "create_project", "arguments": {"name": "<project>", "addTeams": ["<team_key>"]}}` at `mcp_operations[0]` ahead of any issue operations.
- Issue `mcp_operations` entries are ordered deterministically: `create_parent` (`tool: "save_issue"`) -> `create_child` (`tool: "save_issue"`) -> `update` (`tool: "save_issue"`) and deduplicated transition/checkpoint comments (`tool: "save_comment"`).
- Every `save_issue` `arguments` object contains **only** schema-valid `linear` MCP `save_issue` parameters (`team`, `project`, `state`, `title`, `description`, `priority`, `parentId`, plus `id` strictly on `update` operations — zero unknown keys so `additionalProperties: false` succeeds). Every `save_comment` `arguments` object contains only `{"issueId", "body"}`.
- When a `create_child` operation depends on a newly planned `create_parent` operation in the same run, `arguments.parentId` holds `"$PARENT_UUID:<plan_id>#root"`. Execute `create_parent` first, substitute the newly minted parent `uuid`, then execute `create_child`.
- After all `mcp_operations` finish, collect a fresh complete `<post-snapshot.json>` (`includeArchived: true`, `hasNextPage == false`) and run `mcp-verify` (`exit 0` proves `0` remaining drift and `0` conflicts).
