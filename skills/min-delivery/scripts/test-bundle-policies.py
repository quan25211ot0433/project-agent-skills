"""Validate bundled resource wiring; native evaluations prove agent decisions."""
import importlib.util
import json
from pathlib import Path
import re
import shutil
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
_USERS_PREFIX = '/' + 'Users/'
_HOME_PREFIX = '/' + 'home/'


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


class ResourceTests(unittest.TestCase):
    def test_local_document_links_resolve(self):
        files = [ROOT / name / 'SKILL.md' for name in ALL_SKILLS]
        files.append(ROOT / 'min-delivery/references/auto-recommended.md')
        files.append(ROOT / 'ship-to-main/references/project-contract.md')
        files.append(ROOT / 'plans-linear-sync/references/schema-and-mappings.md')
        files.append(ROOT / 'clean-prs/references/plan-and-register-schema.md')
        files.append(ROOT / 'audit-plan/references/workflow-audit-lenses.md')
        for document in files:
            self.assertTrue(document.is_file(), f'missing bundled document: {document}')
            prose = re.sub(r'`[^`\n]+`', '', re.sub(r'```[\s\S]*?```', '', document.read_text()))
            for destination in re.findall(r'\[[^\]]+\]\(([^)]+)\)', prose):
                if '://' in destination or destination.startswith('#'):
                    continue
                destination = destination.split('#', 1)[0]
                self.assertTrue((document.parent / destination).is_file(),
                                f'{document}: missing bundled link {destination}')

    def test_shipping_and_cleanup_discover_shared_contract(self):
        contract = ROOT / 'ship-to-main/references/project-contract.md'
        for name in ('ship-to-main', 'clean-worktree'):
            entrypoint = ROOT / name / 'SKILL.md'
            destinations = [entrypoint.parent / value for value in
                            re.findall(r'\[[^\]]+\]\(([^)]+)\)', entrypoint.read_text())
                            if '://' not in value]
            self.assertIn(contract.resolve(), [path.resolve() for path in destinations])

    def test_helper_resolves_through_installed_relative_alias_outside_cwd(self):
        spec = importlib.util.spec_from_file_location(
            'worktree_fixture', ROOT / 'min-delivery/scripts/test-worktree-preflight.py')
        fixtures = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixtures)
        case = fixtures.WorktreeTests()
        case.setUp()
        try:
            with tempfile.TemporaryDirectory() as directory:
                base = Path(directory).resolve()
                installed = base / '.agents/skills'
                aliases = base / '.claude/skills'
                aliases.mkdir(parents=True)
                for name in ('min-delivery', 'ship-to-main', 'clean-worktree', 'next-step'):
                    shutil.copytree(ROOT / name, installed / name)
                    (aliases / name).symlink_to(Path('../../.agents/skills') / name,
                                               target_is_directory=True)
                unrelated = base / 'unrelated'
                unrelated.mkdir()
                for name in ('ship-to-main', 'clean-worktree'):
                    loaded = aliases / name / 'SKILL.md'
                    siblings = loaded.resolve(strict=True).parent.parent
                    contract = siblings / 'ship-to-main/references/project-contract.md'
                    self.assertEqual(contract.read_bytes(),
                                     (ROOT / 'ship-to-main/references/project-contract.md').read_bytes())
                    fixtures.SCRIPT = siblings / 'min-delivery/scripts/worktree-preflight.py'
                    case.check(case.linked, True, cwd=unrelated)
        finally:
            case.doCleanups()


class PolicyTests(unittest.TestCase):
    def test_follow_up_loop_contract(self):
        skill = (ROOT / 'min-delivery/SKILL.md').read_text()
        for phrase in ('references/follow-up-loop.md', '--no-follow-up', '--max-followups',
                       'rerun min-delivery with `--follow-up`', 'default',
                       'never publication authority', '| Follow-up loop (',
                       'Other maintenance / audit'):
            self.assertIn(phrase, skill)
        for retired in ('Opt-in only', 'keep the standard final-report handoff'):
            self.assertNotIn(retired, skill)
        loop = (ROOT / 'min-delivery/references/follow-up-loop.md').read_text()
        for phrase in ('Default: no item cap', '--no-follow-up', '--max-followups N',
                       'Report mode', 'Discovery mode', 'plans/active/',
                       'current task or plan', 'out-of-scope',
                       'candidate work, not authority', 'deferred',
                       '2 cause-aligned repairs', 'read-only diagnostic advice', 'entire loop',
                       'Follow-up k/N:', 'count toward the same cap', 'all four hosts',
                       'Only executed items count', 'share one worktree',
                       'verified item locally', 'never create one PR per item',
                       'BOUNDARY_REACHED', 'preserve the worktree for resume',
                       'PR merge/close', 'review-only',
                       'an authority blocker inside a running item that cannot be deferred',
                       'Never make filler edits'):
            self.assertIn(phrase, loop)
        self.assertNotIn('Default cap: 5', loop)
        self.assertNotIn('one cause-aligned repair', loop)
        for reason in ('NO_REMAINING_STEPS', 'CAP_REACHED', 'NEEDS_DECISION',
                       'BOUNDARY_REACHED', 'BLOCKED', 'explicit user checkpoint'):
            self.assertIn(reason, loop)

    def test_follow_up_host_repair_exception(self):
        text = (ROOT / 'min-delivery/references/runtime-adapters.md').read_text()
        self.assertNotIn('except for follow-up loop items', text)
        self.assertNotIn('loop-wide one-repair', text)
        self.assertIn('2 cause-aligned repairs', text)
        self.assertIn('read-only diagnostic advice', text)

    def test_follow_up_pointers(self):
        step = (ROOT / 'next-step/SKILL.md').read_text()
        self.assertIn('min-delivery --follow-up', step)
        self.assertIn('MAX_PASSES = 2', step)
        readme = (ROOT / 'min-delivery/README.md').read_text()
        self.assertIn('$min-delivery --max-followups 3 --local-only', readme)
        self.assertIn('--no-follow-up', readme)

    def test_follow_up_evals_present(self):
        data = json.loads((ROOT / 'min-delivery/evals/evals.json').read_text())
        cases = {case['id']: case for case in data['evals']}
        for case_id in ('follow-up-report-defers-push', 'follow-up-discovery-ambiguous-plan',
                        'follow-up-cap-reached', 'follow-up-recurrence-stops-loop',
                        'follow-up-default-loop-to-done', 'follow-up-no-follow-up-opt-out'):
            self.assertIn(case_id, cases)
            self.assertTrue(cases[case_id]['assertions'])

    def test_model_policy_uses_session_and_live_fallbacks(self):
        checked_files = (
            'SKILL.md',
            'README.md',
            'references/runtime-adapters.md',
            'references/stage-roles.md',
            'evals/evals.json',
        )
        retired_tokens = (
            'gpt-6-astra',
            'gpt-6.1-sol',
            'Keep Luna out of defaults',
            'Sol 6.1',
            'Sol6.1',
            'Sol/Astra',
            'Astra medium',
            'Astra high',
            'Astra High',
            'Astra Medium',
        )
        for relative in checked_files:
            text = (ROOT / 'min-delivery' / relative).read_text()
            for token in retired_tokens:
                self.assertNotIn(token, text, f'{relative} still contains {token}')
        for relative in ('SKILL.md', 'README.md', 'references/runtime-adapters.md'):
            text = (ROOT / 'min-delivery' / relative).read_text()
            self.assertIn('gpt-6-luna', text, relative)
            self.assertIn('gpt-5.6-terra', text, relative)
            self.assertIn('Model: "inherit"', text, relative)
        skill = (ROOT / 'min-delivery/SKILL.md').read_text()
        self.assertIn('xhigh', skill)

    def test_unified_worktree_lifecycle_and_quarantine_contract(self):
        for rel in ('SKILL.md', 'README.md', 'evals/evals.json'):
            normalized = ' '.join((ROOT / 'min-delivery' / rel).read_text().split()).lower()
            for retired in (
                'automatically cleans up the isolated worktree directory',
                'automatically clean up the isolated worktree directory',
                'both clean up the isolated worktree directory',
                'worktree cleanup removes only the secondary worktree checkout directory',
            ):
                self.assertNotIn(retired, normalized, f'min-delivery/{rel} still contains retired phrase: {retired}')

        min_normalized = ' '.join((ROOT / 'min-delivery/SKILL.md').read_text().split())
        for required in (
            'Preserves the isolated worktree directory and local git branch intact on disk',
            'Preserves the isolated worktree directory and branch intact on disk for PR review',
            'refs/cleanworktree-backups/',
            'without `--force`',
        ):
            self.assertIn(required, min_normalized, f'min-delivery/SKILL.md missing phrase: {required}')

        ship_skill = (ROOT / 'ship-to-main/SKILL.md').read_text()
        for required in (
            'Preserve Feature Worktree Across Stage 6 Verification',
            '--role stage6-verify',
            'ACTIVE_FOREIGN_CUSTODY',
            'MALFORMED_CUSTODY',
            'pnpm plans:status',
            'scripts/delivery/resolve-plan-status.mjs',
            'scripts/delivery/close-merged-plan.mjs',
            '--head-sha',
            'push-scope',
            'conclusion: "skipped"',
        ):
            self.assertIn(required, ship_skill, f'ship-to-main/SKILL.md missing token: {required}')
        self.assertNotIn(_USERS_PREFIX, ship_skill)

        clean_skill = (ROOT / 'clean-worktree/SKILL.md').read_text()
        self.assertLessEqual(len(clean_skill.rstrip('\n').split('\n')), 190)
        for required in (
            '--quarantine',
            '--reason',
            '--superseded-by',
            '<ts>-<slug>-<pid>-<seq>',
            'ACTIVE_FOREIGN_CUSTODY',
            'MALFORMED_CUSTODY',
            'SKIP_VERIFY_WORKTREE',
            'stage6-verify',
            'verify-origin-main',
            '--require-merged',
            '--delete-remote-branch',
            'Batch-Reclaim All `ALREADY_MERGED_CLEAN` Worktrees First',
        ):
            self.assertIn(required, clean_skill, f'clean-worktree/SKILL.md missing token: {required}')
        self.assertNotIn(_USERS_PREFIX, clean_skill)

    def test_plans_linear_sync_skill_sdo_links_and_delivery_hooks(self):
        for skill_name in ALL_SKILLS:
            skill_dir = ROOT / skill_name
            self.assertTrue(skill_dir.is_dir(), f'missing skill directory: {skill_name}')
            md_files = sorted(skill_dir.rglob('*.md'))
            self.assertTrue(md_files, f'no markdown files in {skill_name}')
            for md_file in md_files:
                content = md_file.read_text()
                self.assertNotIn(_USERS_PREFIX, content, f'{md_file} contains workstation user path')
                self.assertNotIn(_HOME_PREFIX, content, f'{md_file} contains workstation home path')
            skill_doc = (skill_dir / 'SKILL.md').read_text()
            fm_match = re.match(r'\A---\n(.*?)\n---\n', skill_doc, re.DOTALL)
            self.assertIsNotNone(fm_match, f'{skill_name}/SKILL.md missing YAML frontmatter')
            fm = fm_match.group(1)
            self.assertLessEqual(len(fm), 1024, f'{skill_name}/SKILL.md frontmatter exceeds 1024 bytes')
            self.assertRegex(fm, rf'(?m)^name:\s*{re.escape(skill_name)}\s*$')
            sdo_desc = re.search(r'(?m)^description:\s*"?([^"\n]+)"?\s*$', fm)
            self.assertIsNotNone(sdo_desc, f'{skill_name}/SKILL.md missing description')
            self.assertTrue(sdo_desc.group(1).startswith('Use when '),
                            f'{skill_name}/SKILL.md description must start with "Use when "')

        pls_skill_path = ROOT / 'plans-linear-sync/SKILL.md'
        self.assertTrue(pls_skill_path.is_file(), 'missing plans-linear-sync/SKILL.md')
        pls_skill = pls_skill_path.read_text()
        fm_match = re.match(r'\A---\n(.*?)\n---\n', pls_skill, re.DOTALL)
        self.assertIsNotNone(fm_match, 'plans-linear-sync/SKILL.md missing YAML frontmatter')
        frontmatter = fm_match.group(1)
        self.assertLessEqual(len(frontmatter), 1024)
        self.assertRegex(frontmatter, r'(?m)^name:\s*plans-linear-sync\s*$')
        desc_match = re.search(r'(?m)^description:\s*"?([^"\n]+)"?\s*$', frontmatter)
        self.assertIsNotNone(desc_match, 'plans-linear-sync/SKILL.md missing description field')
        description = desc_match.group(1)
        self.assertTrue(description.startswith('Use when '), f'SDO description must start with "Use when ": {description}')
        self.assertLessEqual(len(description), 500)

        pls_links = re.findall(r'\[[^\]]+\]\(([^)]+)\)', pls_skill)
        self.assertIn('references/schema-and-mappings.md', [link.split('#', 1)[0] for link in pls_links])
        for token in (
            '--local-only',
            'includeArchived',
            'LINEAR_API_KEY',
            '--workspace-dir',
            '--all',
            'install_skill.py',
            'mcp-plan',
            'mcp-verify',
            '$PARENT_UUID:',
            'save_issue',
            'save_comment',
            'list_issues',
            'list_issue_statuses',
        ):
            self.assertIn(token, pls_skill, f'plans-linear-sync/SKILL.md missing token: {token}')

        schema_ref_path = ROOT / 'plans-linear-sync/references/schema-and-mappings.md'
        self.assertTrue(schema_ref_path.is_file(), 'missing plans-linear-sync/references/schema-and-mappings.md')
        schema_ref = schema_ref_path.read_text()
        for token in (
            '.agents/plans-linear.json',
            '.agents/plans-linear-seed.json',
            '<!-- plans-linear:start -->',
            '<!-- plans-linear:end -->',
            '<!-- plans-linear-sync:v1',
            '<!-- plans-linear-receipt:v1',
            'CONFLICT_AMBIGUOUS_BINDING',
            'CONFLICT_INCOMPLETE_SNAPSHOT',
        ):
            self.assertIn(token, schema_ref, f'schema-and-mappings.md missing token: {token}')

        for hook_owner in ('min-delivery', 'ship-to-main'):
            hook_doc = (ROOT / hook_owner / 'SKILL.md').read_text()
            self.assertNotIn('../plans-linear-sync', hook_doc,
                             f'{hook_owner}/SKILL.md must not link relatively to ../plans-linear-sync')
            for required in (
                '.agents/plans-linear.json',
                '.agents/skills/plans-linear-sync/scripts/sync_plans_linear.py',
                '--plan',
                'LINEAR_SYNC_SKIPPED',
                'delivery-ledger.md',
            ):
                self.assertIn(required, hook_doc, f'{hook_owner}/SKILL.md missing hook token: {required}')

    def test_linear_session_report_contract(self):
        skill = (ROOT / 'min-delivery/SKILL.md').read_text()
        for phrase in ('references/linear-session-report.md', '[Report]', '--no-report',
                       '--new-report', 'linear-session-report.py', 'Linear report:'):
            self.assertIn(phrase, skill, f'min-delivery/SKILL.md missing {phrase}')
        ref = (ROOT / 'min-delivery/references/linear-session-report.md').read_text()
        for phrase in ('Linear Report Target:', 'prepare init', 'prepare step',
                       'prepare blocker', 'prepare finalize', 'prepare rebind',
                       '--allow-degraded', 'controller-owned'):
            self.assertIn(phrase, ref, f'linear-session-report.md missing {phrase}')
        self.assertNotIn(_USERS_PREFIX, ref)
        self.assertNotIn(_HOME_PREFIX, ref)
        readme = (ROOT / 'min-delivery/README.md').read_text()
        for phrase in ('--no-report', '--new-report', '[Report]'):
            self.assertIn(phrase, readme, f'min-delivery/README.md missing {phrase}')
        data = json.loads((ROOT / 'min-delivery/evals/evals.json').read_text())
        cases = {case['id']: case for case in data['evals']}
        for case_id in ('linear-report-session-lifecycle',
                        'linear-report-opt-out-and-check',
                        'linear-report-resume-reuse'):
            self.assertIn(case_id, cases)
            self.assertTrue(cases[case_id]['assertions'])

    def test_auto_recommended_selected_answers_compaction_and_unified_retry(self):
        auto_ref = ROOT / 'min-delivery/references/auto-recommended.md'
        self.assertTrue(auto_ref.is_file(), 'missing min-delivery/references/auto-recommended.md')
        auto_text = auto_ref.read_text()
        self.assertLessEqual(len(auto_text.rstrip('\n').split('\n')), 130)
        for token in ('Tier 1', 'Tier 2', 'Tier 3', 'Selected Answers',
                      'auto-recommended', 'user-selected', 'project-default', '--interactive'):
            self.assertIn(token, auto_text, f'auto-recommended.md missing {token}')

        openai_yaml = ROOT / 'min-delivery/agents/openai.yaml'
        self.assertTrue(openai_yaml.is_file(), 'missing min-delivery/agents/openai.yaml')
        yaml_text = openai_yaml.read_text()
        self.assertIn('allow_implicit_invocation: true', yaml_text)
        self.assertIn('$min-delivery', yaml_text)

        skill_path = ROOT / 'min-delivery/SKILL.md'
        self.assertLess(len(skill_path.read_bytes()), 30_000, 'min-delivery/SKILL.md must stay < 30,000 bytes')
        skill_text = skill_path.read_text()
        for token in ('references/auto-recommended.md', '**Selected answers:**'):
            self.assertIn(token, skill_text, f'min-delivery/SKILL.md missing {token}')

        next_step = (ROOT / 'next-step/SKILL.md').read_text()
        self.assertIn('**Selected answers:**', next_step)
        self.assertIn('up to 2 repairs, then read-only advice, then 1 more', next_step)
        self.assertNotIn('Max 1 repair', next_step)

        for rel in ('SKILL.md', 'README.md', 'references/runtime-adapters.md', 'references/follow-up-loop.md'):
            doc = (ROOT / 'min-delivery' / rel).read_text()
            for retired in ('one cause-aligned automatic repair', 'one cause-aligned repair',
                            'one-repair recurrence stop', 'loop-wide one-repair',
                            'except for follow-up loop items'):
                self.assertNotIn(retired, doc, f'min-delivery/{rel} contains retired retry phrase: {retired}')

        stage_roles = (ROOT / 'min-delivery/references/stage-roles.md').read_text().lower()
        self.assertIn('selected defaults', stage_roles)

    def test_sibling_openai_yaml_and_ship_preflight_tokens(self):
        explicit_only = {'ship-to-main', 'clean-worktree', 'clean-prs', 'one-gate', 'ship-and-clean', 'auto-deliver-plan'}
        for skill in ALL_SKILLS:
            yaml_path = ROOT / skill / 'agents/openai.yaml'
            self.assertTrue(yaml_path.is_file(), f'missing openai.yaml for {skill}')
            yaml_text = yaml_path.read_text()
            self.assertRegex(
                yaml_text,
                r'(?m)^interface:\n  display_name: ".+"\n  short_description: ".+"\n  default_prompt: ".*\$',
            )
            self.assertIn(f'${skill}', yaml_text)
            expected_imp = 'false' if skill in explicit_only else 'true'
            self.assertIn(f'allow_implicit_invocation: {expected_imp}', yaml_text)
        ship = (ROOT / 'ship-to-main/SKILL.md').read_text()
        for token in ('--strict-verification', '--format-pr-block', 'preflight', 'Selected answers'):
            self.assertIn(token, ship)
        for sibling in ('clean-worktree', 'clean-prs'):
            self.assertIn('Selected answers', (ROOT / sibling / 'SKILL.md').read_text())
        for portable in ('one-gate', 'ship-and-clean', 'audit-plan', 'auto-deliver-plan'):
            self.assertIn('Selected Answers', (ROOT / portable / 'SKILL.md').read_text())

    def test_portable_multi_repo_activation_headers(self):
        for name in ('ship-to-main', 'clean-worktree'):
            text = (ROOT / name / 'SKILL.md').read_text()
            self.assertNotIn('adapted for Inailso only', text, f'{name}/SKILL.md still blocks non-Inailso repos')
            self.assertNotIn('in the Inailso monorepo', text, f'{name}/SKILL.md description still scoped to Inailso only')
            for required in (
                'across Git repositories',
                'project-contract.md',
                'git rev-parse --show-toplevel',
                'docs/min-delivery.md',
                '.github/workflows',
                'worktree-preflight.py',
                'https://github.com/quan25211ot0433/monorepoInailsokit/blob/main/docs/min-delivery.md',
            ):
                self.assertIn(required, text, f'{name}/SKILL.md missing portable contract token: {required}')


if __name__ == '__main__':
    unittest.main()
