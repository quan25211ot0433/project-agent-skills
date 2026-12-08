#!/usr/bin/env python3
"""Unit tests for portable ship-and-clean skill contract and atomic install_skill verification."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
INSTALLER_PATH = HERE / 'install_skill.py'
_USERS_PREFIX = '/' + 'Users/'
_HOME_PREFIX = '/' + 'home/'


def _run_py(script: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, '-B', str(script), *args],
        capture_output=True,
        text=True,
        check=check,
    )


class ShipAndCleanSkillAndInstallTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.project = self.base / 'project'
        self.project.mkdir()

    def test_installer_apply_self_check_drift_permissions_and_symlink_traversal_refusal(self) -> None:
        self.assertTrue(INSTALLER_PATH.is_file(), f'Missing installer: {INSTALLER_PATH}')
        pre_check = _run_py(INSTALLER_PATH, '--project', str(self.project), '--check', '--json')
        self.assertEqual(pre_check.returncode, 1)

        applied = _run_py(INSTALLER_PATH, '--project', str(self.project), '--apply', '--json', check=True)
        applied_json = json.loads(applied.stdout)
        self.assertEqual(applied_json['status'], 'installed')
        self.assertEqual(applied_json['installed_files'], 3)

        dest = self.project / '.agents/skills/ship-and-clean'
        self.assertTrue((dest / 'SKILL.md').is_file())
        self.assertTrue((dest / 'agents/openai.yaml').is_file())
        self.assertTrue((dest / 'scripts/install_skill.py').is_file())
        self.assertFalse(list((dest / 'scripts').glob('test-*.py')))
        self.assertEqual([p.name for p in (self.project / '.agents').iterdir()], ['skills'])

        self.assertEqual((dest / 'scripts/install_skill.py').stat().st_mode & 0o777, 0o755)
        self.assertTrue(os.access(dest / 'scripts/install_skill.py', os.X_OK))
        for non_exec_rel in ('SKILL.md', 'agents/openai.yaml'):
            self.assertEqual((dest / non_exec_rel).stat().st_mode & 0o777, 0o644)

        chk_from_source = _run_py(INSTALLER_PATH, '--project', str(self.project), '--check', '--json', check=True)
        self.assertEqual(json.loads(chk_from_source.stdout)['status'], 'verified')

        installed_installer = dest / 'scripts/install_skill.py'
        chk_from_installed = _run_py(
            installed_installer, '--project', str(self.project), '--check', '--json', check=True
        )
        self.assertEqual(json.loads(chk_from_installed.stdout)['status'], 'verified')

        original_skill_md = (dest / 'SKILL.md').read_text(encoding='utf-8')
        (dest / 'SKILL.md').write_text(original_skill_md + '\n<!-- drifted -->\n', encoding='utf-8')
        for runner in (INSTALLER_PATH, installed_installer):
            drifted = _run_py(runner, '--project', str(self.project), '--check', '--json')
            self.assertEqual(drifted.returncode, 1)
            self.assertIn('SKILL.md', json.loads(drifted.stdout)['mismatched'])
        (dest / 'SKILL.md').write_text(original_skill_md, encoding='utf-8')

        original_installer_text = installed_installer.read_text(encoding='utf-8')
        installed_installer.write_text(original_installer_text + '# tampered\n', encoding='utf-8')
        tampered = _run_py(installed_installer, '--project', str(self.project), '--check', '--json')
        self.assertEqual(tampered.returncode, 1)
        self.assertIn('scripts/install_skill.py', json.loads(tampered.stdout)['mismatched'])
        installed_installer.write_text(original_installer_text, encoding='utf-8')
        installed_installer.chmod(0o755)

        installed_installer.chmod(0o644)
        self.assertEqual(_run_py(installed_installer, '--project', str(self.project), '--check', '--json').returncode, 1)
        installed_installer.chmod(0o755)

        extra = dest / 'unexpected.txt'
        extra.write_text('extra\n', encoding='utf-8')
        self.assertEqual(_run_py(installed_installer, '--project', str(self.project), '--check', '--json').returncode, 1)
        extra.unlink()

        sym_inside = dest / 'sym-link.md'
        sym_inside.symlink_to(dest / 'SKILL.md')
        self.assertEqual(_run_py(installed_installer, '--project', str(self.project), '--check', '--json').returncode, 1)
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

    def test_skill_budget_contract_tokens_openai_yaml_and_portable_fallback(self) -> None:
        skill_path = SKILL_ROOT / 'SKILL.md'
        self.assertTrue(skill_path.is_file(), 'Missing skills/ship-and-clean/SKILL.md')
        skill_md = skill_path.read_text(encoding='utf-8')
        self.assertLess(len(skill_md.split('\n')), 120, 'ship-and-clean SKILL.md must stay under 120 lines')
        self.assertRegex(skill_md, r'(?m)^name:\s*ship-and-clean\s*$')
        self.assertRegex(skill_md, r'(?m)^user-invocable:\s*true\s*$')
        desc_match = re.search(r'(?m)^description:\s*(["\']?)(Use when .+?)\1\s*$', skill_md)
        self.assertIsNotNone(desc_match, 'ship-and-clean description must start with "Use when "')
        self.assertLessEqual(len(desc_match.group(2)), 300)

        for token in (
            'Mode A',
            'Mode B',
            'one-gate',
            'ship-to-main',
            'pnpm delivery:autopilot',
            'close-merged-plan.mjs',
            'HARD GATE',
            'Selected Answers',
            'git worktree list',
            'origin/<headRefName>',
        ):
            self.assertIn(token, skill_md, f'ship-and-clean missing token: {token}')

        yaml_text = (SKILL_ROOT / 'agents/openai.yaml').read_text(encoding='utf-8')
        self.assertRegex(
            yaml_text,
            r'(?m)^interface:\n  display_name: ".+"\n  short_description: ".+"\n  default_prompt: ".*\$',
        )
        self.assertIn('$ship-and-clean', yaml_text)
        self.assertRegex(yaml_text, r'(?m)^policy:\n  allow_implicit_invocation: false\s*$')

        for path in SKILL_ROOT.rglob('*'):
            if path.is_file() and '__pycache__' not in path.parts:
                text = path.read_text(encoding='utf-8')
                self.assertNotIn(_USERS_PREFIX, text, f'{path} contains workstation user path')
                self.assertNotIn(_HOME_PREFIX, text, f'{path} contains workstation home path')


if __name__ == '__main__':
    unittest.main()
