#!/usr/bin/env python3
"""Unit tests for audit_plan.py inspect (read-only) and stamp (custody-guarded atomic updates)."""
from __future__ import annotations
import json, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
AUDIT_SCRIPT = HERE / 'audit_plan.py'


def _git(cwd: Path, *args: str) -> str:
    return subprocess.check_output(['git', '-C', str(cwd), *args], text=True).strip()
def _run_audit(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, '-B', str(AUDIT_SCRIPT), *args], capture_output=True, text=True, check=False)
def _snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob('*')) if p.is_file() and '.git' not in p.parts}


class AuditPlanCliTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo = self.base / 'repo'
        (self.repo / 'apps/web/src').mkdir(parents=True)
        (self.repo / 'apps/web/src/checkout.tsx').write_text('export const ok = 1;\n', encoding='utf-8')
        (self.repo / 'packages/schema/src').mkdir(parents=True)
        (self.repo / 'packages/schema/src/order.ts').write_text('export type Order = {};\n', encoding='utf-8')

        bundle = self.repo / 'plans/active/261212-1900-checkout'
        bundle.mkdir(parents=True)
        (bundle / 'design.md').write_text(
            '# Checkout Design\n\nReads `apps/web/src/checkout.tsx`.\n'
            '- Create: `apps/mobile/src/pay-screen.tsx`\n'
            '- [OPEN_QUESTION: Should partial refunds reverse loyalty points?]\n',
            encoding='utf-8',
        )
        (bundle / 'plan.md').write_text(
            '---\ntitle: "Checkout Plan"\nstatus: pending\ntrack: 2\n'
            'execution_gate: agent_code_ready\naudit_status: pending\n---\n\n'
            '# Checkout Plan\n\nSpec: [design.md](./design.md) and [order.ts](packages/schema/src/order.ts)\n\n'
            '## Acceptance Criteria\n\n- [x] Schema validates order totals\n- [ ] Web and mobile handle retry idempotently\n\n'
            '## Evidence\n\n| Scope | State | Evidence |\n| --- | --- | --- |\n'
            '| local | not_run | Pending unit verification |\n| ci | not_run | Pending PR CI |\n'
            '| deployed | not_run | No runtime deployment in scope |\n| observed | not_run | Pending QA walkthrough |\n\n'
            '## Tasks\n\n- [x] Update `packages/schema/src/order.ts`\n'
            '- [ ] Modify: `apps/web/src/stale-cart.tsx` and add (new) `apps/web/src/cart-v2.tsx`\n'
            '- [ ] Wire `packages/api/src/pay.ts` (new) — TODO confirm timeout\n\n'
            '## Residual Risks\n\n- Webhook retry window is TBD.\n',
            encoding='utf-8',
        )
        (bundle / 'delivery-ledger.md').write_text('# Delivery Ledger\n\nInitial entry.\n', encoding='utf-8')

        single = self.repo / 'docs/plans'
        single.mkdir(parents=True)
        (single / 'feature.md').write_text(
            '# Standalone Feature Plan\n\n## Acceptance Criteria\n\n- [ ] Ship standalone feature\n\n'
            '## Evidence\n\n| Scope | State | Evidence |\n| --- | --- | --- |\n'
            '| local | not_run | Pending local tests |\n| ci | not_run | Pending CI |\n\n'
            '## Tasks\n\n- [ ] Edit `apps/web/src/checkout.tsx` and `apps/web/src/missing-hook.ts`\n'
            '- [ ] Create: `apps/web/src/created-hook.ts`\n',
            encoding='utf-8',
        )

    def test_inspect_bundle_and_single_file_zero_disk_writes(self) -> None:
        self.assertTrue(AUDIT_SCRIPT.is_file(), f'Missing script: {AUDIT_SCRIPT}')
        before = _snapshot(self.repo)
        res = _run_audit('inspect', '--root', str(self.repo), '--plan', 'checkout', '--json')
        self.assertEqual(res.returncode, 0, res.stderr or res.stdout)
        self.assertEqual(before, _snapshot(self.repo))

        data = json.loads(res.stdout)
        self.assertTrue(data['ok'])
        self.assertEqual(data['kind'], 'bundle')
        self.assertEqual(data['plan_path'], 'plans/active/261212-1900-checkout/plan.md')
        self.assertEqual(
            {k: data['frontmatter'][k] for k in ('status', 'track', 'execution_gate', 'audit_status')},
            {'status': 'pending', 'track': '2', 'execution_gate': 'agent_code_ready', 'audit_status': 'pending'},
        )
        self.assertEqual(data['acceptance'], {'checked': 1, 'total': 2, 'open_items': ['Web and mobile handle retry idempotently']})
        self.assertEqual((data['tasks']['checked'], data['tasks']['total'], len(data['tasks']['open_items'])), (1, 3, 2))
        self.assertTrue(data['evidence_valid'])
        self.assertEqual(data['touched_workspaces'], ['apps/mobile', 'apps/web', 'packages/api', 'packages/schema'])
        for existing in ('apps/web/src/checkout.tsx', 'packages/schema/src/order.ts', 'plans/active/261212-1900-checkout/design.md'):
            self.assertIn(existing, data['existing_paths'])
        self.assertEqual(data['missing_paths'], ['apps/web/src/stale-cart.tsx'])
        self.assertEqual(
            {item['marker'] for item in data['unresolved_markers']},
            {'[OPEN_QUESTION: Should partial refunds reverse loyalty points?]', 'TODO', 'TBD'},
        )

        # pass/blocked evidence rows must require a Markdown link
        plan_p = self.repo / 'plans/active/261212-1900-checkout/plan.md'
        orig_plan = plan_p.read_text(encoding='utf-8')
        plan_p.write_text(orig_plan.replace('| local | not_run | Pending unit verification |', '| local | pass | Plain text without link |'), encoding='utf-8')
        unlinked = json.loads(_run_audit('inspect', '--root', str(self.repo), '--plan', 'checkout', '--json').stdout)
        self.assertFalse(unlinked['evidence_valid'])
        plan_p.write_text(orig_plan, encoding='utf-8')

        single_res = _run_audit('inspect', '--root', str(self.repo), '--plan', 'docs/plans/feature.md', '--json')
        self.assertEqual(single_res.returncode, 0, single_res.stderr or single_res.stdout)
        self.assertEqual(before, _snapshot(self.repo))
        sdata = json.loads(single_res.stdout)
        self.assertEqual((sdata['kind'], sdata['evidence_valid'], sdata['tasks']['total'], sdata['acceptance']['total']), ('single_file', False, 2, 1))
        self.assertEqual(sdata['missing_paths'], ['apps/web/src/missing-hook.ts'])

    def test_stamp_custody_guard_and_atomic_bundle_and_single_file_stamping(self) -> None:
        self.assertTrue(AUDIT_SCRIPT.is_file(), f'Missing script: {AUDIT_SCRIPT}')
        custody = self.repo / 'scripts/delivery/worktree-custody.mjs'
        custody.parent.mkdir(parents=True)
        custody.write_text('export {};\n', encoding='utf-8')
        _git(self.repo, 'init', '-q')
        _git(self.repo, 'config', 'user.email', 'test@example.invalid')
        _git(self.repo, 'config', 'user.name', 'Test')
        _git(self.repo, 'add', '.')
        _git(self.repo, 'commit', '-qm', 'init')

        payload_path = self.base / 'payload.json'
        payload: dict[str, object] = {
            'execution_gate': 'agent_code_ready',
            'clarified_workflows': [{'title': 'Partial Refund Flow', 'flow': 'POS submits refund -> API reverses loyalty points atomically', 'edge_cases': ['Idempotent retry key', 'Concurrent void rejection']}],
            'selected_answers': [{'stage': 'Workflow Audit', 'question': 'Loyalty points on partial refund', 'answer': '(Recommended) Proportional reversal', 'source': 'user-selected', 'rationale': 'Confirmed in single-batch upfront Q&A'}],
        }
        payload_path.write_text(json.dumps(payload), encoding='utf-8')

        for bad_root, bad_plan in ((self.repo, 'checkout'), (self.repo / 'plans', 'active/261212-1900-checkout')):
            blocked = _run_audit('stamp', '--root', str(bad_root), '--plan', bad_plan, '--payload', str(payload_path), '--json')
            self.assertEqual(blocked.returncode, 2)
            blocked_json = json.loads(blocked.stdout)
            self.assertEqual((blocked_json['ok'], blocked_json['code']), (False, 'PRIMARY_CHECKOUT_READ_ONLY'))
        self.assertEqual(_git(self.repo, 'status', '--porcelain'), '')

        linked_wt = self.base / 'linked-wt'
        _git(self.repo, 'worktree', 'add', '-q', '-b', 'feat/audit-checkout', str(linked_wt), 'HEAD')

        # Foreign custody must fail closed (exit 3)
        import os as _os
        (linked_wt / '.worktree-owner.json').write_text(
            json.dumps({'schemaVersion': 2, 'sessionId': 'owner-sess', 'pid': _os.getpid()}), encoding='utf-8'
        )
        foreign = _run_audit('stamp', '--root', str(linked_wt), '--plan', 'checkout', '--session', 'other-sess', '--payload', str(payload_path), '--json')
        self.assertEqual(foreign.returncode, 3)
        self.assertEqual(json.loads(foreign.stdout)['code'], 'ACTIVE_FOREIGN_CUSTODY')

        # Unresolved markers / stale missing paths must block certification before repair
        dirty_stamp = _run_audit('stamp', '--root', str(linked_wt), '--plan', 'checkout', '--session', 'owner-sess', '--payload', str(payload_path), '--json')
        self.assertEqual(dirty_stamp.returncode, 1)
        self.assertEqual(json.loads(dirty_stamp.stdout)['code'], 'UNRESOLVED_PLAN_GAPS')

        bundle_wt = linked_wt / 'plans/active/261212-1900-checkout'
        (bundle_wt / 'design.md').write_text((bundle_wt / 'design.md').read_text(encoding='utf-8').replace('- [OPEN_QUESTION: Should partial refunds reverse loyalty points?]\n', ''), encoding='utf-8')
        (bundle_wt / 'plan.md').write_text((bundle_wt / 'plan.md').read_text(encoding='utf-8').replace('stale-cart.tsx', 'checkout.tsx').replace(' — TODO confirm timeout', '').replace('TBD', '60 seconds'), encoding='utf-8')
        stamped = _run_audit('stamp', '--root', str(linked_wt), '--plan', 'checkout', '--session', 'owner-sess', '--payload', str(payload_path), '--json')
        self.assertEqual(stamped.returncode, 0, stamped.stderr or stamped.stdout)
        self.assertTrue(json.loads(stamped.stdout)['ok'])
        design_md = (bundle_wt / 'design.md').read_text(encoding='utf-8')
        for phrase in ('## Clarified App Workflows & Edge Cases', 'Partial Refund Flow', 'Idempotent retry key'):
            self.assertIn(phrase, design_md)

        plan_md = (bundle_wt / 'plan.md').read_text(encoding='utf-8')
        self.assertRegex(plan_md, r'(?m)^audit_status:\s*certified\s*$')
        self.assertRegex(plan_md, r'(?m)^audited_at:\s*\d{4}-\d{2}-\d{2}\s*$')
        self.assertRegex(plan_md, r'(?m)^execution_gate:\s*agent_code_ready\s*$')

        ledger_md = (bundle_wt / 'delivery-ledger.md').read_text(encoding='utf-8')
        for phrase in ('### Selected Answers', 'Loyalty points on partial refund', 'user-selected'):
            self.assertIn(phrase, ledger_md)

        payload['execution_gate'] = 'needs_live_runtime_or_device'
        payload_path.write_text(json.dumps(payload), encoding='utf-8')
        restamped = _run_audit('stamp', '--root', str(linked_wt), '--plan', 'checkout', '--session', 'owner-sess', '--payload', str(payload_path), '--json')
        self.assertEqual(restamped.returncode, 0, restamped.stderr or restamped.stdout)
        self.assertEqual((bundle_wt / 'design.md').read_text(encoding='utf-8').count('## Clarified App Workflows & Edge Cases'), 1)
        self.assertEqual((bundle_wt / 'delivery-ledger.md').read_text(encoding='utf-8').count('### Selected Answers'), 1)
        self.assertRegex((bundle_wt / 'plan.md').read_text(encoding='utf-8'), r'(?m)^execution_gate:\s*needs_live_runtime_or_device\s*$')

        custody.unlink()
        payload.pop('execution_gate')
        payload_path.write_text(json.dumps(payload), encoding='utf-8')
        feat_p = self.repo / 'docs/plans/feature.md'
        feat_p.write_text(
            feat_p.read_text(encoding='utf-8')
            .replace(' and `apps/web/src/missing-hook.ts`', '')
            .replace('| ci | not_run | Pending CI |', '| ci | not_run | Pending CI |\n| deployed | not_run | N/A — local |\n| observed | not_run | Pending QA |')
            .replace('N/A — local', 'No runtime deployment'),
            encoding='utf-8',
        )
        single_stamp = _run_audit('stamp', '--root', str(self.repo), '--plan', 'docs/plans/feature.md', '--payload', str(payload_path), '--json')
        self.assertEqual(single_stamp.returncode, 0, single_stamp.stderr or single_stamp.stdout)
        feature_md = (self.repo / 'docs/plans/feature.md').read_text(encoding='utf-8')
        self.assertRegex(feature_md, r'(?m)^audit_status:\s*certified\s*$')
        self.assertRegex(feature_md, r'(?m)^execution_gate:\s*agent_code_ready\s*$')
        self.assertIn('## Clarified App Workflows & Edge Cases', feature_md)
        self.assertIn('### Selected Answers', feature_md)


if __name__ == '__main__':
    unittest.main()
