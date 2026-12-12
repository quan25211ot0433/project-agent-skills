#!/usr/bin/env python3
"""Unit tests for auto-deliver-plan deterministic plan_queue.py selector."""
from __future__ import annotations
import json, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLAN_QUEUE = HERE / 'plan_queue.py'


def _run_select(root: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, '-B', str(PLAN_QUEUE), 'select', '--root', str(root), *args, '--json']
    return subprocess.run(cmd, capture_output=True, text=True, check=check)


def _write_plan(root: Path, slug: str, *, status: str = 'pending', gate: str = '', audit_status: str = '',
                body: str = '## Acceptance Criteria\n- [ ] AC 1\n- [x] AC 2\n\n## Tasks\n- [ ] Task 1\n- [ ] Task 2\n',
                design_text: str | None = None) -> Path:
    pdir = root / 'plans' / 'active' / slug; pdir.mkdir(parents=True, exist_ok=True)
    fm = ['---', f'title: "Plan {slug}"', f'status: {status}', *([f'execution_gate: {gate}'] if gate else []), *([f'audit_status: {audit_status}'] if audit_status else []), '---\n']
    plan_md = pdir / 'plan.md'; plan_md.write_text('\n'.join(fm) + body, encoding='utf-8')
    if design_text is not None: (pdir / 'design.md').write_text(design_text, encoding='utf-8')
    return plan_md


def _tree_snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob('*')) if p.is_file()}


class AutoDeliverPlanQueueTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / 'repo'
        self.repo.mkdir()

    def test_single_plan_resolution_slug_dir_file_and_zero_disk_writes(self) -> None:
        _write_plan(
            self.repo,
            '261212-1949-demo',
            status='pending',
            gate='agent_code_ready',
            audit_status='certified',
            body='## Acceptance Criteria\n- [ ] AC1\n- [ ] AC2\n- [x] AC3\n\n## Tasks\n- [ ] T1\n- [ ] T2\n- [ ] T3\n- [x] T4\n',
            design_text='Ignore literal `[OPEN_QUESTION]` inside inline code spans.\n',
        )
        before = _tree_snapshot(self.repo)
        expected = {'id': '261212-1949-demo', 'plan_path': 'plans/active/261212-1949-demo/plan.md', 'plan_dir': 'plans/active/261212-1949-demo', 'status': 'pending', 'execution_gate': 'agent_code_ready', 'audit_certified': True, 'has_open_questions': False, 'open_tasks': 3, 'open_acceptance': 2, 'eligible': True, 'skip_reason': None}
        for target in ('demo', '261212-1949-demo', 'plans/active/261212-1949-demo', 'plans/active/261212-1949-demo/plan.md'):
            payload = json.loads(_run_select(self.repo, '--plan', target, '--session', 'sess-1', check=True).stdout)
            self.assertTrue(payload['ok'])
            self.assertEqual(payload['plan'], expected)
            self.assertEqual([r['id'] for r in payload['selected']], ['261212-1949-demo'])
        self.assertEqual(_tree_snapshot(self.repo), before)
        self.assertNotEqual(_run_select(self.repo, '--plan', '261212-9999-missing').returncode, 0)

        # Ambiguous short slug, '..' traversal, outside-root absolute path, and symlinks must fail closed
        _write_plan(self.repo, '261212-2000-demo', status='pending')
        self.assertNotEqual(_run_select(self.repo, '--plan', 'demo').returncode, 0)
        outside = self.repo.parent / 'outside.md'
        outside.write_text('---\nstatus: pending\n---\n', encoding='utf-8')
        self.assertNotEqual(_run_select(self.repo, '--plan', '../outside.md').returncode, 0)
        self.assertNotEqual(_run_select(self.repo, '--plan', str(outside)).returncode, 0)
        sym_root = self.repo.parent / 'sym-repo'
        sym_root.symlink_to(self.repo)
        self.assertNotEqual(_run_select(sym_root, '--all-ready').returncode, 0)
        sym_plan = self.repo / 'plans/active/261212-2100-sym'
        sym_plan.mkdir(parents=True)
        (sym_plan / 'plan.md').symlink_to(outside)
        self.assertNotEqual(_run_select(self.repo, '--plan', '261212-2100-sym').returncode, 0)

    def test_all_ready_portable_mode_filters_statuses_gates_questions_and_max_plans(self) -> None:
        _write_plan(self.repo, '261212-0300-gamma', status='in_progress', audit_status='certified')
        _write_plan(self.repo, '261212-0100-alpha', status='pending', audit_status='certified')
        _write_plan(self.repo, '261212-0200-beta', status='in_progress')
        for st in ('completed', 'cancelled', 'blocked', 'code_complete'):
            _write_plan(self.repo, f'261212-0400-{st}', status=st, audit_status='certified')
        blocked_gates = (
            'needs_live_runtime_or_device',
            'needs_operator_or_credentials',
            'no_git_mutations_stop',
            'paused_recurrence_stop',
        )
        for idx, gate in enumerate(blocked_gates, start=1):
            _write_plan(self.repo, f'261212-050{idx}-gate', status='pending', gate=gate, audit_status='certified')
        _write_plan(
            self.repo,
            '261212-0600-openq',
            status='pending',
            audit_status='certified',
            body='## Acceptance Criteria\n- [ ] AC\n\n[OPEN_QUESTION: Which role approves refunds?]\n',
        )

        all_res = json.loads(_run_select(self.repo, '--all-ready', check=True).stdout)
        self.assertEqual(all_res['source'], 'portable')
        self.assertEqual([r['id'] for r in all_res['selected']], ['261212-0100-alpha', '261212-0200-beta', '261212-0300-gamma'])
        by_id = {r['id']: r for r in all_res['candidates']}
        for st in ('completed', 'cancelled', 'blocked', 'code_complete'):
            self.assertFalse(by_id[f'261212-0400-{st}']['eligible'])
            self.assertTrue(by_id[f'261212-0400-{st}']['skip_reason'])
        for idx in range(1, 5):
            self.assertFalse(by_id[f'261212-050{idx}-gate']['eligible'])
            self.assertTrue(by_id[f'261212-050{idx}-gate']['skip_reason'])
        self.assertTrue(by_id['261212-0600-openq']['has_open_questions'])
        self.assertFalse(by_id['261212-0600-openq']['eligible'])

        cert_res = json.loads(_run_select(self.repo, '--all-ready', '--require-certified', check=True).stdout)
        self.assertEqual([r['id'] for r in cert_res['selected']], ['261212-0100-alpha', '261212-0300-gamma'])
        capped = json.loads(_run_select(self.repo, '--all-ready', '--max-plans', '2', check=True).stdout)
        self.assertEqual([r['id'] for r in capped['selected']], ['261212-0100-alpha', '261212-0200-beta'])

    def test_active_foreign_worktree_custody_blocks_other_sessions_only(self) -> None:
        _write_plan(self.repo, '261212-0100-owned', status='in_progress', audit_status='certified')
        wt = self.repo / '.tmp' / 'worktrees' / 'feat-owned'
        wt.mkdir(parents=True)
        owner = {'schemaVersion': 2, 'sessionId': 'owner-session', 'pid': os.getpid(), 'planPath': 'plans/active/261212-0100-owned/plan.md'}
        (wt / '.worktree-owner.json').write_text(json.dumps(owner), encoding='utf-8')

        foreign = json.loads(_run_select(self.repo, '--plan', '261212-0100-owned', '--session', 'other-session', check=True).stdout)
        self.assertFalse(foreign['plan']['eligible'])
        self.assertEqual(foreign['plan']['skip_reason'], 'ACTIVE_FOREIGN_CUSTODY')
        self.assertEqual(foreign['selected'], [])

        own = json.loads(_run_select(self.repo, '--plan', '261212-0100-owned', '--session', 'owner-session', check=True).stdout)
        self.assertTrue(own['plan']['eligible'])
        self.assertIsNone(own['plan']['skip_reason'])

        # Linked worktree --root itself + malformed negative pid must fail closed
        _write_plan(wt, '261212-0100-owned', status='in_progress', audit_status='certified')
        wt_foreign = json.loads(_run_select(wt, '--plan', '261212-0100-owned', '--session', 'other-session', check=True).stdout)
        self.assertFalse(wt_foreign['plan']['eligible'])
        self.assertEqual(wt_foreign['plan']['skip_reason'], 'ACTIVE_FOREIGN_CUSTODY')
        (wt / '.worktree-owner.json').write_text(json.dumps({**owner, 'pid': -1}), encoding='utf-8')
        bad_pid = json.loads(_run_select(wt, '--plan', '261212-0100-owned', '--session', 'other-session', check=True).stdout)
        self.assertFalse(bad_pid['plan']['eligible'])
        self.assertEqual(bad_pid['plan']['skip_reason'], 'ACTIVE_FOREIGN_CUSTODY')

    @unittest.skipUnless(shutil.which('node'), 'node required for roadmap-loop.mjs delegation test')
    def test_roadmap_loop_delegation_preserves_wave_order_and_enriches_candidates(self) -> None:
        _write_plan(self.repo, '261212-0900-p0', status='pending', audit_status='certified')
        _write_plan(self.repo, '261212-0100-p1', status='in_progress')
        _write_plan(self.repo, '261212-0200-p2', status='pending', audit_status='certified')
        _write_plan(self.repo, '261212-0250-p3', status='pending', audit_status='certified')
        _write_plan(self.repo, '261212-0050-sep', status='pending', audit_status='certified')
        _write_plan(self.repo, '261212-0150-p1-openq', status='pending', audit_status='certified', body='## Open Questions\n- [ ] Route?\n')
        _write_plan(self.repo, '261212-0300-device', status='in_progress', audit_status='certified')

        script_dir = self.repo / 'scripts' / 'delivery'
        script_dir.mkdir(parents=True)
        q = [
            {'id': '261212-0900-p0', 'path': 'plans/active/261212-0900-p0/plan.md', 'wave': 'P0', 'status': 'pending', 'executionClass': 'agent_code_ready'},
            {'id': '261212-0100-p1', 'path': 'plans/active/261212-0100-p1/plan.md', 'wave': 'P1', 'status': 'in_progress', 'executionClass': 'agent_code_ready'},
            {'id': '261212-0150-p1-openq', 'path': 'plans/active/261212-0150-p1-openq/plan.md', 'wave': 'P1', 'status': 'pending', 'executionClass': 'agent_code_ready'},
            {'id': '261212-0200-p2', 'path': 'plans/active/261212-0200-p2/plan.md', 'wave': 'P2', 'status': 'pending', 'executionClass': 'agent_code_ready'},
            {'id': '261212-0250-p3', 'path': 'plans/active/261212-0250-p3/plan.md', 'wave': 'P3', 'status': 'pending', 'executionClass': 'agent_code_ready'},
            {'id': '261212-0050-sep', 'path': 'plans/active/261212-0050-sep/plan.md', 'wave': 'Separate', 'status': 'pending', 'executionClass': 'agent_code_ready'},
        ]
        dev = {'id': '261212-0300-device', 'path': 'plans/active/261212-0300-device/plan.md', 'wave': 'P0', 'status': 'in_progress', 'executionClass': 'needs_live_runtime_or_device'}
        skipped = [{**dev, 'reason': 'needs_live_runtime_or_device'}]
        for payload in ({'queue': q, 'skipped': skipped, 'items': [*q, dev]}, {'candidates': [*reversed(q), dev]}, [*q, dev]):
            js = (
                'const a = process.argv.slice(2);\n'
                'if (!a.includes("--list") || !a.includes("--json") || !a.includes("--root")) process.exit(2);\n'
                f'process.stdout.write({json.dumps(json.dumps(payload))} + "\\n");\n'
            )
            (script_dir / 'roadmap-loop.mjs').write_text(js, encoding='utf-8')
            res = json.loads(_run_select(self.repo, '--all-ready', check=True).stdout)
            self.assertEqual(res['source'], 'roadmap-loop')
            self.assertEqual([r['id'] for r in res['selected']], ['261212-0900-p0', '261212-0100-p1', '261212-0200-p2', '261212-0250-p3', '261212-0050-sep'])
            cert = json.loads(_run_select(self.repo, '--all-ready', '--require-certified', check=True).stdout)
            self.assertEqual([r['id'] for r in cert['selected']], ['261212-0900-p0', '261212-0200-p2', '261212-0250-p3', '261212-0050-sep'])
        # Verify --include-unindexed flag forwards cleanly
        (script_dir / 'roadmap-loop.mjs').write_text(
            'if (!process.argv.includes("--include-unindexed")) process.exit(3);\nprocess.stdout.write("[]\\n");\n',
            encoding='utf-8',
        )
        self.assertEqual(json.loads(_run_select(self.repo, '--all-ready', '--include-unindexed', check=True).stdout)['selected'], [])


if __name__ == '__main__':
    unittest.main()
