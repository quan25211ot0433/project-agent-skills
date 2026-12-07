#!/usr/bin/env python3
"""Unit tests for atomic clean-prs plan bundle generation, queue selection, and outcome recording."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import baseline_scanner  # noqa: E402
import gh_inventory  # noqa: E402
import plan_writer  # noqa: E402

_PLACEHOLDER_RE = re.compile(r'\b(?:TODO|TBD)\b|\bN\s*/\s*A\b', re.IGNORECASE)
_LINK_RE = re.compile(r'\[[^\]]+\]\(([^)]+)\)')


def _git(cwd: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env['GIT_OPTIONAL_LOCKS'] = '0'
    return subprocess.check_output(
        ['git', '-c', 'maintenance.auto=false', '-c', 'gc.auto=0', '-C', str(cwd), *args],
        stderr=subprocess.DEVNULL,
        env=env,
    ).decode().strip()


def _make_snapshot(
    number: int,
    *,
    state: str = 'OPEN',
    is_draft: bool = False,
    head_sha: str | None = None,
    merge_sha: str = '',
    disposition: str = 'OPEN_READY_FOR_AUDIT',
    checks_state: str = 'green',
    local_worktree: str | None = None,
    seeded_from: str | None = None,
) -> gh_inventory.PullRequestSnapshot:
    total = 0 if checks_state == 'unverified_zero_runs' else 1
    passed = 1 if checks_state == 'green' else 0
    failed = 1 if checks_state == 'failing' else 0
    return gh_inventory.PullRequestSnapshot(
        number=number,
        title=f'feat: pull request {number}',
        url=f'https://example.test/pull/{number}',
        state=state,
        is_draft=is_draft,
        head_ref_name=f'feat/pr-{number}',
        head_sha=head_sha if head_sha is not None else f'{number:040x}',
        base_ref_name='main',
        base_sha='0' * 40,
        merge_sha=merge_sha,
        mergeable='CONFLICTING' if disposition == 'OPEN_BLOCKED_OR_CONFLICT' else 'MERGEABLE',
        merge_state_status='DIRTY' if disposition == 'OPEN_BLOCKED_OR_CONFLICT' else 'CLEAN',
        review_decision='',
        checks_summary={'total': total, 'passed': passed, 'failed': failed, 'pending': 0, 'state': checks_state},
        changed_paths_count=2,
        changed_paths_sha256=f'{number:064x}',
        local_worktree=local_worktree,
        seeded_from=seeded_from,
        disposition=disposition,
    )


class PlanWriterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / 'repo'
        self.root.mkdir()
        _git(self.root, 'init', '-q', '-b', 'main')

    def _sample_cohort(self) -> list[gh_inventory.PullRequestSnapshot]:
        return [
            _make_snapshot(
                240,
                state='MERGED',
                head_sha='a' * 40,
                merge_sha='b' * 40,
                disposition='MERGED_NEEDS_POSTMERGE_AUDIT',
            ),
            _make_snapshot(
                241,
                state='OPEN',
                head_sha='d' * 40,
                disposition='OPEN_BLOCKED_OR_CONFLICT',
                checks_state='unverified_zero_runs',
                local_worktree='/tmp/wt-241',
            ),
        ]

    def _assert_valid_plan_contract(self, plan_path: Path) -> str:
        text = plan_path.read_text(encoding='utf-8')
        self.assertIsNone(_PLACEHOLDER_RE.search(text), f'Forbidden placeholder in {plan_path}')
        fm_match = re.match(r'^---\n(.*?)\n---\n', text, re.DOTALL)
        self.assertIsNotNone(fm_match)
        status_match = re.search(r'^status:\s*["\']?([a-z_]+)["\']?\s*$', fm_match.group(1), re.MULTILINE)
        self.assertIsNotNone(status_match)
        status = status_match.group(1)
        self.assertIn(status, {'pending', 'in_progress', 'blocked', 'code_complete', 'completed', 'cancelled'})

        self.assertRegex(text, r'## Acceptance Criteria\n[\s\S]*?- \[[ xX]\] \S')
        self.assertRegex(text, r'## Residual Risks\n\s*\S')

        ev_match = re.search(r'## Evidence\n([\s\S]*?)(?:\n## |\Z)', text)
        self.assertIsNotNone(ev_match)
        ev_body = ev_match.group(1)
        rows = [
            [cell.strip() for cell in line.strip()[1:-1].split('|')]
            for line in ev_body.splitlines()
            if line.strip().startswith('|') and line.strip().endswith('|')
        ]
        self.assertIn(['Scope', 'State', 'Evidence'], rows)
        seen_scopes: dict[str, str] = {}
        for row in rows:
            if len(row) != 3 or row[0] == 'Scope' or set(row[0]) <= {'-', ':'}:
                continue
            scope, state, evidence = row
            seen_scopes[scope] = state
            self.assertIn(state, {'pass', 'not_run', 'blocked'})
            links = _LINK_RE.findall(evidence)
            self.assertTrue(links, f'Missing relative link in {scope} row')
            for target in links:
                if not target.startswith(('http://', 'https://', 'mailto:')):
                    resolved = (plan_path.parent / target.split('#', 1)[0]).resolve()
                    self.assertTrue(resolved.exists(), f'Broken evidence link: {target}')
        self.assertEqual(set(seen_scopes), {'local', 'ci', 'deployed', 'observed'})
        return status

    def test_dry_run_performs_zero_writes_even_with_custody_script_present(self):
        custody = self.root / 'scripts/delivery/worktree-custody.mjs'
        custody.parent.mkdir(parents=True)
        custody.write_text('// custody guard\n', encoding='utf-8')
        base = baseline_scanner.BaselineScanResult(None, 104, {})

        res = plan_writer.sync_plan_bundle(
            self.root,
            base,
            '9' * 40,
            self._sample_cohort(),
            dry_run=True,
            now_iso='2026-12-07T12:00:00Z',
        )

        self.assertTrue(res['dry_run'])
        self.assertEqual(res['plan_dir'], 'plans/active/261207-1200-clean-prs')
        self.assertEqual(res['cohort_count'], 2)
        self.assertEqual(res['origin_main_sha'], '9' * 40)
        self.assertEqual(res['prs']['241']['verdict'], 'PENDING')
        self.assertFalse((self.root / 'plans').exists())

    def test_primary_checkout_guard_blocks_primary_and_allows_linked_worktree_or_override(self):
        _git(self.root, 'config', 'user.email', 'test@example.invalid')
        _git(self.root, 'config', 'user.name', 'Test')
        custody = self.root / 'scripts/delivery/worktree-custody.mjs'
        custody.parent.mkdir(parents=True)
        custody.write_text('// custody guard\n', encoding='utf-8')
        _git(self.root, 'add', 'scripts/delivery/worktree-custody.mjs')
        _git(self.root, 'commit', '-qm', 'add custody guard')

        base = baseline_scanner.BaselineScanResult(None, 104, {})
        with self.assertRaises(plan_writer.PrimaryCheckoutError) as ctx:
            plan_writer.sync_plan_bundle(self.root, base, '9' * 40, self._sample_cohort())
        self.assertIn('PRIMARY_CHECKOUT_READ_ONLY', str(ctx.exception))

        override = plan_writer.sync_plan_bundle(
            self.root,
            base,
            '9' * 40,
            self._sample_cohort(),
            plan_dir='plans/active/override-clean-prs',
            allow_primary_checkout=True,
            now_iso='2026-12-07T12:00:00Z',
        )
        self.assertFalse(override['dry_run'])
        self.assertTrue((self.root / 'plans/active/override-clean-prs/plan.md').is_file())

        linked = self.base / 'linked-wt'
        _git(self.root, 'worktree', 'add', '-q', '-b', 'feat/clean-prs-wt', str(linked), 'HEAD')
        linked_sync = plan_writer.sync_plan_bundle(
            linked,
            base,
            '9' * 40,
            self._sample_cohort(),
            plan_dir='plans/active/linked-clean-prs',
            now_iso='2026-12-07T12:00:00Z',
        )
        self.assertEqual(linked_sync['plan_dir'], 'plans/active/linked-clean-prs')
        self.assertTrue((linked / 'plans/active/linked-clean-prs/register.json').is_file())

    def test_sync_next_record_and_summary_lifecycle_with_plan_contract_compliance(self):
        base = baseline_scanner.BaselineScanResult(None, 104, {})
        cohort = [
            _make_snapshot(
                41,
                state='MERGED',
                head_sha='1' * 40,
                merge_sha='2' * 40,
                disposition='ALREADY_CERTIFIED_SAME_SHA',
                seeded_from='plans/archive/prior/prs/pr-041.md',
            ),
            *self._sample_cohort(),
        ]
        synced = plan_writer.sync_plan_bundle(
            self.root,
            base,
            '9' * 40,
            cohort,
            plan_dir='plans/active/current-clean-prs',
            filters={'open_only': False},
            now_iso='2026-12-07T12:00:00Z',
        )
        pdir = synced['plan_dir']
        bundle = self.root / pdir

        self.assertTrue((bundle / 'design.md').is_file())
        self.assertTrue((bundle / 'delivery-ledger.md').is_file())
        self.assertTrue((bundle / 'prs/pr-041.md').is_file())
        self.assertTrue((bundle / 'prs/pr-240.md').is_file())
        self.assertTrue((bundle / 'prs/pr-241.md').is_file())
        self.assertEqual(self._assert_valid_plan_contract(bundle / 'plan.md'), 'in_progress')

        plan_text = (bundle / 'plan.md').read_text(encoding='utf-8')
        self.assertIn('[#41](./prs/pr-041.md)', plan_text)
        self.assertIn('[#241](./prs/pr-241.md)', plan_text)
        self.assertIn('[delivery-ledger.md](./delivery-ledger.md)', plan_text)
        self.assertIn('[design.md](./design.md)', plan_text)

        for md_file in [bundle / 'design.md', bundle / 'delivery-ledger.md', *sorted((bundle / 'prs').glob('*.md'))]:
            content = md_file.read_text(encoding='utf-8')
            self.assertIsNone(_PLACEHOLDER_RE.search(content), f'Placeholder found in {md_file}')

        dossier_241 = (bundle / 'prs/pr-241.md').read_text(encoding='utf-8')
        for heading in (
            '## Identity and Provenance',
            '## Changed-Path & Check Rollup',
            '## Min-Delivery Review & Audit Findings',
            '## Disposition & Landing / Remediation Receipt',
        ):
            self.assertIn(heading, dossier_241)

        audit_q = plan_writer.select_next_queue(self.root, pdir, phase='audit', batch_size=4)
        self.assertEqual(audit_q['phase'], 'audit')
        self.assertEqual([item['number'] for item in audit_q['items']], [241, 240])

        plan_writer.record_pr_outcome(
            self.root,
            pdir,
            pr_number=241,
            verdict='NEEDS_REPAIR',
            findings=[{
                'id': 'merge-conflict',
                'severity': 'high',
                'file': 'src/app.ts',
                'line': 14,
                'summary': 'Resolve rebase conflict against main',
                'status': 'open',
            }],
            now_iso='2026-12-07T12:05:00Z',
        )
        plan_writer.record_pr_outcome(
            self.root,
            pdir,
            pr_number=240,
            verdict='RESOLVED_ON_MAIN',
            notes='Superseded by subsequent main commit',
            now_iso='2026-12-07T12:06:00Z',
        )
        self.assertEqual(plan_writer.select_next_queue(self.root, pdir, phase='audit')['items'], [])

        exec_q = plan_writer.select_next_queue(self.root, pdir, phase='execute')
        self.assertEqual(exec_q['phase'], 'execute')
        self.assertEqual([item['number'] for item in exec_q['items']], [241])

        plan_writer.record_pr_outcome(
            self.root,
            pdir,
            pr_number=241,
            verdict='REPAIRED_LOCAL',
            head_sha='e' * 40,
            worktree='/tmp/wt-241-repaired',
            findings=[{
                'id': 'merge-conflict',
                'severity': 'high',
                'file': 'src/app.ts',
                'line': 14,
                'summary': 'Resolve rebase conflict against main',
                'status': 'resolved',
            }],
            now_iso='2026-12-07T12:10:00Z',
        )
        self.assertEqual(self._assert_valid_plan_contract(bundle / 'plan.md'), 'code_complete')

        plan_writer.record_pr_outcome(
            self.root,
            pdir,
            pr_number=241,
            verdict='BLOCKED',
            notes='Runner offline awaiting host start',
            now_iso='2026-12-07T12:12:00Z',
        )
        self.assertEqual(self._assert_valid_plan_contract(bundle / 'plan.md'), 'blocked')

        plan_writer.record_pr_outcome(
            self.root,
            pdir,
            pr_number=241,
            verdict='REPAIRED_AND_MERGED',
            merge_sha='f' * 40,
            ci_run_id='98765',
            now_iso='2026-12-07T12:15:00Z',
        )
        self.assertEqual(self._assert_valid_plan_contract(bundle / 'plan.md'), 'completed')

        ledger_text = (bundle / 'delivery-ledger.md').read_text(encoding='utf-8')
        for event in ('PLAN_SYNC', 'AUDIT_VERDICT', 'BLOCKER', 'EXECUTION_RECEIPT'):
            self.assertIn(event, ledger_text)

        summary = plan_writer.build_summary(self.root, pdir)
        self.assertEqual(summary['plan_dir'], pdir)
        self.assertEqual(summary['counts']['certified_clean'], 2)
        self.assertEqual(summary['counts']['repaired_merged'], 1)
        self.assertEqual(summary['counts']['pending'], 0)
        self.assertEqual(summary['counts']['blocked'], 0)
        self.assertIn('#41', summary['markdown_table'])
        self.assertIn('#241', summary['markdown_table'])
        self.assertIsNone(_PLACEHOLDER_RE.search(summary['markdown_table']))

        register = json.loads((bundle / 'register.json').read_text(encoding='utf-8'))
        self.assertEqual(register['prs']['241']['verdict'], 'REPAIRED_AND_MERGED')
        self.assertEqual(register['prs']['241']['merge_sha'], 'f' * 40)
        self.assertEqual(register['prs']['241']['ci_run_id'], '98765')

    def test_open_draft_is_audited_but_excluded_from_execute_queue_and_execute_serializes(self):
        base = baseline_scanner.BaselineScanResult(None, 0, {})
        cohort = [
            _make_snapshot(10, state='MERGED', head_sha='1' * 40, merge_sha='2' * 40,
                           disposition='MERGED_NEEDS_POSTMERGE_AUDIT'),
            _make_snapshot(20, state='OPEN', is_draft=True, head_sha='3' * 40, disposition='OPEN_DRAFT'),
            _make_snapshot(30, state='OPEN', head_sha='4' * 40, disposition='OPEN_READY_FOR_AUDIT'),
            _make_snapshot(40, state='OPEN', head_sha='5' * 40, disposition='OPEN_BLOCKED_OR_CONFLICT'),
        ]
        pdir = plan_writer.sync_plan_bundle(
            self.root, base, '9' * 40, cohort,
            plan_dir='plans/active/queue-clean-prs', now_iso='2026-12-07T12:00:00Z',
        )['plan_dir']

        audit_batch = plan_writer.select_next_queue(self.root, pdir, phase='audit', batch_size=2)
        self.assertEqual([item['number'] for item in audit_batch['items']], [20, 30])
        full_audit = plan_writer.select_next_queue(self.root, pdir, phase='audit', batch_size=10)
        self.assertEqual([item['number'] for item in full_audit['items']], [20, 30, 40, 10])

        plan_writer.record_pr_outcome(self.root, pdir, pr_number=20, verdict='NEEDS_REPAIR')
        plan_writer.record_pr_outcome(self.root, pdir, pr_number=10, verdict='NEEDS_REPAIR')
        plan_writer.record_pr_outcome(self.root, pdir, pr_number=40, verdict='NEEDS_REPAIR')
        plan_writer.record_pr_outcome(self.root, pdir, pr_number=30, verdict='APPROVED_CLEAN')

        first_exec = plan_writer.select_next_queue(self.root, pdir, phase='execute', batch_size=4)
        self.assertEqual([item['number'] for item in first_exec['items']], [30])

        plan_writer.record_pr_outcome(self.root, pdir, pr_number=30, verdict='MERGED_CLEAN', merge_sha='6' * 40)
        second_exec = plan_writer.select_next_queue(self.root, pdir, phase='execute')
        self.assertEqual([item['number'] for item in second_exec['items']], [40])

        plan_writer.record_pr_outcome(self.root, pdir, pr_number=40, verdict='REPAIRED_OPEN_PR')
        third_exec = plan_writer.select_next_queue(self.root, pdir, phase='execute')
        self.assertEqual([item['number'] for item in third_exec['items']], [10])

        plan_writer.record_pr_outcome(
            self.root, pdir, pr_number=10, verdict='REMEDIATED_VIA_PR', remediation_pr=55,
        )
        plan_writer.record_pr_outcome(self.root, pdir, pr_number=20, verdict='DRAFT_DEFERRED')
        self.assertEqual(plan_writer.select_next_queue(self.root, pdir, phase='execute')['items'], [])

        summary = plan_writer.build_summary(self.root, pdir)
        self.assertEqual(summary['counts'], {
            'certified_clean': 1,
            'repaired_merged': 0,
            'repaired_open': 1,
            'remediated_on_main': 1,
            'closed_superseded': 0,
            'draft_deferred': 1,
            'blocked': 0,
            'pending': 0,
        })

    def test_resync_preserves_verdict_when_sha_unchanged_and_resets_when_sha_drifts(self):
        base = baseline_scanner.BaselineScanResult('plans/active/reuse-clean-prs', 0, {})
        initial_cohort = [
            _make_snapshot(50, state='OPEN', head_sha='a' * 40, disposition='OPEN_READY_FOR_AUDIT'),
            _make_snapshot(51, state='MERGED', head_sha='b' * 40, merge_sha='c' * 40,
                           disposition='MERGED_NEEDS_POSTMERGE_AUDIT'),
            _make_snapshot(52, state='MERGED', head_sha='d' * 40, merge_sha='',
                           disposition='MERGED_NEEDS_POSTMERGE_AUDIT'),
        ]
        synced = plan_writer.sync_plan_bundle(
            self.root, base, '1' * 40, initial_cohort, now_iso='2026-12-07T10:00:00Z',
        )
        pdir = synced['plan_dir']
        self.assertEqual(pdir, 'plans/active/reuse-clean-prs')

        custom_design = '# Custom Preserved Design\n\nApproved specification.\n'
        (self.root / pdir / 'design.md').write_text(custom_design, encoding='utf-8')

        plan_writer.record_pr_outcome(
            self.root, pdir, pr_number=50, verdict='APPROVED_CLEAN', ci_run_id='run-50',
        )
        plan_writer.record_pr_outcome(
            self.root, pdir, pr_number=51, verdict='REMEDIATED_VIA_PR', remediation_pr=60,
        )
        plan_writer.record_pr_outcome(
            self.root, pdir, pr_number=52, verdict='MERGED_CLEAN',
        )

        same_resync = plan_writer.sync_plan_bundle(
            self.root, base, '2' * 40, initial_cohort, now_iso='2026-12-07T11:00:00Z',
        )
        self.assertEqual((self.root / pdir / 'design.md').read_text(encoding='utf-8'), custom_design)
        self.assertEqual(same_resync['prs']['50']['verdict'], 'APPROVED_CLEAN')
        self.assertEqual(same_resync['prs']['50']['ci_run_id'], 'run-50')
        self.assertEqual(same_resync['prs']['51']['verdict'], 'REMEDIATED_VIA_PR')
        self.assertEqual(same_resync['prs']['51']['remediation_pr'], 60)
        self.assertEqual(same_resync['prs']['52']['verdict'], 'MERGED_CLEAN')

        newly_conflicted = [
            _make_snapshot(50, state='OPEN', head_sha='a' * 40, disposition='OPEN_BLOCKED_OR_CONFLICT'),
            _make_snapshot(51, state='MERGED', head_sha='b' * 40, merge_sha='c' * 40,
                           disposition='MERGED_NEEDS_POSTMERGE_AUDIT'),
            _make_snapshot(52, state='CLOSED', head_sha='d' * 40, merge_sha='',
                           disposition='CLOSED_UNMERGED_AUDIT'),
        ]
        conflict_resync = plan_writer.sync_plan_bundle(
            self.root, base, '2' * 40, newly_conflicted, now_iso='2026-12-07T11:30:00Z',
        )
        self.assertEqual(conflict_resync['prs']['50']['verdict'], 'NEEDS_REPAIR')
        self.assertEqual(conflict_resync['prs']['52']['verdict'], 'PENDING')
        self.assertEqual(conflict_resync['status'], 'in_progress')

        drifted_cohort = [
            _make_snapshot(50, state='OPEN', head_sha='e' * 40, disposition='OPEN_READY_FOR_AUDIT'),
            _make_snapshot(51, state='MERGED', head_sha='b' * 40, merge_sha='f' * 40,
                           disposition='MERGED_NEEDS_POSTMERGE_AUDIT'),
            _make_snapshot(52, state='MERGED', head_sha='9' * 40, merge_sha='',
                           disposition='MERGED_NEEDS_POSTMERGE_AUDIT'),
        ]
        drifted_resync = plan_writer.sync_plan_bundle(
            self.root, base, '3' * 40, drifted_cohort, now_iso='2026-12-07T12:00:00Z',
        )
        for key in ('50', '51', '52'):
            self.assertEqual(drifted_resync['prs'][key]['verdict'], 'PENDING')
            self.assertIsNone(drifted_resync['prs'][key]['ci_run_id'])
            self.assertIsNone(drifted_resync['prs'][key]['remediation_pr'])

    def test_validation_guards_for_paths_queues_verdicts_and_empty_cohort(self):
        base = baseline_scanner.BaselineScanResult(None, 0, {})
        for bad_dir in ('../escape', 'plans/../../escape', '/tmp/abs-plan'):
            with self.assertRaises(ValueError):
                plan_writer.sync_plan_bundle(self.root, base, '0' * 40, [], plan_dir=bad_dir)

        empty_sync = plan_writer.sync_plan_bundle(
            self.root, base, '0' * 40, [_make_snapshot(70, state='CLOSED', disposition='CLOSED_UNMERGED_AUDIT')],
            plan_dir='plans/active/guards-clean-prs', now_iso='2026-12-07T12:00:00Z',
        )
        pdir = empty_sync['plan_dir']

        with self.assertRaises(ValueError):
            plan_writer.select_next_queue(self.root, pdir, phase='unknown')
        with self.assertRaises(ValueError):
            plan_writer.select_next_queue(self.root, pdir, phase='audit', batch_size=0)
        with self.assertRaises(ValueError):
            plan_writer.record_pr_outcome(self.root, pdir, pr_number=70, verdict='INVALID_VERDICT')
        with self.assertRaises(ValueError):
            plan_writer.record_pr_outcome(self.root, pdir, pr_number=999, verdict='BLOCKED')
        with self.assertRaises(ValueError):
            plan_writer.record_pr_outcome(self.root, pdir, pr_number=70, verdict='REMEDIATED_VIA_PR')

        plan_writer.record_pr_outcome(self.root, pdir, pr_number=70, verdict='STRANDED_DELTA')
        self.assertEqual(plan_writer.build_summary(self.root, pdir)['counts']['pending'], 1)
        plan_writer.record_pr_outcome(self.root, pdir, pr_number=70, verdict='CLOSED_SUPERSEDED')
        self.assertEqual(plan_writer.build_summary(self.root, pdir)['counts']['closed_superseded'], 1)

        merged_only = plan_writer.sync_plan_bundle(
            self.root, base, '0' * 40,
            [_make_snapshot(80, state='MERGED', head_sha='1' * 40, merge_sha='2' * 40, disposition='MERGED_NEEDS_POSTMERGE_AUDIT')],
            plan_dir='plans/active/merged-approved-clean-prs', now_iso='2026-12-07T12:30:00Z',
        )
        rec80 = plan_writer.record_pr_outcome(self.root, merged_only['plan_dir'], pr_number=80, verdict='APPROVED_CLEAN')
        self.assertEqual(rec80['status'], 'completed')


if __name__ == '__main__':
    unittest.main()
