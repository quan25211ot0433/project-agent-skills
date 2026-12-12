#!/usr/bin/env python3
"""Unit tests for portable auto-deliver-plan skill contract and atomic install_skill verification."""
from __future__ import annotations
import json, os, re, subprocess, sys, tempfile, unittest
from pathlib import Path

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


class AutoDeliverPlanSkillAndInstallTests(unittest.TestCase):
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
        self.assertEqual(applied_json['installed_files'], 4)

        dest = self.project / '.agents/skills/auto-deliver-plan'
        for rel in ('SKILL.md', 'agents/openai.yaml', 'scripts/plan_queue.py', 'scripts/install_skill.py'):
            self.assertTrue((dest / rel).is_file(), f'Missing installed file: {rel}')
        self.assertFalse(list((dest / 'scripts').glob('test-*.py')))
        self.assertEqual([p.name for p in (self.project / '.agents').iterdir()], ['skills'])

        for exec_rel in ('scripts/plan_queue.py', 'scripts/install_skill.py'):
            self.assertEqual((dest / exec_rel).stat().st_mode & 0o777, 0o755)
            self.assertTrue(os.access(dest / exec_rel, os.X_OK))
        for non_exec_rel in ('SKILL.md', 'agents/openai.yaml'):
            self.assertEqual((dest / non_exec_rel).stat().st_mode & 0o777, 0o644)

        chk_from_source = _run_py(INSTALLER_PATH, '--project', str(self.project), '--check', '--json', check=True)
        self.assertEqual(json.loads(chk_from_source.stdout)['status'], 'verified')

        installed_installer = dest / 'scripts/install_skill.py'
        chk_from_installed = _run_py(installed_installer, '--project', str(self.project), '--check', '--json', check=True)
        self.assertEqual(json.loads(chk_from_installed.stdout)['status'], 'verified')

        for drift_rel in ('SKILL.md', 'scripts/plan_queue.py'):
            target = dest / drift_rel
            orig = target.read_text(encoding='utf-8')
            target.write_text(orig + '\n# drifted\n', encoding='utf-8')
            for runner in (INSTALLER_PATH, installed_installer):
                drifted = _run_py(runner, '--project', str(self.project), '--check', '--json')
                self.assertEqual(drifted.returncode, 1)
                self.assertIn(drift_rel, json.loads(drifted.stdout)['mismatched'])
            target.write_text(orig, encoding='utf-8')

        orig_inst = installed_installer.read_text(encoding='utf-8')
        installed_installer.write_text(orig_inst + '# tampered\n', encoding='utf-8')
        tampered = _run_py(installed_installer, '--project', str(self.project), '--check', '--json')
        self.assertEqual(tampered.returncode, 1)
        self.assertIn('scripts/install_skill.py', json.loads(tampered.stdout)['mismatched'])
        installed_installer.write_text(orig_inst, encoding='utf-8')
        installed_installer.chmod(0o755)

        (dest / 'scripts/plan_queue.py').chmod(0o644)
        self.assertEqual(_run_py(installed_installer, '--project', str(self.project), '--check', '--json').returncode, 1)
        (dest / 'scripts/plan_queue.py').chmod(0o755)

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

    def test_skill_budget_frontmatter_tokens_openai_yaml_and_portability(self) -> None:
        skill_path = SKILL_ROOT / 'SKILL.md'
        self.assertTrue(skill_path.is_file(), 'Missing skills/auto-deliver-plan/SKILL.md')
        skill_md = skill_path.read_text(encoding='utf-8')
        self.assertLessEqual(len(skill_md.splitlines()), 130, 'auto-deliver-plan SKILL.md must stay <= 130 lines')
        fm_match = re.match(r'\A(---\n(.*?)\n---\n)', skill_md, re.DOTALL)
        self.assertIsNotNone(fm_match, 'SKILL.md missing YAML frontmatter')
        self.assertLessEqual(len(fm_match.group(1)), 300, 'YAML frontmatter block must stay <= 300 chars')
        self.assertRegex(fm_match.group(2), r'(?m)^name:\s*auto-deliver-plan\s*$')
        self.assertRegex(fm_match.group(2), r'(?m)^user-invocable:\s*true\s*$')
        desc_match = re.search(r'(?m)^description:\s*(["\']?)(Use when .+?)\1\s*$', fm_match.group(2))
        self.assertIsNotNone(desc_match, 'description must start with "Use when "')

        for token in (
            'git rev-parse --show-toplevel', 'AGENTS.md', 'docs/min-delivery.md', 'plan_queue.py',
            'audit-plan', '--skip-audit-check', 'ship-and-clean', 'pr-only', 'local-only',
            'pnpm delivery:autopilot', 'clean-prs', 'sync-plan', 'unverified_zero_runs',
            'Model: "inherit"', '### Selected Answers', 'Rationalization Prevention', 'Red Flags — STOP',
        ):
            self.assertIn(token, skill_md, f'auto-deliver-plan missing token: {token}')

        yaml_text = (SKILL_ROOT / 'agents/openai.yaml').read_text(encoding='utf-8')
        self.assertRegex(yaml_text, r'(?m)^interface:\n  display_name: ".+"\n  short_description: ".+"\n  default_prompt: ".*\$')
        self.assertIn('$auto-deliver-plan', yaml_text)
        self.assertRegex(yaml_text, r'(?m)^policy:\n  allow_implicit_invocation: false\s*$')

        for path in SKILL_ROOT.rglob('*'):
            if path.is_file() and '__pycache__' not in path.parts:
                text = path.read_text(encoding='utf-8')
                self.assertNotIn(_USERS_PREFIX, text, f'{path} contains workstation user path')
                self.assertNotIn(_HOME_PREFIX, text, f'{path} contains workstation home path')
                if path.suffix == '.py':
                    self.assertLessEqual(len(text.splitlines()), 200, f'{path.name} exceeds 200 lines')


if __name__ == '__main__':
    unittest.main()
