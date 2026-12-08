#!/usr/bin/env python3
"""Unit tests for Linear [Report] formatting, redaction, state, MCP, and GraphQL."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

sys.dont_write_bytecode = True
SCRIPT_DIR = Path(__file__).resolve().parent
CLI_SCRIPT = SCRIPT_DIR / 'linear-session-report.py'
sys.path.insert(0, str(SCRIPT_DIR))
import linear_report_format as fmt  # noqa: E402


class FormatAndRedactionTests(unittest.TestCase):
    def test_parse_guide_target_extracts_plain_backticked_and_colon_forms(self):
        plain = "# Guide\nLinear Report Target: team=INA, project=inailso\n"
        self.assertEqual(fmt.parse_guide_target(plain), {'team': 'INA', 'project': 'inailso'})
        ticked = "- `Linear Report Target`: team: INA, project: deliverytaxi\n"
        self.assertEqual(fmt.parse_guide_target(ticked), {'team': 'INA', 'project': 'deliverytaxi'})
        bold = "**Linear Report Target**: team=INA, project=kyc\n"
        self.assertEqual(fmt.parse_guide_target(bold), {'team': 'INA', 'project': 'kyc'})
        team_only = "Linear Report Target: team=INA\n"
        self.assertEqual(fmt.parse_guide_target(team_only), {'team': 'INA', 'project': None})
        self.assertEqual(fmt.parse_guide_target("# No target\n"), {'team': None, 'project': None})

    def test_redact_secrets_scrubs_tokens_urls_env_and_home_paths(self):
        fake_pat = 'github_pat_' + '11ABCDEF_secret1234567890'
        fake_akia = 'AKIA' + 'IOSFODNN7EXAMPLE'
        fake_ghp = 'ghp_' + '1234567890abcdefghijklmnop'
        raw = (
            f"lin_api_AbCdEf1234567890 {fake_ghp} "
            f"{fake_pat} {fake_akia} "
            "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig "
            "Bearer standaloneBearerSecretToken999 "
            "postgres://admin:superSecret99@db.local:5432/app "
            'DATABASE_PASSWORD="quotedSecretPassword" JWT_SECRET=\'singleQuotedSecret\' '
            "LINEAR_API_KEY=secret_value_123 sk-proj-abcdef1234567890 "
            "/Users/alice/orca/workspaces/repo /Users/bob"
        )
        cleaned = fmt.redact_secrets(raw)
        for leaked in (
            "AbCdEf1234567890", "1234567890abcdefghijklmnop", "11ABCDEF_secret",
            "IOSFODNN7EXAMPLE", "eyJhbGci", "standaloneBearerSecretToken999",
            "superSecret99", "quotedSecretPassword", "singleQuotedSecret",
            "secret_value_123", "sk-proj-abcdef", "/Users/alice", "/Users/bob",
        ):
            self.assertNotIn(leaked, cleaned)
        self.assertIn("[REDACTED]", cleaned)
        self.assertIn("~/orca/workspaces/repo", cleaned)

    def test_marker_roundtrip_and_parent_subissue_rendering(self):
        session = {
            'goal': 'Add Linear session reporting to min-delivery across portable repos',
            'scope_label': 'feat/261129-linear-report',
            'repo': 'quan25211ot0433/monorepoInailsokit',
            'runtime': 'antigravity',
            'worktree': '/Users/alice/orca/workspaces/linear-report-min-delivery',
            'branch': 'feat/261129-linear-report',
            'plan': 'plans/active/261129-1118/plan.md',
            'authority': 'implement-only',
            'outcome': 'in_progress',
            'steps': [
                {'key': 'step:01-format', 'index': 1, 'title': 'Format module',
                 'state': 'Done', 'summary': 'Passed 3 tests (47b20b6)'},
                {'key': 'step:02-cli', 'index': 2, 'title': 'Session CLI',
                 'state': 'In Progress', 'summary': 'Implementing state + GraphQL'},
            ],
            'blockers': [
                {'key': fmt.blocker_key('pnpm docs:verify'), 'title': 'Broken relative link',
                 'state': 'In Progress', 'attempts': 2, 'hard_stop': True,
                 'error': 'Missing ./foo.md with token ghp_1234567890abcdefghijklmnop',
                 'action': 'Fix link target'},
            ],
            'next_steps': [
                {'key': 'next:push-pr', 'title': 'Authorize push and PR creation',
                 'owner': 'user', 'prerequisite': 'Approve push+PR rung',
                 'state': 'Todo', 'required': False},
            ],
        }
        parent = fmt.render_parent(session)
        self.assertTrue(parent['title'].startswith('[Report] '))
        self.assertLessEqual(len(parent['title']), 120)
        self.assertEqual(parent['state'], 'In Progress')
        self.assertEqual(fmt.extract_marker(parent['description']), 'parent')
        self.assertIn('\n> [!WARNING]\n> ', '\n' + parent['description'])
        self.assertNotIn('/Users/alice/', parent['description'])
        self.assertNotIn('ghp_123456', parent['description'])

        done_session = dict(session, outcome='completed', blockers=[], next_steps=[])
        self.assertEqual(fmt.render_parent(done_session)['state'], 'Done')
        self.assertIn('No required follow-up', fmt.render_parent(done_session)['description'])
        review_session = dict(session, outcome='in_review', blockers=[])
        self.assertEqual(fmt.render_parent(review_session)['state'], 'In Review')

        step_doc = fmt.render_step(session['steps'][0])
        self.assertEqual(step_doc['title'], '[Report][Step 01] Format module')
        self.assertEqual(fmt.extract_marker(step_doc['description']), 'step:01-format')

        blk_doc = fmt.render_blocker(session['blockers'][0])
        self.assertTrue(blk_doc['title'].startswith('[Report][Blocker] '))
        self.assertEqual(blk_doc['priority'], 2)
        self.assertNotIn('ghp_123456', blk_doc['description'])

        nxt_doc = fmt.render_next_step(session['next_steps'][0])
        self.assertIn('[Report][Next Step]', nxt_doc['title'])
        self.assertEqual(fmt.extract_marker(nxt_doc['description']), 'next:push-pr')

    def test_selected_answers_accumulation_rendering_and_redaction(self):
        empty_parent = fmt.render_parent({'goal': 'Empty answers test'})
        self.assertIn('## Selected Answers\n- None recorded.', empty_parent['description'])

        fake_user_prefix = '/' + 'Users/alice'
        fake_user_repo = fake_user_prefix + '/repo'
        fake_ghp = 'ghp_' + '1234567890abcdefghijklmnop'
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / 'state'
            wt = Path(tmp) / 'wt'
            (wt / 'docs').mkdir(parents=True)
            (wt / 'docs/min-delivery.md').write_text('Linear Report Target: team=INA, project=inailso\n')
            init_in = {
                'goal': 'Auto-recommended report test',
                'selected_answers': [{
                    'key': 'ans:handoff',
                    'stage': 'Plan Handoff',
                    'question': 'Execution mode',
                    'answer': '(Recommended) Subagent-Driven',
                    'source': 'auto-recommended',
                    'rationale': f'Disjoint tasks in {fake_user_repo}',
                }],
            }
            p1 = subprocess.run(
                [sys.executable, '-B', str(CLI_SCRIPT), 'prepare', 'init',
                 '--state-key', 'ans:1', '--state-dir', str(state_dir), '--worktree', str(wt), '--input', '-'],
                input=json.dumps(init_in), text=True, capture_output=True, check=True,
            )
            desc1 = json.loads(p1.stdout)['operations'][0]['args']['description']
            self.assertIn('## Selected Answers', desc1)
            self.assertIn('[auto-recommended] Plan Handoff — Execution mode:', desc1)
            self.assertIn('`(Recommended) Subagent-Driven`', desc1)
            self.assertNotIn(fake_user_prefix, desc1)

            fin_in = {
                'outcome': 'completed',
                'selected_answers': [{
                    'key': 'ans:preset',
                    'stage': '1-Gate',
                    'question': 'Authority Preset',
                    'answer': 'local-only',
                    'source': 'user-selected',
                    'rationale': f'Token {fake_ghp} scrubbed',
                }],
            }
            p2 = subprocess.run(
                [sys.executable, '-B', str(CLI_SCRIPT), 'prepare', 'finalize',
                 '--state-key', 'ans:1', '--state-dir', str(state_dir), '--worktree', str(wt), '--input', '-'],
                input=json.dumps(fin_in), text=True, capture_output=True, check=True,
            )
            desc2 = json.loads(p2.stdout)['operations'][0]['args']['description']
            self.assertIn('[auto-recommended] Plan Handoff — Execution mode:', desc2)
            self.assertIn('[user-selected] 1-Gate — Authority Preset:', desc2)
            self.assertNotIn('ghp_123456', desc2)


class MockLinearGraphQL:
    def __init__(self):
        self.auth_headers = []
        self.calls = []
        self.relations = []
        self.fail_status = None
        self.fail_non_json = False
        self.fail_after_creates = None
        self.creates_seen = 0
        self.counter = 3000
        self.id_map = {}

        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_POST(self):
                outer.auth_headers.append(self.headers.get('Authorization', ''))
                if outer.fail_non_json:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'<html>502 Bad Gateway</html>')
                    return
                if outer.fail_status:
                    self.send_response(outer.fail_status)
                    self.end_headers()
                    self.wfile.write(b'{"errors":[{"message":"service unavailable"}]}')
                    return
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', '0'))).decode('utf-8'))
                query = body.get('query', '')
                variables = body.get('variables') or {}
                outer.calls.append((query, variables))
                if 'teams' in query and 'states' in query:
                    resp = {'data': {
                        'teams': {'nodes': [{
                            'id': 'team-uuid-ina', 'key': 'INA', 'name': 'InailsoSysTeam',
                            'states': {'nodes': [
                                {'id': 'st-todo', 'name': 'Todo', 'type': 'unstarted'},
                                {'id': 'st-prog', 'name': 'In Progress', 'type': 'started'},
                                {'id': 'st-rev', 'name': 'In Review', 'type': 'started'},
                                {'id': 'st-done', 'name': 'Done', 'type': 'completed'},
                            ]},
                            'projects': {'nodes': [{'id': 'proj-uuid-inailso', 'name': 'inailso', 'slugId': 'inailso'}]},
                        }]},
                    }}
                elif 'issueRelationCreate' in query:
                    outer.relations.append(variables.get('input'))
                    resp = {'data': {'issueRelationCreate': {'success': True}}}
                elif 'issueCreate' in query:
                    outer.creates_seen += 1
                    if outer.fail_after_creates is not None and outer.creates_seen > outer.fail_after_creates:
                        self.send_response(503)
                        self.end_headers()
                        self.wfile.write(b'{"errors":[{"message":"mid-batch failure"}]}')
                        return
                    outer.counter += 1
                    inp = variables['input']
                    assert 'teamId' in inp and 'team' not in inp
                    uid, ident = f'uuid-{outer.counter}', f'INA-{outer.counter}'
                    outer.id_map[uid] = ident
                    resp = {'data': {'issueCreate': {'success': True, 'issue': {
                        'id': uid, 'identifier': ident,
                        'url': f'https://linear.app/inailsosys/issue/{ident}',
                    }}}}
                elif 'issueUpdate' in query:
                    issue_id = variables['id']
                    ident = outer.id_map.get(issue_id, issue_id)
                    resp = {'data': {'issueUpdate': {'success': True, 'issue': {
                        'id': issue_id, 'identifier': ident,
                        'url': f'https://linear.app/inailsosys/issue/{ident}',
                    }}}}
                else:
                    resp = {'errors': [{'message': 'unknown query'}]}
                raw = json.dumps(resp).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        host, port = self.server.server_address
        return f'http://{host}:{port}/graphql'

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class SessionReportCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.state_dir = self.base / 'state'
        self.worktree = self.base / 'wt'
        (self.worktree / 'docs').mkdir(parents=True)
        (self.worktree / 'docs/min-delivery.md').write_text(
            '# Delivery Guide\nLinear Report Target: team=INA, project=inailso\n'
        )

    def run_cli(self, *args, stdin_obj=None, env_extra=None, expect_ok=True):
        env = dict(os.environ)
        env.pop('LINEAR_API_KEY', None)
        if env_extra:
            env.update(env_extra)
        stdin_text = json.dumps(stdin_obj) if stdin_obj is not None else None
        proc = subprocess.run(
            [sys.executable, '-B', str(CLI_SCRIPT), *map(str, args)],
            input=stdin_text, text=True, capture_output=True, env=env, check=False,
        )
        if expect_ok:
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc.returncode, (json.loads(proc.stdout) if proc.stdout.strip() else None), proc.stderr

    def test_resolve_config_and_skip_modes(self):
        _, cfg, _ = self.run_cli('resolve-config', '--worktree', self.worktree)
        self.assertEqual(cfg, {'team': 'INA', 'project': 'inailso'})
        _, override, _ = self.run_cli('resolve-config', '--worktree', self.worktree, '--linear-project', 'kyc')
        self.assertEqual(override, {'team': 'INA', 'project': 'kyc'})

        # --no-report and check mode skip with zero state files
        _, skipped_flag, _ = self.run_cli(
            'prepare', 'init', '--state-key', 'repo:s1', '--state-dir', self.state_dir,
            '--no-report', '--input', '-', stdin_obj={'goal': 'Test'},
        )
        self.assertTrue(skipped_flag['skipped'])
        self.assertFalse(self.state_dir.exists())

        _, skipped_check, _ = self.run_cli(
            'prepare', 'init', '--state-key', 'repo:s1', '--state-dir', self.state_dir,
            '--input', '-', stdin_obj={'mode': 'check', 'goal': 'Read-only check'},
        )
        self.assertTrue(skipped_check['skipped'])

        # Unconfigured repo (team=None) in MCP mode skips cleanly without invalid team=null save_issue
        empty_wt = self.base / 'empty_wt'
        empty_wt.mkdir()
        _, no_target, _ = self.run_cli(
            'prepare', 'init', '--state-key', 'generic:s1', '--state-dir', self.state_dir,
            '--worktree', empty_wt, '--input', '-', stdin_obj={'goal': 'Generic repo'},
        )
        self.assertEqual(no_target['reason'], 'no_linear_target')
        self.assertTrue(no_target['skipped'])

    def test_mcp_lifecycle_resume_new_report_rebind_and_marker_recovery(self):
        init_payload = {
            'goal': 'Implement Linear report helper',
            'scope_label': '261129-linear-report',
            'runtime': 'antigravity',
            'branch': 'feat/linear-report',
            'worktree': str(self.worktree),
            'authority': 'implement-only',
            'steps': [
                {'key': 'step:01-format', 'index': 1, 'title': 'Format module', 'state': 'In Progress'},
                {'key': 'step:02-cli', 'index': 2, 'title': 'CLI module', 'state': 'Todo'},
            ],
        }
        _, res1, _ = self.run_cli(
            'prepare', 'init', '--state-key', 'pre-wt', '--state-dir', self.state_dir,
            '--worktree', self.worktree, '--input', '-', stdin_obj=init_payload,
        )
        self.assertEqual(len(res1['operations']), 3)
        self.assertEqual(res1['operations'][0]['key'], 'parent')
        self.assertEqual(res1['operations'][0]['args']['team'], 'INA')
        self.assertEqual(res1['operations'][0]['args']['project'], 'inailso')
        self.assertNotIn('id', res1['operations'][0]['args'])
        self.assertEqual(res1['operations'][1]['args']['parentId'], '$PARENT_ID')

        # Record receipt and verify 0600 file mode
        self.run_cli(
            'record-receipt', '--state-key', 'pre-wt', '--state-dir', self.state_dir,
            '--receipt', '-', stdin_obj={
                'bindings': {
                    'parent': {'id': 'INA-2000', 'uuid': 'u-2000', 'url': 'https://linear.app/issue/INA-2000'},
                    'step:01-format': {'id': 'INA-2001', 'uuid': 'u-2001'},
                    'step:02-cli': {'id': 'INA-2002', 'uuid': 'u-2002'},
                }
            },
        )
        state_files = list(self.state_dir.glob('*.json'))
        self.assertEqual(len(state_files), 1)
        self.assertEqual(state_files[0].stat().st_mode & 0o777, 0o600)

        # Rebind from pre-worktree key to isolated worktree key
        self.run_cli(
            'prepare', 'rebind', '--state-key', 'pre-wt', '--new-key', 'iso-wt',
            '--state-dir', self.state_dir, '--input', '-', stdin_obj={},
        )

        # Resume under iso-wt reuses INA-2000 via update (has 'id', no duplicate create)
        _, resumed, _ = self.run_cli(
            'prepare', 'init', '--state-key', 'iso-wt', '--state-dir', self.state_dir,
            '--worktree', self.worktree, '--input', '-', stdin_obj=init_payload,
        )
        self.assertEqual(resumed['operations'][0]['args']['id'], 'INA-2000')
        self.assertNotIn('team', resumed['operations'][0]['args'])

        # Step + Blocker + Finalize transitions
        _, blk_res, _ = self.run_cli(
            'prepare', 'blocker', '--state-key', 'iso-wt', '--state-dir', self.state_dir,
            '--worktree', self.worktree, '--input', '-', stdin_obj={
                'blocker': {'key': 'blocker:gate1', 'title': 'Lint failed', 'state': 'In Progress',
                            'attempts': 1, 'hard_stop': False, 'error': 'unused var', 'action': 'remove var'},
            },
        )
        blk_op = [op for op in blk_res['operations'] if op['key'] == 'blocker:gate1'][0]
        self.assertEqual(blk_op['args']['parentId'], 'INA-2000')
        self.run_cli(
            'record-receipt', '--state-key', 'iso-wt', '--state-dir', self.state_dir,
            '--receipt', '-', stdin_obj={'bindings': {'blocker:gate1': {'id': 'INA-2003'}}},
        )

        _, fin_res, _ = self.run_cli(
            'prepare', 'finalize', '--state-key', 'iso-wt', '--state-dir', self.state_dir,
            '--worktree', self.worktree, '--input', '-', stdin_obj={
                'outcome': 'completed',
                'steps': [
                    {'key': 'step:01-format', 'index': 1, 'title': 'Format module', 'state': 'Done', 'summary': 'OK'},
                    {'key': 'step:02-cli', 'index': 2, 'title': 'CLI module', 'state': 'Done', 'summary': 'OK'},
                ],
                'blockers': [{'key': 'blocker:gate1', 'title': 'Lint failed', 'state': 'Done', 'attempts': 1}],
                'next_steps': [],
            },
        )
        parent_op = [op for op in fin_res['operations'] if op['key'] == 'parent'][0]
        self.assertEqual(parent_op['args']['id'], 'INA-2000')
        self.assertEqual(parent_op['args']['state'], 'Done')

        # --new-report creates a fresh parent linked via relatedTo: ['INA-2000']
        _, fresh, _ = self.run_cli(
            'prepare', 'init', '--state-key', 'iso-wt', '--state-dir', self.state_dir,
            '--worktree', self.worktree, '--new-report', '--input', '-', stdin_obj=init_payload,
        )
        self.assertNotIn('id', fresh['operations'][0]['args'])
        self.assertEqual(fresh['operations'][0]['args']['relatedTo'], ['INA-2000'])

        # Cross-machine marker recovery rebuilds bindings when local state is empty (accepting wrapped {"issues": [...]})
        _, rec, _ = self.run_cli(
            'recover-from-children', '--state-key', 'other-mac', '--parent-id', 'INA-9000',
            '--state-dir', self.state_dir, '--children', '-', stdin_obj={'issues': [
                {'id': 'INA-9001', 'description': 'Body\n\n<!-- min-delivery-report: key=step:01-format -->'},
                {'id': 'INA-9002', 'description': 'Body\n\n<!-- min-delivery-report: key=blocker:gate1 -->'},
            ]},
        )
        self.assertEqual(rec['bindings']['parent']['id'], 'INA-9000')
        self.assertEqual(rec['bindings']['step:01-format']['id'], 'INA-9001')
        self.assertEqual(rec['bindings']['blocker:gate1']['id'], 'INA-9002')

        # MCP degraded record-receipt stores redacted last_error and clears it on synced
        _, deg_rec, _ = self.run_cli(
            'record-receipt', '--state-key', 'other-mac', '--state-dir', self.state_dir,
            '--receipt', '-', stdin_obj={'sync_status': 'degraded', 'last_error': 'OAuth token ghp_1234567890abcdefghijklmnop expired'},
        )
        saved_deg = json.loads(Path(deg_rec['state_path']).read_text())
        self.assertEqual(saved_deg['sync_status'], 'degraded')
        self.assertIn('[REDACTED]', saved_deg['last_error'])
        _, ok_rec, _ = self.run_cli(
            'record-receipt', '--state-key', 'other-mac', '--state-dir', self.state_dir,
            '--receipt', '-', stdin_obj={'sync_status': 'synced'},
        )
        saved_ok = json.loads(Path(ok_rec['state_path']).read_text())
        self.assertNotIn('last_error', saved_ok)

        # Invoking CLI WITHOUT -B produces zero __pycache__ inside scripts/
        proc_no_b = subprocess.run(
            [sys.executable, str(CLI_SCRIPT), 'resolve-config', '--worktree', str(self.worktree)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc_no_b.returncode, 0)
        self.assertFalse((SCRIPT_DIR / '__pycache__').exists())

    def test_graphql_transport_auth_headers_relations_and_degraded_fallback(self):
        mock = MockLinearGraphQL()
        self.addCleanup(mock.close)
        payload = {
            'goal': 'GraphQL transport run',
            'scope_label': 'gql-test',
            'steps': [{'key': 'step:01', 'index': 1, 'title': 'Step one', 'state': 'In Progress'}],
        }
        # 1. Personal lin_api_* key sends raw Authorization header (NO Bearer prefix)
        _, gql_init, _ = self.run_cli(
            'prepare', 'init', '--state-key', 'gql:1', '--state-dir', self.state_dir,
            '--worktree', self.worktree, '--transport', 'graphql', '--input', '-',
            stdin_obj=payload,
            env_extra={'LINEAR_API_KEY': 'lin_api_testPersonalKey999', 'LINEAR_GRAPHQL_URL': mock.url},
        )
        self.assertEqual(gql_init['sync_status'], 'synced')
        self.assertEqual(gql_init['bindings']['parent']['id'], 'INA-3001')
        self.assertEqual(gql_init['bindings']['step:01']['id'], 'INA-3002')
        self.assertTrue(all(h == 'lin_api_testPersonalKey999' for h in mock.auth_headers))

        # 2. --new-report with OAuth token sends Bearer header and calls issueRelationCreate
        mock.auth_headers.clear()
        _, gql_new, _ = self.run_cli(
            'prepare', 'init', '--state-key', 'gql:1', '--state-dir', self.state_dir,
            '--worktree', self.worktree, '--transport', 'graphql', '--new-report', '--input', '-',
            stdin_obj=payload,
            env_extra={'LINEAR_API_KEY': 'oauth_access_token_xyz', 'LINEAR_GRAPHQL_URL': mock.url},
        )
        self.assertEqual(gql_new['sync_status'], 'synced')
        self.assertTrue(all(h == 'Bearer oauth_access_token_xyz' for h in mock.auth_headers))
        self.assertEqual(len(mock.relations), 1)
        self.assertEqual(mock.relations[0]['type'], 'related')

        # 3. Non-JSON 502 HTML under --allow-degraded exits 0 without JSONDecodeError crash
        mock.fail_non_json = True
        _, deg_html, _ = self.run_cli(
            'prepare', 'step', '--state-key', 'gql:1', '--state-dir', self.state_dir,
            '--worktree', self.worktree, '--transport', 'graphql', '--allow-degraded', '--input', '-',
            stdin_obj={'step': {'key': 'step:01', 'index': 1, 'title': 'Step one', 'state': 'Done'}},
            env_extra={'LINEAR_API_KEY': 'Bearer preBearerToken123', 'LINEAR_GRAPHQL_URL': mock.url},
        )
        self.assertEqual(deg_html['sync_status'], 'degraded')
        mock.fail_non_json = False

        # 4. Mid-batch failure after parent issueCreate preserves parent binding so retry does not duplicate parent
        mock.creates_seen = 0
        mock.fail_after_creates = 1
        _, mid_fail, _ = self.run_cli(
            'prepare', 'init', '--state-key', 'gql:mid', '--state-dir', self.state_dir,
            '--worktree', self.worktree, '--transport', 'graphql', '--allow-degraded', '--input', '-',
            stdin_obj=payload,
            env_extra={'LINEAR_API_KEY': 'lin_api_testPersonalKey999', 'LINEAR_GRAPHQL_URL': mock.url},
        )
        self.assertEqual(mid_fail['sync_status'], 'degraded')
        mid_saved = json.loads(Path(mid_fail['state_path']).read_text())
        saved_parent_id = mid_saved['bindings']['parent']['id']
        self.assertTrue(saved_parent_id.startswith('INA-'))

        mock.fail_after_creates = None
        _, mid_retry, _ = self.run_cli(
            'prepare', 'init', '--state-key', 'gql:mid', '--state-dir', self.state_dir,
            '--worktree', self.worktree, '--transport', 'graphql', '--allow-degraded', '--input', '-',
            stdin_obj=payload,
            env_extra={'LINEAR_API_KEY': 'lin_api_testPersonalKey999', 'LINEAR_GRAPHQL_URL': mock.url},
        )
        self.assertEqual(mid_retry['sync_status'], 'synced')
        self.assertEqual(mid_retry['bindings']['parent']['id'], saved_parent_id)


if __name__ == '__main__':
    unittest.main()
