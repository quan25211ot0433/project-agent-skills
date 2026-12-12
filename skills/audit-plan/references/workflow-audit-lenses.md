# Pre-Implementation App-Workflow & Logic Audit Lenses

Reference checklist and payload schema for [SKILL.md](../SKILL.md) Step 2 parallel read-only App-Workflow Scouts and Step 4 `audit_plan.py stamp`.

## 1. Cross-App User & UI Workflow Lens

Verify every user-facing journey end-to-end across all touched surfaces (Web, Mobile, POS/Tablet/Kiosk, Admin):

- **Multi-app actor journeys:** Trace entry triggers, handoffs across apps (for example customer Web/Mobile booking -> POS check-in -> Admin settlement), and role-specific permissions per screen.
- **Screen & interaction state machines:** Confirm explicit handling for initial loading/skeleton, empty state, inline validation error, network/timeout retry UX, disabled double-submit controls, and optimistic UI rollback when the server rejects a mutation.
- **Navigation & deep-links:** Check route params, deep-link/universal-link fallbacks, modal/drawer dismissal back-stacks, and unauthenticated redirect return-URLs.
- **Form, locale & accessibility rules:** Check required/optional field parity with backend schemas, currency/timezone/i18n formatting, keyboard/focus order, and offline/reconnect draft preservation where applicable.

## 2. Domain Logic, API & Persistence Contract Lens

Verify business invariants, wire contracts, and data durability across client, API, and database layers:

- **DTO, schema & OpenAPI parity:** Confirm request/response shapes, enum values, nullability, and pagination/filter contracts match across shared schema packages, API controllers, OpenAPI specs, and client callers.
- **State-transition invariants:** Check allowed vs forbidden lifecycle transitions (for example `pending -> confirmed -> completed` vs cancelled/refunded states), monetary rounding/precision, and partial-operation edge cases.
- **Idempotency & concurrency safety:** Verify idempotency keys on mutating endpoints, duplicate-click/retry safety, database transaction boundaries, and row-level locking or optimistic version checks against race conditions.
- **Migration backward compatibility:** Ensure schema migrations follow expand-and-contract safety (nullable/default columns, non-blocking index creation, zero destructive column drops before readers migrate).
- **Asynchronous side effects:** Trace outbox events, webhooks, push/SMS/email notifications, cache invalidation, and audit-trail writes on both commit and rollback paths.

## 3. Tenant, Auth & Package-Boundary Lens

Verify multi-tenant security, authorization guards, data redaction, and monorepo dependency rules:

- **Tenant & shop isolation:** Confirm every query, mutation, unique lookup, background job, cache key, and file key scopes strictly by `shopId` / `tenantId` derived from authenticated context rather than unverified client input.
- **Authentication & RBAC guards:** Verify route/procedure auth middleware, role/capability enforcement, mutation actor ownership checks, and public-endpoint abuse/rate protections.
- **PII & secret redaction:** Ensure tokens, credentials, payment payloads, and customer PII are redacted from structured logs, error responses, and telemetry.
- **Monorepo package boundaries:** Enforce platform-shell separation (`@repo/web` Next.js-only, `@repo/mobile` and `@repo/tablet` native/tablet shells), forbid shared packages from importing apps or platform shells, preserve generated export-map ownership, and flag any new cycle risk (`pnpm check:package-cycles`, `pnpm check:boundaries`).

## 4. Execution & Verification Readiness Lens

Verify that an autonomous coding agent can execute and prove the plan cleanly without guesswork:

- **Declared manifest tasks vs invented commands:** Check every verification command in the plan against actual `package.json` scripts or repository verification runners (for example `pnpm verify:workspaces --workspace <pkg> --task <task> --dry-run`); replace invented script names with real declared tasks.
- **Disjoint phase & task ownership:** Confirm parallelizable tasks/phases touch disjoint files and serialize shared configs, generated outputs, and sequential migrations.
- **Stale file & symbol drift vs `HEAD`:** Cross-check `audit_plan.py inspect` `missing_paths` and verify referenced functions, classes, and callers against current `HEAD` (using `GitNexus` `context` / `impact` when configured, plus scoped `rg` checks) to catch renamed or deleted targets before coding starts.
- **`execution_gate` classification:**
  - `agent_code_ready`: Implementable and verifiable headlessly via unit/integration tests, typecheck, lint, build, and CI.
  - `needs_live_runtime_or_device`: Requires physical iOS/Android hardware, booted simulator/AVD/Maestro, live interactive PTY, or external browser/compose runtime unavailable in headless code lanes.
  - `needs_operator_or_credentials`: Blocked on external merchant/sandbox credentials, PATs, DNS/webhook tunnels, or manual operator provisioning.
  - `no_git_mutations_stop`: Explicitly restricted to read-only inspection or non-Git artifacts.

## Scout Finding Classification (`Tier 1` vs `Tier 3`)

Each scout classifies every finding into one of two buckets so the controller minimizes user interruptions:

1. **Tier 1 (`auto-recommended` / `project-default`, `0` user questions):** The repository codebase, manifests, schemas, or `AGENTS.md` / `docs/min-delivery.md` deterministically prove the right answer (stale path rename, real manifest task name, existing tenant guard helper, schema field name, `execution_gate`).
2. **Tier 3 (`user-selected`, batched into `1` single Q&A turn):** Genuine business, UX, pricing, compliance, or breaking-contract ambiguity where two or more product behaviors are plausible and codebase evidence cannot decide safely. Formulate 1 concise multiple-choice question with `(Recommended)` placed first.

## `audit_plan.py stamp --payload <file.json>` Schema

Pass a UTF-8 JSON file matching this structure to `python3 -B <skill-dir>/scripts/audit_plan.py stamp --root "<linked-wt>" --plan "<target>" --payload "<decisions.json>" --json`:

```json
{
  "execution_gate": "agent_code_ready",
  "audited_at": "2026-12-12",
  "clarified_workflows": [
    {
      "title": "POS & Web Partial Refund Workflow",
      "flow": "POS cashier submits partial refund with idempotency key -> API locks order row scoped by shopId -> ledger records refund and proportionally reverses loyalty points -> Web order detail reflects refunded line items.",
      "edge_cases": [
        "Duplicate tap or network retry with same idempotency key returns original refund receipt without double-debiting.",
        "Concurrent full-void attempt while partial refund is in flight fails with 409 CONFLICT and rolls back optimistic UI.",
        "Orders paid across split tenders refund card balance only after cash drawer confirmation."
      ]
    }
  ],
  "selected_answers": [
    {
      "stage": "Path & Script Audit",
      "question": "Verification script for @repo/schema",
      "answer": "(Recommended) pnpm verify:workspaces --workspace @repo/schema --task test --task typecheck",
      "source": "auto-recommended",
      "rationale": "Verified declared tasks in packages/schema/package.json"
    },
    {
      "stage": "Workflow Audit",
      "question": "Loyalty point handling on partial refund",
      "answer": "(Recommended) Reverse points proportionally to refunded subtotal",
      "source": "user-selected",
      "rationale": "Confirmed by user in single-batch upfront audit Q&A"
    }
  ]
}
```
