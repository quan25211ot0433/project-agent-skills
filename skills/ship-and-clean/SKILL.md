---
name: ship-and-clean
description: "Use when shipping and retiring an existing branch, worktree, or pull request to main with CWD-safe cleanup, or starting a new task under the one-gate ship-and-clean preset. Don't use for read-only PR audits without merging (use clean-prs) or non-merging presets (use one-gate)."
user-invocable: true
argument-hint: "[<worktree-path | branch-name | #PR | plan-path> ... | <new-task-brief>]"
---

# Ship and Clean (`ship-and-clean`)

Unified `/ship-and-clean` (Antigravity) and `$ship-and-clean` (Codex) entrypoint. Resolve `<worktree-root>` via `git rev-parse --show-toplevel` and read `<worktree-root>/AGENTS.md` plus `<worktree-root>/docs/min-delivery.md` (when present) before acting. All verification gates, TDD invariants, independent read-only review requirements, unified retry budgets, and Auto-Recommended **Selected Answers** reporting rules remain mandatory.

## 1. Deterministic Target Classification

Inspect user arguments and the current Git checkout (`git rev-parse --show-toplevel`, `git branch --show-current`, `git status --porcelain`, `git rev-list --count origin/main..HEAD`):

1. **Mode A — Ship & Retire Existing Work:** Select when:
   - Arguments match an existing PR (`#<N>`, numeric ID, or GitHub PR URL), local/remote branch ref, linked worktree path, or `plans/active/<slug>` bundle; **or**
   - Arguments are **empty** AND the current working directory is a linked feature worktree (not the read-only primary `main` checkout) with commits ahead of `origin/main` or uncommitted local edits.
2. **Mode B — New Task Brief via `one-gate` (`--preset ship-and-clean`):** Select when arguments are non-empty and match no existing PR, branch, worktree, or `plans/active/<slug>` bundle.
3. **Zero-Argument Primary-Checkout Safety Guard:** When arguments are **empty** and the current checkout is the read-only primary `main` checkout (or a clean zero-ahead detached worktree), list active linked worktrees (`git worktree list`) and open PRs (`gh pr list --state open`) and ask the user which target(s) to ship and clean. Never guess a target.

## 2. Mode A — Ship & Retire Existing Work

1. **Upgrade / Verify Linked Worktree Custody:**
   - Never mutate tracked files in the primary checkout (`PRIMARY_CHECKOUT_READ_ONLY`).
   - When targeting `#<N>` or a remote branch with no local linked worktree checked out on `headRefName`, resolve via `git worktree list` (`gh pr view <N> --json headRefName`) or create an isolated linked worktree off `origin/<headRefName>` (`git fetch origin <headRefName> && git worktree add -b <headRefName> <wt> origin/<headRefName>`) before claiming custody.
   - When `scripts/delivery/worktree-custody.mjs` is present, claim or refresh Custody v2 on the target linked worktree with `--preset ship-and-clean` (explicit `/ship-and-clean` or `$ship-and-clean` invocation authorizes shipping + CWD-safe retirement for the named target, preventing `PRESET_FORBIDS_PUBLISH` / `PRESET_FORBIDS_MERGE` on checkouts initially claimed as `local-only` or `pr-only`; fail closed on `WORKTREE_OWNED_BY_ACTIVE_SESSION` / `ACTIVE_FOREIGN_CUSTODY`):
     ```bash
     node scripts/delivery/worktree-custody.mjs claim --worktree <wt> --runtime <codex|antigravity|orca> --session <session-id> --track <1|2|3> --preset ship-and-clean [--plan <plan.md>]
     ```
   - When `worktree-custody.mjs` is absent, verify linked-worktree isolation (`git-dir != git-common-dir`) and idle process handles (`lsof +D <wt>`) per portable `min-delivery` and `ship-to-main`.
2. **Pre-Publish Verification & Review Gate (if not yet `code_complete`):**
   - Run touched workspace/project checks, Stage 3A + Stage 3B gates (`docs/min-delivery.md` or portable `min-delivery` gates), `pnpm delivery:receipt --format-pr-block` and `GitNexus` `detect-changes --scope all` when configured, and 1x independent read-only review (`Model: "inherit"`).
   - Set `status: code_complete` in `plan.md` (when using `plans/active/`) and commit atomic conventional commits.
3. **Preflight & Contract-Validated PR Publication:**
   - **Autopilot repo (`delivery:autopilot` in `package.json`):**
     ```bash
     pnpm delivery:autopilot preflight --worktree <wt> --session <session-id> --body-file <pr-body.md> --run-gates
     pnpm delivery:autopilot publish-pr --worktree <wt> --session <session-id> --title "<type>: <summary>" --body-file <pr-body.md>
     ```
   - **Portable fallback (when `pnpm delivery:autopilot` is absent):** Push `-u origin <branch>`, open or update the PR via `gh pr create --base main`, and watch required checks to green (`>= 1` executed passing check; `0` runs is unverified).
4. **Squash-Merge, Stage 6 Verification & CWD-Safe Retirement:**
   - **Autopilot repo:** Run `pnpm delivery:autopilot merge-and-stage6 --worktree <wt> --session <session-id> --delete-remote-branch`. If `merge-and-stage6` returns `STAGE6_SIBLING_REQUIRED`, execute sibling `$VERIFY_WT` Stage 6 per `.agents/skills/ship-to-main/SKILL.md`, then retire cleanly via:
     ```bash
     node scripts/delivery/close-merged-plan.mjs --branch <branch> --worktree <wt> --session <session-id> --retire-mode=auto --delete-remote-branch
     ```
   - **Portable fallback (when `pnpm delivery:autopilot` / `close-merged-plan.mjs` are absent):** Run `gh pr merge --squash`, verify integrated `origin/main` in a clean sibling worktree (`ship-to-main` Stage 6), run `worktree-preflight.py --worktree <wt>`, park `<wt>` on detached `origin/main` when caller CWD is inside `<wt>` (or `git worktree remove <wt>` without `--force` from outside), and delete local/remote `<branch>` via CAS `git update-ref -d` and `--force-with-lease`.

## 3. Mode B — New Task Brief (`one-gate --preset ship-and-clean`)

Follow `.agents/skills/one-gate/SKILL.md` end-to-end with `--preset ship-and-clean` pre-selected:

1. Run Stage 1 Scout & Tier 1 Discovery (`0–1` clarifying turn) and Stage 2 Single Approval Packet (`Design + Plan + Selected Answers Preview + Preset: ship-and-clean`; honor `--interactive` if passed).
2. **HARD GATE:** Stop and wait for the user's explicit approval of the Stage 2 design/plan packet before writing application code.
3. Once approved, run `pnpm delivery:autopilot prepare-worktree --slug <slug> --runtime <codex|antigravity|orca> --session <session-id> --track <1|2|3> --preset ship-and-clean [--plan <plan.md>] [--sweep-merged]` (or portable linked-worktree intake when `delivery:autopilot` is absent) and execute uninterrupted through Stage 3 (`preflight -> publish-pr -> merge-and-stage6` or portable `ship-to-main` + retirement).

## 4. Mandatory End-of-Run `Selected Answers` Report & Guardrails

- **End-of-Run `Selected Answers` Table:** Conclude every completion, pause, or blocker output (and `delivery-ledger.md` / Linear `[Report]` finalization when enabled) with `### Selected Answers` recording every `auto-recommended`, `user-selected`, and `project-default` choice (or `- **Selected answers:** None` when `0` decision prompts/defaults occurred).
- **Unified Retry Budget:** Max `2` cause-aligned repairs -> `1` read-only diagnostic advice -> `1` final repair -> **HARD STOP**.
- **Authority Ceiling:** Never infer `deploy` authority or run destructive runner commands (`manage.sh up/down`). Fail closed on `PRIMARY_CHECKOUT_READ_ONLY`, `WORKTREE_OWNED_BY_ACTIVE_SESSION`, `ACTIVE_FOREIGN_CUSTODY`, `PR_MERGE_CONFLICT`, `RUNNER_SETUP_REQUIRED`, or non-allowlisted ignored files.
