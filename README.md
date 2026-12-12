# Project agent skills

Install four complete skill bundles as independent project-local copies with
[`project-skills`](docs/installation.md). Use a reviewed compatible Git commit
and inspect the [source provenance](source-provenance.json) before installing.

| Skill | Scope and prerequisites |
| --- | --- |
| [next-step](skills/next-step/SKILL.md) | Session follow-up within the project's instructions and authorization. Includes its `agents/openai.yaml` metadata. |
| [min-delivery](skills/min-delivery/SKILL.md) | Delivery coordination with [Auto-Recommended & Selected Answers](skills/min-delivery/references/auto-recommended.md); requires the external owning skills, runtime adapter, model and delegation capabilities described in its bundle. |
| [ship-to-main](skills/ship-to-main/SKILL.md) | Project-aware shipping with revision-bound CI and integration proof; discovers required project gates and preserves owned verification worktrees. |
| [clean-worktree](skills/clean-worktree/SKILL.md) | Project-aware retirement with ignored-state preservation, custody and integration proof; preserves resources when ownership or proof is unresolved. |

Standalone portable skills install independently into `<project>/.agents/skills/<name>` via `python3 -B skills/<name>/scripts/install_skill.py --project <repo-root> --apply` (`--check` to verify) without changing the four-bundle `.agents/project-skills.json` v1 receipt:

| Standalone skill | Scope and installer |
| --- | --- |
| [plans-linear-sync](skills/plans-linear-sync/SKILL.md) | One-way `plans/` -> Linear project issue synchronization (`GraphQL` or OAuth `linear` MCP) via `skills/plans-linear-sync/scripts/install_skill.py`. |
| [clean-prs](skills/clean-prs/SKILL.md) | Atomic PR backlog `sync-plan`, parallel read-only `min-delivery` audits, and sequential repair/landing via `skills/clean-prs/scripts/install_skill.py`. |
| [one-gate](skills/one-gate/SKILL.md) | Single upfront `Design + Plan + Selected Answers Preview + Preset` checkpoint (`ship-and-clean`, `pr-only`, `local-only`) with `pnpm delivery:autopilot` or portable `min-delivery` fallback via `skills/one-gate/scripts/install_skill.py`. |
| [ship-and-clean](skills/ship-and-clean/SKILL.md) | Unified existing-target ship + CWD-safe retirement (`Mode A`) or new-task `one-gate --preset ship-and-clean` (`Mode B`) via `skills/ship-and-clean/scripts/install_skill.py`. |
| [audit-plan](skills/audit-plan/SKILL.md) | Pre-implementation plan & cross-app workflow validation, stale-path inspection (`audit_plan.py inspect`), single-batch Q&A gate, and atomic `agent_code_ready` stamping (`audit_plan.py stamp`) via `skills/audit-plan/scripts/install_skill.py`. |
| [auto-deliver-plan](skills/auto-deliver-plan/SKILL.md) | Zero-manual-operation plan execution (`plan_queue.py select`), PR publication, pre-merge `clean-prs --pr <N>` whole-diff & CI audit/auto-repair, squash-merge, and worktree retirement via `skills/auto-deliver-plan/scripts/install_skill.py`. |

### Optional repository `AGENTS.md` Auto-Recommended & `Selected Answers` snippet

To enforce the 3-tier [Auto-Recommended contract](skills/min-delivery/references/auto-recommended.md) across external `superpowers:*` skills in a target repository without editing `~/.gemini` or `~/.codex`:

```markdown
- **Auto-Recommended Option, 1-Gate & End-of-Run `Selected Answers` Policy** (`.agents/skills/min-delivery/references/auto-recommended.md`; pass `--interactive` or `/grill-me` to opt out):
  - **Tier 1 (`0` pauses):** Auto-select `(Recommended)` silently for codebase-discoverable technical choices, standing project defaults (`--no-follow-up`), `superpowers:brainstorming` approach/section checks, `superpowers:writing-plans` execution handoff (`Subagent-Driven` when tasks are disjoint, `Inline` otherwise), and `superpowers:finishing-a-development-branch` when `--local-only`, `--no-merge`, or an Authority Preset is active.
  - **Tier 2 (`1` upfront pause vs `0` pauses):** Pause once on unapproved new features/behavior changes with `Design + Plan + Selected Answers Preview + Authority Preset` (`ship-and-clean` *(Recommended)* | `pr-only` | `local-only`); `0` upfront pauses on accepted plans, proven-cause bugfixes, or docs-only edits within existing authority.
  - **Tier 3 (never auto-selected):** Always pause on authority upgrades (`local-edit < commit < push+PR < merge < deploy`), destructive actions (`--quarantine`, `gh pr close`, `manage.sh up/down`), or genuine product/contract ambiguity.
  - **Mandatory `Selected Answers` report:** End every workflow/skill run (and `delivery-ledger.md` / Linear `[Report]` issue) with `### Selected Answers` (`# | Stage | Question / Decision | Selected Answer | Source | Rationale / Override Note` tagged `auto-recommended`, `user-selected`, or `project-default`, or `- **Selected answers:** None` on zero-decision runs).
```

The root executable accepts a clean local Git source or a public GitHub snapshot:

```bash
/path/to/compatible-clone/project-skills install --from /path/to/clean-source
/path/to/compatible-clone/project-skills install --from github:owner/repo --revision "<reviewed-compatible-ref>"
/path/to/compatible-clone/project-skills check
/path/to/compatible-clone/project-skills update --revision "<reviewed-compatible-ref>"
```

Run from the target project's Git checkout, or supply `--project /absolute/path`.
Follow the [bootstrap and installation guide](docs/installation.md) first. The
CLI requires a compatible source commit containing the root executable and
`project-skills-source.json`. Verify the selected ref before use; branch names and
PR state do not establish compatibility. No released tag or npm/npx package is
claimed.

Codex and Antigravity use the copies in `.agents/skills`; Claude Code uses four
relative links in `.claude/skills` pointing to those same copies. These are the
documented discovery layouts, not evidence of activation in a fresh runtime.
No fresh-session runtime qualification is claimed.

Updates are explicit and refuse installed drift. The exact v1 receipt remains
`.agents/project-skills.json`; a transaction-owned source sidecar records origin,
pin and Claude alias ownership. Same-volume backups/cache default to
`.project-skills/`, outside discovery. An exclusive project lock, verified
backups and durable journal support interruption recovery with `project-skills
recover`, even offline without the original source/cache. See the guide for
legacy migration, dependency checks and recovery limits.

Project installations are independent copies; no live source links, automatic
updates or global settings changes are made. The bundled user-level
`sync-installations.py` is a separate operation and refuses project installations.
Inailso's indexed `tools/project-agent-skills` gitlink must separately match the
receipt revision where project policy requires it; this installer does not change
that pin or policy.

For user-global fallback discovery across repositories without `.agents/skills`,
run `python3 -B scripts/global-skills.py install --from /path/to/clean-source [--home "$HOME"]`
(`update [--from /path/to/clean-source]` to advance to a new clean commit; `check`
for offline SHA-256 verification). It atomically populates `<home>/.codex/skills/<name>`
across all ten portable skills (`min-delivery`, `next-step`, `ship-to-main`,
`clean-worktree`, `plans-linear-sync`, `clean-prs`, `one-gate`, `ship-and-clean`,
`audit-plan`, `auto-deliver-plan`)
with a `0600` receipt (`.codex/skills/.project-agent-skills-global.json`) and
`<home>/.gemini/config/skills/<name>` directory symlinks while preserving unmanaged
user skills and allowing repository-local `.agents/skills` copies to take precedence.

[Superpowers](https://github.com/obra/superpowers) remains an external dependency.
Project-specific custody, PR validation, closure and cleanup utilities are not
distributed here. Shipping and cleanup discover the active project contract;
required utilities remain mandatory, while projects without them use the
documented generic checks. Installing skills does not authorize publication or
resource removal.
The min-delivery version/manifest describes that bundle, not a repository release.
No license has been selected.

For contributions, run `python3 -B scripts/check.py` from this checkout. See the
[repository delivery guide](docs/min-delivery.md) for prerequisites, CI evidence,
worktree ownership and closure.
