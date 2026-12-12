---
name: audit-plan
description: "Use when auditing or validating a plan before coding for app workflows, logic, stale paths, or gaps."
user-invocable: true
argument-hint: "[--dry-run|--auto-deliver] [--preset ship-and-clean|pr-only|local-only] <plan>"
---

# Pre-Implementation Plan & App-Workflow Audit (`audit-plan`)

Validate an implementation plan bundle (`plans/active/<slug>/{design.md,plan.md,delivery-ledger.md}` + optional `phase-*.md`) or standalone plan file against live codebase reality, cross-app user journeys, and domain invariants before writing application code.

Resolve `WORKTREE_ROOT="$(git rev-parse --show-toplevel)"` and read `$WORKTREE_ROOT/AGENTS.md` plus `$WORKTREE_ROOT/docs/min-delivery.md` (when present; otherwise apply the portable `min-delivery` contract). Resolve `<skill-dir>` from `$WORKTREE_ROOT/.agents/skills/audit-plan` when installed locally or from this `SKILL.md`'s directory.

## Step 1: Deterministic Structural & Path Inspection (`0` Writes)

Run the stdlib inspector first without mutating disk:

```bash
python3 -B <skill-dir>/scripts/audit_plan.py inspect --root "$WORKTREE_ROOT" --plan "<plan-path-or-slug>" --json
```

Review the JSON output for:
- `frontmatter` (`status`, `track`, `execution_gate`, `audit_status`), `tasks`, and `acceptance` checkbox counts.
- `evidence_valid`: 4-row `## Evidence` table (`local`, `ci`, `deployed`, `observed`) with non-placeholder evidence cells.
- `touched_workspaces` (`apps/<name>`, `packages/<name>`) and `missing_paths` (stale or nonexistent modified paths, while `Create:` / `(new)` files are excluded automatically).
- `unresolved_markers` (`[OPEN_QUESTION]`, `TBD`, `TODO`).

## Step 2: Parallel 4-Lens Read-Only App-Workflow Scouts

Dispatch parallel read-only subagent scouts (`Model: "inherit"` on Antigravity `invoke_subagent` — never downgrading to `"flash"` or `"flash_lite"`; active session or live-catalog coding model `gpt-6-luna` / `gpt-5.6-terra` on Codex) covering the 4 lenses in [workflow-audit-lenses.md](references/workflow-audit-lenses.md):

1. **Cross-App User & UI Workflows:** Actor journeys (Web/Mobile/POS/Admin), loading/empty/error/retry/optimistic-rollback states, deep-links, and form/i18n rules.
2. **Domain Logic, API & Persistence Contracts:** DTO/schema/OpenAPI parity, state-transition invariants, idempotency, concurrency locks, backward-compatible migrations, and outbox/notification side effects.
3. **Tenant, Auth & Package Boundaries:** `shopId`/`tenantId` scoping, RBAC/JWT/ownership guards, PII/secret redaction, and monorepo package import boundaries.
4. **Execution & Verification Readiness:** Real `package.json` tasks vs invented scripts, disjoint phase file ownership, symbol/caller existence (`GitNexus` `context` / `impact` when configured), and `execution_gate` (`agent_code_ready` vs `needs_live_runtime_or_device` / `needs_operator_or_credentials`).

Keep trivial single-workspace plans inline when subagent overhead exceeds scouting value.

## Step 3: Tier 1 Auto-Resolution & Single-Batch Tier 3 Q&A Gate

Apply `.agents/skills/min-delivery/references/auto-recommended.md` strictly:

- **Tier 1 (`0` pauses):** Silently resolve every codebase-discoverable issue (stale file paths, exact workspace verification commands, existing DTO/helper names, package boundary fixes, `execution_gate`) via `(Recommended)` and record each as `auto-recommended` or `project-default`.
- **Tier 3 (`<= 1` batch; `--interactive` / `/grill-me` opt-out):** Consolidate **100% of genuine confusing business, UX, pricing, compliance, or cross-app workflow ambiguities** into **1 single multi-question batch** after Steps 1–2 complete (placing `(Recommended)` first on every option; ask **`0` questions** when no Tier 3 ambiguity exists; run one-by-one post-scouting Q&A only when `--interactive` or `/grill-me` is explicitly requested). Record answers as `user-selected`.
- **`--dry-run` stop:** When `--dry-run` is active, output the structured audit report + `### Selected Answers` table and **STOP** with `0` disk or Git writes.

## Step 4: Linked-Worktree Isolation & Atomic Stamping

1. **Enforce linked-worktree isolation & preset default:** Never mutate a protected primary checkout (`PRIMARY_CHECKOUT_READ_ONLY`, `exit 2`). Resolve `--preset`: standalone `/audit-plan` defaults to `local-only`; explicit `--auto-deliver` defaults to `ship-and-clean` unless narrowed via `--preset pr-only | local-only`. If `$WORKTREE_ROOT` is the primary checkout, create or claim an isolated linked worktree first (`pnpm delivery:autopilot prepare-worktree --slug <slug> --runtime <codex|antigravity|orca> --session <session-id> --track <2|3> --preset <resolved-preset> [--plan <plan.md>] --sweep-merged`, or portable `git worktree add -b feat/<slug> <linked-wt> origin/main`). Fail closed on `ACTIVE_FOREIGN_CUSTODY`.
2. **Repair plan drift & stamp readiness:** Inside `<linked-wt>`, fix any confirmed stale paths, missing `## Evidence` rows (`pass`/`blocked` rows require Markdown links), invented script names, or leftover `[OPEN_QUESTION]`/`TBD`/`TODO` markers in the plan markdown, write `<decisions.json>` matching [workflow-audit-lenses.md](references/workflow-audit-lenses.md), and run:
   ```bash
   python3 -B <skill-dir>/scripts/audit_plan.py stamp --root "<linked-wt>" --plan "<plan-path-or-slug>" --session "<session-id>" --payload "<decisions.json>" --json
   ```
   This verifies `0` remaining markers/missing paths/invalid evidence (`UNRESOLVED_PLAN_GAPS`) and atomically stamps `## Clarified App Workflows & Edge Cases` in `design.md` (or `plan.md`), `audit_status: certified` + `audited_at` + `execution_gate` in `plan.md`, and `### Selected Answers` in `delivery-ledger.md` (or `plan.md`).
3. **Validate plan & docs contracts:** Run `node scripts/validate-plans.mjs "<plan-dir-or-file>"` and `pnpm docs:verify` when present. When `.agents/plans-linear.json` sets `"enabled": true` and remote sync is authorized (never under `--dry-run` or `--preset local-only`), run `.agents/skills/plans-linear-sync/scripts/sync_plans_linear.py` (recording `LINEAR_SYNC_SKIPPED` in `delivery-ledger.md` if unavailable).

## Step 5: Optional `--auto-deliver` Handoff & `Selected Answers` Report

- If `--auto-deliver` was passed and `execution_gate == "agent_code_ready"`, invoke `auto-deliver-plan` immediately inside `<linked-wt>` passing the resolved `plan_path` from `audit_plan.py` and `--preset <resolved-preset>` (never self-escalating above the user's authorized rung on `local-edit < commit < push+PR < merge < deploy`).
- Conclude every run with the stamped audit verdict (`audit_status`, `execution_gate`, repaired paths, clarified workflows) and mandatory `### Selected Answers` table (`# | Stage | Question / Decision | Selected Answer | Source | Rationale / Override Note`, or `- **Selected answers:** None` when `0` decisions occurred).

## Rationalization Prevention

| Excuse | Reality |
| --- | --- |
| "The plan looks clear enough; I'll clarify edge cases while coding" | Mid-coding workflow surprises cause half-built rewrites. Run `audit_plan.py inspect` + 4-lens scouts and stamp `## Clarified App Workflows & Edge Cases` before touching code. |
| "I'll ask clarifying questions one by one across 4 turns" | Sequential question drip wastes user attention. Silently resolve Tier 1 facts from code and batch 100% of Tier 3 ambiguities into **1 single Q&A turn**. |
| "It's just markdown stamping, so editing `plans/active/` in the primary checkout is harmless" | Primary checkouts are read-only (`PRIMARY_CHECKOUT_READ_ONLY`, `exit 2`). Always stamp inside an isolated linked worktree. |
| "Every backticked path that doesn't exist is a new file" | Renamed or deleted targets masquerade as missing paths. Only explicit `Create:` / `(new)` targets are new; verify every modified path and symbol against `HEAD`. |

## Red Flags — STOP

- Stamping `audit_status: certified` while unresolved `[OPEN_QUESTION]`, `TBD`, `TODO` markers, broken `missing_paths`, or invalid 4-row `## Evidence` tables remain
- Mutating files in a protected primary checkout (`PRIMARY_CHECKOUT_READ_ONLY`) or under `ACTIVE_FOREIGN_CUSTODY`, or writing to disk during `--dry-run`
- Asking the user Tier 1 questions answerable from `package.json`, schemas, or source files, or splitting Tier 3 ambiguities across multiple turns
- Downgrading scout subagents from `Model: "inherit"` to `"flash"` / `"flash_lite"`, or self-escalating `--preset` authority on `--auto-deliver`
