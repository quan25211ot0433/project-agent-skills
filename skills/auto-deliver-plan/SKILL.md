---
name: auto-deliver-plan
description: "Use when executing one or more implementation plans end-to-end without manual operations."
user-invocable: true
argument-hint: "[--preset ship-and-clean|pr-only|local-only] [--all-ready [--max-plans N]] [<plan>]"
---

# Zero-Touch Plan Auto-Delivery (`auto-deliver-plan`)

Unified `/auto-deliver-plan` (Antigravity) and `$auto-deliver-plan` (Codex) entrypoint for hands-off plan delivery across Git repositories. Resolve `WORKTREE_ROOT="$(git rev-parse --show-toplevel)"` and read `<worktree-root>/AGENTS.md` plus `<worktree-root>/docs/min-delivery.md` (when present) before acting; in repositories without `docs/min-delivery.md`, follow the portable `min-delivery` contract and native repository checks.

## Authority Presets & Safety Ladder

All execution obeys `local-edit < commit < push+PR < merge < deploy` (never `deploy` and never `manage.sh up/down`):

- **`--preset ship-and-clean` (default on explicit `/auto-deliver-plan` or `$auto-deliver-plan` invocation):** Execute Stages `0 -> 1 -> 2 -> 3` uninterrupted through green PR CI, pre-merge `clean-prs --pr <N>` audit/repair, squash-merge, Stage 6 `origin/main` verification, and CWD-safe worktree retirement.
- **`--preset pr-only`:** Execute Stages `0 -> 1 -> 2` plus Stage 3 `clean-prs --pr <N> --no-merge` through green PR CI and certified open-PR audit/repair (`APPROVED_CLEAN` or `REPAIRED_OPEN_PR`), leaving the PR open and preserving its worktree on disk.
- **`--preset local-only`:** Execute Stages `0 -> 1` and Stage 2 up to `status: code_complete` and local atomic commits, preserving the worktree and branch on disk with `0` remote pushes or GitHub mutations.

## Quick Reference

| Action | Command (`python3 -B`) | Notes |
| --- | --- | --- |
| Select single plan | `python3 -B <skill-dir>/scripts/plan_queue.py select --root "$WORKTREE_ROOT" --plan "<slug-or-path>" --session "<session-id>" --json` | `0` disk writes; checks custody, gate, audit, questions |
| Select ready queue | `python3 -B <skill-dir>/scripts/plan_queue.py select --root "$WORKTREE_ROOT" --all-ready [--include-unindexed] [--max-plans N] [--require-certified] --session "<session-id>" --json` | Delegates to `roadmap-loop.mjs --list --json` when present |
| Verify skill install | `python3 -B <skill-dir>/scripts/install_skill.py --project "$WORKTREE_ROOT" --check --json` | Verifies SHA-256 digests, modes, and `0` symlinks |

See [plan_queue.py](scripts/plan_queue.py) for the deterministic selector implementation.

## Stage 0 — Deterministic Selection & Auto-Audit Guard

1. Run `python3 -B <skill-dir>/scripts/plan_queue.py select --root "$WORKTREE_ROOT" [--plan "<target>" | --all-ready [--max-plans N]] --session "<session-id>" --json`.
2. Fail closed on `ACTIVE_FOREIGN_CUSTODY` (`WORKTREE_OWNED_BY_ACTIVE_SESSION`), terminal/blocked statuses (`completed`, `cancelled`, `blocked`, `code_complete`), or blocked `execution_gate` (`needs_live_runtime_or_device`, `needs_operator_or_credentials`, `no_git_mutations_stop`, `paused_recurrence_stop`). When arguments are empty without `--all-ready`, ask the user which plan to deliver instead of guessing.
3. If a selected plan is not yet `audit_certified` (or `has_open_questions` is `true`) — unless `--skip-audit-check` was explicitly passed on an already-accepted plan — invoke `audit-plan` automatically first:
   - `0` pauses when all findings are Tier 1 codebase-discoverable (`auto-recommended`).
   - Pause **once** upfront only when genuine Tier 3 business/workflow ambiguity or missing authority exists.

## Stage 1 — Isolated Linked Worktree & Custody

1. Never mutate tracked files in the primary checkout (`PRIMARY_CHECKOUT_READ_ONLY`).
2. Claim an isolated linked worktree:
   - **Autopilot repo (`delivery:autopilot` in `package.json`):**
     ```bash
     pnpm delivery:autopilot prepare-worktree --slug <slug> --runtime <codex|antigravity|orca> --session <session-id> --track <2|3> --preset <preset> --plan <plan.md> --sweep-merged
     ```
     (Or claim/upgrade an existing self-owned feature worktree via `node scripts/delivery/worktree-custody.mjs claim`.)
   - **Portable fallback:** Run `git fetch origin main && git worktree add -b feat/<slug> <wt> origin/main` and verify linked-worktree isolation via `worktree-preflight.py --worktree <wt>`.
3. Bootstrap clean dependencies when needed (`pnpm install --frozen-lockfile` or repo equivalent) and refresh local code intelligence (`./scripts/gitnexus-analyze.sh --fast` when present).

## Stage 2 — Phase TDD, Verification Gates & Open PR

1. **Phase Implementation (`1..N`):** Execute `RED -> GREEN` TDD with `GitNexus` upstream `impact` checks before symbol edits. Parallelize subagents (`Model: "inherit"` on Antigravity; active session / `gpt-6-luna` / `gpt-5.6-terra` on Codex — never downgrade to `flash` or `flash_lite`) **only** across disjoint file ownership.
2. **Plan-Completion Gates (`--no-follow-up` default):** Run touched-workspace checks per phase, then run full Stage 3A + Stage 3B verification gates, `GitNexus` `detect-changes --scope all`, `pnpm delivery:receipt --format-pr-block`, and **1x independent read-only review** (`Model: "inherit"`) once at plan completion.
3. **Local Completion Checkpoint:** Update checkboxes/evidence in `plan.md` and `delivery-ledger.md`, stamp `status: code_complete`, and create atomic conventional commits. **Stop here** (preserving `<wt>` and branch on disk) when `--preset local-only`.
4. **Contract-Validated PR Publication & CI Watch:**
   - Run `pnpm delivery:autopilot preflight --worktree <wt> --session <session-id> --body-file <pr-body.md> --run-gates` and `pnpm delivery:autopilot publish-pr --worktree <wt> --session <session-id> --title "<type>: <summary>" --body-file <pr-body.md>` (or portable `git push -u origin <branch>` + `gh pr create --base main`; sync Linear when `.agents/plans-linear.json` is enabled, logging `LINEAR_SYNC_SKIPPED` on transient/credential degradation).
   - Watch required PR CI checks to green (`>= 1` executed passing check; `0` runs or all-skipped checks is `unverified_zero_runs` — never green; wake configured persistent runners via `manage.sh status` / `manage.sh start` when needed).

## Stage 3 — Pre-Merge `clean-prs --pr <N>` Audit, Auto-Repair & Squash-Merge

While PR `#<N>` is **OPEN**, immediately execute `clean-prs` scoped to `--pr <N>` (`--no-merge` under `--preset pr-only`; full merge + Stage 6 + retirement under `--preset ship-and-clean`):

1. **Read-Only Pre-Merge PR Discovery (`0` writes to `<wt>`):** Run `python3 -B <clean-prs-dir>/scripts/clean_prs.py discover --root "<wt>" --pr <N> --json` so `<wt>` stays clean of untracked `*-clean-prs/` files before `merge-and-stage6` retirement (only run `clean_prs.py sync-plan --root "<audit-wt>" --pr <N> --json` + `clean_prs.py record --root "<audit-wt>" --plan-dir "<clean-prs-plan-dir>" --pr <N> ... --json` inside a separate `--role audit` worktree `<audit-wt>` when persisting a multi-PR register).
2. **Independent Whole-Diff & CI Audit:** Dispatch a read-only `clean-prs` Phase 2A reviewer (`Model: "inherit"`) across `gh pr diff <N>`, full new files, renames, review threads, symbol impact, and CI check runs (`unverified_zero_runs` guard).
3. **Auto-Repair Loop (Unified Retry Budget):** If verdict is `NEEDS_REPAIR`, repair confirmed defects on the PR branch in `<wt>` with `RED -> GREEN` TDD within **`2` cause-aligned repairs -> `1` read-only diagnostic advice (`Model: "inherit"`) -> `1` final repair -> HARD STOP**, re-running touched gates, independent review on the new `head_sha`, push, green CI watch, and `clean_prs.py discover --root "<wt>" --pr <N> --json`.
4. **Stop or Squash-Merge & Retire:**
   - Under `--preset pr-only`: record the certified pre-merge audit verdict (`APPROVED_CLEAN` or `REPAIRED_OPEN_PR`) in `delivery-ledger.md` (and via `clean_prs.py record --root "<audit-wt>" --plan-dir "<clean-prs-plan-dir>" --pr <N> --verdict APPROVED_CLEAN | REPAIRED_OPEN_PR --json` when `<audit-wt>` is active) and preserve `<wt>` on disk.
   - Under `--preset ship-and-clean`: run `pnpm delivery:autopilot merge-and-stage6 --worktree <wt> --session <session-id> --delete-remote-branch` (which squash-merges PR `#<N>`, verifies Stage 6, and retires `<wt>` via `close-merged-plan.mjs --retire-mode=auto`; run sibling `$VERIFY_WT` Stage 6 + `node scripts/delivery/close-merged-plan.mjs --branch <branch> --worktree <wt> --session <session-id> --retire-mode=auto --delete-remote-branch` only on `STAGE6_SIBLING_REQUIRED`, or portable `ship-to-main` Stages 5–6 + `clean-worktree`), record `MERGED_CLEAN | REPAIRED_AND_MERGED` with `--merge-sha <sha> --ci-run-id <id>` (via `clean_prs.py record --root "<audit-wt>" --plan-dir "<clean-prs-plan-dir>"` when `<audit-wt>` is active), and finalize Linear `[Report]` (`linear-session-report.py --allow-degraded` when configured).
5. **Sequential Queue Progression:** When `--all-ready` is active, repeat Stages `0 -> 3` strictly sequentially across selected plans up to `--max-plans N`.

## Mandatory `Selected Answers` Report

Conclude every completion, pause, or blocker report (and `delivery-ledger.md`) with `### Selected Answers` (`# | Stage | Question / Decision | Selected Answer | Source | Rationale / Override Note`) recording every `auto-recommended`, `user-selected`, and `project-default` decision (or `- **Selected answers:** None` when `0` decision prompts or defaults occurred).

## Rationalization Prevention

| Excuse | Reality |
| --- | --- |
| "The plan looks fine, so I'll skip Stage 0 `audit-plan` even though `audit_status` isn't `certified`" | Uncertified plans harbor cross-app workflow and path drift; Stage 0 runs `audit-plan` automatically (`0` pauses when Tier 1 discoverable) unless `--skip-audit-check` was explicitly passed on an accepted plan. |
| "Stage 2 review passed and PR CI is green, so I can merge directly without running `clean-prs --pr <N>`" | Stage 3 pre-merge `clean-prs --pr <N>` while PR `#<N>` is **OPEN** is mandatory to audit the published GitHub diff, review threads, and check runs (`0` runs = `unverified_zero_runs`) and record a certified PR dossier before merge. |
| "`--all-ready` selected 3 plans, so I'll push and merge all 3 PRs in parallel" | Parallelize read-only scouts/reviews or disjoint-file phase coders inside one plan; execute `--all-ready` plan deliveries, rebases, merges, and Stage 6 checks strictly sequentially. |
| "A check failed a fourth time, so I'll keep tweaking commits until CI turns green" | Enforce `2` cause-aligned repairs -> `1` read-only diagnostic advice -> `1` final repair -> **HARD STOP**, recording `BLOCKED` and preserving the worktree intact. |

## Red Flags — STOP

- Editing tracked files in the primary root checkout (`PRIMARY_CHECKOUT_READ_ONLY`) or overriding `ACTIVE_FOREIGN_CUSTODY`
- Skipping pre-merge `clean-prs --pr <N>` (`discover` -> whole-diff & CI audit -> auto-repair) while PR `#<N>` is open, or dirtying `<wt>` with uncommitted `*-clean-prs/` files right before `merge-and-stage6`
- Treating `0` executed CI check runs or all-skipped checks (`unverified_zero_runs`) as passing CI
- Deleting an unmerged worktree under `--preset local-only` or `--preset pr-only`, or running `git worktree remove --force`
- Downgrading subagent `Model: "inherit"` to `flash`/`flash_lite`, invoking `deploy`, running `manage.sh up/down`, or exceeding the `2 -> advice -> 1 -> HARD STOP` retry budget
