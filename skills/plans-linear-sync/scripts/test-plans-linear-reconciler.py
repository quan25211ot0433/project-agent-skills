#!/usr/bin/env python3
"""Unit tests for pure Plans-to-Linear reconciler, 3-tier bindings, and description fences."""
from dataclasses import dataclass
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import reconciler  # noqa: E402


@dataclass(frozen=True)
class FakePhase:
    phase_id: str
    phase_num: str
    title: str
    rel_path: str
    effective_status: str
    tasks_checked: int
    tasks_total: int
    summary_line: str


@dataclass(frozen=True)
class FakePlan:
    repo_key: str
    plan_id: str
    title: str
    rel_path: str
    is_archived: bool
    declared_status: str
    effective_status: str
    priority_code: str
    branch: str
    pr_number: int | None
    tasks_checked: int
    tasks_total: int
    criteria_checked: int
    criteria_total: int
    summary_line: str
    phases: tuple[FakePhase, ...] = ()
    parent_only: bool = False


WORKFLOW_STATES = (
    {'id': 'st-backlog', 'name': 'Backlog', 'type': 'backlog'},
    {'id': 'st-todo', 'name': 'Todo', 'type': 'unstarted'},
    {'id': 'st-progress', 'name': 'In Progress', 'type': 'started'},
    {'id': 'st-review', 'name': 'In Review', 'type': 'started'},
    {'id': 'st-done', 'name': 'Done', 'type': 'completed'},
    {'id': 'st-canceled', 'name': 'Canceled', 'type': 'canceled'},
)

REPO_KEY = 'quan25211ot0433/monorepoInailsokit'


def _make_plan(
    plan_id: str = '261129-1129-plans-linear-sync',
    title: str = 'Plans Linear Sync',
    effective_status: str = 'in_progress',
    priority_code: str = 'P1',
    branch: str = 'feat/plans-linear-sync',
    pr_number: int | None = 221,
    tasks_checked: int = 2,
    tasks_total: int = 6,
    criteria_checked: int = 1,
    criteria_total: int = 4,
    summary_line: str = 'Implement pure reconciler',
    phases: tuple[FakePhase, ...] = (),
    parent_only: bool = False,
) -> FakePlan:
    return FakePlan(
        repo_key=REPO_KEY,
        plan_id=plan_id,
        title=title,
        rel_path=f'plans/active/{plan_id}/plan.md',
        is_archived=False,
        declared_status=effective_status,
        effective_status=effective_status,
        priority_code=priority_code,
        branch=branch,
        pr_number=pr_number,
        tasks_checked=tasks_checked,
        tasks_total=tasks_total,
        criteria_checked=criteria_checked,
        criteria_total=criteria_total,
        summary_line=summary_line,
        phases=phases,
        parent_only=parent_only,
    )


def _apply_sync_plan_to_live(
    live_issues: list[reconciler.LinearIssue],
    sync_plan: reconciler.SyncPlan,
) -> list[reconciler.LinearIssue]:
    """Simulate Linear GraphQL execution of SyncPlan to produce post-apply live snapshot."""
    by_id = {issue.id: issue for issue in live_issues}
    ordered_ids = [issue.id for issue in live_issues]
    minted_parent_ids: dict[str, str] = {}
    seq = 9000

    for action in sync_plan.actions:
        if action.kind in ('create_parent', 'create_child'):
            seq += 1
            new_id = f'uuid-{seq}'
            new_ident = f'INA-{seq}'
            parent_id = action.parent_issue_id
            if parent_id is None and action.parent_key:
                parent_id = minted_parent_ids[action.parent_key]
            created = reconciler.LinearIssue(
                id=new_id,
                identifier=new_ident,
                title=action.title,
                description=action.description,
                state_id=action.state_id,
                state_name=action.state_name,
                state_type='',
                priority=action.priority if action.priority is not None else 0,
                parent_id=parent_id,
                comments=(action.comment_body,) if action.comment_body else (),
            )
            by_id[new_id] = created
            ordered_ids.append(new_id)
            if action.kind == 'create_parent':
                minted_parent_ids[action.key] = new_id
        elif action.kind == 'update':
            assert action.issue_id is not None
            prev = by_id[action.issue_id]
            parent_id = action.parent_issue_id
            if parent_id is None and action.parent_key and action.parent_key in minted_parent_ids:
                parent_id = minted_parent_ids[action.parent_key]
            if parent_id is None:
                parent_id = prev.parent_id
            comments = prev.comments + ((action.comment_body,) if action.comment_body else ())
            by_id[action.issue_id] = reconciler.LinearIssue(
                id=prev.id,
                identifier=prev.identifier,
                title=action.title,
                description=action.description,
                state_id=action.state_id,
                state_name=action.state_name,
                state_type=prev.state_type,
                priority=prev.priority if action.priority is None else action.priority,
                parent_id=parent_id,
                comments=comments,
            )
        else:
            raise AssertionError(f'Unexpected action kind: {action.kind}')

    return [by_id[iid] for iid in ordered_ids]


class ReconcilerTests(unittest.TestCase):
    def test_workflow_state_mapping_and_fallbacks(self):
        self.assertEqual(reconciler.resolve_workflow_state('pending', WORKFLOW_STATES), ('st-backlog', 'Backlog'))
        self.assertEqual(reconciler.resolve_workflow_state('blocked', WORKFLOW_STATES), ('st-todo', 'Todo'))
        self.assertEqual(
            reconciler.resolve_workflow_state('in_progress', WORKFLOW_STATES),
            ('st-progress', 'In Progress'),
        )
        self.assertEqual(
            reconciler.resolve_workflow_state('code_complete', WORKFLOW_STATES),
            ('st-review', 'In Review'),
        )
        self.assertEqual(reconciler.resolve_workflow_state('completed', WORKFLOW_STATES), ('st-done', 'Done'))
        self.assertEqual(reconciler.resolve_workflow_state('cancelled', WORKFLOW_STATES), ('st-canceled', 'Canceled'))

        # Fallback when 'In Review' and standard names are absent
        minimal_states = (
            {'id': 'b1', 'name': 'Icebox', 'type': 'backlog'},
            {'id': 'u1', 'name': 'Ready', 'type': 'unstarted'},
            {'id': 's1', 'name': 'Active Work', 'type': 'started'},
            {'id': 'c1', 'name': 'Shipped', 'type': 'completed'},
            {'id': 'x1', 'name': 'Dropped', 'type': 'canceled'},
        )
        self.assertEqual(reconciler.resolve_workflow_state('pending', minimal_states), ('b1', 'Icebox'))
        self.assertEqual(reconciler.resolve_workflow_state('blocked', minimal_states), ('u1', 'Ready'))
        self.assertEqual(reconciler.resolve_workflow_state('code_complete', minimal_states), ('s1', 'Active Work'))
        self.assertEqual(reconciler.resolve_workflow_state('completed', minimal_states), ('c1', 'Shipped'))
        self.assertEqual(reconciler.resolve_workflow_state('cancelled', minimal_states), ('x1', 'Dropped'))

        # Fallback for code_complete preferring 'In Progress' by name before generic 'started'
        no_review_states = (
            {'id': 's-other', 'name': 'Started Early', 'type': 'started'},
            {'id': 's-ip', 'name': 'In Progress', 'type': 'started'},
        )
        self.assertEqual(
            reconciler.resolve_workflow_state('code_complete', no_review_states),
            ('s-ip', 'In Progress'),
        )

    def test_three_tier_binding_and_byte_exact_fence_preservation(self):
        # Plan A: Tier 1 marker match (with existing prose above & below fence)
        plan_a = _make_plan(plan_id='261001-tier1-plan', title='Tier 1 Plan', effective_status='code_complete')
        above_prose = '## Operator Context\r\nKeep this exact checklist:\n- [x] Human note 1  \n\n'
        below_prose = '\n\n---\nFooter owned by human (do not strip trailing spaces)   \n'
        old_fenced = reconciler.merge_description_fence(
            '',
            {'repo': REPO_KEY, 'plan': plan_a.plan_id, 'phase': 'root', 'digest': '000000000000'},
            ['- **Source:** `old`'],
        )
        issue_a = reconciler.LinearIssue(
            id='uuid-a',
            identifier='INA-101',
            title='Custom Human Title A',
            description=f'{above_prose}{old_fenced}{below_prose}',
            state_id='st-progress',
            state_name='In Progress',
            state_type='started',
            priority=1,
        )

        # Plan B: Tier 2 legacy seed_map match (unfenced human description)
        plan_b = _make_plan(plan_id='261002-tier2-seed', title='Tier 2 Seeded', effective_status='completed')
        raw_human_b = 'Legacy issue context from October portfolio sync.\nSecond line with UTF-8: café.'
        issue_b = reconciler.LinearIssue(
            id='uuid-b',
            identifier='INA-102',
            title='[A01] Legacy Portfolio Title',
            description=raw_human_b,
            state_id='st-done',
            state_name='Done',
            state_type='completed',
            priority=3,
        )

        # Plan C: Tier 3 crash-recovery title match for parent + '[Phase 01]' child under bound parent
        phase_c1 = FakePhase(
            phase_id='phase-01-schema',
            phase_num='01',
            title='Schema Setup',
            rel_path='plans/active/261003-tier3-recover/phase-01-schema.md',
            effective_status='in_progress',
            tasks_checked=1,
            tasks_total=3,
            summary_line='Add migration',
        )
        phase_c2 = FakePhase(
            phase_id='phase-02-api',
            phase_num='02',
            title='API Layer',
            rel_path='plans/active/261003-tier3-recover/phase-02-api.md',
            effective_status='pending',
            tasks_checked=0,
            tasks_total=2,
            summary_line='Wire handlers',
        )
        plan_c = _make_plan(
            plan_id='261003-tier3-recover',
            title='Crash Recovery Plan',
            effective_status='in_progress',
            priority_code='P0',
            phases=(phase_c1, phase_c2),
        )
        issue_c_root = reconciler.LinearIssue(
            id='uuid-c-root',
            identifier='INA-103',
            title='[Plan] Crash Recovery Plan (261003-tier3-recover)',
            description='',
            state_id='st-progress',
            state_name='In Progress',
            state_type='started',
            priority=2,
        )
        issue_c_child1 = reconciler.LinearIssue(
            id='uuid-c-child1',
            identifier='INA-104',
            title='[Phase 01] Schema Setup (261003-tier3-recover)',
            description='Child notes',
            state_id='st-progress',
            state_name='In Progress',
            state_type='started',
            priority=2,
            parent_id='uuid-c-root',
        )

        seed_map = {'261002-tier2-seed#root': 'INA-102', '261099-missing#root': 'INA-9999'}
        live = [issue_a, issue_b, issue_c_root, issue_c_child1]

        bound_ids = reconciler.extract_bound_plan_ids(REPO_KEY, live, seed_map)
        self.assertEqual(
            bound_ids,
            {'261001-tier1-plan', '261002-tier2-seed', '261003-tier3-recover'},
        )

        sync_plan = reconciler.reconcile_project(
            repo_key=REPO_KEY,
            project='inailso',
            team_key='INA',
            plans=[plan_a, plan_b, plan_c],
            live_issues=live,
            workflow_states=WORKFLOW_STATES,
            seed_map=seed_map,
        )
        self.assertEqual(sync_plan.conflicts, ())

        # Action order: create_parent (none here) -> create_child (phase_c2) -> update (a, b, c_root, c_child1)
        kinds = [a.kind for a in sync_plan.actions]
        self.assertEqual(kinds, ['create_child', 'update', 'update', 'update', 'update'])

        create_c2 = sync_plan.actions[0]
        self.assertEqual(create_c2.key, '261003-tier3-recover#phase-02-api')
        self.assertEqual(create_c2.parent_issue_id, 'uuid-c-root')
        self.assertEqual(create_c2.parent_key, '261003-tier3-recover#root')
        self.assertEqual(create_c2.priority, 1)  # P0 -> 1 on create
        self.assertEqual(create_c2.title, '[Phase 02] API Layer (261003-tier3-recover)')

        by_key = {a.key: a for a in sync_plan.actions}

        # Tier 1 update: preserves above & below prose byte-for-byte, human title, and priority=None
        upd_a = by_key['261001-tier1-plan#root']
        self.assertEqual(upd_a.issue_id, 'uuid-a')
        self.assertEqual(upd_a.title, 'Custom Human Title A')
        self.assertIsNone(upd_a.priority)
        self.assertEqual(upd_a.state_id, 'st-review')
        self.assertTrue(upd_a.description.startswith(above_prose + reconciler.FENCE_START))
        self.assertTrue(upd_a.description.endswith(reconciler.FENCE_END + below_prose))
        parsed_a = reconciler.parse_fence_marker(upd_a.description)
        self.assertEqual(parsed_a['digest'], upd_a.digest)
        self.assertEqual(parsed_a['plan'], '261001-tier1-plan')

        # Tier 2 update: appends \n\n + fence preserving raw_human_b byte-for-byte, no transition comment (Done->Done)
        upd_b = by_key['261002-tier2-seed#root']
        self.assertEqual(upd_b.issue_identifier, 'INA-102')
        self.assertTrue(upd_b.description.startswith(raw_human_b + '\n\n' + reconciler.FENCE_START))
        self.assertIsNone(upd_b.comment_body)
        self.assertIsNone(upd_b.priority)

    def test_second_run_strict_idempotency_produces_zero_actions(self):
        phase_1 = FakePhase(
            phase_id='phase-01-core',
            phase_num='01',
            title='Core Reconciler',
            rel_path='plans/active/261129-idem/phase-01-core.md',
            effective_status='in_progress',
            tasks_checked=2,
            tasks_total=4,
            summary_line='Halfway there',
        )
        plan = _make_plan(
            plan_id='261129-idem',
            title='Idempotency Plan',
            effective_status='in_progress',
            priority_code='P2',
            phases=(phase_1,),
        )

        # First run against empty project: creates parent then child
        first = reconciler.reconcile_project(
            repo_key=REPO_KEY,
            project='inailso',
            team_key='INA',
            plans=[plan],
            live_issues=(),
            workflow_states=WORKFLOW_STATES,
            seed_map={},
        )
        self.assertEqual([a.kind for a in first.actions], ['create_parent', 'create_child'])
        self.assertEqual(first.actions[0].priority, 3)  # P2 -> 3
        self.assertIsNone(first.actions[0].comment_body)
        self.assertIsNone(first.actions[1].comment_body)
        self.assertEqual(first.noop_keys, ())

        # Apply actions and feed resulting LinearIssue snapshot into second run
        post_live = _apply_sync_plan_to_live([], first)
        second = reconciler.reconcile_project(
            repo_key=REPO_KEY,
            project='inailso',
            team_key='INA',
            plans=[plan],
            live_issues=post_live,
            workflow_states=WORKFLOW_STATES,
            seed_map={},
        )
        self.assertEqual(second.actions, ())
        self.assertEqual(second.conflicts, ())
        self.assertEqual(
            set(second.noop_keys),
            {'261129-idem#root', '261129-idem#phase-01-core'},
        )

        # Also verify MCP-style empty state_id snapshot stays NOOP when state_name matches
        mcp_style_live = [
            reconciler.LinearIssue(
                id=iss.id,
                identifier=iss.identifier,
                title=iss.title,
                description=iss.description,
                state_id='',
                state_name=iss.state_name,
                state_type='started',
                priority=iss.priority,
                parent_id=iss.parent_id,
                comments=iss.comments,
            )
            for iss in post_live
        ]
        second_mcp = reconciler.reconcile_project(
            repo_key=REPO_KEY,
            project='inailso',
            team_key='INA',
            plans=[plan],
            live_issues=mcp_style_live,
            workflow_states=WORKFLOW_STATES,
            seed_map={},
        )
        self.assertEqual(second_mcp.actions, ())
        self.assertEqual(len(second_mcp.noop_keys), 2)

    def test_transition_and_checkpoint_receipt_comments_deduplicate(self):
        plan_initial = _make_plan(
            plan_id='261129-comments',
            title='Comment Receipt Plan',
            effective_status='in_progress',
            tasks_checked=1,
            tasks_total=3,
        )
        created = reconciler.reconcile_project(
            REPO_KEY, 'inailso', 'INA', [plan_initial], (), WORKFLOW_STATES
        )
        live = _apply_sync_plan_to_live([], created)

        # Transition from In Progress -> Done emits receipt comment once
        plan_done = _make_plan(
            plan_id='261129-comments',
            title='Comment Receipt Plan',
            effective_status='completed',
            tasks_checked=3,
            tasks_total=3,
        )
        trans_sync = reconciler.reconcile_project(
            REPO_KEY, 'inailso', 'INA', [plan_done], live, WORKFLOW_STATES
        )
        self.assertEqual(len(trans_sync.actions), 1)
        upd = trans_sync.actions[0]
        expected_receipt = (
            f'<!-- plans-linear-receipt:v1 {{"digest":"{upd.digest}","to_state":"Done"}} -->'
        )
        self.assertIsNotNone(upd.comment_body)
        self.assertIn(expected_receipt, upd.comment_body)

        # Simulate partial failure where comment was posted on Linear, but issue state remained 'In Progress'
        partially_updated_issue = reconciler.LinearIssue(
            id=live[0].id,
            identifier=live[0].identifier,
            title=live[0].title,
            description=live[0].description,
            state_id='st-progress',
            state_name='In Progress',
            state_type='started',
            priority=live[0].priority,
            comments=(upd.comment_body,),
        )
        retry_sync = reconciler.reconcile_project(
            REPO_KEY, 'inailso', 'INA', [plan_done], [partially_updated_issue], WORKFLOW_STATES
        )
        self.assertEqual(len(retry_sync.actions), 1)
        self.assertIsNone(retry_sync.actions[0].comment_body)

        # Checkpoint comment when state stays 'In Progress' and comment_checkpoints=True
        plan_step2 = _make_plan(
            plan_id='261129-comments',
            title='Comment Receipt Plan',
            effective_status='in_progress',
            tasks_checked=2,
            tasks_total=3,
        )
        no_ckpt = reconciler.reconcile_project(
            REPO_KEY, 'inailso', 'INA', [plan_step2], live, WORKFLOW_STATES, comment_checkpoints=False
        )
        self.assertIsNone(no_ckpt.actions[0].comment_body)

        with_ckpt = reconciler.reconcile_project(
            REPO_KEY, 'inailso', 'INA', [plan_step2], live, WORKFLOW_STATES, comment_checkpoints=True
        )
        self.assertIsNotNone(with_ckpt.actions[0].comment_body)
        self.assertIn(
            f'<!-- plans-linear-receipt:v1 {{"digest":"{with_ckpt.actions[0].digest}","to_state":"In Progress"}} -->',
            with_ckpt.actions[0].comment_body,
        )

    def test_unmapped_linear_issues_are_preserved_untouched(self):
        plan = _make_plan(plan_id='261129-mapped', title='Mapped Plan', effective_status='pending', priority_code='')
        unmapped_bug = reconciler.LinearIssue(
            id='uuid-1408',
            identifier='INA-1408',
            title='Ad-hoc production bug report',
            description='Reported by support team',
            state_id='st-todo',
            state_name='Todo',
            state_type='unstarted',
            priority=1,
        )
        unmapped_deploy = reconciler.LinearIssue(
            id='uuid-deploy',
            identifier='INA-1501',
            title='Dev Deploy abc12345 smoke checklist',
            description='- [ ] Verify login',
            state_id='st-progress',
            state_name='In Progress',
            state_type='started',
            priority=2,
        )

        sync_plan = reconciler.reconcile_project(
            REPO_KEY,
            'inailso',
            'INA',
            [plan],
            [unmapped_deploy, unmapped_bug],
            WORKFLOW_STATES,
        )
        self.assertEqual(sync_plan.preserved_unmapped_ids, ('INA-1408', 'INA-1501'))
        self.assertEqual(len(sync_plan.actions), 1)
        self.assertEqual(sync_plan.actions[0].kind, 'create_parent')
        self.assertEqual(sync_plan.actions[0].priority, 0)

    def test_incomplete_snapshot_and_ambiguous_binding_conflicts(self):
        phase = FakePhase(
            phase_id='phase-01-init',
            phase_num='01',
            title='Init',
            rel_path='plans/active/261129-missing/phase-01-init.md',
            effective_status='pending',
            tasks_checked=0,
            tasks_total=1,
            summary_line='',
        )
        unmatched_plan = _make_plan(plan_id='261129-missing', title='Missing In Partial Snapshot', phases=(phase,))

        # 1. Incomplete snapshot refuses create_parent and create_child
        incomplete = reconciler.reconcile_project(
            REPO_KEY,
            'inailso',
            'INA',
            [unmatched_plan],
            live_issues=(),
            workflow_states=WORKFLOW_STATES,
            snapshot_complete=False,
        )
        self.assertEqual(incomplete.actions, ())
        self.assertIn('CONFLICT_INCOMPLETE_SNAPSHOT:261129-missing#root', incomplete.conflicts)
        self.assertIn('CONFLICT_INCOMPLETE_SNAPSHOT:261129-missing#phase-01-init', incomplete.conflicts)

        # 2. Duplicate Tier 1 markers & duplicate Tier 3 child matches emit CONFLICT_AMBIGUOUS_BINDING
        dup_plan = _make_plan(plan_id='261129-dup-marker', title='Dup Marker Plan')
        dup_desc = reconciler.merge_description_fence(
            '',
            {'repo': REPO_KEY, 'plan': '261129-dup-marker', 'phase': 'root', 'digest': 'aaaaaaaaaaaa'},
            [],
        )
        dup_issue_1 = reconciler.LinearIssue(
            id='u-dup-1', identifier='INA-201', title='Dup 1', description=dup_desc,
            state_id='st-progress', state_name='In Progress', state_type='started',
        )
        dup_issue_2 = reconciler.LinearIssue(
            id='u-dup-2', identifier='INA-202', title='Dup 2', description=dup_desc,
            state_id='st-progress', state_name='In Progress', state_type='started',
        )

        child_ambig_phase = FakePhase(
            phase_id='phase-01-ambig',
            phase_num='01',
            title='Ambiguous Child',
            rel_path='plans/active/261129-child-ambig/phase-01-ambig.md',
            effective_status='in_progress',
            tasks_checked=1,
            tasks_total=2,
            summary_line='',
        )
        child_ambig_plan = _make_plan(
            plan_id='261129-child-ambig', title='Parent Clean Child Ambig', phases=(child_ambig_phase,)
        )
        clean_parent = reconciler.LinearIssue(
            id='u-parent', identifier='INA-300',
            title='[Plan] Parent Clean Child Ambig (261129-child-ambig)',
            description='', state_id='st-progress', state_name='In Progress', state_type='started',
        )
        ambig_child_1 = reconciler.LinearIssue(
            id='u-c1', identifier='INA-301', title='[01.1] Subtask A', description='',
            state_id='st-progress', state_name='In Progress', state_type='started', parent_id='u-parent',
        )
        ambig_child_2 = reconciler.LinearIssue(
            id='u-c2', identifier='INA-302', title='[01.2] Subtask B', description='',
            state_id='st-progress', state_name='In Progress', state_type='started', parent_id='u-parent',
        )
        bystander = reconciler.LinearIssue(
            id='u-safe', identifier='INA-999', title='Unrelated Triage Issue', description='',
            state_id='st-backlog', state_name='Backlog', state_type='backlog',
        )

        ambig_sync = reconciler.reconcile_project(
            REPO_KEY,
            'inailso',
            'INA',
            [dup_plan, child_ambig_plan],
            live_issues=[dup_issue_1, dup_issue_2, clean_parent, ambig_child_1, ambig_child_2, bystander],
            workflow_states=WORKFLOW_STATES,
            snapshot_complete=True,
        )
        self.assertIn('CONFLICT_AMBIGUOUS_BINDING:261129-dup-marker#root', ambig_sync.conflicts)
        self.assertIn('CONFLICT_AMBIGUOUS_BINDING:261129-child-ambig#phase-01-ambig', ambig_sync.conflicts)
        # Conflicted issues are NOT reported as preserved_unmapped_ids; only true bystander is
        self.assertEqual(ambig_sync.preserved_unmapped_ids, ('INA-999',))
        # Neither conflicted key emits create or update actions
        action_keys = {a.key for a in ambig_sync.actions}
        self.assertNotIn('261129-dup-marker#root', action_keys)
        self.assertNotIn('261129-child-ambig#phase-01-ambig', action_keys)

        # 3. Two seed_map keys contending on the SAME Linear issue must evict BOTH keys (zero updates)
        contend_plan_1 = _make_plan(plan_id='261129-seed-contend-a', title='Contend A')
        contend_plan_2 = _make_plan(plan_id='261129-seed-contend-b', title='Contend B')
        shared_seed_issue = reconciler.LinearIssue(
            id='u-shared-seed',
            identifier='INA-777',
            title='Legacy Issue',
            description='Legacy human body',
            state_id='st-progress',
            state_name='In Progress',
            state_type='started',
        )
        contend_sync = reconciler.reconcile_project(
            REPO_KEY,
            'inailso',
            'INA',
            [contend_plan_1, contend_plan_2],
            live_issues=[shared_seed_issue],
            workflow_states=WORKFLOW_STATES,
            seed_map={
                '261129-seed-contend-a#root': 'INA-777',
                '261129-seed-contend-b#root': 'INA-777',
            },
        )
        self.assertEqual(contend_sync.actions, ())
        self.assertIn('CONFLICT_AMBIGUOUS_BINDING:261129-seed-contend-a#root', contend_sync.conflicts)
        self.assertIn('CONFLICT_AMBIGUOUS_BINDING:261129-seed-contend-b#root', contend_sync.conflicts)
        self.assertEqual(contend_sync.preserved_unmapped_ids, ())

    def test_sync_titles_priority_codes_and_malformed_fences(self):
        self.assertIsNone(reconciler.parse_fence_marker(''))
        self.assertIsNone(reconciler.parse_fence_marker('<!-- plans-linear:start --> unclosed'))
        self.assertIsNone(
            reconciler.parse_fence_marker(
                f'{reconciler.FENCE_START}\n<!-- plans-linear-sync:v1 [1,2,3] -->\n{reconciler.FENCE_END}'
            )
        )
        self.assertIsNone(
            reconciler.parse_fence_marker(
                f'{reconciler.FENCE_START}\n<!-- plans-linear-sync:v1 {{bad json}} -->\n{reconciler.FENCE_END}'
            )
        )

        # Verify orphan '[Phase 01] ... (<plan_id>)' issue is NOT bound as root in Tier 3
        plan_p3 = _make_plan(plan_id='261129-prio3', title='Low Prio Plan', priority_code='P3')
        orphan_phase_issue = reconciler.LinearIssue(
            id='u-orphan',
            identifier='INA-401',
            title='[Phase 01] Some Child (261129-prio3)',
            description='',
            state_id='st-progress',
            state_name='In Progress',
            state_type='started',
        )
        sync_p3 = reconciler.reconcile_project(
            REPO_KEY, 'inailso', 'INA', [plan_p3], [orphan_phase_issue], WORKFLOW_STATES
        )
        self.assertEqual(len(sync_p3.actions), 1)
        self.assertEqual(sync_p3.actions[0].kind, 'create_parent')
        self.assertEqual(sync_p3.actions[0].priority, 4)  # P3 -> 4
        self.assertEqual(sync_p3.preserved_unmapped_ids, ('INA-401',))

        # Verify sync_titles=True updates an otherwise converged issue whose title was edited
        post_live = _apply_sync_plan_to_live([], sync_p3)
        renamed_live = [
            reconciler.LinearIssue(
                id=post_live[0].id,
                identifier=post_live[0].identifier,
                title='Manually Renamed Title',
                description=post_live[0].description,
                state_id=post_live[0].state_id,
                state_name=post_live[0].state_name,
                state_type=post_live[0].state_type,
                priority=post_live[0].priority,
            )
        ]
        keep_title = reconciler.reconcile_project(
            REPO_KEY, 'inailso', 'INA', [plan_p3], renamed_live, WORKFLOW_STATES, sync_titles=False
        )
        self.assertEqual(keep_title.actions, ())
        self.assertEqual(keep_title.noop_keys, ('261129-prio3#root',))

        force_title = reconciler.reconcile_project(
            REPO_KEY, 'inailso', 'INA', [plan_p3], renamed_live, WORKFLOW_STATES, sync_titles=True
        )
        self.assertEqual(len(force_title.actions), 1)
        self.assertEqual(force_title.actions[0].kind, 'update')
        self.assertEqual(force_title.actions[0].title, '[Plan] Low Prio Plan (261129-prio3)')

    def test_standalone_fence_matching_and_inline_marker_sanitization(self):
        # Inline mentions of <!-- plans-linear:start --> and <!-- plans-linear:end --> in human prose
        # must NOT be mistaken for standalone fence boundaries!
        human_prose = (
            'Operator note: keep `<!-- plans-linear:start -->` and `<!-- plans-linear:end -->` '
            'documented inline without breaking the real fence below.'
        )
        self.assertIsNone(reconciler.parse_fence_marker(human_prose))

        plan = _make_plan(
            plan_id='261129-fence-escape',
            title='Fence Escape Plan',
            effective_status='in_progress',
            summary_line='Handle literal <!-- plans-linear:end --> and <!-- plans-linear:start --> safely',
        )
        old_fence = reconciler.merge_description_fence(
            '',
            {'repo': REPO_KEY, 'plan': plan.plan_id, 'phase': 'root', 'digest': '000000000000'},
            ['- **Source:** `old`'],
        )
        existing_issue = reconciler.LinearIssue(
            id='u-fence-1',
            identifier='INA-555',
            title='[Plan] Fence Escape Plan (261129-fence-escape)',
            description=f'{human_prose}\n\n{old_fence}\n\nTrailing `<!-- plans-linear:end -->` note.',
            state_id='st-progress',
            state_name='In Progress',
            state_type='started',
        )
        first = reconciler.reconcile_project(
            REPO_KEY, 'inailso', 'INA', [plan], [existing_issue], WORKFLOW_STATES
        )
        self.assertEqual(len(first.actions), 1)
        updated_desc = first.actions[0].description
        self.assertTrue(updated_desc.startswith(f'{human_prose}\n\n{reconciler.FENCE_START}\n'))
        self.assertTrue(updated_desc.endswith(f'\n{reconciler.FENCE_END}\n\nTrailing `<!-- plans-linear:end -->` note.'))
        self.assertIn('<!- - plans-linear:end -->', updated_desc)
        self.assertIn('<!- - plans-linear:start -->', updated_desc)

        # Second run must parse the updated standalone fence cleanly and converge with 0 actions
        post_live = _apply_sync_plan_to_live([existing_issue], first)
        second = reconciler.reconcile_project(
            REPO_KEY, 'inailso', 'INA', [plan], post_live, WORKFLOW_STATES
        )
        self.assertEqual(second.actions, ())
        self.assertEqual(second.noop_keys, ('261129-fence-escape#root',))

    def test_linear_prosemirror_indented_fence_and_same_num_phase_disambiguation(self):
        ph_a = FakePhase('phase-01-blocker-resolution', '01', 'Blocker Resolution', 'plans/active/x/phase-01-blocker-resolution.md', 'in_progress', 1, 2, 'Resolve blockers')
        ph_b = FakePhase('phase-01-dependency-matrix', '01', 'Dependency Matrix', 'plans/active/x/phase-01-dependency-matrix.md', 'in_progress', 1, 2, 'Build matrix')
        plan = _make_plan(
            plan_id='261106-1554-upstream-security-migration',
            title='Upstream Security Migration',
            effective_status='in_progress',
            phases=(ph_a, ph_b),
        )
        init_plan = reconciler.reconcile_project(
            REPO_KEY, 'inailso', 'INA', [plan], [], WORKFLOW_STATES
        )
        created_live = _apply_sync_plan_to_live([], init_plan)
        # Simulate Linear ProseMirror re-serializing bullets with '* ' and indenting FENCE_END by 2 spaces
        prosemirror_live = [
            reconciler.LinearIssue(
                id=iss.id,
                identifier=iss.identifier,
                title=iss.title,
                description=iss.description.replace('\n- **', '\n* **').replace(
                    f'\n{reconciler.FENCE_END}', f'\n  {reconciler.FENCE_END}'
                ),
                state_id=iss.state_id,
                state_name=iss.state_name,
                state_type=iss.state_type,
                priority=iss.priority,
                parent_id=iss.parent_id,
            )
            for iss in created_live
        ]
        readback = reconciler.reconcile_project(
            REPO_KEY, 'inailso', 'INA', [plan], prosemirror_live, WORKFLOW_STATES
        )
        self.assertEqual(readback.conflicts, ())
        self.assertEqual(readback.actions, ())
        self.assertEqual(len(readback.noop_keys), 3)

        # Also verify Tier 3 crash recovery disambiguates two [Phase 01] siblings by phase title
        unmarked_live = [
            reconciler.LinearIssue(
                id=iss.id,
                identifier=iss.identifier,
                title=iss.title,
                description='No fence yet',
                state_id=iss.state_id,
                state_name=iss.state_name,
                state_type=iss.state_type,
                priority=iss.priority,
                parent_id=iss.parent_id,
            )
            for iss in created_live
        ]
        recovered = reconciler.reconcile_project(
            REPO_KEY, 'inailso', 'INA', [plan], unmarked_live, WORKFLOW_STATES
        )
        self.assertEqual(recovered.conflicts, ())
        self.assertEqual([a.kind for a in recovered.actions], ['update', 'update', 'update'])

    def test_parent_only_plan_rolls_up_phases_without_creating_child_issues(self):
        screen_ph_1 = FakePhase(
            phase_id='phase-01-spec',
            phase_num='01',
            title='Spec',
            rel_path='plans/active/260729-0710-s001-license-setup/phase-01-spec.md',
            effective_status='completed',
            tasks_checked=2,
            tasks_total=2,
            summary_line='Spec complete',
        )
        screen_ph_2_prog = FakePhase(
            phase_id='phase-02-ui',
            phase_num='02',
            title='UI',
            rel_path='plans/active/260729-0710-s001-license-setup/phase-02-ui.md',
            effective_status='in_progress',
            tasks_checked=1,
            tasks_total=2,
            summary_line='Wire screen',
        )
        screen_plan = _make_plan(
            plan_id='260729-0710-s001-license-setup',
            title='S001 License Setup Migration',
            effective_status='in_progress',
            phases=(screen_ph_1, screen_ph_2_prog),
            parent_only=True,
        )

        core_ph_1 = FakePhase(
            phase_id='phase-01-db',
            phase_num='01',
            title='Database',
            rel_path='plans/active/260729-1136-core-arch/phase-01-db.md',
            effective_status='completed',
            tasks_checked=3,
            tasks_total=3,
            summary_line='Schema ready',
        )
        core_ph_2 = FakePhase(
            phase_id='phase-02-api',
            phase_num='02',
            title='API',
            rel_path='plans/active/260729-1136-core-arch/phase-02-api.md',
            effective_status='in_progress',
            tasks_checked=1,
            tasks_total=4,
            summary_line='Build endpoints',
        )
        core_plan = _make_plan(
            plan_id='260729-1136-core-arch',
            title='Core Architecture',
            effective_status='in_progress',
            phases=(core_ph_1, core_ph_2),
            parent_only=False,
        )

        # First run on mixed batch: screen plan -> 1 create_parent + 0 create_child;
        # core plan -> 1 create_parent + 2 create_child
        first = reconciler.reconcile_project(
            repo_key='minduc2020/hqPosAppV2',
            project='hqposappv2',
            team_key='INA',
            plans=[screen_plan, core_plan],
            live_issues=(),
            workflow_states=WORKFLOW_STATES,
            snapshot_complete=True,
        )
        self.assertEqual(first.conflicts, ())
        screen_actions = [a for a in first.actions if a.plan_id == screen_plan.plan_id]
        core_actions = [a for a in first.actions if a.plan_id == core_plan.plan_id]
        self.assertEqual([a.kind for a in screen_actions], ['create_parent'])
        self.assertEqual(
            [a.kind for a in core_actions],
            ['create_parent', 'create_child', 'create_child'],
        )
        self.assertIn('* **Phases:** `1/2 completed`', screen_actions[0].description)
        desc_lines = screen_actions[0].description.splitlines()
        lifecycle_idx = next(i for i, ln in enumerate(desc_lines) if '**Lifecycle:**' in ln)
        self.assertEqual(desc_lines[lifecycle_idx + 1], '* **Phases:** `1/2 completed`')
        self.assertNotIn('**Phases:**', core_actions[0].description)

        # Empty-phases parent_only plan omits * **Phases:** line cleanly
        empty_phase_screen = _make_plan(
            plan_id='260729-0711-s002-empty',
            title='S002 Empty Phases',
            effective_status='pending',
            phases=(),
            parent_only=True,
        )
        self.assertNotIn(
            '**Phases:**',
            '\n'.join(reconciler._render_plan_fence_body(empty_phase_screen)),
        )

        # Second run with created issues -> 0 actions (strict idempotency)
        live_after_first = _apply_sync_plan_to_live([], first)
        second = reconciler.reconcile_project(
            repo_key='minduc2020/hqPosAppV2',
            project='hqposappv2',
            team_key='INA',
            plans=[screen_plan, core_plan],
            live_issues=live_after_first,
            workflow_states=WORKFLOW_STATES,
            snapshot_complete=True,
        )
        self.assertEqual(second.actions, ())
        self.assertEqual(second.conflicts, ())
        self.assertEqual(
            set(second.noop_keys),
            {
                '260729-0710-s001-license-setup#root',
                '260729-1136-core-arch#root',
                '260729-1136-core-arch#phase-01-db',
                '260729-1136-core-arch#phase-02-api',
            },
        )

        # Advancing screen plan's second phase to completed updates ONLY screen parent fence -> 2/2 completed
        screen_ph_2_done = FakePhase(
            phase_id='phase-02-ui',
            phase_num='02',
            title='UI',
            rel_path='plans/active/260729-0710-s001-license-setup/phase-02-ui.md',
            effective_status='completed',
            tasks_checked=2,
            tasks_total=2,
            summary_line='UI complete',
        )
        screen_plan_advanced = _make_plan(
            plan_id='260729-0710-s001-license-setup',
            title='S001 License Setup Migration',
            effective_status='in_progress',
            phases=(screen_ph_1, screen_ph_2_done),
            parent_only=True,
        )
        third = reconciler.reconcile_project(
            repo_key='minduc2020/hqPosAppV2',
            project='hqposappv2',
            team_key='INA',
            plans=[screen_plan_advanced, core_plan],
            live_issues=live_after_first,
            workflow_states=WORKFLOW_STATES,
            snapshot_complete=True,
        )
        self.assertEqual(third.conflicts, ())
        self.assertEqual(len(third.actions), 1)
        upd = third.actions[0]
        self.assertEqual(upd.kind, 'update')
        self.assertEqual(upd.key, '260729-0710-s001-license-setup#root')
        self.assertIn('* **Phases:** `2/2 completed`', upd.description)
        self.assertNotIn('1/2 completed', upd.description)

        # Fourth run after applying parent rollup update (even with a manual child issue under parent) -> 0 actions
        live_after_third = _apply_sync_plan_to_live(live_after_first, third)
        screen_parent_issue = next(
            iss for iss in live_after_third if iss.title.endswith('(260729-0710-s001-license-setup)')
        )
        manual_child = reconciler.LinearIssue(
            id='uuid-manual-child',
            identifier='INA-9999',
            title='[Phase 01] Spec (260729-0710-s001-license-setup)',
            description='Manual sub-issue note',
            state_id='st-backlog',
            state_name='Backlog',
            state_type='backlog',
            parent_id=screen_parent_issue.id,
        )
        fourth = reconciler.reconcile_project(
            repo_key='minduc2020/hqPosAppV2',
            project='hqposappv2',
            team_key='INA',
            plans=[screen_plan_advanced, core_plan],
            live_issues=[*live_after_third, manual_child],
            workflow_states=WORKFLOW_STATES,
            snapshot_complete=True,
        )
        self.assertEqual(fourth.actions, ())
        self.assertEqual(fourth.conflicts, ())
        self.assertEqual(fourth.preserved_unmapped_ids, ('INA-9999',))


if __name__ == '__main__':
    unittest.main()
