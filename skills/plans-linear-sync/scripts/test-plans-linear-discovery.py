#!/usr/bin/env python3
"""Unit tests for multi-repository discovery and linked-worktree deduplication."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import discovery


def git(cwd: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env['GIT_OPTIONAL_LOCKS'] = '0'
    return subprocess.check_output(
        ['git', '-c', 'maintenance.auto=false', '-c', 'gc.auto=0', '-C', str(cwd), *args],
        stderr=subprocess.DEVNULL,
        env=env,
    ).decode().strip()


class DiscoveryTests(unittest.TestCase):
    def _init_repo(
        self,
        path: Path,
        branch: str = 'main',
        remote_url: str | None = None,
        with_plans: bool = True,
    ) -> Path:
        path.mkdir(parents=True, exist_ok=True)
        git(path, 'init', '-q', '-b', branch)
        git(path, 'config', 'user.email', 'test@example.invalid')
        git(path, 'config', 'user.name', 'Test')
        if with_plans:
            sample = path / 'plans/active/261129-sample'
            sample.mkdir(parents=True, exist_ok=True)
            (sample / 'plan.md').write_text('---\ntitle: Sample\nstatus: pending\n---\n')
        else:
            (path / 'README.md').write_text('# Repo\n')
        if remote_url:
            git(path, 'remote', 'add', 'origin', remote_url)
        git(path, 'add', '.')
        git(path, 'commit', '-qm', 'init')
        return path

    def test_single_root_explicit_config_defaults_and_remote_slug_fallback(self):
        self.assertEqual(discovery.DEFAULT_PLAN_DIRS, ('plans/active', 'plans/proposals', 'plans'))
        self.assertEqual(discovery.DEFAULT_ARCHIVE_DIR, 'plans/archive')
        self.assertEqual(discovery.DEFAULT_PLAN_FILENAMES, ('plan.md',))

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp).resolve()
            ssh_repo = self._init_repo(
                ws / 'localClone',
                remote_url='git@github.com:quan25211ot0433/monorepoInailsokit.git',
                with_plans=False,
            )
            (ssh_repo / '.agents').mkdir()
            (ssh_repo / '.agents/plans-linear.json').write_text(json.dumps({
                'schema_version': 1,
                'enabled': True,
                'team_key': 'INA',
                'project': 'inailso',
                'plan_dirs': ['plans/active', 'plans'],
                'archive_dir': 'plans/archive-custom',
                'legacy_seed_path': '.agents/plans-linear-seed.json',
            }))

            targets = discovery.discover_repos(root=ssh_repo)
            self.assertEqual(len(targets), 1)
            target = targets[0]
            self.assertEqual(target.root, ssh_repo)
            self.assertEqual(target.common_git_dir, (ssh_repo / '.git').resolve())
            self.assertTrue(target.is_git_repo)
            self.assertIsNone(target.skipped_reason)
            self.assertIsNotNone(target.config)
            assert target.config is not None
            self.assertEqual(target.config.repo_key, 'quan25211ot0433/monorepoInailsokit')
            self.assertEqual(target.config.team_key, 'INA')
            self.assertEqual(target.config.project, 'inailso')
            self.assertEqual(target.config.plan_dirs, ('plans/active', 'plans'))
            self.assertEqual(target.config.archive_dir, 'plans/archive-custom')
            self.assertEqual(target.config.legacy_seed_path, '.agents/plans-linear-seed.json')
            self.assertEqual(target.config.plan_filenames, ('plan.md',))
            self.assertEqual(target.config.parent_only_plan_globs, ())

            no_remote = self._init_repo(ws / 'standaloneRepo')
            (no_remote / '.agents').mkdir()
            (no_remote / '.agents/plans-linear.json').write_text(json.dumps({
                'schema_version': 1,
                'enabled': True,
                'team_key': 'INA',
                'project': 'standalone',
            }))
            cfg, reason = discovery.load_repo_config(no_remote)
            self.assertIsNone(reason)
            assert cfg is not None
            self.assertEqual(cfg.repo_key, 'standaloneRepo')
            self.assertEqual(cfg.plan_dirs, discovery.DEFAULT_PLAN_DIRS)
            self.assertEqual(cfg.archive_dir, discovery.DEFAULT_ARCHIVE_DIR)
            self.assertIsNone(cfg.legacy_seed_path)
            self.assertEqual(cfg.plan_filenames, discovery.DEFAULT_PLAN_FILENAMES)
            self.assertEqual(cfg.parent_only_plan_globs, ())

    def test_config_schema_validation_rejects_invalid_duplicate_unknown_and_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._init_repo(Path(tmp).resolve() / 'repo')
            cfg_file = repo / '.agents/plans-linear.json'
            cfg_file.parent.mkdir()
            outside = Path(tmp).resolve() / 'outside'
            outside.mkdir()
            (repo / 'escape-link').symlink_to(outside, target_is_directory=True)

            bad_payloads = [
                '{not valid json',
                '[]',
                '{"schema_version": 1, "enabled": true, "enabled": false, "team_key": "INA", "project": "p"}',
                json.dumps({'schema_version': 1, 'enabled': True, 'team_key': 'INA', 'project': 'p', 'extra': 1}),
                json.dumps({'schema_version': 2, 'enabled': True, 'team_key': 'INA', 'project': 'p'}),
                json.dumps({'schema_version': True, 'enabled': True, 'team_key': 'INA', 'project': 'p'}),
                json.dumps({'schema_version': 1, 'enabled': 'yes', 'team_key': 'INA', 'project': 'p'}),
                json.dumps({'schema_version': 1, 'enabled': True, 'team_key': '', 'project': 'p'}),
                json.dumps({'schema_version': 1, 'enabled': True, 'team_key': 'INA', 'project': '   '}),
                json.dumps({'schema_version': 1, 'enabled': True, 'team_key': 'INA', 'project': 'p', 'repo_key': ''}),
                json.dumps({'schema_version': 1, 'enabled': True, 'team_key': 'INA', 'project': 'p', 'plan_dirs': []}),
                json.dumps({'schema_version': 1, 'enabled': True, 'team_key': 'INA', 'project': 'p', 'plan_dirs': 'plans'}),
                json.dumps({'schema_version': 1, 'enabled': True, 'team_key': 'INA', 'project': 'p', 'plan_dirs': ['../outside']}),
                json.dumps({'schema_version': 1, 'enabled': True, 'team_key': 'INA', 'project': 'p', 'plan_dirs': ['/abs/plans']}),
                json.dumps({'schema_version': 1, 'enabled': True, 'team_key': 'INA', 'project': 'p', 'archive_dir': 'plans/../../x'}),
                json.dumps({'schema_version': 1, 'enabled': True, 'team_key': 'INA', 'project': 'p', 'legacy_seed_path': '../seed.json'}),
                json.dumps({'schema_version': 1, 'enabled': True, 'team_key': 'INA', 'project': 'p', 'plan_dirs': ['escape-link/plans']}),
            ]
            for payload in bad_payloads:
                with self.subTest(payload=payload):
                    cfg_file.write_text(payload)
                    with self.assertRaises(discovery.ConfigError):
                        discovery.load_repo_config(repo)

    def test_deduplicates_linked_worktrees_preferring_configured_then_main_then_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp).resolve()
            primary = self._init_repo(
                ws / 'inailsoClaude',
                branch='main',
                remote_url='https://github.com/quan25211ot0433/monorepoInailsokit.git',
            )
            # Lexicographically earlier feature worktree should still lose to 'main'.
            wt_early = ws / 'aaa-worktrees/feat-early'
            wt_early.parent.mkdir(parents=True)
            git(primary, 'worktree', 'add', '-q', '-b', 'feat/early', str(wt_early), 'main')

            wt_late = ws / 'zzz-worktrees/feat-late'
            wt_late.parent.mkdir(parents=True)
            git(primary, 'worktree', 'add', '-q', '-b', 'feat/late', str(wt_late), 'main')

            targets = discovery.discover_repos(
                workspace_dirs=[ws],
                all_repos=True,
                known_linear_projects={'inailso', 'deliverytaxi', 'kyc'},
            )
            self.assertEqual(len(targets), 1)
            self.assertEqual(targets[0].root, primary)
            self.assertEqual(targets[0].common_git_dir, (primary / '.git').resolve())
            assert targets[0].config is not None
            self.assertEqual(targets[0].config.project, 'inailso')

            # Now write explicit .agents/plans-linear.json ONLY in linked feature worktree wt_late:
            # configured linked worktree must beat unconfigured 'main' primary checkout!
            (wt_late / '.agents').mkdir()
            (wt_late / '.agents/plans-linear.json').write_text(json.dumps({
                'schema_version': 1,
                'enabled': True,
                'repo_key': 'quan25211ot0433/monorepoInailsokit',
                'team_key': 'INA',
                'project': 'inailso',
            }))
            targets_configured_wt = discovery.discover_repos(workspace_dirs=[ws], all_repos=True)
            self.assertEqual(len(targets_configured_wt), 1)
            self.assertEqual(targets_configured_wt[0].root, wt_late)
            assert targets_configured_wt[0].config is not None
            self.assertEqual(targets_configured_wt[0].config.project, 'inailso')

            # If primary also gets explicit config, 'main' beats feature worktree again.
            (primary / '.agents').mkdir()
            (primary / '.agents/plans-linear.json').write_text(json.dumps({
                'schema_version': 1,
                'enabled': True,
                'repo_key': 'quan25211ot0433/monorepoInailsokit',
                'team_key': 'INA',
                'project': 'inailso',
            }))
            targets_both = discovery.discover_repos(workspace_dirs=[ws], all_repos=True)
            self.assertEqual(len(targets_both), 1)
            self.assertEqual(targets_both[0].root, primary)

    def test_depth_zero_git_workspace_descends_without_inheriting_ancestor_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp).resolve()
            # Initialize a stray .git directly on workspace_dir (depth == 0), like ~/dev/.git.
            self._init_repo(ws, branch='main', with_plans=True)

            # Non-Git child directory with plans/ must NOT inherit ws/.git!
            non_git_child = ws / 'nonGitWithPlans'
            (non_git_child / 'plans/active/261129-x').mkdir(parents=True)
            (non_git_child / 'plans/active/261129-x/plan.md').write_text('# Not a git repo\n')

            # Depth 1, 2, 3 Git repos must be discovered; depth 4 and skipped dirs must be ignored.
            d1 = self._init_repo(ws / 'kyc', remote_url='https://github.com/quan25211ot0433/kyc.git')
            d2 = self._init_repo(ws / 'nested/deliverytaxi', remote_url='https://github.com/quan25211ot0433/deliverytaxi.git')
            d3 = self._init_repo(ws / 'org/team/inailsoClaude')
            self._init_repo(ws / 'a/b/c/tooDeepRepo', remote_url='https://github.com/quan25211ot0433/kyc.git')
            self._init_repo(ws / 'node_modules/ignoredRepo', remote_url='https://github.com/quan25211ot0433/kyc.git')

            # Also verify polluted GIT_* environment variables are stripped.
            old_env = {k: os.environ.get(k) for k in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE')}
            os.environ['GIT_DIR'] = str(ws / '.git')
            os.environ['GIT_WORK_TREE'] = str(ws)
            os.environ['GIT_INDEX_FILE'] = str(ws / '.git/index')
            try:
                targets = discovery.discover_repos(
                    workspace_dirs=[ws],
                    all_repos=True,
                    known_linear_projects={'inailso', 'deliverytaxi', 'kyc'},
                )
                with self.assertRaises(discovery.ConfigError):
                    discovery.discover_repos(root=non_git_child)
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

            roots = {t.root for t in targets}
            self.assertEqual(roots, {d1, d2, d3})
            by_root = {t.root: t for t in targets}
            self.assertEqual(by_root[d1].config.project, 'kyc')
            self.assertEqual(by_root[d2].config.project, 'deliverytaxi')
            self.assertEqual(by_root[d3].config.project, 'inailso')

    def test_auto_matches_known_projects_and_handles_skipped_or_create_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp).resolve()
            self._init_repo(
                ws / 'featureWorktreeName',
                remote_url='https://github.com/quan25211ot0433/monorepoInailsokit.git',
            )
            self._init_repo(ws / 'deliverytaxi', remote_url='https://github.com/quan25211ot0433/deliverytaxi.git')
            self._init_repo(ws / 'kyc', remote_url='https://github.com/quan25211ot0433/kyc.git')
            self._init_repo(ws / 'skycast', remote_url='https://github.com/quan25211ot0433/skycast.git')
            self._init_repo(ws / 'inailsoClaude')
            self._init_repo(ws / 'hqPosAppV2', remote_url='https://github.com/quan25211ot0433/hqPosAppV2.git')
            self._init_repo(ws / 'inailso_deliverytaxi')

            disabled = self._init_repo(ws / 'disabledRepo')
            (disabled / '.agents').mkdir()
            (disabled / '.agents/plans-linear.json').write_text(json.dumps({
                'schema_version': 1,
                'enabled': False,
            }))

            targets = discovery.discover_repos(
                workspace_dirs=[ws],
                all_repos=True,
                known_linear_projects={'inailso', 'deliverytaxi', 'kyc'},
            )
            by_name = {t.root.name: t for t in targets}
            self.assertEqual(by_name['featureWorktreeName'].config.project, 'inailso')
            self.assertEqual(
                by_name['featureWorktreeName'].config.repo_key,
                'quan25211ot0433/monorepoInailsokit',
            )
            self.assertEqual(by_name['inailsoClaude'].config.project, 'inailso')
            self.assertEqual(by_name['deliverytaxi'].config.project, 'deliverytaxi')
            self.assertEqual(by_name['kyc'].config.project, 'kyc')
            self.assertIsNone(by_name['skycast'].config)
            self.assertEqual(by_name['skycast'].skipped_reason, 'SKIPPED_UNCONFIGURED')
            self.assertIsNone(by_name['hqPosAppV2'].config)
            self.assertEqual(by_name['hqPosAppV2'].skipped_reason, 'SKIPPED_UNCONFIGURED')
            self.assertIsNone(by_name['inailso_deliverytaxi'].config)
            self.assertEqual(by_name['inailso_deliverytaxi'].skipped_reason, 'SKIPPED_UNCONFIGURED')
            self.assertIsNone(by_name['disabledRepo'].config)
            self.assertEqual(by_name['disabledRepo'].skipped_reason, 'SKIPPED_DISABLED')

            created = discovery.discover_repos(
                root=ws / 'hqPosAppV2',
                create_missing_project=True,
            )
            self.assertEqual(len(created), 1)
            self.assertIsNone(created[0].skipped_reason)
            assert created[0].config is not None
            self.assertEqual(created[0].config.project, 'hqPosAppV2')
            self.assertEqual(created[0].config.repo_key, 'quan25211ot0433/hqPosAppV2')
            self.assertEqual(created[0].config.team_key, 'INA')

    def test_invalid_flag_combinations_raise_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp).resolve()
            repo = self._init_repo(ws / 'repo')
            with self.assertRaises(discovery.ConfigError):
                discovery.discover_repos(root=repo, workspace_dirs=[ws], all_repos=True)
            with self.assertRaises(discovery.ConfigError):
                discovery.discover_repos(workspace_dirs=[ws], all_repos=False)
            with self.assertRaises(discovery.ConfigError):
                discovery.discover_repos(all_repos=True)

    def test_plan_filenames_and_parent_only_globs_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._init_repo(Path(tmp).resolve() / 'repo')
            cfg_file = repo / '.agents/plans-linear.json'
            cfg_file.parent.mkdir()

            # Valid deduplicating plan_filenames + parent_only_plan_globs
            cfg_file.write_text(json.dumps({
                'schema_version': 1,
                'enabled': True,
                'team_key': 'INA',
                'project': 'hqposappv2',
                'plan_filenames': ['plan.md', 'roadmap.md', 'plan.md'],
                'parent_only_plan_globs': ['*-s[0-9][0-9][0-9]-*', 'legacy-*', '*-s[0-9][0-9][0-9]-*'],
            }))
            cfg, reason = discovery.load_repo_config(repo)
            self.assertIsNone(reason)
            assert cfg is not None
            self.assertEqual(cfg.plan_filenames, ('plan.md', 'roadmap.md'))
            self.assertEqual(cfg.parent_only_plan_globs, ('*-s[0-9][0-9][0-9]-*', 'legacy-*'))

            # Explicit empty list for parent_only_plan_globs is allowed and yields ()
            cfg_file.write_text(json.dumps({
                'schema_version': 1,
                'enabled': True,
                'team_key': 'INA',
                'project': 'hqposappv2',
                'parent_only_plan_globs': [],
            }))
            cfg_empty_globs, _ = discovery.load_repo_config(repo)
            assert cfg_empty_globs is not None
            self.assertEqual(cfg_empty_globs.parent_only_plan_globs, ())

            bad_plan_filenames = [
                [],
                'plan.md',
                {},
                None,
                [123],
                [None],
                [True],
                [''],
                ['   '],
                [' plan.md '],
                ['plan\x00.md'],
                ['sub/plan.md'],
                ['/plan.md'],
                ['sub\\plan.md'],
                ['..'],
                ['../plan.md'],
                ['..md'],
                ['plan..md'],
                ['.'],
                ['.md'],
                ['plan.txt'],
                ['roadmap'],
                ['PLAN.MD'],
            ]
            for invalid_names in bad_plan_filenames:
                with self.subTest(plan_filenames=invalid_names):
                    cfg_file.write_text(json.dumps({
                        'schema_version': 1,
                        'enabled': True,
                        'team_key': 'INA',
                        'project': 'p',
                        'plan_filenames': invalid_names,
                    }))
                    with self.assertRaises(discovery.ConfigError):
                        discovery.load_repo_config(repo)

            bad_globs = [
                '*-s[0-9][0-9][0-9]-*',
                {},
                None,
                123,
                True,
                [123],
                [None],
                [False],
                [''],
                ['   '],
                [' *-s* '],
                ['*-s\x00*'],
                ['plans/*-s*'],
                ['/s001*'],
                ['plans\\*-s*'],
            ]
            for invalid_globs in bad_globs:
                with self.subTest(parent_only_plan_globs=invalid_globs):
                    cfg_file.write_text(json.dumps({
                        'schema_version': 1,
                        'enabled': True,
                        'team_key': 'INA',
                        'project': 'p',
                        'parent_only_plan_globs': invalid_globs,
                    }))
                    with self.assertRaises(discovery.ConfigError):
                        discovery.load_repo_config(repo)

    def test_non_git_opt_in_and_nested_git_coexistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp).resolve()
            # Simulate workstation-level ws/.git (with remote, no plans/ or .agents/) that must NOT
            # block ws/* non-Git folders in either --all or single --root mode, nor leak its origin remote.
            self._init_repo(ws, branch='main', remote_url='https://github.com/example/workstation.git', with_plans=False)

            # 1. Non-Git folder WITH .agents/plans-linear.json -> discovered (is_git_repo=False)
            lab = ws / '200lab'
            (lab / 'plans/261025-roadmap').mkdir(parents=True)
            (lab / 'plans/261025-roadmap/roadmap.md').write_text('# Learning Roadmap\n- [x] Done\n')
            (lab / '.agents').mkdir()
            (lab / '.agents/plans-linear.json').write_text(json.dumps({
                'schema_version': 1,
                'enabled': True,
                'repo_key': 'local/200lab',
                'team_key': 'INA',
                'project': '200lab',
                'plan_filenames': ['plan.md', 'roadmap.md'],
            }))

            # Non-Git folder omitting repo_key falls back cleanly to root.name ('CanvaImages')
            canva = ws / 'CanvaImages'
            (canva / 'plans/261101-canva').mkdir(parents=True)
            (canva / 'plans/261101-canva/plan.md').write_text('---\ntitle: Canva\nstatus: pending\n---\n')
            (canva / '.agents').mkdir()
            (canva / '.agents/plans-linear.json').write_text(json.dumps({
                'schema_version': 1,
                'enabled': True,
                'team_key': 'INA',
                'project': 'canvaimages',
            }))

            # 2. Non-Git parent folder WITH .agents/plans-linear.json AND nested Git repo inside it
            market = ws / 'supermarket'
            (market / 'plans/260623-fiscal').mkdir(parents=True)
            (market / 'plans/260623-fiscal/plan.md').write_text('---\ntitle: Fiscal\nstatus: pending\n---\n')
            (market / '.agents').mkdir()
            (market / '.agents/plans-linear.json').write_text(json.dumps({
                'schema_version': 1,
                'enabled': True,
                'repo_key': 'local/supermarket',
                'team_key': 'INA',
                'project': 'supermarket',
            }))
            nested_git = self._init_repo(
                market / 'hqposvb6',
                remote_url='https://github.com/minduc2020/hqposvb6.git',
            )
            (nested_git / '.agents').mkdir(exist_ok=True)
            (nested_git / '.agents/plans-linear.json').write_text(json.dumps({
                'schema_version': 1,
                'enabled': True,
                'repo_key': 'minduc2020/hqposvb6',
                'team_key': 'INA',
                'project': 'hqposvb6',
                'parent_only_plan_globs': ['*-s[0-9][0-9][0-9]-*'],
            }))

            # 3. Subdirectories inside Git repos carrying .agents/plans-linear.json -> MUST be rejected
            # Test both depth-3 (visited by _scan_workspace) and deeper nested subdirectories!
            d1_repo = self._init_repo(ws / 'monorepo', remote_url='https://github.com/quan25211ot0433/monorepo.git')
            bogus_d3 = d1_repo / 'packages/subpkg'
            (bogus_d3 / '.agents').mkdir(parents=True)
            (bogus_d3 / '.agents/plans-linear.json').write_text(json.dumps({
                'schema_version': 1,
                'enabled': True,
                'repo_key': 'local/bogus-d3',
                'team_key': 'INA',
                'project': 'bogus-d3',
            }))

            bogus_nested_direct = nested_git / 'subpkg'
            (bogus_nested_direct / '.agents').mkdir(parents=True)
            (bogus_nested_direct / '.agents/plans-linear.json').write_text(json.dumps({
                'schema_version': 1,
                'enabled': True,
                'repo_key': 'local/bogus-direct',
                'team_key': 'INA',
                'project': 'bogus-direct',
            }))

            bogus_sub = nested_git / 'packages/subpkg'
            (bogus_sub / '.agents').mkdir(parents=True)
            (bogus_sub / '.agents/plans-linear.json').write_text(json.dumps({
                'schema_version': 1,
                'enabled': True,
                'repo_key': 'local/bogus',
                'team_key': 'INA',
                'project': 'bogus',
            }))

            # 4. Non-Git folder WITHOUT .agents/plans-linear.json -> ignored in --all, ConfigError in --root
            scratch = ws / 'scratch_notes'
            (scratch / 'plans').mkdir(parents=True)

            # Symlinked .agents/plans-linear.json on non-Git folder -> rejected
            outside_cfg = ws / 'outside-config.json'
            outside_cfg.write_text(json.dumps({
                'schema_version': 1,
                'enabled': True,
                'team_key': 'INA',
                'project': 'symlinked',
            }))
            symlink_dir = ws / 'symlinkedNonGit'
            (symlink_dir / '.agents').mkdir(parents=True)
            (symlink_dir / '.agents/plans-linear.json').symlink_to(outside_cfg)

            # 5. Non-Git folder WITH enabled: false (inailsoArchitecture) -> SKIPPED_DISABLED, is_git_repo=False
            arch = ws / 'inailsoArchitecture'
            (arch / 'plans').mkdir(parents=True)
            (arch / '.agents').mkdir()
            (arch / '.agents/plans-linear.json').write_text(json.dumps({
                'schema_version': 1,
                'enabled': False,
                'repo_key': 'local/inailsoArchitecture',
            }))

            targets = {
                t.root: t
                for t in discovery.discover_repos(
                    workspace_dirs=[ws],
                    all_repos=True,
                    known_linear_projects={'monorepo'},
                )
            }
            self.assertIn(lab, targets)
            self.assertFalse(targets[lab].is_git_repo)
            self.assertEqual(targets[lab].common_git_dir, lab.resolve())
            assert targets[lab].config is not None
            self.assertEqual(targets[lab].config.repo_key, 'local/200lab')
            self.assertEqual(targets[lab].config.plan_filenames, ('plan.md', 'roadmap.md'))

            self.assertIn(canva, targets)
            self.assertFalse(targets[canva].is_git_repo)
            self.assertEqual(targets[canva].common_git_dir, canva.resolve())
            assert targets[canva].config is not None
            self.assertEqual(targets[canva].config.repo_key, 'CanvaImages')

            self.assertIn(market, targets)
            self.assertFalse(targets[market].is_git_repo)
            self.assertEqual(targets[market].common_git_dir, market.resolve())

            self.assertIn(nested_git, targets)
            self.assertTrue(targets[nested_git].is_git_repo)
            self.assertEqual(targets[nested_git].common_git_dir, (nested_git / '.git').resolve())
            assert targets[nested_git].config is not None
            self.assertEqual(targets[nested_git].config.parent_only_plan_globs, ('*-s[0-9][0-9][0-9]-*',))

            self.assertIn(arch, targets)
            self.assertFalse(targets[arch].is_git_repo)
            self.assertEqual(targets[arch].common_git_dir, arch.resolve())
            self.assertIsNone(targets[arch].config)
            self.assertEqual(targets[arch].skipped_reason, 'SKIPPED_DISABLED')

            self.assertNotIn(bogus_d3, targets)
            self.assertNotIn(bogus_nested_direct, targets)
            self.assertNotIn(bogus_sub, targets)
            self.assertNotIn(scratch, targets)
            self.assertNotIn(symlink_dir, targets)

            # Single --root mode works on opt-in non-Git folders (even under ws/.git) and disabled non-Git folder
            single_lab = discovery.discover_repos(root=lab)
            self.assertEqual(len(single_lab), 1)
            self.assertFalse(single_lab[0].is_git_repo)
            self.assertEqual(single_lab[0].common_git_dir, lab.resolve())

            single_market = discovery.discover_repos(root=market)
            self.assertEqual(len(single_market), 1)
            self.assertFalse(single_market[0].is_git_repo)
            self.assertEqual(single_market[0].common_git_dir, market.resolve())

            single_arch = discovery.discover_repos(root=arch)
            self.assertEqual(len(single_arch), 1)
            self.assertFalse(single_arch[0].is_git_repo)
            self.assertIsNone(single_arch[0].config)
            self.assertEqual(single_arch[0].skipped_reason, 'SKIPPED_DISABLED')

            for rejected in (bogus_d3, bogus_nested_direct, bogus_sub, scratch, symlink_dir):
                with self.subTest(rejected=rejected):
                    with self.assertRaises(discovery.ConfigError):
                        discovery.discover_repos(root=rejected)


if __name__ == '__main__':
    unittest.main()
