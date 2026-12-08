---
name: one-gate
description: "Use when starting a new feature, refactor, or bounded change where the user wants a single upfront approval checkpoint instead of multi-turn brainstorming, plan review, and manual shipping handoffs."
user-invocable: true
argument-hint: "[--preset ship-and-clean | pr-only | local-only] [--interactive] <task-brief>"
---

# One-Gate Delivery (`one-gate`)

Compress `brainstorming -> writing-plans -> min-delivery -> ship-to-main -> clean-worktree` into **at most 1 discovery question + 1 unified approval gate** backed by an explicit **Authority Preset**, silent Tier 1 `(Recommended)` auto-selection (`.agents/skills/min-delivery/references/auto-recommended.md`), and deterministic `pnpm delivery:autopilot` subcommands (or portable `min-delivery` fallbacks) across **Codex** and **Antigravity**.

Resolve `<worktree-root>` via `git rev-parse --show-toplevel` and read `<worktree-root>/AGENTS.md` plus `<worktree-root>/docs/min-delivery.md` (when present) before acting. When the user passes `--interactive` (or invokes `/grill-me`), suspend Tier 1/Tier 2 batching and run step-by-step interactive Q&A while still emitting the end-of-run **Selected Answers** report.

## 1. Stage 1 — Scout & Tier 1 Auto-Recommended Discovery (`0–1` Turn)

1. Inspect relevant docs, source files, and nearby tests first; resolve every discoverable technical, approach, section-check, and execution-handoff choice silently via **Tier 1 `(Recommended)`** (`0` extra turns; log each decision as `auto-recommended` or `project-default`).
2. Classify risk track (`Track 1 -> Track 2 -> Track 3`, strictly one-way) per `docs/ai-delivery-workflow.md` and `scripts/ci/classify-change-risk.cjs` when present (`Track 1`: `<= 3` files, `<= 1` workspace, `<= 400` LOC, non-binary, zero Track 3 triggers; otherwise `Track 2`/`Track 3`). If selecting from a roadmap queue with `scripts/delivery/plan-execution-capability.mjs`, honor `agent_code_ready` filtering.
3. Ask **at most 1 turn** of clarifying questions covering only **Tier 3** undiscoverable product, pricing, compliance, UX, or breaking public-contract ambiguity (`0` turns when discoverable).

## 2. Stage 2 — Single Approval Packet (`Design + Plan + Selected Answers Preview + Preset`)

Produce the complete reviewable contract in **one pass** before asking for approval:

- **Track 1 (`<= 3` files, zero Track 3 triggers):** Present a concise inline bounded design (goal, exact files, tests, verification commands) directly in chat without creating a `plans/active/` folder.
- **Track 2 & Track 3:** Isolate in a linked worktree first (`pnpm delivery:autopilot prepare-worktree --slug <slug> --runtime <codex|antigravity|orca> --session <session-id> --track <2|3> --preset local-only --sweep-merged`, or portable `git worktree add -b feat/<slug> <sibling-wt> origin/main` when `delivery:autopilot` is absent), write `plans/active/<YYMMDD-HHMM-slug>/{design.md,plan.md,delivery-ledger.md}` (plus optional disjoint `phase-NN-*.md` files), run `node scripts/validate-plans.mjs plans/active` and `pnpm docs:verify` when present (plus 4-lens red-team plan review for Track 3), and link the artifacts in chat.
- **Pre-Execution `Selected Answers` Preview:** Include the `Selected Answers (Auto-Recommended Defaults)` table showing every Tier 1 `auto-recommended` and `project-default` choice made so far so the user can approve or override any row in the same reply.

Ask for **1 unified approval** paired with an explicit **Authority Preset** (`local-edit < commit < push+PR < merge < deploy`):

| Preset | Authorized Ceiling | Worktree Disposition |
| --- | --- | --- |
| `ship-and-clean` *(Recommended)* | `local-edit` + `commit` + `push+PR` + non-destructive runner wake (`manage.sh start`, `mode self-hosted` on Type C) + `squash-merge` + Stage 6 + CWD-safe retirement (never `deploy` or `manage.sh up/down`) | Deletes disposable `.tmp/worktrees/<slug>`; parks live session/Orca CWD cleanly on detached `origin/main` + deletes feature branches |
| `pr-only` (`--no-merge`) | `local-edit` + `commit` + `push+PR` + non-destructive runner wake; stops at green PR CI | Preserves worktree & branch on disk |
| `local-only` (`--local-only`) | `local-edit` + verified local `commit`; zero remote push/PR/merge | Preserves worktree & branch on disk |

**HARD GATE:** Stop and wait for the user's explicit approval + preset selection (`user-selected`) before writing application code.

## 3. Stage 3 — Uninterrupted Execution (`pnpm delivery:autopilot` or Portable Fallback)

Once approved, execute continuously to the preset ceiling without routine check-ins:

1. **Worktree & Custody Intake:**
   - **Autopilot repo (`delivery:autopilot` in `package.json`):** `pnpm delivery:autopilot prepare-worktree --slug <slug> --runtime <codex|antigravity|orca> --session <session-id> --track <1|2|3> --preset <ship-and-clean|pr-only|local-only> [--plan <plan.md>] [--sweep-merged]`.
   - **Portable fallback (when `pnpm delivery:autopilot` is absent):** Create or reuse an isolated linked Git worktree off `origin/main` (`git worktree add -b feat/<slug> <wt> origin/main`) without mutating the primary checkout.
2. **TDD Implementation, Verification & 1x Independent Review:**
   - Run upstream symbol impact analysis (`GitNexus` when configured) before editing symbols, implement tasks with strict `RED -> GREEN` TDD (parallelizing disjoint tasks via `Model: "inherit"` subagents when beneficial), run required project verification gates (`docs/min-delivery.md` or portable `min-delivery` test/typecheck/lint/build gates), generate strict PR verification bullets (`pnpm delivery:receipt --format-pr-block` + `pnpm delivery:autopilot preflight --worktree <wt> --session <session-id> --body-file <pr-body.md> --run-gates` when present), run 1x independent read-only review, and create atomic conventional commits.
   - *(If `preset === "local-only"`, stop here and emit the final report + **Selected Answers** table.)*
3. **PR Publication & CI (`pr-only` / `ship-and-clean`):**
   - Run `pnpm delivery:autopilot publish-pr --worktree <wt> --session <session-id> --title "<type>: <summary>" --body-file <pr-body.md>`, or portable `git push -u origin <branch>` + `gh pr create --base main` + `gh pr checks --watch` (`>= 1` executed passing check; `0` runs is unverified).
   - *(If `preset === "pr-only"`, stop here and report PR URL + CI run IDs + **Selected Answers** table.)*
4. **Squash-Merge, Stage 6 & CWD-Safe Retirement (`ship-and-clean`):**
   - Run `pnpm delivery:autopilot merge-and-stage6 --worktree <wt> --session <session-id> --delete-remote-branch` (completing sibling `$VERIFY_WT` Stage 6 + `node scripts/delivery/close-merged-plan.mjs --retire-mode=auto --delete-remote-branch` on `STAGE6_SIBLING_REQUIRED`), or portable `gh pr merge --squash` + post-merge `origin/main` verification + `worktree-preflight.py`-guarded non-force worktree/branch retirement (`ship-to-main` / `clean-worktree`).

## 4. Mandatory End-of-Run `Selected Answers` Report & Guardrails

- **End-of-Run `Selected Answers` Table:** Conclude every completion, pause, or blocker report (and `delivery-ledger.md` / Linear `[Report]` finalization when enabled) with `### Selected Answers` listing `# | Stage | Question / Decision | Selected Answer | Source | Rationale / Override Note` (`auto-recommended`, `user-selected`, or `project-default`).
- **Unified Retry Budget:** Max `2` cause-aligned repairs -> `1` read-only diagnostic advice -> `1` final repair -> **HARD STOP**.
- **Safety Boundaries:** Never infer ungranted authority rungs (`deploy`, `manage.sh up/down`), and fail closed on `PRIMARY_CHECKOUT_READ_ONLY`, `ACTIVE_FOREIGN_CUSTODY`, `RUNNER_SETUP_REQUIRED`, semantic merge conflicts, or non-allowlisted ignored files.
