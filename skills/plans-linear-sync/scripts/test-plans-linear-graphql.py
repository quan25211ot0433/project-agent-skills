#!/usr/bin/env python3
"""Unit and integration tests for linear_graphql.py, sync_plans_linear.py, and install_skill.py."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import linear_graphql  # noqa: E402
import install_skill  # noqa: E402
import reconciler  # noqa: E402
import sync_plans_linear  # noqa: E402


WORKFLOW_STATES = [
    {'id': 'st-backlog', 'name': 'Backlog', 'type': 'backlog'},
    {'id': 'st-todo', 'name': 'Todo', 'type': 'unstarted'},
    {'id': 'st-progress', 'name': 'In Progress', 'type': 'started'},
    {'id': 'st-review', 'name': 'In Review', 'type': 'started'},
    {'id': 'st-done', 'name': 'Done', 'type': 'completed'},
    {'id': 'st-canceled', 'name': 'Canceled', 'type': 'canceled'},
]

ALLOWED_SAVE_ISSUE_KEYS = frozenset({
    'id',
    'team',
    'project',
    'title',
    'description',
    'state',
    'priority',
    'parentId',
})
ALLOWED_SAVE_COMMENT_KEYS = frozenset({'issueId', 'body'})


def _git(cwd: Path, *args: str) -> str:
    return subprocess.check_output(
        ['git', '-C', str(cwd), *args],
        stderr=subprocess.DEVNULL,
    ).decode('utf-8').strip()


class _MockLinearState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests: list[dict] = []
        self.mutation_count = 0
        self.rate_limit_remaining = 0
        self.echo_secret_error = False
        self.redirect_to: str | None = None
        self.fail_parent_create = False
        self.freeze_readback = False
        self.page_size = 100
        self.seq = 2000
        self.team = {'id': 'team-ina-uuid', 'key': 'INA', 'name': 'InailsoSysTeam'}
        self.projects = [
            {'id': 'proj-inailso-uuid', 'name': 'inailso', 'slugId': 'p-ina-5'},
            {'id': 'proj-taxi-uuid', 'name': 'deliverytaxi', 'slugId': 'p-ina-6'},
            {'id': 'proj-kyc-uuid', 'name': 'kyc', 'slugId': 'p-ina-7'},
        ]
        self.issues: list[dict] = []

    def add_issue(
        self,
        *,
        issue_id: str,
        identifier: str,
        project_name: str,
        title: str,
        description: str,
        state_id: str,
        priority: int = 0,
        parent_id: str | None = None,
        comments: list[str] | None = None,
    ) -> dict:
        state_obj = next(
            (s for s in WORKFLOW_STATES if s['id'] == state_id),
            {'id': state_id, 'name': 'Backlog', 'type': 'backlog'},
        )
        parent_obj = None
        if parent_id:
            parent_match = next((i for i in self.issues if i['id'] == parent_id), None)
            parent_obj = {
                'id': parent_id,
                'identifier': parent_match['identifier'] if parent_match else parent_id,
            }
        rec = {
            'id': issue_id,
            'identifier': identifier,
            'project_name': project_name,
            'title': title,
            'description': description,
            'priority': priority,
            'state': dict(state_obj),
            'parent': parent_obj,
            'comments': list(comments or []),
        }
        self.issues.append(rec)
        return rec


def _start_mock_server(state: _MockLinearState) -> tuple[ThreadingHTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get('Content-Length', '0'))
            raw_body = self.rfile.read(length).decode('utf-8', errors='replace')
            auth_header = self.headers.get('Authorization', '')
            try:
                payload = json.loads(raw_body)
            except json.JSONDecodeError:
                payload = {}

            with state.lock:
                state.requests.append({
                    'path': self.path,
                    'auth': auth_header,
                    'payload': payload,
                })

                if state.redirect_to:
                    self.send_response(302)
                    self.send_header('Location', state.redirect_to)
                    self.end_headers()
                    return

                if state.rate_limit_remaining > 0:
                    state.rate_limit_remaining -= 1
                    self.send_response(429)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(b'{"errors":[{"message":"Rate limit exceeded"}]}')
                    return

                if state.echo_secret_error:
                    self.send_response(500)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    msg = f'Upstream failure for key {auth_header} and lin_api_extraSecret987'
                    self.wfile.write(json.dumps({'errors': [{'message': msg}]}).encode('utf-8'))
                    return

                query = str(payload.get('query') or '')
                variables = payload.get('variables') or {}
                response = self._dispatch_graphql(query, variables)

            encoded = json.dumps(response).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def _dispatch_graphql(self, query: str, variables: dict) -> dict:
            if 'issueCreate' in query:
                state.mutation_count += 1
                inp = variables.get('input') or {}
                if state.fail_parent_create and not inp.get('parentId'):
                    return {'errors': [{'message': 'Simulated parent create failure'}]}
                state.seq += 1
                new_id = f'uuid-minted-{state.seq}'
                new_ident = f'INA-{state.seq}'
                proj_id = inp.get('projectId', '')
                proj = next((p for p in state.projects if p['id'] == proj_id), {'name': 'inailso'})
                if not state.freeze_readback:
                    state.add_issue(
                        issue_id=new_id,
                        identifier=new_ident,
                        project_name=proj['name'],
                        title=str(inp.get('title') or ''),
                        description=str(inp.get('description') or ''),
                        state_id=str(inp.get('stateId') or 'st-backlog'),
                        priority=int(inp.get('priority') or 0),
                        parent_id=inp.get('parentId'),
                    )
                return {
                    'data': {
                        'issueCreate': {
                            'success': True,
                            'issue': {'id': new_id, 'identifier': new_ident},
                        }
                    }
                }

            if 'issueUpdate' in query:
                state.mutation_count += 1
                target_id = str(variables.get('id') or '')
                inp = variables.get('input') or {}
                issue = next(
                    (i for i in state.issues if i['id'] == target_id or i['identifier'] == target_id),
                    None,
                )
                if issue is None:
                    return {'errors': [{'message': f'Issue not found: {target_id}'}]}
                if not state.freeze_readback:
                    if 'title' in inp and inp['title'] is not None:
                        issue['title'] = inp['title']
                    if 'description' in inp and inp['description'] is not None:
                        issue['description'] = inp['description']
                    if 'stateId' in inp and inp['stateId']:
                        st = next(
                            (s for s in WORKFLOW_STATES if s['id'] == inp['stateId']),
                            issue['state'],
                        )
                        issue['state'] = dict(st)
                    if 'priority' in inp and inp['priority'] is not None:
                        issue['priority'] = int(inp['priority'])
                    if 'parentId' in inp and inp['parentId']:
                        parent_match = next(
                            (i for i in state.issues if i['id'] == inp['parentId']),
                            None,
                        )
                        issue['parent'] = {
                            'id': inp['parentId'],
                            'identifier': parent_match['identifier'] if parent_match else inp['parentId'],
                        }
                return {
                    'data': {
                        'issueUpdate': {
                            'success': True,
                            'issue': {'id': issue['id'], 'identifier': issue['identifier']},
                        }
                    }
                }

            if 'commentCreate' in query:
                state.mutation_count += 1
                inp = variables.get('input') or {}
                target_id = str(inp.get('issueId') or '')
                issue = next(
                    (i for i in state.issues if i['id'] == target_id or i['identifier'] == target_id),
                    None,
                )
                if issue is None:
                    return {'errors': [{'message': f'Comment target not found: {target_id}'}]}
                if not state.freeze_readback:
                    issue['comments'].append(str(inp.get('body') or ''))
                return {
                    'data': {
                        'commentCreate': {
                            'success': True,
                            'comment': {'id': f'comment-{len(issue["comments"])}'},
                        }
                    }
                }

            data: dict = {}
            if 'teams' in query:
                p_cursor = variables.get('cursor') if 'issues' not in query else None
                p_idx = int(p_cursor.split('-')[-1]) if p_cursor else 0
                proj_slice = state.projects[p_idx : p_idx + 2] if 'issues' not in query else state.projects
                proj_has_next = ('issues' not in query) and (p_idx + 2 < len(state.projects))
                proj_end_cursor = f'proj-{p_idx + 2}' if proj_has_next else None
                data['teams'] = {
                    'nodes': [
                        {
                            'id': state.team['id'],
                            'key': state.team['key'],
                            'name': state.team['name'],
                            'states': {'nodes': list(WORKFLOW_STATES)},
                            'projects': {
                                'nodes': proj_slice,
                                'pageInfo': {
                                    'hasNextPage': proj_has_next,
                                    'endCursor': proj_end_cursor,
                                },
                            },
                        }
                    ]
                }

            if 'issues' in query:
                proj_name = str(variables.get('projectName') or '').lower()
                matching = [
                    i for i in state.issues if i['project_name'].lower() == proj_name
                ]
                cursor = variables.get('cursor')
                start = int(cursor.split('-')[-1]) if cursor else 0
                end = start + state.page_size
                chunk = matching[start:end]
                has_next = end < len(matching)
                end_cursor = f'cursor-{end}' if has_next else None
                nodes = [
                    {
                        'id': item['id'],
                        'identifier': item['identifier'],
                        'title': item['title'],
                        'description': item['description'],
                        'priority': item['priority'],
                        'state': dict(item['state']),
                        'parent': dict(item['parent']) if item['parent'] else None,
                        'comments': {'nodes': [{'body': b} for b in item['comments']]},
                    }
                    for item in chunk
                ]
                data['issues'] = {
                    'nodes': nodes,
                    'pageInfo': {'hasNextPage': has_next, 'endCursor': end_cursor},
                }

            return {'data': data}

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    return server, f'http://{host}:{port}/graphql'


class LinearGraphQLAndCliTests(unittest.TestCase):
    def _init_repo_fixture(self, repo_dir: Path, project_name: str = 'inailso') -> Path:
        repo_dir.mkdir(parents=True, exist_ok=True)
        _git(repo_dir, 'init', '-q', '-b', 'main')
        _git(repo_dir, 'config', 'user.email', 'test@example.invalid')
        _git(repo_dir, 'config', 'user.name', 'Test')
        (repo_dir / '.agents').mkdir(parents=True, exist_ok=True)
        (repo_dir / '.agents' / 'plans-linear.json').write_text(
            json.dumps({
                'schema_version': 1,
                'enabled': True,
                'repo_key': f'quan25211ot0433/{project_name}',
                'team_key': 'INA',
                'project': project_name,
                'legacy_seed_path': '.agents/plans-linear-seed.json',
            }),
            encoding='utf-8',
        )
        plan_dir = repo_dir / 'plans' / 'active' / '261129-alpha-feature'
        plan_dir.mkdir(parents=True, exist_ok=True)
        (plan_dir / 'plan.md').write_text(
            '---\n'
            'title: Alpha Feature\n'
            'status: in_progress\n'
            'priority: P1\n'
            'branch: feat/alpha\n'
            '---\n\n'
            '# Alpha Feature\n\n'
            '- [x] Task 1\n'
            '- [ ] Task 2\n\n'
            '## Acceptance Criteria\n'
            '- [ ] Criterion 1\n',
            encoding='utf-8',
        )
        (plan_dir / 'phase-01-foundation.md').write_text(
            '---\n'
            'title: Foundation Layer\n'
            'status: completed\n'
            '---\n\n'
            '- [x] Setup schema\n',
            encoding='utf-8',
        )
        _git(repo_dir, 'add', '.')
        _git(repo_dir, 'commit', '-qm', 'initial plan fixture')
        return repo_dir

    def test_multi_page_include_archived_pagination_and_project_discovery(self):
        state = _MockLinearState()
        state.page_size = 2
        state.add_issue(
            issue_id='uuid-1',
            identifier='INA-1',
            project_name='inailso',
            title='First issue',
            description='Body 1',
            state_id='st-backlog',
        )
        state.add_issue(
            issue_id='uuid-2',
            identifier='INA-2',
            project_name='inailso',
            title='Second issue',
            description='Body 2',
            state_id='st-progress',
        )
        state.add_issue(
            issue_id='uuid-3',
            identifier='INA-3',
            project_name='inailso',
            title='Third archived issue',
            description='Body 3',
            state_id='st-done',
            parent_id='uuid-1',
            comments=['Archived note'],
        )
        server, endpoint = _start_mock_server(state)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)

        client = linear_graphql.LinearGraphQLClient(
            api_key='lin_api_testPaginationKey',
            endpoint=endpoint,
        )
        known = client.fetch_known_projects('INA')
        self.assertEqual(set(known.keys()), {'inailso', 'deliverytaxi', 'kyc'})

        state.requests.clear()
        snapshot = client.fetch_project_snapshot('INA', 'inailso')
        self.assertTrue(snapshot['complete'])
        self.assertTrue(snapshot['include_archived'])
        self.assertEqual(snapshot['schema_version'], 1)
        self.assertEqual(snapshot['team']['key'], 'INA')
        self.assertEqual(snapshot['project']['id'], 'proj-inailso-uuid')
        self.assertEqual(len(snapshot['workflow_states']), len(WORKFLOW_STATES))
        self.assertEqual([i['identifier'] for i in snapshot['issues']], ['INA-1', 'INA-2', 'INA-3'])
        self.assertEqual(snapshot['issues'][2]['parent']['id'], 'uuid-1')
        self.assertEqual(snapshot['issues'][2]['comments'], ['Archived note'])

        # Confirm 2 cursor-paginated queries were issued with includeArchived: true and comments(last: 50)
        self.assertEqual(len(state.requests), 2)
        self.assertIn('includeArchived: true', state.requests[0]['payload']['query'])
        self.assertIn('comments(last: 50)', state.requests[0]['payload']['query'])
        self.assertIn('comments(last: 50)', state.requests[1]['payload']['query'])
        self.assertIsNone(state.requests[0]['payload']['variables'].get('cursor'))
        self.assertEqual(state.requests[1]['payload']['variables'].get('cursor'), 'cursor-2')

    def test_http_429_retry_backoff_redirect_refusal_https_and_key_scrubbing(self):
        # 1. Reject non-loopback HTTP scheme without leaking key
        secret_key = 'lin_api_superSecretTokenValue123'
        with self.assertRaises(linear_graphql.LinearGraphQLError) as scheme_err:
            linear_graphql.LinearGraphQLClient(
                api_key=secret_key,
                endpoint='http://api.linear.app/graphql',
            )
        self.assertNotIn(secret_key, str(scheme_err.exception))

        state = _MockLinearState()
        server, endpoint = _start_mock_server(state)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)

        # 2. Retry HTTP 429 twice (backoff 1.0s, 2.0s) and succeed on retry #2
        sleeps: list[float] = []
        state.rate_limit_remaining = 2
        client = linear_graphql.LinearGraphQLClient(
            api_key=secret_key,
            endpoint=endpoint,
            sleep_fn=sleeps.append,
            max_retries=3,
        )
        snap = client.fetch_project_snapshot('INA', 'inailso')
        self.assertTrue(snap['complete'])
        self.assertEqual(sleeps, [1.0, 2.0])

        # 3. Scrub api_key and lin_api_* tokens from HTTP / GraphQL error messages
        state.echo_secret_error = True
        with self.assertRaises(linear_graphql.LinearGraphQLError) as scrub_err:
            client.fetch_project_snapshot('INA', 'inailso')
        err_text = str(scrub_err.exception)
        self.assertNotIn(secret_key, err_text)
        self.assertNotIn('lin_api_extraSecret987', err_text)
        self.assertIn('<redacted>', err_text)
        state.echo_secret_error = False

        # 4. Refuse cross-origin redirect without forwarding Authorization header
        capture_state = _MockLinearState()
        capture_server, capture_endpoint = _start_mock_server(capture_state)
        self.addCleanup(capture_server.shutdown)
        self.addCleanup(capture_server.server_close)

        state.redirect_to = capture_endpoint
        with self.assertRaises(linear_graphql.LinearGraphQLError) as redir_err:
            client.fetch_project_snapshot('INA', 'inailso')
        self.assertNotIn(secret_key, str(redir_err.exception))
        self.assertEqual(capture_state.requests, [])

    def test_cli_apply_parent_child_propagation_comments_readback_and_idempotency(self):
        state = _MockLinearState()
        # Pre-seed a Tier 2 legacy issue that transitions In Progress -> Done while keeping human priority=1
        state.add_issue(
            issue_id='uuid-seeded-1410',
            identifier='INA-1410',
            project_name='inailso',
            title='Legacy Seeded Plan Title',
            description='Human prose preserved above fence.',
            state_id='st-progress',
            priority=1,
        )
        server, endpoint = _start_mock_server(state)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = self._init_repo_fixture(root / 'inailso')
            (repo / '.agents' / 'plans-linear-seed.json').write_text(
                json.dumps({
                    'schema_version': 1,
                    'bindings': {'261001-pruned-legacy#root': 'INA-1410'},
                    'pruned_plans': [
                        {
                            'plan_id': '261001-pruned-legacy',
                            'title': 'Pruned Legacy Plan',
                            'rel_path': 'plans/archive/261001-pruned-legacy/plan.md',
                            'effective_status': 'completed',
                        }
                    ],
                }),
                encoding='utf-8',
            )

            script = Path(__file__).resolve().with_name('sync_plans_linear.py')

            # Missing LINEAR_API_KEY in apply mode must exit 2
            env_no_key = {k: v for k, v in os.environ.items() if k != 'LINEAR_API_KEY'}
            missing_key_proc = subprocess.run(
                [sys.executable, '-B', str(script), 'apply', '--root', str(repo), '--endpoint', endpoint],
                env=env_no_key,
                capture_output=True,
                text=True,
            )
            self.assertEqual(missing_key_proc.returncode, 2)

            # First apply: creates parent, propagates minted UUID to child, updates seeded INA-1410 + comment, verifies readback
            env_with_key = {**env_no_key, 'LINEAR_API_KEY': 'lin_api_mockApplyKey'}
            first_apply = subprocess.run(
                [
                    sys.executable,
                    '-B',
                    str(script),
                    'apply',
                    '--root',
                    str(repo),
                    '--endpoint',
                    endpoint,
                    '--json',
                ],
                env=env_with_key,
                capture_output=True,
                text=True,
            )
            self.assertEqual(first_apply.returncode, 0, first_apply.stdout + first_apply.stderr)
            first_out = json.loads(first_apply.stdout)
            self.assertTrue(first_out['ok'])

            by_ident = {i['identifier']: i for i in state.issues}
            created_parent = next(
                i for i in state.issues if '[Plan] Alpha Feature (261129-alpha-feature)' in i['title']
            )
            created_child = next(
                i for i in state.issues if '[Phase 01] Foundation Layer (261129-alpha-feature)' in i['title']
            )
            self.assertEqual(created_child['parent']['id'], created_parent['id'])
            self.assertEqual(created_parent['priority'], 2)  # P1 -> 2

            seeded_after = by_ident['INA-1410']
            self.assertEqual(seeded_after['state']['name'], 'Done')
            self.assertEqual(seeded_after['priority'], 1)  # Human priority preserved!
            self.assertTrue(seeded_after['description'].startswith('Human prose preserved above fence.\n\n'))
            self.assertEqual(len(seeded_after['comments']), 1)
            self.assertIn('plans-linear-receipt:v1', seeded_after['comments'][0])

            # Second apply: strict idempotency -> 0 GraphQL mutation calls!
            mutations_before_second = state.mutation_count
            second_apply = subprocess.run(
                [
                    sys.executable,
                    '-B',
                    str(script),
                    'apply',
                    '--root',
                    str(repo),
                    '--endpoint',
                    endpoint,
                    '--json',
                ],
                env=env_with_key,
                capture_output=True,
                text=True,
            )
            self.assertEqual(second_apply.returncode, 0, second_apply.stdout + second_apply.stderr)
            self.assertEqual(state.mutation_count, mutations_before_second)

            # Verify parent create failure skips dependent child creation
            client = linear_graphql.LinearGraphQLClient(api_key='lin_api_mockApplyKey', endpoint=endpoint)
            state.fail_parent_create = True
            synthetic_plan = reconciler.SyncPlan(
                repo_key='quan25211ot0433/inailso',
                project='inailso',
                team_key='INA',
                actions=(
                    reconciler.SyncAction(
                        kind='create_parent',
                        key='261130-fail#root',
                        plan_id='261130-fail',
                        phase_id='root',
                        title='[Plan] Fail Parent (261130-fail)',
                        description='desc',
                        state_id='st-backlog',
                        state_name='Backlog',
                        priority=2,
                        parent_issue_id=None,
                        parent_key=None,
                        issue_id=None,
                        issue_identifier=None,
                        comment_body=None,
                        digest='111111111111',
                    ),
                    reconciler.SyncAction(
                        kind='create_child',
                        key='261130-fail#phase-01',
                        plan_id='261130-fail',
                        phase_id='phase-01',
                        title='[Phase 01] Child (261130-fail)',
                        description='desc',
                        state_id='st-backlog',
                        state_name='Backlog',
                        priority=2,
                        parent_issue_id=None,
                        parent_key='261130-fail#root',
                        issue_id=None,
                        issue_identifier=None,
                        comment_body=None,
                        digest='222222222222',
                    ),
                ),
                noop_keys=(),
                preserved_unmapped_ids=(),
                conflicts=(),
            )
            mutations_before_fail = state.mutation_count
            fail_receipt = client.apply_sync_plan('team-ina-uuid', 'proj-inailso-uuid', synthetic_plan)
            self.assertFalse(fail_receipt['ok'])
            self.assertEqual(fail_receipt['skipped_children'], ['261130-fail#phase-01'])
            # Only the 1 parent create was attempted; the child create was skipped!
            self.assertEqual(state.mutation_count, mutations_before_fail + 1)
            state.fail_parent_create = False

            # Verify readback drift causes apply to exit 1
            (repo / 'plans' / 'active' / '261129-alpha-feature' / 'plan.md').write_text(
                '---\n'
                'title: Alpha Feature\n'
                'status: completed\n'
                'priority: P1\n'
                '---\n\n'
                '# Alpha Feature\n\n'
                '- [x] Task 1\n'
                '- [x] Task 2\n',
                encoding='utf-8',
            )
            state.freeze_readback = True
            drift_apply = subprocess.run(
                [
                    sys.executable,
                    '-B',
                    str(script),
                    'apply',
                    '--root',
                    str(repo),
                    '--endpoint',
                    endpoint,
                    '--json',
                ],
                env=env_with_key,
                capture_output=True,
                text=True,
            )
            self.assertEqual(drift_apply.returncode, 1)

    def test_mcp_snapshot_normalization_mcp_plan_strict_keys_verify_and_offline_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ws = root / 'ws'
            repo = self._init_repo_fixture(ws / 'inailso', project_name='inailso')
            unconfigured = self._init_repo_fixture(ws / 'randomTool', project_name='randomTool')
            (unconfigured / '.agents' / 'plans-linear.json').unlink()

            (repo / '.agents' / 'plans-linear-seed.json').write_text(
                json.dumps({
                    'schema_version': 1,
                    'bindings': {'261005-mcp-seeded#root': 'INA-1450'},
                    'pruned_plans': [
                        {
                            'plan_id': '261005-mcp-seeded',
                            'title': 'MCP Seeded Plan',
                            'rel_path': 'plans/archive/261005-mcp-seeded/plan.md',
                            'effective_status': 'completed',
                        }
                    ],
                }),
                encoding='utf-8',
            )

            mcp_snapshot_path = root / 'mcp-pre-snapshot.json'
            mcp_snapshot = {
                'hasNextPage': False,
                'team': {'id': 'team-ina-uuid', 'key': 'INA', 'name': 'InailsoSysTeam'},
                'project': {'id': 'proj-inailso-uuid', 'name': 'inailso'},
                'workflow_states': WORKFLOW_STATES,
                'issues': [
                    {
                        'id': 'INA-1450',
                        'uuid': 'uuid-1450',
                        'title': 'Existing MCP Seeded Issue',
                        'description': 'Operator note.',
                        'status': 'In Progress',
                        'statusType': 'started',
                        'priority': 2,
                        'parentId': None,
                    },
                    {
                        'id': 'INA-1499',
                        'uuid': 'uuid-1499',
                        'title': 'Unmapped Triage Bug',
                        'description': 'Leave me alone',
                        'status': 'Todo',
                        'statusType': 'unstarted',
                        'priority': 1,
                        'parentId': None,
                    },
                ],
            }
            mcp_snapshot_path.write_text(json.dumps(mcp_snapshot), encoding='utf-8')

            # Unit-check load_normalized_snapshot directly
            meta, live_issues, wf_states, complete = sync_plans_linear.load_normalized_snapshot(
                mcp_snapshot_path
            )
            self.assertTrue(complete)
            self.assertEqual(meta['project']['name'], 'inailso')
            self.assertEqual(len(wf_states), len(WORKFLOW_STATES))
            self.assertEqual(live_issues[0].id, 'uuid-1450')
            self.assertEqual(live_issues[0].identifier, 'INA-1450')
            self.assertEqual(live_issues[0].state_id, 'st-progress')
            self.assertEqual(live_issues[0].state_name, 'In Progress')

            script = Path(__file__).resolve().with_name('sync_plans_linear.py')
            env_clean = {k: v for k, v in os.environ.items() if k != 'LINEAR_API_KEY'}

            # diff without snapshot or LINEAR_API_KEY must exit 2
            diff_missing_creds = subprocess.run(
                [sys.executable, '-B', str(script), 'diff', '--root', str(repo)],
                env=env_clean,
                capture_output=True,
                text=True,
            )
            self.assertEqual(diff_missing_creds.returncode, 2)

            # mcp-plan on incomplete snapshot (hasNextPage: True) must emit conflict and exit 1
            incomplete_snap_path = root / 'mcp-incomplete.json'
            incomplete_snap_path.write_text(
                json.dumps({**mcp_snapshot, 'hasNextPage': True}),
                encoding='utf-8',
            )
            incomplete_proc = subprocess.run(
                [
                    sys.executable,
                    '-B',
                    str(script),
                    'mcp-plan',
                    '--root',
                    str(repo),
                    '--live-snapshot',
                    str(incomplete_snap_path),
                ],
                env=env_clean,
                capture_output=True,
                text=True,
            )
            self.assertEqual(incomplete_proc.returncode, 1)
            incomplete_env = json.loads(incomplete_proc.stdout)
            self.assertFalse(incomplete_env['ok'])
            self.assertTrue(
                any(c.startswith('CONFLICT_INCOMPLETE_SNAPSHOT:') for c in incomplete_env['conflicts'])
            )

            # Run mcp-plan and validate strict save_issue / save_comment argument keys
            mcp_plan_proc = subprocess.run(
                [
                    sys.executable,
                    '-B',
                    str(script),
                    'mcp-plan',
                    '--root',
                    str(repo),
                    '--live-snapshot',
                    str(mcp_snapshot_path),
                ],
                env=env_clean,
                capture_output=True,
                text=True,
            )
            self.assertEqual(mcp_plan_proc.returncode, 0, mcp_plan_proc.stdout + mcp_plan_proc.stderr)
            plan_envelope = json.loads(mcp_plan_proc.stdout)
            self.assertEqual(plan_envelope['conflicts'], [])
            self.assertEqual(plan_envelope['preserved_unmapped_count'], 1)
            ops = plan_envelope['mcp_operations']
            self.assertEqual(len(ops), 4)  # create_parent, create_child, update, save_comment

            for op in ops:
                args = op['arguments']
                if op['tool'] == 'save_issue':
                    self.assertTrue(set(args).issubset(ALLOWED_SAVE_ISSUE_KEYS), args)
                    if op['kind'] == 'create_parent':
                        self.assertEqual(
                            set(args),
                            {'team', 'project', 'title', 'description', 'state', 'priority'},
                        )
                    elif op['kind'] == 'create_child':
                        self.assertEqual(
                            set(args),
                            {'team', 'project', 'title', 'description', 'state', 'priority', 'parentId'},
                        )
                        self.assertEqual(args['parentId'], '$PARENT_UUID:261129-alpha-feature#root')
                    elif op['kind'] == 'update':
                        self.assertEqual(set(args), {'id', 'title', 'description', 'state'})
                        self.assertEqual(args['id'], 'INA-1450')
                elif op['tool'] == 'save_comment':
                    self.assertEqual(set(args), ALLOWED_SAVE_COMMENT_KEYS)
                    self.assertEqual(args['issueId'], 'INA-1450')
                else:
                    self.fail(f'Unexpected MCP tool: {op["tool"]}')

            expected_plan_path = root / 'expected-mcp-plan.json'
            expected_plan_path.write_text(mcp_plan_proc.stdout, encoding='utf-8')

            # mcp-verify against pre-apply snapshot must fail (exit 1) due to remaining drift
            verify_pre = subprocess.run(
                [
                    sys.executable,
                    '-B',
                    str(script),
                    'mcp-verify',
                    '--root',
                    str(repo),
                    '--expected-plan',
                    str(expected_plan_path),
                    '--live-snapshot',
                    str(mcp_snapshot_path),
                ],
                env=env_clean,
                capture_output=True,
                text=True,
            )
            self.assertEqual(verify_pre.returncode, 1)

            # Simulate executing mcp_operations to build post-apply MCP snapshot
            post_issues = [dict(item) for item in mcp_snapshot['issues']]
            minted_parent_uuid = 'uuid-mcp-parent-1'
            for op in ops:
                args = op['arguments']
                if op['tool'] == 'save_issue' and op['kind'] == 'create_parent':
                    post_issues.append({
                        'id': 'INA-3001',
                        'uuid': minted_parent_uuid,
                        'title': args['title'],
                        'description': args['description'],
                        'status': args['state'],
                        'statusType': 'started',
                        'priority': args['priority'],
                        'parentId': None,
                    })
                elif op['tool'] == 'save_issue' and op['kind'] == 'create_child':
                    post_issues.append({
                        'id': 'INA-3002',
                        'uuid': 'uuid-mcp-child-1',
                        'title': args['title'],
                        'description': args['description'],
                        'status': args['state'],
                        'statusType': 'completed',
                        'priority': args['priority'],
                        'parentId': minted_parent_uuid,
                    })
                elif op['tool'] == 'save_issue' and op['kind'] == 'update':
                    for iss in post_issues:
                        if iss['id'] == args['id']:
                            iss['title'] = args['title']
                            iss['description'] = args['description']
                            iss['status'] = args['state']
                elif op['tool'] == 'save_comment':
                    for iss in post_issues:
                        if iss['id'] == args['issueId']:
                            iss.setdefault('comments', []).append(args['body'])

            post_snapshot_path = root / 'mcp-post-snapshot.json'
            post_snapshot_path.write_text(
                json.dumps({**mcp_snapshot, 'issues': post_issues}),
                encoding='utf-8',
            )

            verify_post = subprocess.run(
                [
                    sys.executable,
                    '-B',
                    str(script),
                    'mcp-verify',
                    '--root',
                    str(repo),
                    '--expected-plan',
                    str(expected_plan_path),
                    '--live-snapshot',
                    str(post_snapshot_path),
                ],
                env=env_clean,
                capture_output=True,
                text=True,
            )
            self.assertEqual(verify_post.returncode, 0, verify_post.stdout + verify_post.stderr)
            verify_out = json.loads(verify_post.stdout)
            self.assertTrue(verify_out['ok'])

            # Also verify offline diff --workspace-dir --all --snapshot-dir
            snap_dir = root / 'snapshots'
            snap_dir.mkdir()
            (snap_dir / 'linear-snapshot-inailso.json').write_text(
                post_snapshot_path.read_text(encoding='utf-8'),
                encoding='utf-8',
            )
            diff_all = subprocess.run(
                [
                    sys.executable,
                    '-B',
                    str(script),
                    'diff',
                    '--workspace-dir',
                    str(ws),
                    '--all',
                    '--snapshot-dir',
                    str(snap_dir),
                    '--json',
                ],
                env=env_clean,
                capture_output=True,
                text=True,
            )
            self.assertEqual(diff_all.returncode, 0, diff_all.stdout + diff_all.stderr)
            diff_data = json.loads(diff_all.stdout)
            self.assertTrue(diff_data['ok'])
            skipped_reasons = {
                item['skipped_reason'] for item in diff_data['skipped_repositories']
            }
            self.assertIn('SKIPPED_UNCONFIGURED', skipped_reasons)

    def test_install_skill_apply_check_drift_and_symlink_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            src = base / 'skill-source'
            (src / 'references').mkdir(parents=True)
            (src / 'scripts' / '__pycache__').mkdir(parents=True)

            (src / 'SKILL.md').write_text('---\nname: plans-linear-sync\n---\n# Skill\n', encoding='utf-8')
            (src / 'references' / 'schema-and-mappings.md').write_text('# Schema\n', encoding='utf-8')
            (src / 'scripts' / 'sync_plans_linear.py').write_text(
                '#!/usr/bin/env python3\nprint("cli")\n',
                encoding='utf-8',
            )
            (src / 'scripts' / 'install_skill.py').write_text(
                '#!/usr/bin/env python3\nprint("installer")\n',
                encoding='utf-8',
            )
            (src / 'scripts' / 'reconciler.py').write_text(
                '#!/usr/bin/env python3\n"""Library module."""\nX = 1\n',
                encoding='utf-8',
            )
            # Excluded artifacts that must NOT be installed
            (src / 'scripts' / 'test-plans-linear-dummy.py').write_text('import unittest\n', encoding='utf-8')
            (src / 'scripts' / '__pycache__' / 'reconciler.cpython-312.pyc').write_bytes(b'\x00\x01')
            (src / '.DS_Store').write_bytes(b'dsstore')

            project = base / 'target-project'
            project.mkdir()

            installer_script = Path(__file__).resolve().with_name('install_skill.py')

            # Check before install fails with exit 1
            pre_check = subprocess.run(
                [
                    sys.executable,
                    '-B',
                    str(installer_script),
                    '--project',
                    str(project),
                    '--source-dir',
                    str(src),
                    '--check',
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(pre_check.returncode, 1)

            # Apply installs exact 5 runtime files with expected modes
            apply_proc = subprocess.run(
                [
                    sys.executable,
                    '-B',
                    str(installer_script),
                    '--project',
                    str(project),
                    '--source-dir',
                    str(src),
                    '--apply',
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(apply_proc.returncode, 0, apply_proc.stdout + apply_proc.stderr)
            apply_json = json.loads(apply_proc.stdout)
            self.assertEqual(apply_json, {'ok': True, 'mode': 'apply', 'installed_files': 5})

            dest = project / '.agents' / 'skills' / 'plans-linear-sync'
            self.assertTrue((dest / 'SKILL.md').is_file())
            self.assertFalse((dest / 'scripts' / 'test-plans-linear-dummy.py').exists())
            self.assertFalse((dest / '.DS_Store').exists())
            self.assertEqual((dest / 'scripts' / 'sync_plans_linear.py').stat().st_mode & 0o777, 0o755)
            self.assertEqual((dest / 'scripts' / 'install_skill.py').stat().st_mode & 0o777, 0o755)
            self.assertEqual((dest / 'scripts' / 'reconciler.py').stat().st_mode & 0o777, 0o644)
            self.assertEqual((dest / 'SKILL.md').stat().st_mode & 0o777, 0o644)
            # Ensure no temp staging directories remain inside .agents/
            self.assertEqual([p.name for p in (project / '.agents').iterdir()], ['skills'])

            # Check passes with exit 0 (ignoring __pycache__ and .DS_Store in destination)
            (dest / '.DS_Store').write_bytes(b'ignored')
            (dest / 'scripts' / '__pycache__').mkdir()
            check_ok = subprocess.run(
                [
                    sys.executable,
                    '-B',
                    str(installer_script),
                    '--project',
                    str(project),
                    '--source-dir',
                    str(src),
                    '--check',
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(check_ok.returncode, 0, check_ok.stdout + check_ok.stderr)

            # Extra unexpected file in destination causes --check to exit 1
            extra_file = dest / 'unexpected-extra.txt'
            extra_file.write_text('drift', encoding='utf-8')
            check_extra = subprocess.run(
                [
                    sys.executable,
                    '-B',
                    str(installer_script),
                    '--project',
                    str(project),
                    '--source-dir',
                    str(src),
                    '--check',
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(check_extra.returncode, 1)

            # Mode drift also causes --check to exit 1
            extra_file.unlink()
            (dest / 'scripts' / 'sync_plans_linear.py').chmod(0o644)
            check_mode = subprocess.run(
                [
                    sys.executable,
                    '-B',
                    str(installer_script),
                    '--project',
                    str(project),
                    '--source-dir',
                    str(src),
                    '--check',
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(check_mode.returncode, 1)

            # Symlinked project ancestor is refused by both --apply and --check
            symlink_project = base / 'symlink-project'
            symlink_project.symlink_to(project)
            for flag in ('--apply', '--check'):
                sym_proc = subprocess.run(
                    [
                        sys.executable,
                        '-B',
                        str(installer_script),
                        '--project',
                        str(symlink_project),
                        '--source-dir',
                        str(src),
                        flag,
                    ],
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(sym_proc.returncode, 0)
            self.assertIsNotNone(install_skill)

    def test_cli_fetch_prs_default_and_no_fetch_prs_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = self._init_repo_fixture(root / 'inailso', project_name='inailso')
            # Remove default alpha plan and create a squash-merged commit + retired-branch code_complete plan
            (repo / 'plans' / 'active' / '261129-alpha-feature' / 'phase-01-foundation.md').unlink()
            (repo / 'plans' / 'active' / '261129-alpha-feature' / 'plan.md').unlink()
            (repo / 'plans' / 'active' / '261129-alpha-feature').rmdir()

            (repo / 'squashed_feature.txt').write_text('merged via squash PR\n', encoding='utf-8')
            _git(repo, 'add', 'squashed_feature.txt')
            _git(repo, 'commit', '-qm', 'feat: squash merged (#219)')
            squash_oid = _git(repo, 'rev-parse', 'HEAD')

            plan_dir = repo / 'plans' / 'active' / '261129-squash-cli'
            plan_dir.mkdir(parents=True, exist_ok=True)
            (plan_dir / 'plan.md').write_text(
                '---\n'
                'title: Squash Merged CLI Plan\n'
                'status: code_complete\n'
                'branch: feat/squashed-via-gh\n'
                'created: 2026-11-28\n'
                '---\n\n'
                '## Acceptance Criteria\n'
                '- [x] Landed\n',
                encoding='utf-8',
            )

            snap_path = root / 'snap.json'
            snap_path.write_text(
                json.dumps({
                    'complete': True,
                    'team': {'id': 'team-ina-uuid', 'key': 'INA', 'name': 'InailsoSysTeam'},
                    'project': {'id': 'proj-inailso-uuid', 'name': 'inailso'},
                    'workflow_states': WORKFLOW_STATES,
                    'issues': [],
                }),
                encoding='utf-8',
            )

            # Local shim for gh CLI (zero network calls)
            bin_dir = root / 'fake-bin'
            bin_dir.mkdir()
            gh_marker = root / 'gh-invoked.log'
            fake_prs = json.dumps([
                {
                    'number': 219,
                    'state': 'MERGED',
                    'headRefName': 'feat/squashed-via-gh',
                    'headRefOid': '1111111111111111111111111111111111111111',
                    'mergedAt': '2026-11-29T01:00:00Z',
                    'mergeCommit': {'oid': squash_oid},
                }
            ])
            gh_shim = bin_dir / 'gh'
            gh_shim.write_text(
                f'#!{sys.executable}\n'
                'from pathlib import Path\n'
                f'Path({str(gh_marker)!r}).write_text("called\\n", encoding="utf-8")\n'
                f'print({fake_prs!r})\n',
                encoding='utf-8',
            )
            gh_shim.chmod(0o755)

            env_with_shim = {k: v for k, v in os.environ.items() if k != 'LINEAR_API_KEY'}
            env_with_shim['PATH'] = f"{bin_dir}{os.pathsep}{env_with_shim.get('PATH', '')}"
            script = Path(__file__).resolve().with_name('sync_plans_linear.py')

            # 1. Without refs/remotes/origin/main (local-only git init), gh must NOT be spawned!
            no_origin_proc = subprocess.run(
                [sys.executable, '-B', str(script), 'mcp-plan', '--root', str(repo), '--live-snapshot', str(snap_path)],
                env=env_with_shim,
                capture_output=True,
                text=True,
            )
            self.assertEqual(no_origin_proc.returncode, 0, no_origin_proc.stderr)
            self.assertFalse(gh_marker.exists())
            no_origin_env = json.loads(no_origin_proc.stdout)
            self.assertEqual(no_origin_env['mcp_operations'][0]['arguments']['state'], 'In Review')

            # 2. Add refs/remotes/origin/main: --no-fetch-prs must suppress gh lookup
            _git(repo, 'update-ref', 'refs/remotes/origin/main', squash_oid)
            no_fetch_proc = subprocess.run(
                [
                    sys.executable,
                    '-B',
                    str(script),
                    'mcp-plan',
                    '--root',
                    str(repo),
                    '--live-snapshot',
                    str(snap_path),
                    '--no-fetch-prs',
                ],
                env=env_with_shim,
                capture_output=True,
                text=True,
            )
            self.assertEqual(no_fetch_proc.returncode, 0, no_fetch_proc.stderr)
            self.assertFalse(gh_marker.exists())
            no_fetch_env = json.loads(no_fetch_proc.stdout)
            self.assertEqual(no_fetch_env['mcp_operations'][0]['arguments']['state'], 'In Review')

            # 3. Default fetch_prs=True invokes gh shim and promotes squash-merged plan to Done with PR #219
            default_fetch_proc = subprocess.run(
                [sys.executable, '-B', str(script), 'mcp-plan', '--root', str(repo), '--live-snapshot', str(snap_path)],
                env=env_with_shim,
                capture_output=True,
                text=True,
            )
            self.assertEqual(default_fetch_proc.returncode, 0, default_fetch_proc.stderr)
            self.assertTrue(gh_marker.exists())
            default_fetch_env = json.loads(default_fetch_proc.stdout)
            op_args = default_fetch_env['mcp_operations'][0]['arguments']
            self.assertEqual(op_args['state'], 'Done')
            self.assertIn('#219', op_args['description'])

            # 4. Rejects MCP list_issues snapshots containing truncated description previews (exit 2)
            truncated_snap = snap_path.parent / 'truncated.json'
            truncated_snap.write_text(json.dumps({
                'schema_version': 1,
                'complete': True,
                'workflow_states': [{'id': 'st-review', 'name': 'In Review', 'type': 'started'}],
                'issues': [{
                    'id': 'INA-1530',
                    'uuid': '94bddcd7-9e45-4fd0-8bd4-4b0c1226a82d',
                    'title': '[Plan] Sample',
                    'status': 'In Review',
                    'description': 'Short preview… (truncated, use `get_issue` for full description)',
                }],
            }))
            trunc_proc = subprocess.run(
                [sys.executable, '-B', str(script), 'mcp-plan', '--root', str(repo), '--live-snapshot', str(truncated_snap), '--no-fetch-prs'],
                capture_output=True,
                text=True,
            )
            self.assertEqual(trunc_proc.returncode, 2)
            self.assertIn('truncated', trunc_proc.stderr.lower())


if __name__ == '__main__':
    unittest.main()
