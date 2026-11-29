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
            self.assertIsNone(target.skipped_reason)
            self.assertIsNotNone(target.config)
            assert target.config is not None
            self.assertEqual(target.config.repo_key, 'quan25211ot0433/monorepoInailsokit')
            self.assertEqual(target.config.team_key, 'INA')
            self.assertEqual(target.config.project, 'inailso')
            self.assertEqual(target.config.plan_dirs, ('plans/active', 'plans'))
            self.assertEqual(target.config.archive_dir, 'plans/archive-custom')
            self.assertEqual(target.config.legacy_seed_path, '.agents/plans-linear-seed.json')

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


if __name__ == '__main__':
    unittest.main()
