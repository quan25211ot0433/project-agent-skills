#!/usr/bin/env python3
"""Unit tests for PR check-rollup normalization, path digests, worktrees, and cohort selection."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gh_inventory


@dataclass(frozen=True)
class CertifiedRecordStub:
    pr: int
    state: str
    head_sha: str
    merge_sha: str
    verdict: str
    certified: bool
    source_path: str


@dataclass(frozen=True)
class BaselineScanResultStub:
    active_plan_dir: str | None
    highest_certified_pr: int
    records: dict[int, CertifiedRecordStub]


def _git(cwd: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env['GIT_OPTIONAL_LOCKS'] = '0'
    return subprocess.check_output(
        ['git', '-c', 'maintenance.auto=false', '-c', 'gc.auto=0', '-C', str(cwd), *args],
        stderr=subprocess.DEVNULL,
        env=env,
    ).decode().strip()


def _make_raw_pr(
    number: int,
    *,
    state: str = 'OPEN',
    is_draft: bool = False,
    head_ref: str | None = None,
    head_sha: str | None = None,
    merge_sha: str | None = None,
    mergeable: str = 'MERGEABLE',
    merge_state_status: str = 'CLEAN',
    review_decision: str = '',
    rollup: list[dict[str, object]] | None = None,
    files: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    return {
        'number': number,
        'title': f'PR {number}',
        'url': f'https://example.test/pull/{number}',
        'state': state,
        'isDraft': is_draft,
        'headRefName': head_ref if head_ref is not None else f'feat/pr-{number}',
        'headRefOid': head_sha if head_sha is not None else f'{number:040x}',
        'baseRefName': 'main',
        'baseRefOid': '0' * 40,
        'mergeCommit': {'oid': merge_sha} if merge_sha else None,
        'mergeable': mergeable,
        'mergeStateStatus': merge_state_status,
        'reviewDecision': review_decision,
        'statusCheckRollup': [] if rollup is None else rollup,
        'files': [] if files is None else files,
    }


class CheckRollupNormalizationTests(unittest.TestCase):
    def test_empty_and_none_rollups_return_unverified_zero_runs(self):
        for empty in ([], None):
            summary = gh_inventory.summarize_checks(empty)
            self.assertEqual(
                summary,
                {'total': 0, 'passed': 0, 'failed': 0, 'pending': 0, 'state': 'unverified_zero_runs'},
            )

    def test_all_skipped_check_runs_classify_as_unverified_zero_runs(self):
        summary = gh_inventory.summarize_checks([
            {'status': 'COMPLETED', 'conclusion': 'SKIPPED'},
            {'status': 'completed', 'conclusion': 'skipped'},
        ])
        self.assertEqual(summary['total'], 2)
        self.assertEqual(summary['passed'], 2)
        self.assertEqual(summary['failed'], 0)
        self.assertEqual(summary['pending'], 0)
        self.assertEqual(summary['state'], 'unverified_zero_runs')

    def test_mixed_skipped_and_successful_checks_classify_as_green(self):
        summary = gh_inventory.summarize_checks([
            {'status': 'COMPLETED', 'conclusion': 'SKIPPED'},
            {'status': 'COMPLETED', 'conclusion': 'NEUTRAL'},
            {'state': 'SUCCESS'},
        ])
        self.assertEqual(
            summary,
            {'total': 3, 'passed': 3, 'failed': 0, 'pending': 0, 'state': 'green'},
        )

    def test_failing_and_pending_precedence_across_check_runs_and_status_contexts(self):
        for conclusion in ('FAILURE', 'TIMED_OUT', 'CANCELLED', 'ACTION_REQUIRED', 'STARTUP_FAILURE', 'STALE'):
            summary = gh_inventory.summarize_checks([
                {'status': 'COMPLETED', 'conclusion': 'SUCCESS'},
                {'status': 'IN_PROGRESS', 'conclusion': None},
                {'status': 'COMPLETED', 'conclusion': conclusion},
            ])
            self.assertEqual(summary['state'], 'failing', conclusion)
            self.assertEqual(summary['failed'], 1)
            self.assertEqual(summary['pending'], 1)
            self.assertEqual(summary['passed'], 1)

        for ctx_state in ('FAILURE', 'ERROR'):
            summary = gh_inventory.summarize_checks([{'state': ctx_state}, {'state': 'PENDING'}])
            self.assertEqual(summary['state'], 'failing', ctx_state)
            self.assertEqual(summary['failed'], 1)
            self.assertEqual(summary['pending'], 1)

        pending_summary = gh_inventory.summarize_checks([
            {'status': 'COMPLETED', 'conclusion': 'SUCCESS'},
            {'status': 'QUEUED', 'conclusion': ''},
            {'state': 'PENDING'},
        ])
        self.assertEqual(
            pending_summary,
            {'total': 3, 'passed': 1, 'failed': 0, 'pending': 2, 'state': 'pending'},
        )


class ChangedPathsDigestTests(unittest.TestCase):
    def test_digest_is_order_independent_and_normalizes_field_aliases(self):
        first = [
            {'filename': 'packages/b.ts', 'status': 'MODIFIED'},
            {'filename': 'packages/a.ts', 'previous_filename': 'packages/old_a.ts', 'status': 'RENAMED'},
        ]
        second = [
            {'path': 'packages/a.ts', 'previousFilename': 'packages/old_a.ts', 'changeType': 'renamed'},
            {'path': 'packages/b.ts'},
        ]
        count_first, sha_first = gh_inventory.compute_changed_paths_digest(first)
        count_second, sha_second = gh_inventory.compute_changed_paths_digest(second)
        self.assertEqual(count_first, 2)
        self.assertEqual(count_second, 2)
        self.assertEqual(sha_first, sha_second)

    def test_digest_distinguishes_different_rename_origins(self):
        _, sha_one = gh_inventory.compute_changed_paths_digest([
            {'filename': 'packages/a.ts', 'previous_filename': 'packages/origin_one.ts', 'status': 'renamed'},
        ])
        _, sha_two = gh_inventory.compute_changed_paths_digest([
            {'filename': 'packages/a.ts', 'previous_filename': 'packages/origin_two.ts', 'status': 'renamed'},
        ])
        self.assertNotEqual(sha_one, sha_two)


class WorktreeMappingTests(unittest.TestCase):
    def test_parse_worktree_porcelain_maps_nested_branches_and_ignores_detached_or_bare(self):
        porcelain = (
            'worktree /repo/primary\n'
            'HEAD 1111111111111111111111111111111111111111\n'
            'branch refs/heads/main\n\n'
            'worktree /repo/.tmp/worktrees/feat-nested\n'
            'HEAD 2222222222222222222222222222222222222222\n'
            'branch refs/heads/feat/nested/slice\n\n'
            'worktree /repo/.tmp/worktrees/detached\n'
            'HEAD 3333333333333333333333333333333333333333\n'
            'detached\n\n'
            'worktree /repo/bare\n'
            'bare\n'
        )
        parsed = gh_inventory.parse_worktree_porcelain(porcelain)
        self.assertEqual(
            parsed,
            {
                'main': '/repo/primary',
                'feat/nested/slice': '/repo/.tmp/worktrees/feat-nested',
            },
        )

    def test_map_local_worktrees_returns_empty_dict_outside_git_and_maps_linked_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            non_git = base / 'plain'
            non_git.mkdir()
            self.assertEqual(gh_inventory.map_local_worktrees(non_git), {})

            repo = base / 'repo'
            repo.mkdir()
            _git(repo, 'init', '-q', '-b', 'main')
            _git(repo, 'config', 'user.email', 'test@example.invalid')
            _git(repo, 'config', 'user.name', 'Test')
            (repo / 'README.md').write_text('# Repo\n', encoding='utf-8')
            _git(repo, 'add', 'README.md')
            _git(repo, 'commit', '-qm', 'initial')

            linked = base / 'wt-feature'
            _git(repo, 'worktree', 'add', '-q', '-b', 'feat/worktree-check', str(linked), 'HEAD')
            mapped = gh_inventory.map_local_worktrees(repo)
            self.assertEqual(Path(mapped['main']).resolve(), repo)
            self.assertEqual(Path(mapped['feat/worktree-check']).resolve(), linked)


class CohortSelectionAndDispositionTests(unittest.TestCase):
    def _fixture_dataset(self) -> tuple[list[dict[str, object]], BaselineScanResultStub]:
        green_checks = [{'status': 'COMPLETED', 'conclusion': 'SUCCESS'}]
        prs = [
            _make_raw_pr(
                85,
                state='OPEN',
                head_ref='feat/open-blocked',
                head_sha='1' * 40,
                mergeable='CONFLICTING',
                merge_state_status='DIRTY',
                rollup=[],
                files=[{'filename': 'src/conflict.ts', 'status': 'modified'}],
            ),
            _make_raw_pr(
                88,
                state='OPEN',
                is_draft=True,
                head_ref='feat/open-draft',
                head_sha='2' * 40,
                rollup=green_checks,
            ),
            _make_raw_pr(
                90,
                state='OPEN',
                head_ref='feat/open-certified',
                head_sha='3' * 40,
                rollup=green_checks,
            ),
            _make_raw_pr(
                92,
                state='OPEN',
                head_ref='feat/open-ready',
                head_sha='4' * 40,
                rollup=green_checks,
            ),
            _make_raw_pr(
                100,
                state='MERGED',
                head_sha='5' * 40,
                merge_sha='6' * 40,
                rollup=green_checks,
            ),
            _make_raw_pr(
                101,
                state='MERGED',
                head_sha='7' * 40,
                merge_sha='9' * 40,
                rollup=green_checks,
            ),
            _make_raw_pr(
                102,
                state='CLOSED',
                head_sha='a' * 40,
                rollup=green_checks,
            ),
            _make_raw_pr(
                105,
                state='MERGED',
                head_sha='b' * 40,
                merge_sha='c' * 40,
                rollup=green_checks,
            ),
        ]
        baseline = BaselineScanResultStub(
            active_plan_dir='plans/active/existing-clean-prs',
            highest_certified_pr=104,
            records={
                90: CertifiedRecordStub(
                    pr=90,
                    state='OPEN',
                    head_sha='3' * 40,
                    merge_sha='',
                    verdict='APPROVED_CLEAN',
                    certified=True,
                    source_path='plans/active/existing-clean-prs/register.json',
                ),
                100: CertifiedRecordStub(
                    pr=100,
                    state='MERGED',
                    head_sha='5' * 40,
                    merge_sha='6' * 40,
                    verdict='MERGED_CLEAN',
                    certified=True,
                    source_path='plans/active/old-refresh/prs/pr-100.md',
                ),
                101: CertifiedRecordStub(
                    pr=101,
                    state='MERGED',
                    head_sha='7' * 40,
                    merge_sha='8' * 40,
                    verdict='MERGED_CLEAN',
                    certified=True,
                    source_path='plans/active/old-refresh/prs/pr-101.md',
                ),
                102: CertifiedRecordStub(
                    pr=102,
                    state='CLOSED',
                    head_sha='a' * 40,
                    merge_sha='',
                    verdict='NEEDS_REPAIR',
                    certified=False,
                    source_path='plans/active/old-refresh/prs/pr-102.md',
                ),
            },
        )
        return prs, baseline

    def test_default_incremental_cohort_includes_open_post_baseline_uncertified_and_sha_drifted(self):
        prs, baseline = self._fixture_dataset()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            fixture = root / 'prs.json'
            fixture.write_text(json.dumps(list(reversed(prs))), encoding='utf-8')

            origin_sha, cohort = gh_inventory.collect_cohort(root, baseline, fixture_prs=fixture)
            self.assertEqual(origin_sha, '0' * 40)
            self.assertEqual([item.number for item in cohort], [85, 88, 90, 92, 101, 102, 105])
            by_num = {item.number: item for item in cohort}
            self.assertEqual(by_num[85].disposition, 'OPEN_BLOCKED_OR_CONFLICT')
            self.assertEqual(by_num[88].disposition, 'OPEN_DRAFT')
            self.assertEqual(by_num[90].disposition, 'OPEN_READY_FOR_AUDIT')
            self.assertIsNone(by_num[90].seeded_from)
            self.assertEqual(by_num[92].disposition, 'OPEN_READY_FOR_AUDIT')
            self.assertEqual(by_num[101].disposition, 'MERGED_NEEDS_POSTMERGE_AUDIT')
            self.assertIsNone(by_num[101].seeded_from)
            self.assertEqual(by_num[102].disposition, 'CLOSED_UNMERGED_AUDIT')
            self.assertEqual(by_num[105].disposition, 'MERGED_NEEDS_POSTMERGE_AUDIT')

    def test_open_only_range_and_explicit_pr_filters_and_git_sha_resolution(self):
        prs, baseline = self._fixture_dataset()
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            repo = base / 'repo'
            repo.mkdir()
            _git(repo, 'init', '-q', '-b', 'main')
            _git(repo, 'config', 'user.email', 'test@example.invalid')
            _git(repo, 'config', 'user.name', 'Test')
            (repo / 'README.md').write_text('# Repo\n', encoding='utf-8')
            _git(repo, 'add', 'README.md')
            _git(repo, 'commit', '-qm', 'head-commit')
            head_sha = _git(repo, 'rev-parse', 'HEAD')

            wt_ready = base / 'wt-92'
            _git(repo, 'worktree', 'add', '-q', '-b', 'feat/open-ready', str(wt_ready), 'HEAD')

            fixture = base / 'prs.json'
            fixture.write_text(json.dumps(prs), encoding='utf-8')

            resolved_head, open_cohort = gh_inventory.collect_cohort(
                repo, baseline, open_only=True, fixture_prs=fixture
            )
            self.assertEqual(resolved_head, head_sha)
            self.assertEqual([item.number for item in open_cohort], [85, 88, 90, 92])
            by_open = {item.number: item for item in open_cohort}
            self.assertEqual(Path(by_open[92].local_worktree).resolve(), wt_ready)
            self.assertIsNone(by_open[85].local_worktree)

            (repo / 'README.md').write_text('# Origin Main\n', encoding='utf-8')
            _git(repo, 'add', 'README.md')
            _git(repo, 'commit', '-qm', 'origin-commit')
            origin_commit = _git(repo, 'rev-parse', 'HEAD')
            _git(repo, 'update-ref', 'refs/remotes/origin/main', origin_commit)
            _git(repo, 'reset', '--hard', '-q', head_sha)

            resolved_origin, ranged_cohort = gh_inventory.collect_cohort(
                repo, baseline, pr_range=(92, 101), fixture_prs=fixture
            )
            self.assertEqual(resolved_origin, origin_commit)
            self.assertEqual([item.number for item in ranged_cohort], [92, 100, 101])
            ranged_by_num = {item.number: item for item in ranged_cohort}
            self.assertEqual(ranged_by_num[100].disposition, 'ALREADY_CERTIFIED_SAME_SHA')
            self.assertEqual(ranged_by_num[100].seeded_from, 'plans/active/old-refresh/prs/pr-100.md')

            _, explicit_cohort = gh_inventory.collect_cohort(
                repo, baseline, explicit_prs=[105, 100], pr_range=(85, 90), open_only=True, fixture_prs=fixture
            )
            self.assertEqual([item.number for item in explicit_cohort], [100, 105])

    def test_classify_initial_disposition_covers_review_changes_behind_and_head_fallback(self):
        green = {'total': 1, 'passed': 1, 'failed': 0, 'pending': 0, 'state': 'green'}
        failing = {'total': 1, 'passed': 0, 'failed': 1, 'pending': 0, 'state': 'failing'}

        for field, value in (
            ('mergeStateStatus', 'BEHIND'),
            ('mergeStateStatus', 'BLOCKED'),
            ('reviewDecision', 'CHANGES_REQUESTED'),
        ):
            raw = _make_raw_pr(200, state='OPEN')
            raw[field] = value
            disp, seeded = gh_inventory.classify_initial_disposition(raw, green, None)
            self.assertEqual((disp, seeded), ('OPEN_BLOCKED_OR_CONFLICT', None))

        disp_fail, _ = gh_inventory.classify_initial_disposition(
            _make_raw_pr(201, state='OPEN'), failing, None
        )
        self.assertEqual(disp_fail, 'OPEN_BLOCKED_OR_CONFLICT')

        merged_head_only_rec = CertifiedRecordStub(
            pr=202,
            state='MERGED',
            head_sha='e' * 40,
            merge_sha='',
            verdict='APPROVED_CLEAN',
            certified=True,
            source_path='plans/archive/legacy/prs/pr-202.md',
        )
        disp_merged, seeded_merged = gh_inventory.classify_initial_disposition(
            _make_raw_pr(202, state='MERGED', head_sha='e' * 40, merge_sha='f' * 40),
            green,
            merged_head_only_rec,
        )
        self.assertEqual(disp_merged, 'ALREADY_CERTIFIED_SAME_SHA')
        self.assertEqual(seeded_merged, 'plans/archive/legacy/prs/pr-202.md')

        open_certified_rec = CertifiedRecordStub(
            pr=203, state='OPEN', head_sha='9' * 40, merge_sha='',
            verdict='APPROVED_CLEAN', certified=True, source_path='plans/active/p/register.json',
        )
        disp_open, seeded_open = gh_inventory.classify_initial_disposition(
            _make_raw_pr(203, state='OPEN', head_sha='9' * 40), green, open_certified_rec,
        )
        self.assertEqual((disp_open, seeded_open), ('OPEN_READY_FOR_AUDIT', None))

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            fixture = base / 'partial.json'
            partial_pr = _make_raw_pr(204, state='OPEN', head_sha='8' * 40)
            partial_pr.pop('files', None)
            partial_pr.pop('statusCheckRollup', None)
            fixture.write_text(json.dumps([partial_pr]), encoding='utf-8')
            old_path = os.environ.get('PATH', '')
            os.environ['PATH'] = str(base / 'no-gh-bin')
            try:
                _, partial_cohort = gh_inventory.collect_cohort(base, BaselineScanResultStub(None, 0, {}), fixture_prs=fixture)
                self.assertEqual(partial_cohort[0].checks_summary['state'], 'unverified_zero_runs')
                self.assertEqual(partial_cohort[0].changed_paths_count, 0)
            finally:
                os.environ['PATH'] = old_path

    def test_collect_cohort_uses_two_stage_gh_query_skipping_excluded_prs_and_retrying_502(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            bin_dir = base / 'bin'
            bin_dir.mkdir()
            fake_gh = bin_dir / 'gh'
            calls_log = base / 'gh_calls.log'
            flag_502 = base / 'first_view_502'
            list_items = []
            for num, st in ((100, 'MERGED'), (301, 'OPEN')):
                item = _make_raw_pr(num, state=st)
                item.pop('statusCheckRollup', None)
                item.pop('files', None)
                list_items.append(item)
            list_payload = json.dumps(list_items)
            view_payload = json.dumps({
                'statusCheckRollup': [{'status': 'COMPLETED', 'conclusion': 'SUCCESS'}],
                'files': [{'path': 'src/app.py', 'changeType': 'MODIFIED'}],
            })
            fake_gh.write_text(
                '#!/bin/sh\n'
                f'printf "%s\\n" "$*" >> "{calls_log}"\n'
                'if [ "$1" = "pr" ] && [ "$2" = "list" ]; then\n'
                '  case "$*" in *statusCheckRollup*|*files*) echo "HTTP 502: Bad Gateway" >&2; exit 1;; esac\n'
                f'  printf \'%s\\n\' \'{list_payload}\'\n'
                '  exit 0\n'
                'fi\n'
                'if [ "$1" = "pr" ] && [ "$2" = "view" ] && [ "$3" = "301" ]; then\n'
                f'  if [ ! -f "{flag_502}" ]; then touch "{flag_502}"; echo "HTTP 502: 502 Bad Gateway" >&2; exit 1; fi\n'
                f'  printf \'%s\\n\' \'{view_payload}\'\n'
                '  exit 0\n'
                'fi\n'
                'echo "unexpected gh call: $*" >&2\n'
                'exit 1\n',
                encoding='utf-8',
            )
            fake_gh.chmod(0o755)
            old_path = os.environ.get('PATH', '')
            os.environ['PATH'] = f'{bin_dir}{os.pathsep}{old_path}'
            try:
                rec100 = CertifiedRecordStub(
                    pr=100, state='MERGED', head_sha='a' * 40, merge_sha='c' * 40,
                    verdict='APPROVED_CLEAN', certified=True, source_path='plans/active/p/prs/pr-100.md',
                )
                baseline = BaselineScanResultStub(None, 104, {100: rec100})
                _, cohort = gh_inventory.collect_cohort(base, baseline, open_only=True)
                self.assertEqual([item.number for item in cohort], [301])
                self.assertEqual(cohort[0].disposition, 'OPEN_READY_FOR_AUDIT')
                self.assertEqual(cohort[0].changed_paths_count, 1)
                logged = calls_log.read_text(encoding='utf-8')
                self.assertIn('--state open', logged)
                self.assertNotIn('pr view 100', logged)
            finally:
                os.environ['PATH'] = old_path


if __name__ == '__main__':
    unittest.main()
