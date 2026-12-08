#!/usr/bin/env python3
"""Unit tests for clean_prs CLI subcommands and atomic install_skill verification."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
CLI_PATH = HERE / 'clean_prs.py'
INSTALLER_PATH = HERE / 'install_skill.py'


def _run_py(script: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, '-B', str(script), *args],
        capture_output=True,
        text=True,
        check=check,
    )


def _git(repo: Path, *args: str) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env['GIT_OPTIONAL_LOCKS'] = '0'
    subprocess.run(
        ['git', '-c', 'maintenance.auto=false', '-c', 'gc.auto=0', '-C', str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )


class CleanPrsCliAndInstallTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.project = self.base / 'project'
        self.project.mkdir()
        _git(self.project, 'init', '-q', '-b', 'main')

    def _write_fixture(self) -> Path:
        fixture = self.base / 'fixture.json'
        fixture.write_text(
            json.dumps([
                {
                    'number': 240,
                    'title': 'fix: merged regression candidate',
                    'url': 'https://example.test/pull/240',
                    'state': 'MERGED',
                    'isDraft': False,
                    'headRefName': 'fix/merged-240',
                    'headRefOid': 'a' * 40,
                    'baseRefName': 'main',
                    'baseRefOid': '0' * 40,
                    'mergeCommit': {'oid': 'b' * 40},
                    'mergeable': 'UNKNOWN',
                    'mergeStateStatus': 'UNKNOWN',
                    'reviewDecision': 'APPROVED',
                    'statusCheckRollup': [{'status': 'COMPLETED', 'conclusion': 'SUCCESS'}],
                    'files': [{'filename': 'src/merged.ts', 'status': 'modified'}],
                },
                {
                    'number': 241,
                    'title': 'feat: open pull request',
                    'url': 'https://example.test/pull/241',
                    'state': 'OPEN',
                    'isDraft': False,
                    'headRefName': 'feat/open-241',
                    'headRefOid': '1' * 40,
                    'baseRefName': 'main',
                    'baseRefOid': '0' * 40,
                    'mergeCommit': None,
                    'mergeable': 'MERGEABLE',
                    'mergeStateStatus': 'CLEAN',
                    'reviewDecision': '',
                    'statusCheckRollup': [],
                    'files': [{'filename': 'src/open.ts', 'status': 'added'}],
                },
                {
                    'number': 242,
                    'title': 'wip: draft pull request',
                    'url': 'https://example.test/pull/242',
                    'state': 'OPEN',
                    'isDraft': True,
                    'headRefName': 'feat/draft-242',
                    'headRefOid': '2' * 40,
                    'baseRefName': 'main',
                    'baseRefOid': '0' * 40,
                    'mergeCommit': None,
                    'mergeable': 'MERGEABLE',
                    'mergeStateStatus': 'CLEAN',
                    'reviewDecision': '',
                    'statusCheckRollup': [],
                    'files': [{'filename': 'src/draft.ts', 'status': 'added'}],
                },
            ]),
            encoding='utf-8',
        )
        return fixture

    def test_cli_end_to_end_discover_sync_next_record_and_summary(self) -> None:
        fixture = self._write_fixture()

        disc = _run_py(
            CLI_PATH, 'discover', '--root', str(self.project), '--fixture-prs', str(fixture), '--json', check=True
        )
        disc_payload = json.loads(disc.stdout)
        self.assertEqual(disc_payload['cohort_count'], 3)
        self.assertEqual(
            disc_payload['dispositions'],
            {'MERGED_NEEDS_POSTMERGE_AUDIT': 1, 'OPEN_BLOCKED_OR_CONFLICT': 1, 'OPEN_DRAFT': 1},
        )
        self.assertIsNone(disc_payload['active_plan_dir'])
        self.assertEqual(disc_payload['highest_seeded_baseline_pr'], 0)
        self.assertFalse((self.project / 'plans').exists())

        disc_open = _run_py(
            CLI_PATH, 'discover', '--root', str(self.project), '--open-only', '--fixture-prs', str(fixture), '--json',
            check=True,
        )
        self.assertEqual(json.loads(disc_open.stdout)['cohort_count'], 2)

        disc_range = _run_py(
            CLI_PATH, 'discover', '--root', str(self.project), '--range', '240..241', '--fixture-prs', str(fixture),
            '--json', check=True,
        )
        self.assertEqual([p['number'] for p in json.loads(disc_range.stdout)['prs']], [240, 241])

        disc_pr = _run_py(
            CLI_PATH, 'discover', '--root', str(self.project), '--pr', '240', '--pr', '242',
            '--fixture-prs', str(fixture), '--json', check=True,
        )
        self.assertEqual([p['number'] for p in json.loads(disc_pr.stdout)['prs']], [240, 242])

        dry_sync = _run_py(
            CLI_PATH, 'sync-plan', '--root', str(self.project), '--dry-run', '--fixture-prs', str(fixture),
            '--now-iso', '2026-12-07T13:00:00Z', '--json', check=True,
        )
        self.assertTrue(json.loads(dry_sync.stdout)['dry_run'])
        self.assertFalse((self.project / 'plans').exists())

        sync = _run_py(
            CLI_PATH, 'sync-plan', '--root', str(self.project), '--plan-dir', 'plans/active/261207-1300-clean-prs',
            '--fixture-prs', str(fixture), '--now-iso', '2026-12-07T13:00:00Z', '--json', check=True,
        )
        pdir = json.loads(sync.stdout)['plan_dir']
        self.assertEqual(pdir, 'plans/active/261207-1300-clean-prs')

        next_audit = _run_py(
            CLI_PATH, 'next', '--root', str(self.project), '--plan-dir', pdir, '--phase', 'audit',
            '--batch-size', '2', '--json', check=True,
        )
        self.assertEqual([item['number'] for item in json.loads(next_audit.stdout)['items']], [241, 242])

        findings_payload = json.dumps([
            {'id': 'F1', 'severity': 'high', 'file': 'src/open.ts', 'line': 12, 'summary': 'Missing guard', 'status': 'open'}
        ])
        rec_241 = _run_py(
            CLI_PATH, 'record', '--root', str(self.project), '--plan-dir', pdir, '--pr', '241',
            '--verdict', 'NEEDS_REPAIR', '--findings-json', findings_payload, '--json', check=True,
        )
        self.assertEqual(json.loads(rec_241.stdout)['verdict'], 'NEEDS_REPAIR')

        _run_py(
            CLI_PATH, 'record', '--root', str(self.project), '--plan-dir', pdir, '--pr', '242',
            '--verdict', 'DRAFT_DEFERRED', '--json', check=True,
        )
        _run_py(
            CLI_PATH, 'record', '--root', str(self.project), '--plan-dir', pdir, '--pr', '240',
            '--verdict', 'NEEDS_REPAIR', '--notes', 'Live main defect confirmed', '--json', check=True,
        )

        exec_first = _run_py(
            CLI_PATH, 'next', '--root', str(self.project), '--plan-dir', pdir, '--phase', 'execute', '--json',
            check=True,
        )
        self.assertEqual([item['number'] for item in json.loads(exec_first.stdout)['items']], [241])

        resolved_findings = self.base / 'resolved-findings.json'
        resolved_findings.write_text(
            json.dumps([
                {'id': 'F1', 'severity': 'high', 'file': 'src/open.ts', 'line': 12, 'summary': 'Fixed guard', 'status': 'resolved'}
            ]),
            encoding='utf-8',
        )
        _run_py(
            CLI_PATH, 'record', '--root', str(self.project), '--plan-dir', pdir, '--pr', '241',
            '--verdict', 'REPAIRED_AND_MERGED', '--findings-file', str(resolved_findings),
            '--head-sha', '3' * 40, '--merge-sha', '4' * 40, '--ci-run-id', '98765', '--json', check=True,
        )

        exec_second = _run_py(
            CLI_PATH, 'next', '--root', str(self.project), '--plan-dir', pdir, '--phase', 'execute', '--json',
            check=True,
        )
        self.assertEqual([item['number'] for item in json.loads(exec_second.stdout)['items']], [240])

        _run_py(
            CLI_PATH, 'record', '--root', str(self.project), '--plan-dir', pdir, '--pr', '240',
            '--verdict', 'REMEDIATED_VIA_PR', '--remediation-pr', '250', '--notes', 'Fixed via forward PR', '--json',
            check=True,
        )

        summ = _run_py(CLI_PATH, 'summary', '--root', str(self.project), '--plan-dir', pdir, '--json', check=True)
        summ_json = json.loads(summ.stdout)
        self.assertEqual(summ_json['status'], 'completed')
        self.assertEqual(summ_json['counts']['repaired_merged'], 1)
        self.assertEqual(summ_json['counts']['remediated_on_main'], 1)
        self.assertEqual(summ_json['counts']['draft_deferred'], 1)
        self.assertIn('| #241 |', summ_json['markdown_table'])

        plain_summ = _run_py(CLI_PATH, 'summary', '--root', str(self.project), '--plan-dir', pdir, check=True)
        self.assertIn('| #240 |', plain_summ.stdout)

    def test_cli_exit_codes_for_primary_checkout_guard_usage_errors_and_runtime_errors(self) -> None:
        fixture = self._write_fixture()
        sync = _run_py(
            CLI_PATH, 'sync-plan', '--root', str(self.project), '--plan-dir', 'plans/active/261207-1315-clean-prs',
            '--fixture-prs', str(fixture), '--json', check=True,
        )
        pdir = json.loads(sync.stdout)['plan_dir']

        unknown_pr = _run_py(
            CLI_PATH, 'record', '--root', str(self.project), '--plan-dir', pdir, '--pr', '999',
            '--verdict', 'APPROVED_CLEAN', '--json',
        )
        self.assertEqual(unknown_pr.returncode, 1)
        self.assertFalse(json.loads(unknown_pr.stdout)['ok'])

        bad_findings_conflict = _run_py(
            CLI_PATH, 'record', '--root', str(self.project), '--plan-dir', pdir, '--pr', '241',
            '--verdict', 'APPROVED_CLEAN', '--findings-json', '[]', '--findings-file', str(fixture), '--json',
        )
        self.assertEqual(bad_findings_conflict.returncode, 2)

        for bad_args in (
            ('discover', '--root', str(self.project), '--range', '250..240', '--fixture-prs', str(fixture)),
            ('discover', '--root', str(self.project), '--range', '0..5', '--fixture-prs', str(fixture)),
            ('discover', '--root', str(self.project), '--range', 'invalid', '--fixture-prs', str(fixture)),
            ('discover', '--root', str(self.project), '--open-only', '--range', '1..5', '--fixture-prs', str(fixture)),
            ('discover', '--root', str(self.project), '--open-only', '--pr', '241', '--fixture-prs', str(fixture)),
            ('record', '--root', str(self.project), '--plan-dir', pdir, '--pr', '240', '--verdict', 'REMEDIATED_VIA_PR', '--remediation-pr', '0'),
        ):
            res = _run_py(CLI_PATH, *bad_args)
            self.assertEqual(res.returncode, 2, f'Expected exit 2 for {bad_args}, got {res.returncode}')

        # End-to-end OPEN PR APPROVED_CLEAN across sync-plan re-run must stay OPEN_* and remain queued in execute
        open_only_fx = self.base / 'open_only.json'
        open_only_fx.write_text(json.dumps([
            {'number': 310, 'title': 'feat: clean open pr', 'url': 'https://example/310', 'state': 'OPEN',
             'isDraft': False, 'headRefName': 'feat/clean310', 'headRefOid': '7' * 40,
             'baseRefName': 'main', 'baseRefOid': '0' * 40, 'mergeCommit': None,
             'mergeable': 'MERGEABLE', 'mergeStateStatus': 'CLEAN', 'reviewDecision': 'APPROVED',
             'statusCheckRollup': [{'status': 'COMPLETED', 'conclusion': 'SUCCESS'}], 'files': []},
        ]), encoding='utf-8')
        s1 = _run_py(CLI_PATH, 'sync-plan', '--root', str(self.project), '--plan-dir', 'plans/active/261207-1320-clean-prs',
                     '--fixture-prs', str(open_only_fx), '--json', check=True)
        p310 = json.loads(s1.stdout)['plan_dir']
        _run_py(CLI_PATH, 'record', '--root', str(self.project), '--plan-dir', p310, '--pr', '310',
                '--verdict', 'APPROVED_CLEAN', '--json', check=True)
        s2 = _run_py(CLI_PATH, 'sync-plan', '--root', str(self.project), '--plan-dir', p310,
                     '--fixture-prs', str(open_only_fx), '--json', check=True)
        s2_json = json.loads(s2.stdout)
        self.assertEqual(s2_json['status'], 'code_complete')
        self.assertEqual(s2_json['prs']['310']['disposition'], 'OPEN_READY_FOR_AUDIT')
        self.assertEqual(s2_json['prs']['310']['verdict'], 'APPROVED_CLEAN')
        q_exec = _run_py(CLI_PATH, 'next', '--root', str(self.project), '--plan-dir', p310, '--phase', 'execute', '--json', check=True)
        self.assertEqual([i['number'] for i in json.loads(q_exec.stdout)['items']], [310])

        # Transitioning PR #310 OPEN -> CLOSED at identical head_sha must re-include and reset verdict to PENDING
        closed_fx = self.base / 'closed_310.json'
        closed_fx.write_text(json.dumps([
            {'number': 310, 'title': 'feat: clean open pr', 'url': 'https://example/310', 'state': 'CLOSED',
             'isDraft': False, 'headRefName': 'feat/clean310', 'headRefOid': '7' * 40,
             'baseRefName': 'main', 'baseRefOid': '0' * 40, 'mergeCommit': None,
             'mergeable': 'UNKNOWN', 'mergeStateStatus': 'UNKNOWN', 'reviewDecision': '',
             'statusCheckRollup': [], 'files': []},
        ]), encoding='utf-8')
        s3 = _run_py(CLI_PATH, 'sync-plan', '--root', str(self.project), '--plan-dir', p310,
                     '--fixture-prs', str(closed_fx), '--json', check=True)
        s3_json = json.loads(s3.stdout)
        self.assertEqual(s3_json['status'], 'in_progress')
        self.assertEqual(s3_json['prs']['310']['state'], 'CLOSED')
        self.assertEqual(s3_json['prs']['310']['disposition'], 'CLOSED_UNMERGED_AUDIT')
        self.assertEqual(s3_json['prs']['310']['verdict'], 'PENDING')

        custody = self.project / 'scripts/delivery/worktree-custody.mjs'
        custody.parent.mkdir(parents=True)
        custody.write_text('// custody guard\n', encoding='utf-8')

        blocked = _run_py(
            CLI_PATH, 'sync-plan', '--root', str(self.project), '--fixture-prs', str(fixture), '--json'
        )
        self.assertEqual(blocked.returncode, 2)
        self.assertIn('PRIMARY_CHECKOUT_READ_ONLY', json.loads(blocked.stdout)['error'])

        blocked_rec = _run_py(
            CLI_PATH, 'record', '--root', str(self.project), '--plan-dir', pdir, '--pr', '241',
            '--verdict', 'APPROVED_CLEAN', '--json',
        )
        self.assertEqual(blocked_rec.returncode, 2)
        self.assertIn('PRIMARY_CHECKOUT_READ_ONLY', json.loads(blocked_rec.stdout)['error'])

        allowed = _run_py(
            CLI_PATH, 'sync-plan', '--root', str(self.project), '--allow-primary-checkout',
            '--plan-dir', pdir, '--fixture-prs', str(fixture), '--json', check=True,
        )
        self.assertFalse(json.loads(allowed.stdout)['dry_run'])

    def test_installer_apply_self_check_drift_detection_permissions_and_symlink_traversal_refusal(self) -> None:
        pre_check = _run_py(INSTALLER_PATH, '--project', str(self.project), '--check', '--json')
        self.assertEqual(pre_check.returncode, 1)

        applied = _run_py(INSTALLER_PATH, '--project', str(self.project), '--apply', '--json', check=True)
        applied_json = json.loads(applied.stdout)
        self.assertEqual(applied_json['status'], 'installed')
        self.assertEqual(applied_json['installed_files'], 8)

        dest = self.project / '.agents/skills/clean-prs'
        self.assertTrue((dest / 'SKILL.md').is_file())
        self.assertTrue((dest / 'agents/openai.yaml').is_file())
        self.assertTrue((dest / 'references/plan-and-register-schema.md').is_file())
        self.assertFalse(list((dest / 'scripts').glob('test-*.py')))
        self.assertEqual([p.name for p in (self.project / '.agents').iterdir()], ['skills'])

        for exec_rel in ('scripts/clean_prs.py', 'scripts/install_skill.py'):
            self.assertEqual((dest / exec_rel).stat().st_mode & 0o777, 0o755)
            self.assertTrue(os.access(dest / exec_rel, os.X_OK))
        for non_exec_rel in (
            'SKILL.md',
            'agents/openai.yaml',
            'references/plan-and-register-schema.md',
            'scripts/baseline_scanner.py',
            'scripts/gh_inventory.py',
            'scripts/plan_writer.py',
        ):
            self.assertEqual((dest / non_exec_rel).stat().st_mode & 0o777, 0o644)

        chk_from_source = _run_py(INSTALLER_PATH, '--project', str(self.project), '--check', '--json', check=True)
        self.assertEqual(json.loads(chk_from_source.stdout)['status'], 'verified')

        installed_installer = dest / 'scripts/install_skill.py'
        chk_from_installed = _run_py(
            installed_installer, '--project', str(self.project), '--check', '--json', check=True
        )
        self.assertEqual(json.loads(chk_from_installed.stdout)['status'], 'verified')

        original_skill_md = (dest / 'SKILL.md').read_text(encoding='utf-8')
        self.assertTrue(original_skill_md.startswith('---\nname: clean-prs\n'))
        (dest / 'SKILL.md').write_text(original_skill_md + '\n<!-- drifted -->\n', encoding='utf-8')

        drifted_from_source = _run_py(INSTALLER_PATH, '--project', str(self.project), '--check', '--json')
        self.assertEqual(drifted_from_source.returncode, 1)
        self.assertIn('SKILL.md', json.loads(drifted_from_source.stdout)['mismatched'])

        drifted_from_installed = _run_py(installed_installer, '--project', str(self.project), '--check', '--json')
        self.assertEqual(drifted_from_installed.returncode, 1)
        self.assertIn('SKILL.md', json.loads(drifted_from_installed.stdout)['mismatched'])

        (dest / 'SKILL.md').write_text(original_skill_md, encoding='utf-8')
        self.assertEqual(
            _run_py(installed_installer, '--project', str(self.project), '--check', '--json').returncode, 0
        )

        original_installer_text = installed_installer.read_text(encoding='utf-8')
        installed_installer.write_text(original_installer_text + '# tampered\n', encoding='utf-8')
        tampered_self = _run_py(installed_installer, '--project', str(self.project), '--check', '--json')
        self.assertEqual(tampered_self.returncode, 1)
        self.assertIn('scripts/install_skill.py', json.loads(tampered_self.stdout)['mismatched'])
        installed_installer.write_text(original_installer_text, encoding='utf-8')
        installed_installer.chmod(0o755)

        (dest / 'scripts/clean_prs.py').chmod(0o644)
        mode_drift = _run_py(installed_installer, '--project', str(self.project), '--check', '--json')
        self.assertEqual(mode_drift.returncode, 1)
        (dest / 'scripts/clean_prs.py').chmod(0o755)

        extra = dest / 'unexpected.txt'
        extra.write_text('extra\n', encoding='utf-8')
        extra_drift = _run_py(installed_installer, '--project', str(self.project), '--check', '--json')
        self.assertEqual(extra_drift.returncode, 1)
        extra.unlink()

        sym_inside = dest / 'sym-link.md'
        sym_inside.symlink_to(dest / 'SKILL.md')
        self.assertEqual(
            _run_py(installed_installer, '--project', str(self.project), '--check', '--json').returncode, 1
        )
        sym_inside.unlink()

        sym_proj = self.base / 'sym-project'
        sym_proj.symlink_to(self.project)
        for flag in ('--apply', '--check'):
            self.assertEqual(_run_py(INSTALLER_PATH, '--project', str(sym_proj), flag, '--json').returncode, 1)

        traversal_proj = f'{self.project}/../project'
        for flag in ('--apply', '--check'):
            self.assertEqual(_run_py(INSTALLER_PATH, '--project', traversal_proj, flag, '--json').returncode, 1)

        reapplied = _run_py(INSTALLER_PATH, '--project', str(self.project), '--apply', '--json', check=True)
        self.assertEqual(json.loads(reapplied.stdout)['status'], 'installed')
        self.assertEqual(_run_py(installed_installer, '--project', str(self.project), '--apply', '--json').returncode, 1)

    def test_skill_contract_tokens_schema_coverage_and_custom_source_filters(self) -> None:
        import contextlib
        import io
        sys.path.insert(0, str(HERE))
        import clean_prs  # noqa: E402
        import plan_writer  # noqa: E402

        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(clean_prs.main(['--help']), 0)

        skill_md = (SKILL_ROOT / 'SKILL.md').read_text(encoding='utf-8')
        self.assertLess(len(skill_md.splitlines()), 230)
        self.assertIn('description: "Use when ', skill_md)
        for token in (
            'sync-plan', 'min-delivery', '--audit-only', '--plan-only',
            '--no-merge', '--local-only', 'unverified_zero_runs',
            'references/plan-and-register-schema.md', 'Selected answers',
        ):
            self.assertIn(token, skill_md)
        self.assertTrue((SKILL_ROOT / 'references/plan-and-register-schema.md').is_file())

        schema_md = (SKILL_ROOT / 'references/plan-and-register-schema.md').read_text(encoding='utf-8')
        for verdict in plan_writer.VALID_VERDICTS:
            self.assertIn(verdict, schema_md)
        for disp in (
            'ALREADY_CERTIFIED_SAME_SHA', 'OPEN_DRAFT', 'OPEN_BLOCKED_OR_CONFLICT',
            'OPEN_READY_FOR_AUDIT', 'MERGED_NEEDS_POSTMERGE_AUDIT', 'CLOSED_UNMERGED_AUDIT',
        ):
            self.assertIn(disp, schema_md)

        forbidden_prefix = '/' + 'Users/'
        for path in SKILL_ROOT.rglob('*'):
            if path.is_file():
                self.assertNotIn(forbidden_prefix, path.read_text(encoding='utf-8'))

        custom_src = self.base / 'custom-src'
        (custom_src / 'scripts' / '__pycache__').mkdir(parents=True)
        (custom_src / 'SKILL.md').write_text('---\nname: clean-prs\n---\n', encoding='utf-8')
        (custom_src / 'scripts/clean_prs.py').write_text('#!/usr/bin/env python3\n', encoding='utf-8')
        (custom_src / 'scripts/test-ignored.py').write_text('x = 1\n', encoding='utf-8')
        (custom_src / 'scripts/__pycache__/x.pyc').write_bytes(b'\x00')
        (custom_src / '.DS_Store').write_bytes(b'ds')

        custom_proj = self.base / 'custom-proj'
        custom_proj.mkdir()
        app = _run_py(INSTALLER_PATH, '--project', str(custom_proj), '--source', str(custom_src), '--apply', '--json', check=True)
        self.assertEqual(json.loads(app.stdout)['installed_files'], 2)
        chk = _run_py(INSTALLER_PATH, '--project', str(custom_proj), '--source', str(custom_src), '--check', '--json', check=True)
        self.assertEqual(json.loads(chk.stdout)['status'], 'verified')

        (custom_src / 'bad-sym').symlink_to(custom_src / 'SKILL.md')
        self.assertEqual(
            _run_py(INSTALLER_PATH, '--project', str(custom_proj), '--source', str(custom_src), '--apply', '--json').returncode,
            1,
        )


if __name__ == '__main__':
    unittest.main()
