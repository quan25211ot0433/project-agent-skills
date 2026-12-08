# Linear `[Report]` Session Tracking

Use this reference to maintain live Linear `[Report]` parent and sub-issue session visibility during executable `min-delivery` runs across Codex and Antigravity.

## Ownership and activation

- **Controller-owned:** Only the outer `min-delivery` controller creates or updates Linear `[Report]` issues (strictly controller-owned; delegated subagents `min-plan`, `min-implement`, `min-test`, `min-review`, and `min-ship` return their evidence to the controller and never create competing `[Report]` parents).
- **Default ON for executable runs:** Active on default delivery, `plan-only`, `implement-only`, `resume`, and `/next-step` follow-up loops unless `--no-report` is supplied.
- **Skipped on read-only `check`:** `check` mode performs zero state writes and zero Linear calls.
- **Non-blocking `--allow-degraded`:** Tracker or credential errors record `sync_status: "degraded"` locally under `~/.local/share/project-agent-skills/linear-reports/` (`0700` dir / `0600` file, outside Git worktrees so `worktree-preflight.py` stays clean) and never abort local implementation, tests, or CI.

## Destination discovery (`Linear Report Target:`)

Declare the repository destination in `<worktree-root>/docs/min-delivery.md`:

```markdown
Linear Report Target: team=INA, project=inailso
```

Resolve target settings via the bundled stdlib helper (`MIN_DELIVERY_SKILL` resolved from the active catalog path):

```bash
python3 -B "$MIN_DELIVERY_SKILL/scripts/linear-session-report.py" resolve-config \
  --worktree "$WORKTREE_ROOT" [--linear-team <TEAM>] [--linear-project <PROJECT>]
```

When `team` is unconfigured (`team: null`) and `--linear-team` is not passed, `--transport mcp` skips cleanly with `reason: "no_linear_target"`, while `--transport graphql` auto-selects the workspace team only when the workspace has exactly one team.

## Four bounded checkpoints

Invoke `linear-session-report.py` only at bounded lifecycle transitions (never per file edit):

1. **`prepare init` (Session Start / Resume):**
   - Run after Stage 1 request normalization using state key `<repo>:<plan-slug-or-branch>`.
   - Reuses an existing open `[Report]` parent on `resume` / `/next-step` unless `--new-report` is passed (which creates a fresh `[Report]` parent linked via `relatedTo` / `issueRelationCreate`).
   - Creates `[Report] <Goal> (<scope>)` in `In Progress` plus `[Report][Step NN]` sub-issues (`Todo` / `In Progress`).
   - When `min-delivery` subsequently creates an isolated worktree, run `prepare rebind --state-key <pre-key> --new-key <worktree-key> --input -` (`{}`) so the isolated worktree continues updating the same `[Report]` parent.
2. **`prepare step` (Phase / Stage Transitions):**
   - Marks the active `[Report][Step NN]` sub-issue `In Progress` on entry and `Done` (with HEAD SHA + check receipt) on completion, refreshing the Parent description's **What Has Been Done** and **Remaining Work & Progress** sections.
3. **`prepare blocker` (Formal Post-Green Issues & Blockers Only):**
   - Run only on formal `min-delivery` issues (verification failure after claiming green), unified retry-budget stops (`2 repairs -> advice -> 1 repair -> HARD STOP`), or missing prerequisite/authority blockers. Initial TDD `RED` and in-flight compile edits never emit blockers.
   - Upserts `[Report][Blocker] <Summary>` (`priority: 2` on HARD STOP); mark `state: "Done"` when repaired or unblocked on `resume`.
4. **`prepare finalize` (Route End, Pause, or Blocker Stop):**
   - Syncs `min-delivery`'s **Required final report** into the Parent description, upserts `[Report][Next Step]` sub-issues (with `owner` and `prerequisite`) or records `No required follow-up`, and sets Parent state (`Done` when completed with zero open blockers/required follow-ups, `In Review` under `--no-merge` with open green PR, otherwise `In Progress`).
   - Accumulates optional `selected_answers` entries (`[{key?, stage?, question, answer, source?, rationale?}]`, upserted by `key` or `ans:<stage>:<question>` across `prepare init`, `prepare step`, `prepare blocker`, and `prepare finalize`) and renders a secret/path-redacted `## Selected Answers` section (`- **[{source}] {stage} — {question}:** \`{answer}\` ({rationale})`, or `- None recorded.` when empty) in the Parent description.

## Transport execution

- **Host Linear MCP (`--transport mcp`, default when `linear` MCP `save_issue` is exposed):**
  1. Run `prepare <action> --state-key "$KEY" --worktree "$WORKTREE_ROOT" --allow-degraded --input -` with JSON on stdin.
  2. Execute each returned `operations[]` item via Linear MCP `save_issue` in order (`parent` first; substitute the returned parent identifier into `$PARENT_ID` on new child creates).
  3. Persist returned identifiers/URLs with `record-receipt --state-key "$KEY" --receipt -`.
  4. When resuming on another machine without local state for a known parent (`INA-XXXX`), call Linear MCP `list_issues(parentId="INA-XXXX", fields=["id", "uuid", "description"])` and pass the returned payload to `recover-from-children --state-key "$KEY" --parent-id "INA-XXXX" --children -` to rebuild sub-issue bindings from `<!-- min-delivery-report: key=... -->` markers without duplicates.
- **Direct GraphQL (`--transport graphql`, CLI fallback when `LINEAR_API_KEY` is exported):**
  - Run `prepare <action> --state-key "$KEY" --worktree "$WORKTREE_ROOT" --transport graphql --allow-degraded --input -`. Personal `lin_api_*` keys use raw `Authorization: <key>` automatically; OAuth tokens use `Authorization: Bearer <token>`.
