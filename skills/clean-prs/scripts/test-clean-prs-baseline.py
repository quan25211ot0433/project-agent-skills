#!/usr/bin/env python3
"""Unit tests for read-only historical pull-request baseline discovery."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import baseline_scanner  # noqa: E402


class BaselineScannerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def _write(self, rel: str, text: str) -> Path:
        target = self.root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')
        return target

    def test_seeds_historical_pr_dossiers_without_mutating_bytes(self):
        pr100 = self._write(
            'plans/active/261027-1618-pr-review-refresh/prs/pr-100.md',
            '---\npr: 100\nstate: merged\nreview_status: reviewed_with_limits\n---\n'
            '# PR #100\n'
            '- Head `845b6ee39aaefc0aa1102a1f004540dc489543a1`; '
            'base `3b0e1c737ce8e32ae8fca1d6c7f06b86208165d8`; '
            'merge `be85ea0caf5f32f24f6df9574a9a430ee0831707`.\n'
            '## Acceptance\n- [x] Any confirmed findings resolved by admitted verified repair.\n',
        )
        before = pr100.read_bytes()

        result = baseline_scanner.scan_baselines(self.root)

        self.assertIsNone(result.active_plan_dir)
        self.assertEqual(result.highest_certified_pr, 100)
        self.assertIn(100, result.records)
        record = result.records[100]
        self.assertEqual(record.pr, 100)
        self.assertEqual(record.state, 'MERGED')
        self.assertTrue(record.certified)
        self.assertEqual(record.head_sha, '845b6ee39aaefc0aa1102a1f004540dc489543a1')
        self.assertEqual(record.merge_sha, 'be85ea0caf5f32f24f6df9574a9a430ee0831707')
        self.assertEqual(
            record.source_path,
            'plans/active/261027-1618-pr-review-refresh/prs/pr-100.md',
        )
        self.assertEqual(pr100.read_bytes(), before)

    def test_leaves_historical_dossier_uncertified_when_findings_box_unchecked(self):
        self._write(
            'plans/active/261027-1618-pr-review-refresh/prs/pr-101.md',
            '---\npr: 101\nstate: merged\nreview_status: reviewed_with_limits\n---\n'
            '- Head `' + 'a' * 40 + '`; merge `' + 'b' * 40 + '`.\n'
            '## Acceptance\n'
            '- [x] Identity and metadata digest recorded.\n'
            '- [ ] Any confirmed findings resolved by admitted verified repair.\n',
        )

        result = baseline_scanner.scan_baselines(self.root)

        self.assertIn(101, result.records)
        self.assertFalse(result.records[101].certified)
        self.assertEqual(result.highest_certified_pr, 0)

    def test_reuses_latest_active_clean_prs_bundle_ignoring_completed_and_cancelled(self):
        self._write(
            'plans/active/261201-0900-clean-prs/plan.md',
            '---\ntitle: Earlier active bundle\nstatus: in_progress\n---\n',
        )
        self._write(
            'plans/active/261207-1000-clean-prs/plan.md',
            '---\ntitle: Latest active bundle\nstatus: in_progress\n---\n',
        )
        self._write(
            'plans/active/261208-0900-clean-prs/plan.md',
            '---\ntitle: Completed later bundle\nstatus: completed\n---\n',
        )
        self._write(
            'plans/active/261209-0900-clean-prs/plan.md',
            '---\ntitle: Cancelled later bundle\nstatus: cancelled\n---\n',
        )
        self._write(
            'plans/active/261207-1000-clean-prs/register.json',
            json.dumps({
                'schema_version': 1,
                'prs': {
                    '150': {
                        'number': 150,
                        'state': 'merged',
                        'head_sha': 'c' * 40,
                        'merge_sha': 'd' * 40,
                        'verdict': 'APPROVED_CLEAN',
                        'findings': [],
                    },
                },
            }),
        )

        result = baseline_scanner.scan_baselines(self.root)

        self.assertEqual(result.active_plan_dir, 'plans/active/261207-1000-clean-prs')
        self.assertEqual(result.highest_certified_pr, 150)
        self.assertTrue(result.records[150].certified)
        self.assertEqual(result.records[150].state, 'MERGED')

    def test_active_register_overrides_historical_dossier_and_blocks_open_high_findings(self):
        self._write(
            'plans/archive/261020-0800-review/prs/pr-120.md',
            '---\npr: 120\nstate: merged\nreview_status: reviewed_with_limits\n---\n'
            '- Head `' + '1' * 40 + '`; merge `' + '2' * 40 + '`.\n'
            '## Acceptance\n- [x] Any confirmed findings resolved.\n',
        )
        self._write(
            'plans/archive/261020-0800-review/prs/pr-130.md',
            '---\npr: 130\nstate: merged\nreview_status: in_review\n---\n'
            '- Head `' + '3' * 40 + '`; merge `' + '4' * 40 + '`.\n'
            '## Acceptance\n- [ ] Any confirmed findings resolved.\n',
        )
        self._write(
            'plans/active/261207-1000-clean-prs/plan.md',
            '---\ntitle: Active audit\nstatus: in_progress\n---\n',
        )
        self._write(
            'plans/active/261207-1000-clean-prs/register.json',
            json.dumps({
                'schema_version': 1,
                'prs': {
                    '120': {
                        'number': 120,
                        'state': 'MERGED',
                        'head_sha': '1' * 40,
                        'merge_sha': '2' * 40,
                        'verdict': 'APPROVED_CLEAN',
                        'findings': [
                            {'severity': 'high', 'status': 'open', 'summary': 'Unresolved regression'},
                        ],
                    },
                    '130': {
                        'number': 130,
                        'state': 'MERGED',
                        'head_sha': '3' * 40,
                        'merge_sha': '4' * 40,
                        'verdict': 'RESOLVED_ON_MAIN',
                        'findings': [
                            {'severity': 'critical', 'status': 'resolved', 'summary': 'Fixed upstream'},
                        ],
                    },
                    '140': {
                        'number': 140,
                        'state': 'MERGED',
                        'head_sha': '5' * 40,
                        'merge_sha': '6' * 40,
                        'verdict': 'REPAIRED_AND_MERGED',
                        'findings': [
                            {'severity': 'low', 'status': 'open', 'summary': 'Non-blocking note'},
                        ],
                    },
                },
            }),
        )

        result = baseline_scanner.scan_baselines(self.root)

        self.assertEqual(result.active_plan_dir, 'plans/active/261207-1000-clean-prs')
        self.assertFalse(result.records[120].certified)
        self.assertEqual(
            result.records[120].source_path,
            'plans/active/261207-1000-clean-prs/register.json',
        )
        self.assertTrue(result.records[130].certified)
        self.assertTrue(result.records[140].certified)
        self.assertEqual(result.highest_certified_pr, 140)

    def test_frontmatter_verdict_and_filename_fallback_in_archive_dossiers(self):
        self._write(
            'plans/archive/261101-1200-audit/prs/pr-088.md',
            '---\nstate: closed\nverdict: SUPERSEDED_VERIFIED\nhead_sha: '
            + 'e' * 40
            + '\nmerge_sha: ""\n---\n# Closed Superseded PR\n',
        )

        result = baseline_scanner.scan_baselines(self.root)

        self.assertIn(88, result.records)
        self.assertTrue(result.records[88].certified)
        self.assertEqual(result.records[88].head_sha, 'e' * 40)
        self.assertEqual(result.records[88].merge_sha, '')
        self.assertEqual(result.highest_certified_pr, 88)

    def test_skips_symlinked_directories_and_files_safely(self):
        ext_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(ext_tmp.cleanup)
        ext_root = Path(ext_tmp.name).resolve()

        ext_bundle = ext_root / 'external-clean-prs'
        ext_bundle.mkdir(parents=True)
        (ext_bundle / 'plan.md').write_text(
            '---\ntitle: External\nstatus: in_progress\n---\n',
            encoding='utf-8',
        )
        (ext_bundle / 'register.json').write_text(
            json.dumps({
                'schema_version': 1,
                'prs': {
                    '999': {
                        'number': 999,
                        'state': 'MERGED',
                        'head_sha': 'f' * 40,
                        'merge_sha': '9' * 40,
                        'verdict': 'APPROVED_CLEAN',
                        'findings': [],
                    },
                },
            }),
            encoding='utf-8',
        )
        ext_dossier = ext_root / 'pr-888.md'
        ext_dossier.write_text(
            '---\npr: 888\nstate: MERGED\nverdict: MERGED_CLEAN\nhead_sha: '
            + '7' * 40
            + '\nmerge_sha: '
            + '8' * 40
            + '\n---\n',
            encoding='utf-8',
        )

        ext_prs_dir = ext_root / 'external-prs'
        ext_prs_dir.mkdir(parents=True)
        (ext_prs_dir / 'pr-777.md').write_text(
            '---\npr: 777\nstate: MERGED\nverdict: MERGED_CLEAN\nhead_sha: '
            + '1' * 40
            + '\nmerge_sha: '
            + '2' * 40
            + '\n---\n',
            encoding='utf-8',
        )

        active_dir = self.root / 'plans/active'
        active_dir.mkdir(parents=True)
        (active_dir / '261210-1200-clean-prs').symlink_to(ext_bundle, target_is_directory=True)

        archive_review = self.root / 'plans/archive/261015-0900-review'
        archive_review.mkdir(parents=True)
        (archive_review / 'prs').symlink_to(ext_prs_dir, target_is_directory=True)

        prs_dir = active_dir / '261101-1000-review/prs'
        prs_dir.mkdir(parents=True)
        (prs_dir / 'pr-888.md').symlink_to(ext_dossier)
        self._write(
            'plans/active/261101-1000-review/prs/pr-050.md',
            '---\npr: 50\nstate: MERGED\nverdict: MERGED_CLEAN\nhead_sha: '
            + 'a' * 40
            + '\nmerge_sha: '
            + 'b' * 40
            + '\n---\n',
        )

        result = baseline_scanner.scan_baselines(self.root)

        self.assertIsNone(result.active_plan_dir)
        self.assertNotIn(999, result.records)
        self.assertNotIn(888, result.records)
        self.assertNotIn(777, result.records)
        self.assertEqual(result.highest_certified_pr, 50)
        self.assertTrue(result.records[50].certified)

    def test_returns_empty_result_when_plans_directory_absent(self):
        result = baseline_scanner.scan_baselines(self.root)

        self.assertIsNone(result.active_plan_dir)
        self.assertEqual(result.highest_certified_pr, 0)
        self.assertEqual(result.records, {})

    def test_completed_or_archived_register_with_open_high_finding_not_overridden_by_sibling_dossier(self):
        self._write(
            'plans/archive/261205-0900-clean-prs/plan.md',
            '---\ntitle: Archived clean-prs\nstatus: completed\n---\n',
        )
        self._write(
            'plans/archive/261205-0900-clean-prs/prs/pr-120.md',
            '---\npr: 120\nstate: MERGED\nverdict: APPROVED_CLEAN\nhead_sha: "'
            + 'a' * 40 + '"\nmerge_sha: "' + 'b' * 40 + '"\n---\n'
            '## Min-Delivery Review & Audit Findings\n- [ ] `F1` (high) `a.ts:1` — Open regression (`open`)\n',
        )
        self._write(
            'plans/archive/261205-0900-clean-prs/register.json',
            '{"schema_version": 1, "prs": {"120": {"number": 120, "state": "MERGED", '
            '"head_sha": "' + 'a' * 40 + '", "merge_sha": "' + 'b' * 40 + '", '
            '"verdict": "APPROVED_CLEAN", "findings": [{"id": "F1", "severity": "high", "status": "open"}]}}}',
        )
        self._write(
            'plans/archive/261110-0800-standalone/prs/pr-125.md',
            '---\npr: 125\nstate: MERGED\nverdict: APPROVED_CLEAN\nhead_sha: "'
            + 'c' * 40 + '"\nmerge_sha: "' + 'd' * 40 + '"\n---\n'
            '## Min-Delivery Review & Audit Findings\n- [ ] `F2` (critical) `b.ts:2` — Open blocker (`open`)\n',
        )
        result = baseline_scanner.scan_baselines(self.root)
        self.assertFalse(result.records[120].certified)
        self.assertFalse(result.records[125].certified)
        self.assertEqual(result.highest_certified_pr, 0)

    def test_open_approved_clean_does_not_inflate_highest_certified_pr_and_custom_slug_register_scans(self):
        self._write(
            'plans/active/261206-0800-custom-slug/register.json',
            '{"schema_version": 1, "prs": {'
            '"104": {"number": 104, "state": "MERGED", "head_sha": "' + '1' * 40 + '", "merge_sha": "' + '2' * 40 + '", "verdict": "APPROVED_CLEAN", "findings": []},'
            '"310": {"number": 310, "state": "OPEN", "head_sha": "' + '7' * 40 + '", "merge_sha": "", "verdict": "APPROVED_CLEAN", "findings": []}'
            '}}',
        )
        result = baseline_scanner.scan_baselines(self.root)
        self.assertTrue(result.records[104].certified)
        self.assertFalse(result.records[310].certified)
        self.assertEqual(result.highest_certified_pr, 104)


if __name__ == '__main__':
    unittest.main()
