#!/usr/bin/env python3
"""Unit tests for portable audit-plan skill contract and atomic install_skill verification."""
from __future__ import annotations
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


class AuditPlanSkillAndInstallTests(unittest.TestCase):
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
        self.assertEqual(applied_json['installed_files'], 5)

        dest = self.project / '.agents/skills/audit-plan'
        for rel in (
            'SKILL.md',
            'agents/openai.yaml',
            'references/workflow-audit-lenses.md',
            'scripts/audit_plan.py',
            'scripts/install_skill.py',
        ):
            self.assertTrue((dest / rel).is_file(), f'Missing installed file: {rel}')
        self.assertFalse(list((dest / 'scripts').glob('test-*.py')))
        self.assertEqual([p.name for p in (self.project / '.agents').iterdir()], ['skills'])

        for exec_rel in ('scripts/audit_plan.py', 'scripts/install_skill.py'):
            self.assertEqual((dest / exec_rel).stat().st_mode & 0o777, 0o755)
            self.assertTrue(os.access(dest / exec_rel, os.X_OK))
        for non_exec_rel in ('SKILL.md', 'agents/openai.yaml', 'references/workflow-audit-lenses.md'):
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

        (dest / 'scripts/audit_plan.py').chmod(0o644)
        self.assertEqual(_run_py(installed_installer, '--project', str(self.project), '--check', '--json').returncode, 1)
        (dest / 'scripts/audit_plan.py').chmod(0o755)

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

    def test_skill_budget_frontmatter_links_openai_yaml_and_home_path_hygiene(self) -> None:
        skill_path = SKILL_ROOT / 'SKILL.md'
        self.assertTrue(skill_path.is_file(), 'Missing skills/audit-plan/SKILL.md')
        skill_md = skill_path.read_text(encoding='utf-8')
        self.assertLessEqual(len(skill_md.rstrip('\n').split('\n')), 130)

        fm_match = re.match(r'\A---\n(.*?)\n---\n', skill_md, re.DOTALL)
        self.assertIsNotNone(fm_match, 'SKILL.md missing YAML frontmatter')
        self.assertLessEqual(len(fm_match.group(0)), 300, 'YAML frontmatter block must stay <= 300 chars')
        fm = fm_match.group(1)
        self.assertRegex(fm, r'(?m)^name:\s*audit-plan\s*$')
        self.assertRegex(fm, r'(?m)^user-invocable:\s*true\s*$')
        desc_match = re.search(r'(?m)^description:\s*(["\']?)(Use when .+?)\1\s*$', fm)
        self.assertIsNotNone(desc_match, 'description must start with "Use when "')

        for token in (
            'audit_plan.py inspect',
            'audit_plan.py stamp',
            'references/workflow-audit-lenses.md',
            'Model: "inherit"',
            '--dry-run',
            '--auto-deliver',
            'auto-deliver-plan',
            'Selected Answers',
            'PRIMARY_CHECKOUT_READ_ONLY',
            'Rationalization Prevention',
            'Red Flags',
        ):
            self.assertIn(token, skill_md, f'SKILL.md missing token: {token}')

        for doc in (skill_path, SKILL_ROOT / 'references/workflow-audit-lenses.md'):
            self.assertTrue(doc.is_file(), f'Missing doc: {doc}')
            prose = re.sub(r'`[^`\n]+`', '', re.sub(r'```[\s\S]*?```', '', doc.read_text(encoding='utf-8')))
            for target in re.findall(r'\[[^\]]+\]\(([^)]+)\)', prose):
                if '://' in target or target.startswith('#'):
                    continue
                resolved = doc.parent / target.split('#', 1)[0]
                self.assertTrue(resolved.is_file(), f'{doc}: broken relative link {target}')

        yaml_text = (SKILL_ROOT / 'agents/openai.yaml').read_text(encoding='utf-8')
        self.assertIn('$audit-plan', yaml_text)
        self.assertRegex(yaml_text, r'(?m)^policy:\n  allow_implicit_invocation: true\s*$')

        for py_rel, limit in (('scripts/audit_plan.py', 200), ('scripts/install_skill.py', 200)):
            py_lines = (SKILL_ROOT / py_rel).read_text(encoding='utf-8').rstrip('\n').split('\n')
            self.assertLessEqual(len(py_lines), limit, f'{py_rel} exceeds {limit} lines')

        for path in SKILL_ROOT.rglob('*'):
            if path.is_file() and '__pycache__' not in path.parts:
                text = path.read_text(encoding='utf-8')
                self.assertNotIn(_USERS_PREFIX, text, f'{path} contains workstation user path')
                self.assertNotIn(_HOME_PREFIX, text, f'{path} contains workstation home path')


if __name__ == '__main__':
    unittest.main()
