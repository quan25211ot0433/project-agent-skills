---
name: clean-prs
description: "Use when reviewing, auditing, triaging, repairing, or cleaning up open or unreviewed pull requests across a repository (clean-prs / cleanPrs), or when PR review plans and pull-request queues have accumulated since the last audit checkpoint."
user-invocable: true
argument-hint: "[--open-only | --range <A..B> | --pr <N>...] [--dry-run | --plan-only | --audit-only | --local-only | --no-merge]"
---

# Pull Request Backlog Plan Sync, Audit & Remediation (`clean-prs` / `cleanPrs`)

## Overview

Clean a repository's pull-request backlog deterministically in two mandatory waves: **first** synchronize an atomic co-located `plans/active/<YYMMDD-HHMM-clean-prs>/` bundle (`clean_prs.py sync-plan`) seeded read-only from certified historical PR plans, and **second** audit every uncertified PR via parallel read-only `min-delivery` reviews before repairing, landing, or remediating actionable items sequentially within session authority.

Resolve the active Git root via `git rev-parse --show-toplevel` and read the repository's root `AGENTS.md` plus `docs/min-delivery.md` (when present) before executing any mutation. In repositories without `docs/min-delivery.md`, apply the portable `min-delivery` skill contract and the repository's native verification commands. See [plan-and-register-schema.md](references/plan-and-register-schema.md) for `register.json`, disposition/verdict state machines, `prs/pr-<NNN>.md` dossiers, `plan.md` 4-row `## Evidence` rules, and CLI exit codes.

## Authority Ladder & Completion Flags

All operations obey the monotonic authority ladder `local-edit < commit < push+PR < merge < deploy`; lower tiers never authorize higher tiers.

- **`--dry-run`:** Run `clean_prs.py discover --json` (or `sync-plan --dry-run --json`), report cohort dispositions, and stop with `0` disk, Git, GitHub, or Linear writes.
- **`--plan-only`:** Execute **Phase 0** and **Phase 1** (`sync-plan` + plan/docs validation + optional authorized `plans-linear-sync`) in an isolated linked worktree, then stop before Phase 2.
- **`--audit-only`:** Execute **Phase 0**, **Phase 1**, and **Phase 2A** read-only `min-delivery` audits, record structured findings and verdicts in the PRs plan, and stop before Phase 2B repairs or merges.
- **`--local-only`:** Execute **Phase 0**, **Phase 1**, **Phase 2A**, and local-only **Phase 2B** worktree repairs/commits (`REPAIRED_LOCAL`). Never fetch/push remotes, mutate GitHub PRs, merge, mutate Linear, or delete any worktree directory.
- **`--no-merge` (or merge unauthorized):** Execute **Phase 0**, **Phase 1**, **Phase 2A**, and **Phase 2B** open-PR repairs through green PR CI (`ship-to-main` Stage 4, recording `REPAIRED_OPEN_PR`), leave PRs unmerged, and **preserve every open-PR worktree on disk**.
- **Authorized merge (default when full PR cleanup/landing is authorized):** Complete **Phase 0 → Phase 1 → Phase 2A → Phase 2B → Phase 3** sequentially through post-merge `origin/main` verification and merge-verified worktree retirement.

## Quick Reference

| Operation | Command (`python3 -B`) | Notes |
| --- | --- | --- |
| Read-only discovery | `python3 -B .agents/skills/clean-prs/scripts/clean_prs.py discover --root "<wt>" [--open-only \| --range A..B \| --pr N...] [--json]` | `0` disk writes; prints dispositions |
| Sync PRs plan (Phase 1) | `python3 -B .agents/skills/clean-prs/scripts/clean_prs.py sync-plan --root "<wt>" [--dry-run] [--json]` | Reuses active `*-clean-prs` or creates new bundle |
| Next audit batch (Phase 2A) | `python3 -B .agents/skills/clean-prs/scripts/clean_prs.py next --root "<wt>" --plan-dir "<plan-dir>" --phase audit --batch-size 4 --json` | Up to `4` uncertified PRs (`OPEN` first) |
| Next execution item (Phase 2B) | `python3 -B .agents/skills/clean-prs/scripts/clean_prs.py next --root "<wt>" --plan-dir "<plan-dir>" --phase execute --json` | At most `1` sequential mutating item |
| Record PR verdict | `python3 -B .agents/skills/clean-prs/scripts/clean_prs.py record --root "<wt>" --plan-dir "<plan-dir>" --pr <N> --verdict <V> [--findings-file <f>] --json` | Atomically updates register, dossier, `plan.md`, ledger |
| Render Receipt Table | `python3 -B .agents/skills/clean-prs/scripts/clean_prs.py summary --root "<wt>" --plan-dir "<plan-dir>" [--json]` | Final Markdown table + bucket counts |
| Verify installed skill | `python3 -B .agents/skills/clean-prs/scripts/install_skill.py --project "<wt>" --check --json` | Verifies SHA-256 digests, modes, and `0` symlinks |

## Phase 0: Worktree Isolation & Custody Preflight

1. Resolve `WORKTREE_ROOT="$(git rev-parse --show-toplevel)"` and inspect `AGENTS.md` and `docs/min-delivery.md` (when present).
2. Unless `--dry-run` is active, confirm execution is inside an isolated linked Git worktree (`git-dir != git-common-dir`, never the primary checkout). When `scripts/delivery/worktree-custody.mjs` exists, `sync-plan` enforces `PRIMARY_CHECKOUT_READ_ONLY` (`exit 2`) on the primary checkout; claim Custody v2 (`pnpm delivery:autopilot prepare-worktree` or `node scripts/delivery/worktree-custody.mjs claim`) before writing plan artifacts.
3. Never mutate, pull, reset, or clean the primary root checkout, and never modify historical PR review plans in `plans/archive/**` or frozen `plans/active/**` baselines.

## Phase 1: First Update to PRs Plan (`sync-plan`)

1. Refresh `origin/main` (`git fetch origin main`, skipped under offline `--local-only`).
2. Synchronize the canonical PRs plan bundle before reviewing or touching any PR:
   ```bash
   python3 -B .agents/skills/clean-prs/scripts/clean_prs.py sync-plan --root "$WORKTREE_ROOT" --json
   ```
   Pass `--open-only`, `--range <A..B>`, or `--pr <N>...` only when the user scoped the cohort.
3. Validate the generated plan bundle with repository gates when present (`node scripts/validate-plans.mjs "<plan-dir>"` and `pnpm docs:verify`).
4. When `.agents/plans-linear.json` sets `"enabled": true` and `push+PR` or `merge` authority is active (never under `--dry-run` or `--local-only`), run `plans-linear-sync` (`--plan <plan-id>`). On missing credentials or transient Linear unavailability, append `LINEAR_SYNC_SKIPPED: <reason>` to `delivery-ledger.md` and continue.
5. Stop and emit the Phase 1 plan receipt if `--plan-only` is active.

## Phase 2A: Parallel Read-Only `min-delivery` Audit Wave

1. Poll `clean_prs.py next --root "$WORKTREE_ROOT" --plan-dir "<plan-dir>" --phase audit --batch-size 4 --json` until `items` is empty.
2. For each batch, dispatch independent read-only subagent reviewers under `min-delivery`'s `Existing PR` review contract:
   - **Model & runtime discipline:** Pass `Model: "inherit"` on Antigravity `invoke_subagent` calls (never downgrading reviewers to `"flash"` or `"flash_lite"`), and use the active session or live-catalog coding model on Codex. Never invoke headless `agy -p` loops or `orca terminal send`.
   - **Whole-diff & boundary audit:** Inspect the full PR diff (`gh pr diff <N>` or `git diff <base>...<head>`), complete contents of new files, both sides of renames, PR review threads/comments, upstream symbol impact (`GitNexus` when configured), and project architecture/security/test gates.
   - **Zero-run check rule (`unverified_zero_runs`):** Empty status rollups (`0` check runs) or all-`SKIPPED` checks classify strictly as `unverified_zero_runs` — **never** green — and require `NEEDS_REPAIR` / CI execution before merge.
   - **Merged PR containment against `origin/main`:** For `MERGED_NEEDS_POSTMERGE_AUDIT` targets, verify every candidate defect against current `origin/main` blobs; record `RESOLVED_ON_MAIN` if later `main` commits already fixed or superseded it, `APPROVED_CLEAN` if clean, or `NEEDS_REPAIR` only if a live regression persists on `origin/main`.
   - **Closed unmerged PR containment:** For `CLOSED_UNMERGED_AUDIT` targets, verify commit/tree containment in `origin/main` (`SUPERSEDED_VERIFIED`) versus unshipped work (`STRANDED_DELTA`). *(For still-`OPEN` PRs suspected of being superseded, record `NEEDS_REPAIR` with superseding PR evidence in `--notes` so Phase 2B sequences operator-authorized `--superseded-by` closure and records `CLOSED_SUPERSEDED`.)*
   - **Draft PRs (`OPEN_DRAFT`):** Audit read-only and record `DRAFT_DEFERRED` unless the user explicitly requested draft promotion.
3. Record each PR's verdict and structured findings (`[{id, severity, file, line, summary, status}]`) sequentially in the controller via `clean_prs.py record`.
4. Stop and emit `clean_prs.py summary` if `--audit-only` is active.

## Phase 2B: Sequential `min-delivery` Repair, Land & Remediation Wave

Poll `clean_prs.py next --root "$WORKTREE_ROOT" --plan-dir "<plan-dir>" --phase execute --json` **strictly one target at a time** (complete item `N` and `clean_prs.py record` before polling item `N+1`):

1. **Open Actionable PRs (`OPEN_READY_FOR_AUDIT`, `OPEN_BLOCKED_OR_CONFLICT`):**
   - Locate or attach an isolated linked worktree for `head_ref_name`. Check Custody v2 and `lsof` handles first; fail closed (`--verdict BLOCKED`) and preserve the worktree on `ACTIVE_FOREIGN_CUSTODY` or `MALFORMED_CUSTODY`.
   - Execute `min-delivery` + `ship-to-main` Stages 1–6 up to the session's authority ceiling:
     - Rebase/reconcile onto `origin/main`; fix confirmed `Critical`/`High` findings, unresolved review threads, and failing checks via `systematic-debugging` + `test-driven-development` (`RED -> GREEN`); check persistent self-hosted runners (`manage.sh status` / authorized `manage.sh start`) when present.
     - Run touched Stage 3A + Stage 3B verification gates; obtain 1x independent read-only review whenever repair commits changed `head_sha`; validate PR body (`scripts/ci/pr-body-contract.cjs` when present).
     - Stop at `REPAIRED_LOCAL` under `--local-only`, or push + verify green PR CI on `head_sha` and stop at `REPAIRED_OPEN_PR` (preserving the worktree) under `--no-merge`.
     - When `merge` is authorized and PR CI is green (`checks_summary.state == "green"`, never `unverified_zero_runs`), complete Stage 5 squash-merge, Stage 6 `origin/main` verification, and merge-verified worktree retirement (`scripts/delivery/close-merged-plan.mjs --retire-mode=auto` or `pnpm worktree:clean --require-merged`), then record `MERGED_CLEAN` or `REPAIRED_AND_MERGED` with `--merge-sha` and `--ci-run-id`.
2. **Superseded Open PRs:**
   - Never close an open PR based on title similarity (`SUPERSEDED_UNVERIFIED`). Close via `gh pr close` **only** when containment in `origin/main` is proven (`--superseded-by` merged ancestor PR) **and** closing is explicitly authorized by the operator; record `CLOSED_SUPERSEDED`.
3. **Draft Open PRs (`OPEN_DRAFT`):**
   - Preserve draft PRs and their worktrees untouched (`DRAFT_DEFERRED`).
4. **Merged PRs with Live Regressions on `origin/main` (`MERGED` + `NEEDS_REPAIR`):**
   - Never rewrite `main` history. Cut a fresh forward `min-delivery` remediation branch/worktree off clean `origin/main`, fix the confirmed regression with `RED -> GREEN` tests, run full verification + independent read-only review, ship within session authority, and record `REMEDIATED_VIA_PR --remediation-pr <M>` on each remediated PR dossier.

## Phase 3: Final Plan Validation, Receipt Table & Linear Report

1. Re-run `node scripts/validate-plans.mjs "<plan-dir>"` and `pnpm docs:verify` (when present).
2. Commit, publish, or preserve the updated `plans/active/<plan-id>/` bundle within the active session's publication boundary.
3. When `.agents/skills/min-delivery/scripts/linear-session-report.py` is present and external reporting is permitted (skip on `--dry-run` and `--local-only`), finalize the controller-owned Linear `[Report]` issue with `--allow-degraded`.
4. Run `clean_prs.py summary --root "$WORKTREE_ROOT" --plan-dir "<plan-dir>"`, output the final per-PR Markdown Receipt Table, and append a concise **Selected answers** summary (`auto-recommended`, `user-selected`, `project-default`, or `None` when 0 decision prompts or auto-selected defaults occurred).

## Unified Retry Budget (`docs/min-delivery.md`)

For any distinct verification or CI failure after claiming green: allow at most **`2` cause-aligned repairs → `1` read-only diagnostic advice (`Model: "inherit"` on Antigravity / high-reasoning advisor on Codex) → `1` informed repair → HARD STOP**. On HARD STOP, record `--verdict BLOCKED` with exact command/diff evidence in `prs/pr-<NNN>.md` and `delivery-ledger.md`, preserve the target worktree and branch intact, and continue or report honestly.

## Rationalization Prevention

| Excuse | Reality |
| --- | --- |
| "Let's jump straight into fixing or merging open PRs and update the plan afterward" | **Phase 1 (`clean_prs.py sync-plan`) is mandatory before touching any PR** so certified baselines, SHA drift, and cohort scope are locked atomically on disk first. |
| "`statusCheckRollup` is empty (`[]`), which means zero failed checks, so PR CI is green" | `0` check runs is `unverified_zero_runs`, **never** green. Merging without executed passing required checks is forbidden. |
| "A merged PR had a bug in its diff, so I'll open a fix PR without checking `origin/main` first" | Later commits on `origin/main` may have already fixed or replaced that code. Always verify current `origin/main` blobs in Phase 2A and stamp `RESOLVED_ON_MAIN` when already resolved. |
| "Two open PRs look similar by title, so I'll close the older one as superseded" | Title similarity is `SUPERSEDED_UNVERIFIED`. Require commit/tree containment proof on `origin/main` (`--superseded-by`) plus explicit operator authorization before closing any open PR. |
| "I'll repair and merge three open PRs in parallel to clear the queue faster" | Phase 2A read-only audits parallelize; **Phase 2B mutations must run strictly sequentially** (`next --phase execute` returns `1` item) because `origin/main` rebases, Stage 6 verification, and persistent CI runners serialize. |
| "`--no-merge` or `--local-only` is set, so I'll delete the open-PR worktree once commits are clean" | Never remove an open-PR or unmerged worktree directory under `--no-merge` or `--local-only`; preserve it on disk for review and iteration. |

## Red Flags — STOP

- Auditing, editing, pushing, closing, or merging any PR before running `clean_prs.py sync-plan` (except read-only `discover` / `sync-plan --dry-run`)
- Running `sync-plan` without `--dry-run` inside a primary root checkout protected by linked-worktree custody, or editing frozen historical `plans/archive/**` / `plans/active/**` baselines
- Treating `unverified_zero_runs` (`0` checks or all-skipped checks) as passing CI
- Parallelizing Phase 2B branch pushes, squash merges, Stage 6 `origin/main` checks, or worktree retirements
- Closing an open PR without verified `origin/main` containment proof (`--superseded-by`) and operator authorization, or auto-merging `OPEN_DRAFT` PRs
- Deleting any unmerged worktree, bypassing `ACTIVE_FOREIGN_CUSTODY`, downgrading subagent `Model: "inherit"`, or exceeding the `2 -> advice -> 1 -> HARD STOP` retry budget
