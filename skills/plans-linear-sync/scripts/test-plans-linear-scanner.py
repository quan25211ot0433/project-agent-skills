#!/usr/bin/env python3
"""Unit tests for canonical plan, phase, merge-status scanner, and redaction."""
from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import plan_scanner  # noqa: E402


@dataclass(frozen=True)
class FakeConfig:
    repo_key: str = 'quan25211ot0433/monorepoInailsokit'
    project: str = 'inailso'
    plan_dirs: tuple[str, ...] = ('plans/active', 'plans/proposals', 'plans')
    archive_dir: str = 'plans/archive'
    legacy_seed_path: str | None = None
    plan_filenames: tuple[str, ...] = ('plan.md',)
    parent_only_plan_globs: tuple[str, ...] = ()


@dataclass(frozen=True)
class FakeTarget:
    root: Path
    config: FakeConfig
    is_git_repo: bool = True


def git(cwd: Path, *args: str) -> str:
    return subprocess.check_output(
        ['git', '-C', str(cwd), *args],
        stderr=subprocess.DEVNULL,
    ).decode().strip()


class PlanScannerTests(unittest.TestCase):
    def _init_repo(self, root: Path) -> Path:
        root.mkdir(parents=True, exist_ok=True)
        git(root, 'init', '-q', '-b', 'main')
        git(root, 'config', 'user.email', 'test@example.invalid')
        git(root, 'config', 'user.name', 'Test Runner')
        (root / 'README.md').write_text('# Repo\n', encoding='utf-8')
        git(root, 'add', 'README.md')
        git(root, 'commit', '-qm', 'initial commit')
        main_sha = git(root, 'rev-parse', 'HEAD')
        git(root, 'update-ref', 'refs/remotes/origin/main', main_sha)
        return root.resolve()

    def _write_plan(self, root: Path, rel_dir: str, plan_id: str, content: str) -> Path:
        plan_dir = root / rel_dir / plan_id
        plan_dir.mkdir(parents=True, exist_ok=True)
        plan_file = plan_dir / 'plan.md'
        plan_file.write_text(content, encoding='utf-8')
        return plan_dir

    def test_status_token_dialects_and_delivery_state_override(self):
        cases = {
            'pending': 'pending',
            'TODO': 'pending',
            'backlog': 'pending',
            'planned': 'pending',
            'draft': 'pending',
            'blocked': 'blocked',
            'hold': 'blocked',
            'on_hold': 'blocked',
            'on-hold': 'blocked',
            'in_progress': 'in_progress',
            'in-progress': 'in_progress',
            'In Progress': 'in_progress',
            'active': 'in_progress',
            'partial': 'in_progress',
            'scout': 'in_progress',
            'source-verified-live-unobserved': 'in_progress',
            'wip': 'in_progress',
            'code_complete': 'code_complete',
            'code-complete': 'code_complete',
            'code complete': 'code_complete',
            'in_review': 'code_complete',
            'in-review': 'code_complete',
            'in review': 'code_complete',
            'review': 'code_complete',
            'completed': 'completed',
            'complete': 'completed',
            'done': 'completed',
            'merged': 'completed',
            'retained': 'completed',
            'cancelled': 'cancelled',
            'canceled': 'cancelled',
            'superseded': 'cancelled',
            'retired': 'cancelled',
            'abandoned': 'cancelled',
            'deleted': 'cancelled',
            '`code_complete` — Source merged via PR #5': 'code_complete',
            '**Complete** (verified on main)': 'completed',
            'in-progress – wave 2': 'in_progress',
            'done; all checks green': 'completed',
            'Complete...': 'completed',
            '`blocked`: awaiting credentials': 'blocked',
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(plan_scanner.normalize_status_token(raw), expected)

        self.assertIsNone(plan_scanner.normalize_status_token('Foundation/source verified; acceptance pending'))
        self.assertIsNone(plan_scanner.normalize_status_token(''))

        with tempfile.TemporaryDirectory() as tmp:
            repo = self._init_repo(Path(tmp) / 'repo')
            self._write_plan(
                repo,
                'plans/active',
                '261001-kyc-inprog-cc',
                '---\n'
                'title: "KYC Workspace"\n'
                'status: in-progress\n'
                'delivery_state: code_complete\n'
                'priority: P1\n'
                'branch: main\n'
                '---\n\n'
                '## Acceptance criteria\n'
                '- [x] Unit suite\n'
                '- [ ] Live TUI run\n',
            )
            self._write_plan(
                repo,
                'plans/active',
                '261002-kyc-comp-cc',
                '---\n'
                'title: "KYC Cutover"\n'
                'status: completed\n'
                'delivery_state: code_complete\n'
                'priority: p0\n'
                'branch: main\n'
                '---\n',
            )
            self._write_plan(
                repo,
                'plans/active',
                '261003-dialect-scout',
                '---\n'
                'title: "Scout Plan"\n'
                'status: source-verified-live-unobserved\n'
                'priority: P3\n'
                '---\n',
            )

            plans = {
                p.plan_id: p
                for p in plan_scanner.scan_repository_plans(FakeTarget(root=repo, config=FakeConfig()))
            }
            self.assertEqual(plans['261001-kyc-inprog-cc'].declared_status, 'code_complete')
            self.assertEqual(plans['261001-kyc-inprog-cc'].effective_status, 'code_complete')
            self.assertEqual(plans['261001-kyc-inprog-cc'].priority_code, 'P1')
            self.assertEqual(plans['261001-kyc-inprog-cc'].criteria_checked, 1)
            self.assertEqual(plans['261001-kyc-inprog-cc'].criteria_total, 2)

            self.assertEqual(plans['261002-kyc-comp-cc'].declared_status, 'code_complete')
            self.assertEqual(plans['261002-kyc-comp-cc'].effective_status, 'code_complete')
            self.assertEqual(plans['261002-kyc-comp-cc'].priority_code, 'P0')

            self.assertEqual(plans['261003-dialect-scout'].declared_status, 'in_progress')
            self.assertEqual(plans['261003-dialect-scout'].effective_status, 'in_progress')
            self.assertEqual(plans['261003-dialect-scout'].priority_code, 'P3')

    def test_frontmatter_less_plans_and_fenced_code_block_exclusion(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._init_repo(Path(tmp) / 'repo')
            self._write_plan(
                repo,
                'plans',
                '261010-inline-complete',
                '# Master Plan\n\n'
                'Status: Complete. Landed across workspace.\n\n'
                '- [ ] Unchecked follow-up note\n',
            )
            self._write_plan(
                repo,
                'plans',
                '261011-inline-bold',
                '# Bold Status Plan\n\n'
                '**Status:** in progress (wave 2)\n',
            )
            self._write_plan(
                repo,
                'plans',
                '261012-checkbox-partial',
                '# Checkbox Partial Plan\n\n'
                '- [x] Task 1\n'
                '- [x] Task 2\n'
                '- [ ] Task 3\n'
                '- [ ] Task 4\n'
                '- [ ] Task 5\n\n'
                '```markdown\n'
                '- [x] Fake checked in backtick fence\n'
                '- [ ] Fake unchecked in backtick fence\n'
                '## Evidence\n'
                '| Scope | State | Evidence |\n'
                '| --- | --- | --- |\n'
                '| local | blocked | Fake blocked inside code block |\n'
                '```\n\n'
                '~~~markdown\n'
                '- [x] Fake checked in tilde fence\n'
                '~~~\n',
            )
            self._write_plan(
                repo,
                'plans',
                '261013-checkbox-zero',
                '# Checkbox Zero Plan\n\n'
                '- [ ] Step A\n'
                '- [ ] Step B\n',
            )
            self._write_plan(
                repo,
                'plans',
                '261014-checkbox-all',
                '# Checkbox All Plan\n\n'
                '- [x] Step A\n'
                '- [X] Step B\n',
            )
            self._write_plan(
                repo,
                'plans',
                '261015-no-checkboxes',
                '# Prose Only Plan\n\n'
                'Exploratory architecture notes.\n',
            )

            plans = {
                p.plan_id: p
                for p in plan_scanner.scan_repository_plans(FakeTarget(root=repo, config=FakeConfig()))
            }
            self.assertEqual(plans['261010-inline-complete'].title, 'Master Plan')
            self.assertEqual(plans['261010-inline-complete'].effective_status, 'completed')

            self.assertEqual(plans['261011-inline-bold'].effective_status, 'in_progress')

            partial = plans['261012-checkbox-partial']
            self.assertEqual((partial.tasks_checked, partial.tasks_total), (2, 5))
            self.assertEqual(partial.declared_status, 'in_progress')
            self.assertEqual(partial.effective_status, 'in_progress')

            self.assertEqual(plans['261013-checkbox-zero'].effective_status, 'pending')
            self.assertEqual((plans['261013-checkbox-zero'].tasks_checked, plans['261013-checkbox-zero'].tasks_total), (0, 2))

            self.assertEqual(plans['261014-checkbox-all'].declared_status, 'code_complete')
            self.assertEqual(plans['261014-checkbox-all'].effective_status, 'code_complete')
            self.assertEqual((plans['261014-checkbox-all'].tasks_checked, plans['261014-checkbox-all'].tasks_total), (2, 2))

            self.assertEqual(plans['261015-no-checkboxes'].effective_status, 'pending')

    def test_strict_merge_promotion_and_safety_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._init_repo(Path(tmp) / 'repo')

            # 1. Feature branch merged via ancestry -> promotes to completed
            git(repo, 'checkout', '-qb', 'feat/ancestry-merged')
            (repo / 'feature_a.txt').write_text('a\n', encoding='utf-8')
            git(repo, 'add', 'feature_a.txt')
            git(repo, 'commit', '-qm', 'feat: ancestry merged')
            git(repo, 'checkout', '-q', 'main')
            git(repo, 'merge', '--no-ff', '-qm', 'Merge feat/ancestry-merged', 'feat/ancestry-merged')

            # 2. Feature branch merged then reverted on main -> stays code_complete
            git(repo, 'checkout', '-qb', 'feat/reverted-branch')
            (repo / 'feature_rev.txt').write_text('rev\n', encoding='utf-8')
            git(repo, 'add', 'feature_rev.txt')
            git(repo, 'commit', '-qm', 'feat: will revert')
            reverted_sha = git(repo, 'rev-parse', 'HEAD')
            git(repo, 'checkout', '-q', 'main')
            git(repo, 'merge', '--ff-only', '-q', 'feat/reverted-branch')
            git(repo, 'revert', '--no-edit', reverted_sha)

            # 3. Squash-merged commit on main (retired branch, matched via prs_override)
            (repo / 'feature_squash.txt').write_text('squash\n', encoding='utf-8')
            git(repo, 'add', 'feature_squash.txt')
            git(repo, 'commit', '-qm', 'feat: squash commit (#214)')
            squash_merge_oid = git(repo, 'rev-parse', 'HEAD')

            # 4. Unmerged feature branch -> stays code_complete
            git(repo, 'checkout', '-qb', 'feat/unmerged')
            (repo / 'unmerged.txt').write_text('wip\n', encoding='utf-8')
            git(repo, 'add', 'unmerged.txt')
            git(repo, 'commit', '-qm', 'feat: unmerged')
            git(repo, 'checkout', '-q', 'main')

            main_tip = git(repo, 'rev-parse', 'main')
            git(repo, 'update-ref', 'refs/remotes/origin/main', main_tip)

            # Plan A: clean merged ancestry
            self._write_plan(
                repo,
                'plans/active',
                '261020-merged-ancestry',
                '---\n'
                'title: "Ancestry Merged"\n'
                'status: code_complete\n'
                'branch: feat/ancestry-merged\n'
                '---\n\n'
                '## Acceptance Criteria\n'
                '- [x] All tests pass\n'
                '- [x] Docs updated\n\n'
                '## Evidence\n'
                '| Scope | State | Evidence |\n'
                '| --- | --- | --- |\n'
                '| local | pass | 12/12 |\n',
            )

            # Plan B: squash-merged retired branch via prs_override
            self._write_plan(
                repo,
                'plans/active',
                '261021-squash-merged',
                '---\n'
                'title: "Squash Merged"\n'
                'status: code_complete\n'
                'branch: feat/squash-retired\n'
                '---\n\n'
                '## Acceptance Criteria\n'
                '- [x] Verified\n',
            )

            # Plan C: INA-1511 guard (branch: main with 10/11 criteria) -> stays code_complete
            criteria_lines = '\n'.join(['- [x] Met criterion'] * 10 + ['- [ ] Live PTY matrix'])
            self._write_plan(
                repo,
                'plans/active',
                '261012-1022-reliable-dev-startup',
                '---\n'
                'title: "Reliable development startup"\n'
                'status: code_complete\n'
                'branch: main\n'
                '---\n\n'
                '## Acceptance criteria\n'
                f'{criteria_lines}\n',
            )

            # Plan D: branch: main even with 0 unchecked criteria (no head_sha) -> stays code_complete
            self._write_plan(
                repo,
                'plans/active',
                '261022-main-branch-guard',
                '---\n'
                'title: "Main Branch Guard"\n'
                'status: code_complete\n'
                'branch: origin/main\n'
                '---\n\n'
                '## Acceptance Criteria\n'
                '- [x] Done\n',
            )

            # Plan E: Reverted commit -> stays code_complete
            self._write_plan(
                repo,
                'plans/active',
                '261023-reverted',
                '---\n'
                'title: "Reverted Plan"\n'
                'status: code_complete\n'
                'branch: feat/reverted-branch\n'
                '---\n\n'
                '## Acceptance Criteria\n'
                '- [x] Done\n',
            )

            # Plan F: Merged branch, all criteria checked, but Evidence has blocked row -> stays code_complete
            self._write_plan(
                repo,
                'plans/active',
                '261024-evidence-blocked',
                '---\n'
                'title: "Blocked Evidence Hold"\n'
                'status: code_complete\n'
                'branch: feat/ancestry-merged\n'
                '---\n\n'
                '## Acceptance Criteria\n'
                '- [x] Code ready\n\n'
                '## Evidence\n'
                '| Scope | State | Evidence |\n'
                '| --- | --- | --- |\n'
                '| local | pass | green |\n'
                '| deployed | blocked | Awaiting production secret |\n',
            )

            # Plan G: Merged branch, zero blocked evidence, but unchecked acceptance criterion -> stays code_complete
            self._write_plan(
                repo,
                'plans/active',
                '261025-unchecked-criterion',
                '---\n'
                'title: "Unchecked Criterion Hold"\n'
                'status: code_complete\n'
                'branch: feat/ancestry-merged\n'
                '---\n\n'
                '## Acceptance Criteria\n'
                '- [x] Unit tests\n'
                '- [ ] Production canary\n',
            )

            # Plan H: Unmerged feature branch -> stays code_complete
            self._write_plan(
                repo,
                'plans/active',
                '261026-unmerged',
                '---\n'
                'title: "Unmerged Feature"\n'
                'status: code_complete\n'
                'branch: feat/unmerged\n'
                '---\n',
            )

            # Plan I: New unmerged local branch reusing a previously squash-merged branch name -> MUST stay code_complete
            git(repo, 'checkout', '-qb', 'feat/squash-reused')
            (repo / 'reused_wip.txt').write_text('new unmerged work\n', encoding='utf-8')
            git(repo, 'add', 'reused_wip.txt')
            git(repo, 'commit', '-qm', 'feat: new unmerged work on reused branch name')
            git(repo, 'checkout', '-q', 'main')

            self._write_plan(
                repo,
                'plans/active',
                '261128-reused-branch-name',
                '---\n'
                'title: "Reused Branch Unmerged Work"\n'
                'status: code_complete\n'
                'branch: feat/squash-reused\n'
                'created: 2026-11-10\n'
                '---\n\n'
                '## Acceptance Criteria\n'
                '- [x] Ready for new PR\n',
            )

            prs_override = [
                {
                    'number': 214,
                    'state': 'MERGED',
                    'headRefName': 'feat/squash-retired',
                    'headRefOid': 'deadbeef' * 5,
                    'mergedAt': '2026-11-20T10:00:00Z',
                    'mergeCommit': {'oid': squash_merge_oid},
                },
                {
                    'number': 199,
                    'state': 'MERGED',
                    'headRefName': 'feat/squash-reused',
                    'headRefOid': 'cafebabe' * 5,
                    'mergedAt': '2026-11-20T10:00:00Z',
                    'mergeCommit': {'oid': squash_merge_oid},
                },
            ]

            plans = {
                p.plan_id: p
                for p in plan_scanner.scan_repository_plans(
                    FakeTarget(root=repo, config=FakeConfig()),
                    prs_override=prs_override,
                )
            }

            self.assertEqual(plans['261020-merged-ancestry'].effective_status, 'completed')
            self.assertEqual(plans['261021-squash-merged'].effective_status, 'completed')
            self.assertEqual(plans['261021-squash-merged'].pr_number, 214)

            ina_1511 = plans['261012-1022-reliable-dev-startup']
            self.assertEqual(ina_1511.declared_status, 'code_complete')
            self.assertEqual(ina_1511.effective_status, 'code_complete')
            self.assertEqual((ina_1511.criteria_checked, ina_1511.criteria_total), (10, 11))

            self.assertEqual(plans['261022-main-branch-guard'].effective_status, 'code_complete')
            self.assertEqual(plans['261023-reverted'].effective_status, 'code_complete')
            self.assertEqual(plans['261024-evidence-blocked'].effective_status, 'code_complete')
            self.assertEqual(plans['261025-unchecked-criterion'].effective_status, 'code_complete')
            self.assertEqual(plans['261026-unmerged'].effective_status, 'code_complete')
            self.assertEqual(plans['261128-reused-branch-name'].effective_status, 'code_complete')
            self.assertIsNone(plans['261128-reused-branch-name'].pr_number)

            # Case 9: Freshly created branch sitting right at base_ref (0 commits ahead) with uncommitted code_complete plan
            git(repo, 'branch', 'feat/zero-commit-unmerged', 'main')
            self._write_plan(
                repo,
                'plans/active',
                '261129-zero-commit-branch',
                '---\ntitle: "Zero Commit Branch"\nstatus: code_complete\nbranch: feat/zero-commit-unmerged\ncreated: 2026-11-29\n---\n\n'
                '## Acceptance Criteria\n- [x] Done locally\n\n'
                '## Evidence\n| Scope | State | Evidence |\n|---|---|---|\n| local | pass | [ledger](./plan.md) |\n',
            )
            plans_with_zero = {
                p.plan_id: p
                for p in plan_scanner.scan_repository_plans(
                    FakeTarget(root=repo, config=FakeConfig()),
                    prs_override=[
                        {
                            'number': 999,
                            'state': 'OPEN',
                            'headRefName': 'feat/unrelated-open-pr',
                            'headRefOid': git(repo, 'rev-parse', 'HEAD'),
                        }
                    ],
                )
            }
            self.assertEqual(plans_with_zero['261129-zero-commit-branch'].effective_status, 'code_complete')
            self.assertIsNone(plans_with_zero['261129-zero-commit-branch'].pr_number)

    def test_phase_tables_two_col_three_col_and_checkbox_derivation(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._init_repo(Path(tmp) / 'repo')

            # Plan 1: 2-column ## Phases table + frontmatter override + checkbox fallback
            p1_dir = self._write_plan(
                repo,
                'plans/active',
                '261030-two-col-phases',
                '---\n'
                'title: "Two Column Phases"\n'
                'status: in_progress\n'
                '---\n\n'
                '## Phases\n\n'
                '| Phase | Status | Notes |\n'
                '| --- | --- | --- |\n'
                '| [Phase One](./phase-01-setup.md) | complete — merged in PR #10 | Done |\n'
                '| [Phase Two](./phase-02-api.md) | in_progress (wave 1) | Active |\n'
                '| [Phase Three](./phase-03-ui.md) | Foundation ready; acceptance pending | Prose |\n',
            )
            # phase-01: table says complete — overrides 0/2 checkboxes
            (p1_dir / 'phase-01-setup.md').write_text(
                '# Setup\n\n- [ ] Old checkbox 1\n- [ ] Old checkbox 2\n',
                encoding='utf-8',
            )
            # phase-02: frontmatter says blocked — overrides table in_progress
            (p1_dir / 'phase-02-api.md').write_text(
                '---\ntitle: "API Layer"\nstatus: blocked\n---\n\n- [x] Route\n- [x] Test\n',
                encoding='utf-8',
            )
            # phase-03: table status is unrecognized prose -> falls back to checkboxes (2/2 -> code_complete)
            (p1_dir / 'phase-03-ui.md').write_text(
                '# UI Layer\n\n- [x] Screen\n- [x] Test\n',
                encoding='utf-8',
            )
            # phase-04: not in table -> checkbox 1/3 -> in_progress
            (p1_dir / 'phase-04-docs.md').write_text(
                '# Docs\n\n- [x] Draft\n- [ ] Review\n- [ ] Publish\n',
                encoding='utf-8',
            )

            # Plan 2: 3-column ## Phases and dependencies table + blocked parent inheritance for 0/N phase
            p2_dir = self._write_plan(
                repo,
                'plans/active',
                '261031-three-col-blocked',
                '---\n'
                'title: "Three Column Blocked"\n'
                'status: blocked\n'
                '---\n\n'
                '## Phases and dependencies\n\n'
                '| # | Phase | Status | Depends on |\n'
                '| --- | --- | --- | --- |\n'
                '| 1 | Bootstrap | done (PR #2) | - |\n',
            )
            (p2_dir / 'phase-01-bootstrap.md').write_text('# Bootstrap\n- [ ] item\n', encoding='utf-8')
            (p2_dir / 'phase-02-waiting.md').write_text('# Waiting\n- [ ] item 1\n- [ ] item 2\n', encoding='utf-8')

            # Plan 3: completed parent advances code_complete/implicit phases to completed while keeping explicit hold
            p3_dir = self._write_plan(
                repo,
                'plans/active',
                '261032-parent-completed',
                '---\n'
                'title: "Completed Parent"\n'
                'status: completed\n'
                '---\n',
            )
            (p3_dir / 'phase-01-impl.md').write_text(
                '---\ntitle: "Impl"\nstatus: code_complete\n---\n- [x] a\n',
                encoding='utf-8',
            )
            (p3_dir / 'phase-02-verify.md').write_text('# Verify\n- [x] b\n', encoding='utf-8')
            (p3_dir / 'phase-03-held.md').write_text(
                '---\ntitle: "Held"\nstatus: blocked\n---\n- [ ] c\n',
                encoding='utf-8',
            )

            plans = {
                p.plan_id: p
                for p in plan_scanner.scan_repository_plans(FakeTarget(root=repo, config=FakeConfig()))
            }

            p1_phases = {ph.phase_id: ph for ph in plans['261030-two-col-phases'].phases}
            self.assertEqual(p1_phases['phase-01-setup'].phase_num, '01')
            self.assertEqual(p1_phases['phase-01-setup'].effective_status, 'completed')
            self.assertEqual(p1_phases['phase-02-api'].effective_status, 'blocked')
            self.assertEqual(p1_phases['phase-03-ui'].effective_status, 'code_complete')
            self.assertEqual(p1_phases['phase-04-docs'].effective_status, 'in_progress')

            p2_phases = {ph.phase_id: ph for ph in plans['261031-three-col-blocked'].phases}
            self.assertEqual(p2_phases['phase-01-bootstrap'].effective_status, 'completed')
            self.assertEqual(p2_phases['phase-02-waiting'].effective_status, 'blocked')

            p3_phases = {ph.phase_id: ph for ph in plans['261032-parent-completed'].phases}
            self.assertEqual(p3_phases['phase-01-impl'].effective_status, 'completed')
            self.assertEqual(p3_phases['phase-02-verify'].effective_status, 'completed')
            self.assertEqual(p3_phases['phase-03-held'].effective_status, 'blocked')

    def test_archive_filtering_container_exclusion_and_pruned_plans(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._init_repo(Path(tmp) / 'repo')
            self._write_plan(
                repo,
                'plans/active',
                '261101-active-plan',
                '---\ntitle: "Active Plan"\nstatus: in_progress\n---\n',
            )
            # Duplicate in plans/ should be deduplicated in favor of plans/active
            self._write_plan(
                repo,
                'plans',
                '261101-active-plan',
                '---\ntitle: "Duplicate Stale"\nstatus: pending\n---\n',
            )
            # Container directory plans/templates/plan.md must be ignored
            self._write_plan(
                repo,
                'plans',
                'templates',
                '---\ntitle: "Template"\nstatus: pending\n---\n',
            )
            # Unbound archived plan
            self._write_plan(
                repo,
                'plans/archive',
                '260801-old-unbound',
                '---\ntitle: "Old Unbound"\nstatus: completed\n---\n',
            )
            # Bound archived plan
            self._write_plan(
                repo,
                'plans/archive',
                '260915-bound-archived',
                '---\ntitle: "Bound Archived"\nstatus: completed\n---\n',
            )

            seed_dir = repo / '.agents'
            seed_dir.mkdir()
            pruned_entry = {
                'plan_id': '261002-1641-separate-service-subscriptions',
                'title': 'Separate Service Subscriptions (/Users/alice/private/note)',
                'rel_path': 'plans/archive/261002-1641-separate-service-subscriptions/plan.md',
                'effective_status': 'completed',
                'summary_line': 'Completed & pruned with token ghp_secret999',
                'phases': [
                    {
                        'phase_id': 'phase-01-schema',
                        'phase_num': '01',
                        'title': 'Schema (/Users/alice/schema.sql)',
                        'rel_path': 'plans/archive/261002-1641-separate-service-subscriptions/phase-01-schema.md',
                        'effective_status': 'completed',
                        'summary_line': 'Pruned phase lin_api_secret123',
                    }
                ],
            }
            (seed_dir / 'plans-linear-seed.json').write_text(
                json.dumps({'bindings': {}, 'pruned_plans': [pruned_entry]}),
                encoding='utf-8',
            )
            target = FakeTarget(
                root=repo,
                config=FakeConfig(legacy_seed_path='.agents/plans-linear-seed.json'),
            )

            # Default scan with bound_plan_ids={'260915-bound-archived'}
            default_plans = {
                p.plan_id: p
                for p in plan_scanner.scan_repository_plans(
                    target,
                    include_archive=False,
                    bound_plan_ids={'260915-bound-archived'},
                )
            }
            self.assertIn('261101-active-plan', default_plans)
            self.assertEqual(default_plans['261101-active-plan'].title, 'Active Plan')
            self.assertFalse(default_plans['261101-active-plan'].is_archived)
            self.assertNotIn('templates', default_plans)
            self.assertNotIn('260801-old-unbound', default_plans)
            self.assertIn('260915-bound-archived', default_plans)
            self.assertTrue(default_plans['260915-bound-archived'].is_archived)

            pruned = default_plans['261002-1641-separate-service-subscriptions']
            self.assertEqual(pruned.effective_status, 'completed')
            self.assertTrue(pruned.is_archived)
            self.assertNotIn('/Users/alice', pruned.title)
            self.assertIn('<redacted-path>', pruned.title)
            self.assertNotIn('ghp_secret999', pruned.summary_line)
            self.assertEqual(len(pruned.phases), 1)
            self.assertEqual(pruned.phases[0].effective_status, 'completed')
            self.assertNotIn('lin_api_secret123', pruned.phases[0].summary_line)

            # Explicit include_archive=True includes unbound archive
            all_plans = {
                p.plan_id: p
                for p in plan_scanner.scan_repository_plans(target, include_archive=True)
            }
            self.assertIn('260801-old-unbound', all_plans)

            # Explicit plan_filter on unbound archive includes only that plan
            filtered = plan_scanner.scan_repository_plans(target, plan_filter='260801-old-unbound')
            self.assertEqual([p.plan_id for p in filtered], ['260801-old-unbound'])

            # Explicit pruned_plans parameter also works without legacy_seed_path
            direct_pruned = plan_scanner.scan_repository_plans(
                FakeTarget(root=repo, config=FakeConfig()),
                plan_filter='261002-1641-separate-service-subscriptions',
                pruned_plans=[pruned_entry],
            )
            self.assertEqual(len(direct_pruned), 1)
            self.assertEqual(direct_pruned[0].plan_id, '261002-1641-separate-service-subscriptions')

    def test_redaction_strips_workstation_paths_and_credentials_preserving_delimiters(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._init_repo(Path(tmp) / 'repo')
            aws_fixture = 'AKIA' + 'IOSFODNN7EXAMPLE'
            raw = (
                f'Repo file `{repo}/apps/api/src/main.ts` and '
                '`/Users/alice/secret/app/file.ts`, '
                '(/home/bob/.ssh/id_rsa), '
                '[/private/var/tmp/socket], '
                '"/var/folders/xx/tmp/cache" '
                'tokens: `lin_api_123456`, (ghp_abcdef), [github_pat_11AA], '
                f'{aws_fixture}, `sk-proj-999`, (Bearer eyJhbG.abc_123-xyz), '
                '`postgres://u:p@h/db`, and (`MY_API_KEY=xyz`) plus SECRET_TOKEN="topsecret".'
            )
            redacted = plan_scanner.redact_sensitive(raw, repo_root=repo)

            self.assertIn('`apps/api/src/main.ts`', redacted)
            self.assertIn('`<redacted-path>`', redacted)
            self.assertIn('(<redacted-path>)', redacted)
            self.assertIn('[<redacted-path>]', redacted)
            self.assertIn('"<redacted-path>"', redacted)
            self.assertIn('`postgres://u:<redacted>@h/db`', redacted)
            self.assertIn('(`MY_API_KEY=<redacted>`)', redacted)

            for leaked in (
                '/Users/alice',
                '/home/bob',
                '/private/var/tmp',
                '/var/folders/xx',
                'lin_api_123456',
                'ghp_abcdef',
                'github_pat_11AA',
                aws_fixture,
                'sk-proj-999',
                'eyJhbG.abc_123-xyz',
                ':p@',
                'MY_API_KEY=xyz',
                'topsecret',
            ):
                with self.subTest(leaked=leaked):
                    self.assertNotIn(leaked, redacted)

            # Verify scanner applies redact_sensitive to plan & phase titles and summary lines
            p_dir = self._write_plan(
                repo,
                'plans/active',
                '261110-redact-scan',
                '---\n'
                'title: "Fix `/Users/alice/secret/app/file.ts` auth"\n'
                'status: in_progress\n'
                '---\n\n'
                '- [ ] Rotate `lin_api_123456` in `/var/folders/xx/tmp`\n',
            )
            (p_dir / 'phase-01-rotate.md').write_text(
                '---\n'
                'title: "Phase (/Users/alice/key.pem)"\n'
                'status: in_progress\n'
                '---\n\n'
                '- [ ] Replace MY_API_KEY=xyz and postgres://u:p@h/db\n',
                encoding='utf-8',
            )
            scanned = plan_scanner.scan_repository_plans(
                FakeTarget(root=repo, config=FakeConfig()),
                plan_filter='261110-redact-scan',
            )
            self.assertEqual(len(scanned), 1)
            plan = scanned[0]
            self.assertEqual(plan.title, 'Fix `<redacted-path>` auth')
            self.assertNotIn('lin_api_123456', plan.summary_line)
            self.assertNotIn('/var/folders/xx', plan.summary_line)
            self.assertEqual(plan.phases[0].title, 'Phase (<redacted-path>)')
            self.assertNotIn('MY_API_KEY=xyz', plan.phases[0].summary_line)
            self.assertNotIn(':p@', plan.phases[0].summary_line)

    def test_root_plan_md_custom_filenames_non_git_and_parent_only_globs(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Root-level <plan_dir>/<plan_filename> bundle (nail-shop layout)
            nail = self._init_repo(Path(tmp) / 'nail-shop')
            (nail / 'plans/active').mkdir(parents=True, exist_ok=True)
            (nail / 'plans/proposals').mkdir(parents=True, exist_ok=True)
            (nail / 'plans/plan.md').write_text(
                '---\n'
                'title: "Nail Shop Master"\n'
                'status: in_progress\n'
                '---\n\n'
                '- [x] Step A\n'
                '- [ ] Step B\n',
                encoding='utf-8',
            )
            (nail / 'plans/phase-01-auth.md').write_text(
                '# Phase 1: Auth\n\n- [x] Done\n',
                encoding='utf-8',
            )
            (nail / 'plans/phase-02-ui.md').write_text(
                '# Phase 2: UI\n\n- [ ] Open\n',
                encoding='utf-8',
            )

            nail_single_dir = plan_scanner.scan_repository_plans(
                FakeTarget(root=nail, config=FakeConfig(project='nail-shop', plan_dirs=('plans',))),
                fetch_prs=False,
            )
            self.assertEqual(len(nail_single_dir), 1)
            master = nail_single_dir[0]
            self.assertEqual(master.plan_id, 'nail-shop-master-plan')
            self.assertEqual(master.rel_path, 'plans/plan.md')
            self.assertFalse(master.parent_only)
            self.assertEqual([ph.phase_id for ph in master.phases], ['phase-01-auth', 'phase-02-ui'])
            self.assertEqual(
                [ph.rel_path for ph in master.phases],
                ['plans/phase-01-auth.md', 'plans/phase-02-ui.md'],
            )

            # Verify no duplicate scan across ('plans/active', 'plans/proposals', 'plans') and plan_filter support
            nail_multi_cfg = FakeConfig(
                project='Nail_Shop',
                plan_dirs=('plans/active', 'plans/proposals', 'plans'),
            )
            nail_multi = plan_scanner.scan_repository_plans(
                FakeTarget(root=nail, config=nail_multi_cfg),
                fetch_prs=False,
            )
            self.assertEqual([p.plan_id for p in nail_multi], ['nail-shop-master-plan'])

            nail_filtered = plan_scanner.scan_repository_plans(
                FakeTarget(root=nail, config=nail_multi_cfg),
                plan_filter='nail-shop-master-plan',
                fetch_prs=False,
            )
            self.assertEqual([p.plan_id for p in nail_filtered], ['nail-shop-master-plan'])
            self.assertEqual(
                plan_scanner.scan_repository_plans(
                    FakeTarget(root=nail, config=nail_multi_cfg),
                    plan_filter='261201-other',
                    fetch_prs=False,
                ),
                [],
            )

            # 2 & 3. Custom plan_filenames=('plan.md', 'roadmap.md') + Non-Git target (is_git_repo=False)
            lab = Path(tmp) / '200lab'
            (lab / 'plans/261025-1155-learning-roadmap').mkdir(parents=True)
            (lab / 'plans/261025-1155-learning-roadmap/roadmap.md').write_text(
                '# 200lab Learning Roadmap\n\n- [x] Module 1\n- [ ] Module 2\n',
                encoding='utf-8',
            )
            (lab / 'plans/261026-both-present').mkdir(parents=True)
            (lab / 'plans/261026-both-present/plan.md').write_text(
                '---\n'
                'title: "Primary Plan Wins"\n'
                'status: code_complete\n'
                'branch: feat/non-git-branch\n'
                'head_sha: 1234567\n'
                '---\n\n'
                '## Acceptance Criteria\n'
                '- [x] Verified\n',
                encoding='utf-8',
            )
            (lab / 'plans/261026-both-present/roadmap.md').write_text(
                '---\ntitle: "Fallback Ignored"\nstatus: pending\n---\n',
                encoding='utf-8',
            )

            lab_cfg = FakeConfig(
                repo_key='local/200lab',
                project='200lab',
                plan_dirs=('plans',),
                plan_filenames=('plan.md', 'roadmap.md'),
            )
            with mock.patch(
                'plan_scanner.subprocess.run',
                side_effect=AssertionError('git/gh subprocess must not run when is_git_repo=False'),
            ):
                lab_plans = {
                    p.plan_id: p
                    for p in plan_scanner.scan_repository_plans(
                        FakeTarget(root=lab, config=lab_cfg, is_git_repo=False),
                        fetch_prs=True,
                    )
                }

            roadmap_plan = lab_plans['261025-1155-learning-roadmap']
            self.assertEqual(roadmap_plan.rel_path, 'plans/261025-1155-learning-roadmap/roadmap.md')
            self.assertEqual(roadmap_plan.title, '200lab Learning Roadmap')
            self.assertEqual(roadmap_plan.effective_status, 'in_progress')

            both_plan = lab_plans['261026-both-present']
            self.assertEqual(both_plan.rel_path, 'plans/261026-both-present/plan.md')
            self.assertEqual(both_plan.title, 'Primary Plan Wins')
            self.assertEqual(both_plan.declared_status, 'code_complete')
            self.assertEqual(both_plan.effective_status, 'code_complete')
            self.assertIsNone(both_plan.pr_number)

            # 4. parent_only_plan_globs=('*-s[0-9][0-9][0-9]-*',) (hqPosAppV2 layout)
            hq = self._init_repo(Path(tmp) / 'hqpos')
            s001_dir = self._write_plan(
                hq,
                'plans',
                '260729-0710-s001-license-setup',
                '---\n'
                'title: "S001 License Setup"\n'
                'status: in_progress\n'
                '---\n',
            )
            (s001_dir / 'phase-01-spec.md').write_text(
                '# Phase 1: Spec\n\n- [x] Spec 1\n- [x] Spec 2\n',
                encoding='utf-8',
            )
            (s001_dir / 'phase-02-ui.md').write_text(
                '# Phase 2: UI\n\n- [x] UI 1\n- [ ] UI 2\n',
                encoding='utf-8',
            )
            core_dir = self._write_plan(
                hq,
                'plans',
                '260729-1136-core-arch',
                '---\n'
                'title: "Core Arch"\n'
                'status: in_progress\n'
                '---\n',
            )
            (core_dir / 'phase-01-db.md').write_text(
                '# Phase 1: DB\n\n- [ ] Schema\n',
                encoding='utf-8',
            )

            hq_cfg = FakeConfig(
                repo_key='minduc2020/hqPosAppV2',
                project='hqposappv2',
                plan_dirs=('plans',),
                parent_only_plan_globs=('*-s[0-9][0-9][0-9]-*',),
            )
            hq_plans = {
                p.plan_id: p
                for p in plan_scanner.scan_repository_plans(
                    FakeTarget(root=hq, config=hq_cfg),
                    fetch_prs=False,
                )
            }
            s001 = hq_plans['260729-0710-s001-license-setup']
            self.assertTrue(s001.parent_only)
            self.assertEqual([ph.phase_id for ph in s001.phases], ['phase-01-spec', 'phase-02-ui'])
            self.assertEqual((s001.tasks_checked, s001.tasks_total), (3, 4))

            core = hq_plans['260729-1136-core-arch']
            self.assertFalse(core.parent_only)
            self.assertEqual([ph.phase_id for ph in core.phases], ['phase-01-db'])

            # Verify getattr defaults when target/config omit v1.1 attributes
            legacy_target = types.SimpleNamespace(
                root=nail,
                config=types.SimpleNamespace(
                    repo_key='minduc2020/WebTemplate',
                    plan_dirs=('plans',),
                    archive_dir='plans/archive',
                ),
            )
            legacy_scanned = plan_scanner.scan_repository_plans(legacy_target, fetch_prs=False)
            self.assertEqual([p.plan_id for p in legacy_scanned], ['webtemplate-master-plan'])
            self.assertFalse(legacy_scanned[0].parent_only)

    def test_uncommitted_active_branch_behind_advanced_origin_main_stays_code_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._init_repo(Path(tmp) / 'repo')
            base_commit = git(repo, 'rev-parse', 'HEAD')
            # Advance main + origin/main ahead of base_commit while feature branch remains uncommitted at base_commit
            (repo / 'unrelated.txt').write_text('other pr\n', encoding='utf-8')
            git(repo, 'add', 'unrelated.txt')
            git(repo, 'commit', '-qm', 'feat: unrelated merged pr')
            advanced_main = git(repo, 'rev-parse', 'HEAD')
            git(repo, 'update-ref', 'refs/remotes/origin/main', advanced_main)

            git(repo, 'checkout', '-qb', 'feat/261201-uncommitted-rollout', base_commit)
            self._write_plan(
                repo,
                'plans/active',
                '261201-1235-uncommitted-rollout',
                '---\n'
                'title: "Uncommitted Active Rollout"\n'
                'status: code_complete\n'
                'branch: feat/261201-uncommitted-rollout\n'
                '---\n\n'
                '## Acceptance Criteria\n'
                '- [x] Ready locally\n\n'
                '## Evidence\n'
                '| Scope | State | Evidence |\n'
                '| --- | --- | --- |\n'
                '| local | pass | 207/207 |\n',
            )
            scanned = {
                p.plan_id: p
                for p in plan_scanner.scan_repository_plans(
                    FakeTarget(root=repo, config=FakeConfig()),
                    fetch_prs=False,
                )
            }
            self.assertEqual(
                scanned['261201-1235-uncommitted-rollout'].effective_status,
                'code_complete',
            )


if __name__ == '__main__':
    unittest.main()
