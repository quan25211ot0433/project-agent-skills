# Plan Bundle & Register Schema (`clean-prs`)

Reference specification for `skills/clean-prs/`. All runtime scripts (`baseline_scanner.py`, `gh_inventory.py`, `plan_writer.py`, `clean_prs.py`, `install_skill.py`) use Python 3.11+ standard library only (`python3 -B`, zero external dependencies).

---

## 1. Co-Located Plan Bundle Layout (`plans/active/<YYMMDD-HHMM-clean-prs>/`)

`clean_prs.py sync-plan` reuses the lexicographically latest non-terminal `plans/active/*-clean-prs/` directory (`status` not in `completed`, `cancelled`, `canceled`) or creates a new timestamped bundle (`--plan-dir` overrides the relative path; `--slug` overrides `clean-prs`). Every write stages via `tempfile.NamedTemporaryFile` + `os.fsync` + `os.replace`.

| Artifact | Ownership & Update Cadence |
| --- | --- |
| `register.json` | Machine-readable cohort state (`schema_version: 1`); rewritten atomically on `sync-plan` and `record`. |
| `design.md` | Created on initial `sync-plan` if absent; preserved across subsequent refreshes and `record` calls. |
| `plan.md` | Canonical plan contract with cohort summary, acceptance checkboxes, 4-row `## Evidence` table, and `## Residual Risks`; regenerated on every `sync-plan` and `record`. |
| `prs/pr-<NNN>.md` | Per-PR dossier zero-padded to at least 3 digits (`pr-041.md`, `pr-241.md`, `pr-1024.md`); updated for every cohort PR on `sync-plan` and for the targeted PR on `record`. |
| `delivery-ledger.md` | Append-only chronological receipt log (`PLAN_SYNC`, `AUDIT_VERDICT`, `EXECUTION_RECEIPT`, `BLOCKER`, and optional `LINEAR_SYNC_SKIPPED` entries). |

Historical dossiers and registers under `plans/archive/**` and non-target `plans/active/**` folders are scanned **read-only** to seed certified baselines and are never modified.

---

## 2. `register.json` (`schema_version: 1`) Field Reference

### Top-Level Fields

| Field | Type | Description |
| --- | --- | --- |
| `schema_version` | `int` | Fixed integer `1`. |
| `plan_id` | `str` | Plan directory basename (for example `"261207-1300-clean-prs"`). |
| `created_at` | `str` | Initial UTC ISO-8601 timestamp (`"YYYY-MM-DDTHH:MM:SSZ"`). |
| `updated_at` | `str` | Most recent `sync-plan` or `record` UTC ISO-8601 timestamp. |
| `origin_main_sha` | `str` | Resolved 40-hex commit OID for `refs/remotes/origin/main` (falling back to `HEAD` or `'0' * 40`). |
| `highest_seeded_baseline_pr` | `int` | Highest certified PR number discovered across historical dossiers/registers (`0` when none exist). |
| `filters` | `object` | Active cohort filter metadata (`{}`, `{"open_only": true}`, `{"range": "A..B"}`, or `{"prs": [N, ...]}`). |
| `prs` | `object` | Map of stringified PR number `"<N>"` to PR record object, sorted numerically. |

### Per-PR Record Fields (`prs["<N>"]`)

| Field | Type | Description |
| --- | --- | --- |
| `number` | `int` | Pull request number (`>= 1`). |
| `title` | `str` | Pull request title. |
| `url` | `str` | Forge URL for the pull request. |
| `state` | `str` | Uppercase PR state: `"OPEN"`, `"MERGED"`, or `"CLOSED"` (`record` updates `"MERGED"` on `MERGED_CLEAN` / `REPAIRED_AND_MERGED`, and `"CLOSED"` on `CLOSED_SUPERSEDED`). |
| `is_draft` | `bool` | Whether the pull request is marked as a draft on the forge. |
| `head_ref_name` | `str` | Source branch name (`headRefName`). |
| `head_sha` | `str` | 40-hex head commit OID (`headRefOid`). |
| `base_ref_name` | `str` | Target base branch name (`baseRefName`, typically `"main"`). |
| `base_sha` | `str` | 40-hex base commit OID (`baseRefOid`). |
| `merge_sha` | `str` | 40-hex merge commit OID (`mergeCommit.oid`, or `""` when unmerged). |
| `mergeable` | `str` | Forge mergeability status (`"MERGEABLE"`, `"CONFLICTING"`, `"UNKNOWN"`, or `""`). |
| `merge_state_status` | `str` | Forge merge-state status (`"CLEAN"`, `"DIRTY"`, `"BEHIND"`, `"BLOCKED"`, `"UNKNOWN"`, or `""`). |
| `review_decision` | `str` | Forge review state (`"APPROVED"`, `"CHANGES_REQUESTED"`, `"REVIEW_REQUIRED"`, or `""`). |
| `checks_summary` | `object` | `{"total": int, "passed": int, "failed": int, "pending": int, "state": str}` where `state` is `"green"`, `"failing"`, `"pending"`, or `"unverified_zero_runs"`. Empty rollups (`total == 0`) or all-`SKIPPED` rollups always classify as `"unverified_zero_runs"`. |
| `changed_paths_count` | `int` | Count of changed file entries on the PR. |
| `changed_paths_sha256` | `str` | SHA-256 hex digest over sorted `<status>\t<previous_filename>\t<filename>\n` rows. |
| `local_worktree` | `str \| null` | Local checkout path matched from `git worktree list --porcelain` for `head_ref_name` (or updated via `record --worktree`). |
| `seeded_from` | `str \| null` | Repo-relative historical dossier/register path when `disposition == "ALREADY_CERTIFIED_SAME_SHA"`, else `null`. |
| `disposition` | `str` | Initial classification assigned during `discover` / `sync-plan` (Section 3). |
| `verdict` | `str` | `"PENDING"` until audited (or `"ALREADY_CERTIFIED_SAME_SHA"` when baseline-matched), then one of the 14 `VALID_VERDICTS` (Section 4). |
| `findings` | `list[object]` | Structured findings `[{"id": str, "severity": str, "file": str, "line": int, "summary": str, "status": "open" \| "resolved"}]`. Unresolved `critical`, `high`, `p0`, or `p1` findings prevent baseline certification. |
| `remediation_pr` | `int \| null` | Follow-up remediation PR number recorded for `REMEDIATED_VIA_PR`. |
| `ci_run_id` | `str \| null` | Verified CI run identifier recorded during execution/landing. |
| `notes` | `str` | Operator or reviewer receipt notes. |
| `updated_at` | `str` | UTC ISO-8601 timestamp of last sync or verdict update for this PR. |

**SHA & State-Drift Invalidation:** When `sync-plan` refreshes an existing `register.json`, an entry preserves its prior `verdict`, `findings`, `remediation_pr`, `ci_run_id`, and `notes` **only** when both its forge `state` and governing SHA match (`merge_sha || head_sha` for `MERGED`; `head_sha` for `OPEN`/`CLOSED`). If an `OPEN` PR previously audited `"APPROVED_CLEAN"` becomes `"OPEN_BLOCKED_OR_CONFLICT"` at the same `head_sha` (e.g., new base conflict or check failure), `sync-plan` downgrades `verdict` to `"NEEDS_REPAIR"`. Any state transition or new push/merge SHA resets `verdict` to `"PENDING"` and clears stale findings/receipts.

---

## 3. Initial Dispositions (`6` Values)

| Disposition | Classification Rule |
| --- | --- |
| `ALREADY_CERTIFIED_SAME_SHA` | Terminal `MERGED` or `CLOSED` PR whose seeded historical dossier or register has `certified == True` (no open blocking findings) at identical `merge_sha` (`MERGED`, falling back to `head_sha`) or `head_sha` (`CLOSED`). `OPEN` PRs never classify as `ALREADY_CERTIFIED_SAME_SHA`. |
| `OPEN_DRAFT` | `state == "OPEN"` and `is_draft == True` (not already certified at `head_sha`). |
| `OPEN_BLOCKED_OR_CONFLICT` | Non-draft `OPEN` PR where `mergeable == "CONFLICTING"`, `merge_state_status` is in `{"DIRTY", "BEHIND", "BLOCKED"}`, `review_decision == "CHANGES_REQUESTED"`, or `checks_summary.state` is in `{"failing", "unverified_zero_runs"}`. |
| `OPEN_READY_FOR_AUDIT` | Non-draft `OPEN` PR with no known conflict, requested changes, failed check, or zero-run rollup. |
| `MERGED_NEEDS_POSTMERGE_AUDIT` | `state == "MERGED"` without a matching certified baseline at `merge_sha` / `head_sha`. |
| `CLOSED_UNMERGED_AUDIT` | `state == "CLOSED"` (unmerged) without a matching certified baseline at `head_sha`. |

---

## 4. Lifecycle Verdicts (`14` `VALID_VERDICTS`) & `summary` Buckets

`select_next_queue` (`clean_prs.py next`) orders `--phase audit` up to `--batch-size K` across entries where `disposition != "ALREADY_CERTIFIED_SAME_SHA"` and `verdict == "PENDING"` (`OPEN` PRs first, then ascending PR number). `--phase execute` returns at most `1` item: `OPEN` PRs with `disposition` in `{"OPEN_READY_FOR_AUDIT", "OPEN_BLOCKED_OR_CONFLICT"}` and `verdict` in `{"APPROVED_CLEAN", "NEEDS_REPAIR"}` first, followed by `MERGED` PRs with `verdict == "NEEDS_REPAIR"`.

| Verdict | Stage / Ledger Event | `summary.counts` Bucket | Terminal for `completed`? | Behavior & Constraints |
| --- | --- | --- | --- | --- |
| `ALREADY_CERTIFIED_SAME_SHA` | Baseline / `AUDIT_VERDICT` | `certified_clean` | Yes | Certified at identical SHA with zero unresolved blocking findings. |
| `APPROVED_CLEAN` | Phase 2A / `AUDIT_VERDICT` | `certified_clean` | `MERGED`: Yes; `OPEN`/`CLOSED`: No (`code_complete`) | Read-only audit passed; `MERGED` PRs are already on `main`, while actionable `OPEN` PRs still await Phase 2B merge (`MERGED_CLEAN`) to reach `completed`. |
| `MERGED_CLEAN` | Phase 2B / `EXECUTION_RECEIPT` | `certified_clean` | Yes | Clean open PR merged to `main` and verified; sets `state = "MERGED"`. |
| `RESOLVED_ON_MAIN` | Phase 2A / `AUDIT_VERDICT` | `certified_clean` | Yes | Merged PR defect no longer reproduces on current `origin/main` blobs. |
| `SUPERSEDED_VERIFIED` | Phase 2A / `AUDIT_VERDICT` | `certified_clean` | Yes | Closed unmerged PR whose commits/tree delta are proven contained in `origin/main`. |
| `REPAIRED_AND_MERGED` | Phase 2B / `EXECUTION_RECEIPT` | `repaired_merged` | Yes | Open PR repaired, verified, and merged to `main`; sets `state = "MERGED"`. |
| `REPAIRED_OPEN_PR` | Phase 2B / `EXECUTION_RECEIPT` | `repaired_open` | No (`code_complete`) | Open PR repaired and pushed with green PR CI under `--no-merge`. |
| `REPAIRED_LOCAL` | Phase 2B / `EXECUTION_RECEIPT` | `repaired_open` | No (`code_complete`) | Local worktree repair and commit completed under `--local-only`. |
| `REMEDIATED_VIA_PR` | Phase 2B / `EXECUTION_RECEIPT` | `remediated_on_main` | Yes | Live regression from a merged PR fixed via forward branch/PR; requires `--remediation-pr <M>`, `--merge-sha`, or non-empty `--notes`. |
| `CLOSED_SUPERSEDED` | Phase 2B / `EXECUTION_RECEIPT` | `closed_superseded` | Yes | Open superseded PR closed with verified containment proof and operator authorization; sets `state = "CLOSED"`. |
| `DRAFT_DEFERRED` | Phase 2A / `AUDIT_VERDICT` | `draft_deferred` | Yes | Draft PR audited and preserved untouched on forge/worktree. |
| `BLOCKED` | Phase 2A or 2B / `BLOCKER` | `blocked` | No (`blocked`) | Hard blocker (foreign custody, semantic conflict, retry-budget stop); sets `plan.md` `status: blocked`. |
| `NEEDS_REPAIR` | Phase 2A / `AUDIT_VERDICT` | `pending` | No (`in_progress`) | Actionable defect, conflict, or missing/failing check queued for Phase 2B. |
| `STRANDED_DELTA` | Phase 2A / `AUDIT_VERDICT` | `pending` | No (`in_progress`) | Closed unmerged PR containing unshipped changes awaiting operator triage or forward recovery. |

*(Unrecorded `"PENDING"` entries also tally under `summary.counts["pending"]` and keep `plan.md` at `status: in_progress`.)*

---

## 5. `prs/pr-<NNN>.md` Dossier & `plan.md` `## Evidence` Contracts

### `prs/pr-<NNN>.md` Structure

- **YAML Frontmatter:** `pr` (`int`), `state`, `disposition`, `verdict`, `head_sha`, `merge_sha`, `updated`.
- **Mandatory H2 Sections:**
  1. `## Identity and Provenance` — Forge URL, `head` `<head_sha>` (`<head_ref_name>`) into `<base_ref_name>` (`<base_sha>`), `merge` `<merge_sha>`, worktree path, seeded baseline source, and `origin/main` checkpoint SHA.
  2. `## Changed-Path & Check Rollup` — Changed path count + `sha256:<digest>`, mergeable/merge-state/review decision, and `checks_summary` rollup (`state`, `total`, `passed`, `failed`, `pending`).
  3. `## Min-Delivery Review & Audit Findings` — Markdown task-list checkboxes (`- [x]` when `status == "resolved"`, `- [ ]` otherwise) for every finding, or summary checkbox when zero findings exist.
  4. `## Disposition & Landing / Remediation Receipt` — Initial disposition, current verdict, `ci_run_id`, `remediation_pr`, and sanitized notes.

### `plan.md` Status & 4-Row `## Evidence` Table

- **Frontmatter `status` derivation (`_compute_plan_status`):**
  - `blocked` if any entry has `verdict == "BLOCKED"`.
  - `in_progress` if cohort is empty or any entry has `verdict` in `{"PENDING", "NEEDS_REPAIR", "STRANDED_DELTA"}`.
  - `completed` if every entry is in the terminal set (`ALREADY_CERTIFIED_SAME_SHA`, `MERGED_CLEAN`, `RESOLVED_ON_MAIN`, `SUPERSEDED_VERIFIED`, `REPAIRED_AND_MERGED`, `REMEDIATED_VIA_PR`, `CLOSED_SUPERSEDED`, `DRAFT_DEFERRED`, plus `APPROVED_CLEAN` when `state == "MERGED"`).
  - `code_complete` otherwise (for example when open PRs stop at `APPROVED_CLEAN`, `REPAIRED_OPEN_PR`, or `REPAIRED_LOCAL`).
- **4-Row `## Evidence` Table:** Always emits exact scopes `local`, `ci`, `deployed`, and `observed` with states in `{"pass", "not_run", "blocked"}`, verified relative links to `[delivery-ledger.md](./delivery-ledger.md)` and `[design.md](./design.md)`, and automatic placeholder sanitization so `TODO`, `TBD`, and `N/A` never appear in generated Markdown.

---

## 6. CLI Exit Codes (`clean_prs.py` & `install_skill.py`)

| Exit Code | Meaning | Triggers |
| --- | --- | --- |
| `0` | Success | Clean discovery, plan sync, queue query, outcome record, summary render, `--apply` install, or verified `--check`. |
| `1` | Runtime / Verification Error | Failed `gh` subprocess, malformed JSON/register, unknown PR in `record`, invalid verdict or missing `REMEDIATED_VIA_PR` receipt, missing destination on `--check`, file/mode drift, extra files, parent traversal (`..`), or symlink in `install_skill.py`. |
| `2` | CLI Usage / Primary-Checkout Refusal | Invalid subcommand or flag, malformed or inverted `--range`, combining `--open-only` / `--range` / `--pr`, combining `--findings-file` and `--findings-json`, non-positive `--pr` / `--remediation-pr` / `--batch-size`, or `PRIMARY_CHECKOUT_READ_ONLY` when `sync-plan` or `record` runs in a primary checkout enforcing `scripts/delivery/worktree-custody.mjs` without `--dry-run` or `--allow-primary-checkout`. |
