# Auto-Recommended Decision, 1-Gate Approval, and Selected Answers Contract

Use this shared contract across [Min Delivery](../SKILL.md), sibling delivery/cleanup skills, and composed `superpowers:*` owners to eliminate repetitive `(Recommended)` prompt churn while preserving intent approval, monotonic authority boundaries, and end-of-run auditability.

## Opt-out (`--interactive` / `/grill-me`)

- **Default ON:** Auto-Recommended mode is active by default across Codex and Antigravity runs.
- **Explicit interactive opt-out:** When the user passes `--interactive`, invokes `/grill-me`, or explicitly requests manual step-by-step review checkpoints, suspend Tier 1/Tier 2 batching and run interactive Q&A. Still emit the mandatory end-of-run **Selected Answers** report recording every `user-selected` decision.

## Three-tier decision predicate

| Tier | Observable Predicate | Required Agent Action |
| --- | --- | --- |
| **Tier 1: Silent Auto-Select `(Recommended)` (`0` pauses)** | Codebase-discoverable technical choices (file layout, module boundaries, risk track `1/2/3`, existing helpers, verification lanes); standing repository defaults declared in `<worktree-root>/docs/min-delivery.md` (such as single-pass `--no-follow-up`); composed `superpowers:brainstorming` routine clarifications, `2–3` approach comparisons, and per-section `"looks right?"` checks; `superpowers:writing-plans` execution handoff (`Subagent-Driven` when host subagents exist and tasks have disjoint file ownership, `Inline` otherwise); `superpowers:finishing-a-development-branch` branch menu when `--local-only`, `--no-merge`, or an explicit Authority Preset (`local-only` \| `pr-only` \| `ship-and-clean`) is active. | Select the `(Recommended)` option silently (`0` extra turns; do not call `ask_question` or halt turn execution), append the decision to the session's cumulative **Selected Answers** log (`auto-recommended` or `project-default`), and include it in the end-of-run report and `delivery-ledger.md`. |
| **Tier 2: Single Upfront Approval Packet (`1` pause vs `0` pauses)** | **1 pause:** New feature, user-visible behavior change, public-contract change, or architectural restructuring without prior approval. **0 pauses:** Accepted plan (`implement-only` / `resume`), bugfix with proven root cause, read-only investigation/audit (`check` / PR review), documentation-only edit, or explicit implementation command within an already-authorized preset ceiling. | On `1`-pause work, emit **1 unified packet** containing concise Design + Plan summary + pre-execution `Selected Answers (Auto-Recommended Defaults)` preview table + recommended Authority Preset (`ship-and-clean` *(Recommended)* \| `pr-only` \| `local-only`), then **STOP** once for user approval or row overrides. On `0`-pause work, proceed directly without an upfront pause. |
| **Tier 3: Hard Human Pause (never auto-selected)** | Ungranted authority upgrade along `local-edit < commit < push+PR < merge < deploy`; destructive or irreversible actions (`--quarantine`, `gh pr close`, branch/worktree discard, runner `manage.sh up`/`mac-up`/`down`); or genuine undiscoverable product, pricing, UX, compliance, or breaking public-contract ambiguity where repository evidence cannot choose a safe reversible default. | Stop before the action, ask **1 focused question** stating the unresolved trade-off or required authority rung, and record the user's reply as `user-selected` in the end-of-run **Selected Answers** report. |

## Composed `superpowers:*` handoff rules

1. **`superpowers:brainstorming`:** Scout repository docs, code, and tests first. Resolve discoverable approach comparisons and section checks via Tier 1 (`0` turns) and fold non-trivial design intent into the single Tier 2 approval packet unless `--interactive` is active or a Tier 3 product/contract ambiguity blocks design.
2. **`superpowers:writing-plans`:** After writing or loading a plan, do not pause to ask `"Subagent-Driven vs Inline Execution"`. Auto-select `Subagent-Driven` when host subagent delegation is callable (`Model: "inherit"` on Antigravity; session/live-catalog model on Codex) and tasks own disjoint files; otherwise auto-select `Inline`, logging the choice as `auto-recommended`.
3. **`superpowers:finishing-a-development-branch`:** When `--local-only`, `--no-merge`, or an approved Authority Preset already defines the stop point, execute that exact endpoint without re-prompting the 4-option branch menu.

## Monotonic authority non-escalation

```text
local-edit < commit < push+PR < merge < deploy
```

- Tier 1 `(Recommended)` auto-selection **never** upgrades authority rungs.
- On new-feature Tier 2 packets, `ship-and-clean` may be marked `*(Recommended)*` inside the approval packet, but push/PR/merge authority takes effect **only** after the user explicitly approves that packet (`source: user-selected`).
- On `0`-pause runs (accepted plans, direct bugfixes, or `--no-follow-up` single passes) where no higher preset was granted by the user, execution stops cleanly at the already-authorized boundary (`local-edit` or `local-only`).

## Mandatory end-of-run `Selected Answers` report

Every workflow completion, pause, or blocker report — inline chat output, `delivery-ledger.md`, and [Linear `[Report]` finalization](linear-session-report.md) — must include a **Selected Answers** section listing every question or decision resolved during the run:

```markdown
### Selected Answers (`4` total: `2` auto-recommended, `1` user-selected, `1` project-default)

| # | Stage | Question / Decision | Selected Answer | Source | Rationale / Override Note |
| --- | --- | --- | --- | --- | --- |
| 1 | Brainstorm | Architecture approach | `(Recommended) Extend existing module` | `auto-recommended` | Matches repository boundary rules; override via `--interactive` |
| 2 | Plan Handoff | Execution mode (`writing-plans`) | `(Recommended) Subagent-Driven` | `auto-recommended` | Disjoint file ownership + callable host subagents |
| 3 | 1-Gate | Authority Preset | `local-only` | `user-selected` | User narrowed preset at Stage 2 approval checkpoint |
| 4 | Follow-up | Loop mode (`min-delivery`) | `--no-follow-up` (single-pass) | `project-default` | Declared in `docs/min-delivery.md`; override via `--follow-up` |
```

- **Allowed `Source` values:**
  - `auto-recommended`: Tier 1 `(Recommended)` option selected silently from repository evidence or skill contract.
  - `user-selected`: Explicit user flag, prompt instruction, Tier 2 preset approval/override, or Tier 3 answer.
  - `project-default`: Standing repository policy read from `<worktree-root>/docs/min-delivery.md` or `AGENTS.md` (for example `--no-follow-up` single-pass default or `Linear Report Target`).
- **Zero-decision runs:** Emit `- **Selected answers:** None (0 decision prompts or auto-selected defaults in this run)` on read-only `check` or trivial probes so zero decisions are never confused with an omitted report.
- **Delegate roll-up:** Stage delegates (`min-brainstorm`, `min-plan`, `min-implement`, `min-test`, `min-review`, `min-ship`) return any stage-level selected defaults in their closing summary so the outer controller merges them in chronological order without duplicates and forwards `selected_answers` to `linear-session-report.py`.
