#!/usr/bin/env python3
"""Isolated unittest suite for deterministic user-global skill installer (scripts/global-skills.py)."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SCRIPT = HERE / 'global-skills.py'
ALL_SKILLS = (
    'min-delivery',
    'next-step',
    'ship-to-main',
    'clean-worktree',
    'plans-linear-sync',
    'clean-prs',
    'one-gate',
    'ship-and-clean',
    'audit-plan',
    'auto-deliver-plan',
)
RECEIPT_REL = '.codex/skills/.project-agent-skills-global.json'


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        ['git', '-C', str(repo), *args],
        stderr=subprocess.DEVNULL,
    ).decode('utf-8').strip()


def snapshot_tree(root: Path) -> dict[str, tuple]:
    if not os.path.lexists(root):
        return {}
    entries: dict[str, tuple] = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        folder = Path(dirpath)
        dirnames.sort()
        filenames.sort()
        for name in (*dirnames, *filenames):
            child = folder / name
            rel = child.relative_to(root).as_posix()
            st = child.lstat()
            if child.is_symlink():
                entries[rel] = ('symlink', os.readlink(child))
            elif child.is_dir():
                entries[rel] = ('dir',)
            else:
                entries[rel] = (
                    'file',
                    hashlib.sha256(child.read_bytes()).hexdigest(),
                    st.st_mode & 0o777,
                )
    return entries


class GlobalSkillsTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.home = self.base / 'home'
        self.home.mkdir()
        self.source = self.base / 'source'
        self._init_source_repo(self.source)

    def _init_source_repo(self, repo: Path) -> None:
        repo.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / 'project-skills-source.json', repo / 'project-skills-source.json')
        for skill in ALL_SKILLS:
            src_skill = ROOT / 'skills' / skill
            dst_skill = repo / 'skills' / skill
            shutil.copytree(
                src_skill,
                dst_skill,
                ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.DS_Store'),
            )
        git(repo, 'init', '-q')
        git(repo, 'config', 'user.email', 'fixture@example.invalid')
        git(repo, 'config', 'user.name', 'Fixture')
        git(repo, 'add', '-f', '.')
        git(repo, 'commit', '-qm', 'Initial clean 8-skill fixture')
        self.revision = git(repo, 'rev-parse', 'HEAD')

    def _seed_unmanaged_user_skills(self) -> None:
        codex_sys = self.home / '.codex/skills/.system'
        codex_sys.mkdir(parents=True, exist_ok=True)
        (codex_sys / 'marker.txt').write_text('system-skill\n', encoding='utf-8')
        codex_user = self.home / '.codex/skills/map-inailso-booking-workflow'
        codex_user.mkdir(parents=True, exist_ok=True)
        (codex_user / 'SKILL.md').write_text('---\nname: map-inailso-booking-workflow\n---\n', encoding='utf-8')

        gemini_skills = self.home / '.gemini/config/skills'
        for foreign in ('modern-engineer-print', 'reverse-engineer-anything'):
            fdir = gemini_skills / foreign
            fdir.mkdir(parents=True, exist_ok=True)
            (fdir / 'SKILL.md').write_text(f'---\nname: {foreign}\n---\n', encoding='utf-8')

    def run_cli(self, *args: str, expect_ok: bool = True) -> subprocess.CompletedProcess[str]:
        self.assertTrue(SCRIPT.is_file(), f'Missing installer script: {SCRIPT}')
        proc = subprocess.run(
            [sys.executable, '-B', str(SCRIPT), *args],
            cwd=self.base,
            capture_output=True,
            text=True,
        )
        if expect_ok:
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        else:
            self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc

    def test_script_executable_budget_and_no_bytecode(self) -> None:
        self.assertTrue(SCRIPT.is_file(), f'Missing {SCRIPT}')
        self.assertTrue(os.access(SCRIPT, os.X_OK), 'global-skills.py must be executable (0755)')
        self.assertEqual(SCRIPT.stat().st_mode & 0o777, 0o755)
        lines = SCRIPT.read_text(encoding='utf-8').splitlines()
        self.assertEqual(lines[0], '#!/usr/bin/env python3')
        self.assertLessEqual(len(lines), 200, f'global-skills.py exceeds 200-line budget ({len(lines)})')

    def test_install_idempotent_repeat_and_offline_check_after_source_deleted(self) -> None:
        self._seed_unmanaged_user_skills()
        res1 = json.loads(self.run_cli('install', '--from', str(self.source), '--home', str(self.home)).stdout)
        self.assertEqual(res1['status'], 'installed')
        self.assertTrue(res1['changed'])
        self.assertEqual(res1['source_revision'], self.revision)

        receipt_path = self.home / RECEIPT_REL
        self.assertTrue(receipt_path.is_file())
        self.assertEqual(receipt_path.stat().st_mode & 0o777, 0o600)
        receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
        self.assertEqual(receipt['schema_version'], 1)
        self.assertEqual(receipt['mode'], 'global')
        self.assertEqual(receipt['source_revision'], self.revision)
        self.assertEqual(receipt['skills'], list(ALL_SKILLS))

        for skill in ALL_SKILLS:
            codex_dir = self.home / '.codex/skills' / skill
            gemini_link = self.home / '.gemini/config/skills' / skill
            self.assertTrue(codex_dir.is_dir() and not codex_dir.is_symlink())
            self.assertTrue((codex_dir / 'SKILL.md').is_file())
            self.assertTrue(gemini_link.is_symlink())
            self.assertEqual(gemini_link.resolve(strict=True), codex_dir.resolve(strict=True))

        exec_script = self.home / '.codex/skills/ship-and-clean/scripts/install_skill.py'
        self.assertEqual(exec_script.stat().st_mode & 0o777, 0o755)
        regular_doc = self.home / '.codex/skills/ship-and-clean/SKILL.md'
        self.assertEqual(regular_doc.stat().st_mode & 0o777, 0o644)

        before_repeat = snapshot_tree(self.home)
        res2 = json.loads(self.run_cli('install', '--from', str(self.source), '--home', str(self.home)).stdout)
        self.assertEqual(res2['status'], 'installed')
        self.assertFalse(res2['changed'])
        self.assertEqual(snapshot_tree(self.home), before_repeat)

        # Delete source completely to prove check is 100% offline and read-only.
        shutil.rmtree(self.source)
        before_check = snapshot_tree(self.home)
        chk = json.loads(self.run_cli('check', '--home', str(self.home)).stdout)
        self.assertEqual(chk['status'], 'verified')
        self.assertEqual(chk['source_revision'], self.revision)
        self.assertEqual(snapshot_tree(self.home), before_check)

        # Unmanaged skills remain intact.
        self.assertEqual((self.home / '.codex/skills/.system/marker.txt').read_text(encoding='utf-8'), 'system-skill\n')
        self.assertTrue((self.home / '.codex/skills/map-inailso-booking-workflow/SKILL.md').is_file())
        self.assertTrue((self.home / '.gemini/config/skills/modern-engineer-print/SKILL.md').is_file())
        self.assertTrue((self.home / '.gemini/config/skills/reverse-engineer-anything/SKILL.md').is_file())

    def test_check_on_empty_home_creates_zero_files_or_directories(self) -> None:
        empty_home = self.base / 'empty-home'
        empty_home.mkdir()
        self.run_cli('check', '--home', str(empty_home), expect_ok=False)
        self.assertEqual(list(empty_home.iterdir()), [])

    def test_source_inside_home_workspace_is_allowed_while_discovery_dirs_are_refused(self) -> None:
        nested_workspace_source = self.home / 'dev/project-agent-skills'
        self._init_source_repo(nested_workspace_source)
        res = json.loads(self.run_cli('install', '--from', str(nested_workspace_source), '--home', str(self.home)).stdout)
        self.assertEqual(res['status'], 'installed')
        self.run_cli('check', '--home', str(self.home))

        for bad_rel in (
            '.agents/skills/src',
            '.codex/skills/src',
            '.gemini/skills/src',
            '.gemini/config/skills/src',
            '.agent/skills/src',
            '.claude/skills/src',
        ):
            bad_home = self.base / f'home-{bad_rel.replace("/", "_")}'
            bad_home.mkdir()
            bad_src = self.base / 'project' / bad_rel
            self._init_source_repo(bad_src)
            self.run_cli('install', '--from', str(bad_src), '--home', str(bad_home), expect_ok=False)
            self.assertEqual(snapshot_tree(bad_home), {})

    def test_update_advances_commit_adds_and_removes_files_and_preserves_unmanaged_skills(self) -> None:
        self._seed_unmanaged_user_skills()
        self.run_cli('install', '--from', str(self.source), '--home', str(self.home))

        added_ref = self.source / 'skills/ship-to-main/references/extra-note.md'
        added_ref.write_text('# Extra note\n', encoding='utf-8')
        git(self.source, 'add', '.')
        git(self.source, 'commit', '-qm', 'Add extra reference')
        rev2 = git(self.source, 'rev-parse', 'HEAD')

        # Re-running install on a different revision must refuse and point to update.
        self.run_cli('install', '--from', str(self.source), '--home', str(self.home), expect_ok=False)

        # Default update uses recorded local source.
        upd1 = json.loads(self.run_cli('update', '--home', str(self.home)).stdout)
        self.assertEqual(upd1['source_revision'], rev2)
        self.assertTrue(upd1['changed'])
        self.assertTrue((self.home / '.codex/skills/ship-to-main/references/extra-note.md').is_file())
        self.run_cli('check', '--home', str(self.home))

        # Remove the extra reference in rev3 and update via explicit --from clone.
        cloned_source = self.base / 'cloned-source'
        git(self.base, 'clone', '-q', str(self.source), str(cloned_source))
        git(cloned_source, 'config', 'user.email', 'fixture@example.invalid')
        git(cloned_source, 'config', 'user.name', 'Fixture')
        (cloned_source / 'skills/ship-to-main/references/extra-note.md').unlink()
        git(cloned_source, 'add', '-A')
        git(cloned_source, 'commit', '-qm', 'Remove extra reference')
        rev3 = git(cloned_source, 'rev-parse', 'HEAD')

        upd2 = json.loads(self.run_cli('update', '--from', str(cloned_source), '--home', str(self.home)).stdout)
        self.assertEqual(upd2['source_revision'], rev3)
        self.assertFalse((self.home / '.codex/skills/ship-to-main/references/extra-note.md').exists())
        self.run_cli('check', '--home', str(self.home))

        # Unmanaged user skills remain untouched.
        self.assertEqual((self.home / '.codex/skills/.system/marker.txt').read_text(encoding='utf-8'), 'system-skill\n')
        self.assertTrue((self.home / '.gemini/config/skills/modern-engineer-print/SKILL.md').is_file())

    def test_update_rolls_back_atomically_on_swap_failure(self) -> None:
        self.run_cli('install', '--from', str(self.source), '--home', str(self.home))
        before = snapshot_tree(self.home)

        (self.source / 'skills/one-gate/SKILL.md').write_text(
            (self.source / 'skills/one-gate/SKILL.md').read_text(encoding='utf-8') + '\n<!-- rev2 -->\n',
            encoding='utf-8',
        )
        git(self.source, 'add', '.')
        git(self.source, 'commit', '-qm', 'Update one-gate')

        spec = importlib.util.spec_from_file_location('global_skills_mod', SCRIPT)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        real_replace = os.replace
        calls = {'count': 0}

        def flaky_replace(src, dst):
            calls['count'] += 1
            # Fail midway through swapping the 8 skill bundles.
            if calls['count'] == 6:
                raise OSError('simulated mid-swap disk failure')
            return real_replace(src, dst)

        with mock.patch.object(mod.os, 'replace', side_effect=flaky_replace):
            rc = mod.main(['update', '--from', str(self.source), '--home', str(self.home)])
        self.assertNotEqual(rc, 0)
        self.assertEqual(snapshot_tree(self.home), before)
        self.run_cli('check', '--home', str(self.home))

    def test_check_and_update_refuse_modified_extra_missing_or_mode_drifted_files(self) -> None:
        self.run_cli('install', '--from', str(self.source), '--home', str(self.home))
        (self.source / 'skills/next-step/SKILL.md').write_text(
            (self.source / 'skills/next-step/SKILL.md').read_text(encoding='utf-8') + '\n<!-- next -->\n',
            encoding='utf-8',
        )
        git(self.source, 'add', '.')
        git(self.source, 'commit', '-qm', 'Advance source for update refusal checks')

        target_doc = self.home / '.codex/skills/min-delivery/SKILL.md'
        orig_bytes = target_doc.read_bytes()

        # 1. Modified file
        target_doc.write_bytes(orig_bytes + b'\ndrift\n')
        drifted_snap = snapshot_tree(self.home)
        self.run_cli('check', '--home', str(self.home), expect_ok=False)
        self.run_cli('update', '--from', str(self.source), '--home', str(self.home), expect_ok=False)
        self.assertEqual(snapshot_tree(self.home), drifted_snap)
        target_doc.write_bytes(orig_bytes)
        self.run_cli('check', '--home', str(self.home))

        # 2. Extra file inside managed skill
        extra = self.home / '.codex/skills/clean-prs/extra.txt'
        extra.write_text('extra\n', encoding='utf-8')
        self.run_cli('check', '--home', str(self.home), expect_ok=False)
        self.run_cli('update', '--from', str(self.source), '--home', str(self.home), expect_ok=False)
        extra.unlink()
        self.run_cli('check', '--home', str(self.home))

        # 3. Missing managed file
        target_doc.unlink()
        self.run_cli('check', '--home', str(self.home), expect_ok=False)
        self.run_cli('update', '--from', str(self.source), '--home', str(self.home), expect_ok=False)
        target_doc.write_bytes(orig_bytes)
        os.chmod(target_doc, 0o644)
        self.run_cli('check', '--home', str(self.home))

        # 4. Symlink inside managed skill
        inner_sym = self.home / '.codex/skills/one-gate/sym.md'
        inner_sym.symlink_to(target_doc)
        self.run_cli('check', '--home', str(self.home), expect_ok=False)
        self.run_cli('update', '--from', str(self.source), '--home', str(self.home), expect_ok=False)
        inner_sym.unlink()

        # 5. Executable mode drift & receipt mode drift
        exec_file = self.home / '.codex/skills/one-gate/scripts/install_skill.py'
        os.chmod(exec_file, 0o644)
        self.run_cli('check', '--home', str(self.home), expect_ok=False)
        os.chmod(exec_file, 0o755)
        receipt_path = self.home / RECEIPT_REL
        os.chmod(receipt_path, 0o644)
        self.run_cli('check', '--home', str(self.home), expect_ok=False)
        os.chmod(receipt_path, 0o600)
        self.run_cli('check', '--home', str(self.home))

    def test_install_refuses_foreign_targets_dangling_aliases_and_symlinked_parents_without_writes(self) -> None:
        # 1. Foreign pre-existing directory in .codex/skills/<name>
        foreign_codex = self.home / '.codex/skills/one-gate'
        foreign_codex.mkdir(parents=True)
        (foreign_codex / 'custom.md').write_text('keep\n', encoding='utf-8')
        before = snapshot_tree(self.home)
        self.run_cli('install', '--from', str(self.source), '--home', str(self.home), expect_ok=False)
        self.assertEqual(snapshot_tree(self.home), before)
        shutil.rmtree(foreign_codex)

        # 2. Dangling symlink in .gemini/config/skills/<name>
        dangling = self.home / '.gemini/config/skills/ship-and-clean'
        dangling.parent.mkdir(parents=True, exist_ok=True)
        dangling.symlink_to(self.base / 'nonexistent-target')
        before = snapshot_tree(self.home)
        self.run_cli('install', '--from', str(self.source), '--home', str(self.home), expect_ok=False)
        self.assertEqual(snapshot_tree(self.home), before)
        dangling.unlink()

        # 3. Wrong-target symlink in .gemini/config/skills/<name>
        other_dir = self.base / 'other-dir'
        other_dir.mkdir()
        wrong = self.home / '.gemini/config/skills/clean-worktree'
        wrong.symlink_to(other_dir)
        before = snapshot_tree(self.home)
        self.run_cli('install', '--from', str(self.source), '--home', str(self.home), expect_ok=False)
        self.assertEqual(snapshot_tree(self.home), before)
        wrong.unlink()

        # 4. Symlinked parent directory (.gemini -> outside)
        shutil.rmtree(self.home / '.gemini')
        outside = self.base / 'outside-gemini'
        outside.mkdir()
        (self.home / '.gemini').symlink_to(outside)
        before_home = snapshot_tree(self.home)
        self.run_cli('install', '--from', str(self.source), '--home', str(self.home), expect_ok=False)
        self.assertEqual(snapshot_tree(self.home), before_home)
        self.assertEqual(list(outside.iterdir()), [])
        (self.home / '.gemini').unlink()

        # 5. Symlinked --home and '..' traversal
        sym_home = self.base / 'sym-home'
        sym_home.symlink_to(self.home)
        self.run_cli('install', '--from', str(self.source), '--home', str(sym_home), expect_ok=False)
        self.run_cli('install', '--from', str(self.source), '--home', f'{self.home}/../home', expect_ok=False)

    def test_refuses_dirty_untracked_or_gitlink_sources(self) -> None:
        # 1. Untracked file in source
        untracked = self.source / 'skills/one-gate/untracked.txt'
        untracked.write_text('dirty\n', encoding='utf-8')
        self.run_cli('install', '--from', str(self.source), '--home', str(self.home), expect_ok=False)
        self.assertEqual(snapshot_tree(self.home), {})
        untracked.unlink()

        # 2. Modified tracked file in source
        orig = (self.source / 'README_TMP.md')
        orig.write_text('tracked\n', encoding='utf-8')
        git(self.source, 'add', 'README_TMP.md')
        git(self.source, 'commit', '-qm', 'Add tracked file')
        orig.write_text('dirty edit\n', encoding='utf-8')
        self.run_cli('install', '--from', str(self.source), '--home', str(self.home), expect_ok=False)
        self.assertEqual(snapshot_tree(self.home), {})
        git(self.source, 'checkout', '--', 'README_TMP.md')

        # 3. Embedded gitlink (160000) entry in index/HEAD
        sub_sha = git(self.source, 'rev-parse', 'HEAD')
        git(self.source, 'update-index', '--add', '--cacheinfo', f'160000,{sub_sha},vendor/sub')
        git(self.source, 'commit', '-qm', 'Add unsupported gitlink')
        self.run_cli('install', '--from', str(self.source), '--home', str(self.home), expect_ok=False)
        self.assertEqual(snapshot_tree(self.home), {})

    def test_update_upgrades_legacy_subset_receipt_to_full_ten_skill_catalog(self) -> None:
        self.run_cli('install', '--from', str(self.source), '--home', str(self.home))
        receipt_path = self.home / RECEIPT_REL
        receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
        legacy_skills = list(ALL_SKILLS[:-2])
        for dropped in ALL_SKILLS[-2:]:
            shutil.rmtree(self.home / '.codex/skills' / dropped)
            (self.home / '.gemini/config/skills' / dropped).unlink()
            receipt['aliases'].pop(f'.gemini/config/skills/{dropped}', None)
        receipt['skills'] = legacy_skills
        receipt['files'] = {k: v for k, v in receipt['files'].items() if k.split('/')[2] in legacy_skills}
        receipt_path.write_text(json.dumps(receipt, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        os.chmod(receipt_path, 0o600)

        # check must reject incomplete 8-skill receipt against 10-skill catalog, while update upgrades cleanly.
        self.run_cli('check', '--home', str(self.home), expect_ok=False)
        before_legacy = snapshot_tree(self.home)

        spec = importlib.util.spec_from_file_location('global_skills_mod_sub', SCRIPT)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        real_replace = os.replace
        target_fail = str(self.home / '.codex/skills' / ALL_SKILLS[-1])

        def fail_on_tenth_skill(src, dst):
            if str(dst) == target_fail:
                raise OSError('simulated failure after 9th new skill alias created')
            return real_replace(src, dst)

        with mock.patch.object(mod.os, 'replace', side_effect=fail_on_tenth_skill):
            self.assertNotEqual(mod.main(['update', '--from', str(self.source), '--home', str(self.home)]), 0)
        self.assertEqual(snapshot_tree(self.home), before_legacy)

        upd = json.loads(self.run_cli('update', '--from', str(self.source), '--home', str(self.home)).stdout)
        self.assertEqual(upd['skills'], len(ALL_SKILLS))
        chk = json.loads(self.run_cli('check', '--home', str(self.home)).stdout)
        self.assertEqual(chk['status'], 'verified')
        self.assertEqual(chk['skills'], len(ALL_SKILLS))


if __name__ == '__main__':
    unittest.main()
