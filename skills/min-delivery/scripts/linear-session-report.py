#!/usr/bin/env python3
"""Portable Linear [Report] session tracker for min-delivery."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import linear_report_format as fmt  # noqa: E402
import linear_report_transport as tx  # noqa: E402

DEFAULT_STATE_DIR = Path.home() / '.local/share/project-agent-skills/linear-reports'
SESSION_FIELDS = ('goal', 'scope_label', 'repo', 'runtime', 'worktree', 'branch', 'plan', 'authority', 'outcome', 'pr_url')


def _state_path(state_dir, state_key):
    return Path(state_dir).expanduser().resolve() / f'{hashlib.sha256(state_key.encode("utf-8")).hexdigest()[:24]}.json'

def _load_json_arg(source):
    return json.loads((sys.stdin.read() if source == '-' else Path(source).read_text(encoding='utf-8')) or '{}')

def _load_state(state_dir, state_key):
    path = _state_path(state_dir, state_key)
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {'state_key': state_key, 'session': {}, 'bindings': {}, 'sync_status': 'pending'}

def _save_state(state_dir, state_key, data):
    folder = Path(state_dir).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    target = _state_path(folder, state_key)
    fd, tmp_name = tempfile.mkstemp(prefix='.report-', dir=folder)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(json.dumps(data, indent=2, sort_keys=True) + '\n')
        os.replace(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
    return target

def _resolve_target(worktree, team_override=None, project_override=None):
    guide = Path(worktree).expanduser().resolve() / 'docs/min-delivery.md' if worktree else None
    parsed = fmt.parse_guide_target(guide.read_text(encoding='utf-8')) if (guide and guide.is_file()) else {'team': None, 'project': None}
    return {'team': team_override or parsed['team'], 'project': project_override or parsed['project']}

def _default_steps(authority):
    base = [{'key': 'step:01-implement', 'index': 1, 'title': 'Implementation & TDD', 'state': 'In Progress'},
            {'key': 'step:02-verify-review', 'index': 2, 'title': 'Verification & Independent Review', 'state': 'Todo'}]
    return base if (authority or '').lower() in ('local-edit', 'implement-only', 'local-only', '--local-only') else [*base, {'key': 'step:03-publish', 'index': 3, 'title': 'Publication & CI', 'state': 'Todo'}]

def _upsert_by_key(items, new_item):
    keys = {x.get('key') for x in items}
    return [{**x, **new_item} if x.get('key') == new_item.get('key') else x for x in items] if new_item.get('key') in keys else [*items, new_item]

def _apply_action(action, session, payload):
    updated = {**session, **{k: payload[k] for k in SESSION_FIELDS if payload.get(k) is not None}}
    if 'steps' not in updated and 'steps' not in payload:
        updated['steps'] = _default_steps(updated.get('authority'))
    for field in ('steps', 'blockers', 'next_steps', 'selected_answers'):
        updated.setdefault(field, [])
    for idx, item in enumerate(payload.get('steps') or [], start=1):
        item.setdefault('index', idx)
        updated['steps'] = _upsert_by_key(updated['steps'], item)
    if action == 'step' and isinstance(payload.get('step'), dict):
        step_item = dict(payload['step'])
        step_item.setdefault('index', len(updated['steps']) + 1)
        updated['steps'] = _upsert_by_key(updated['steps'], step_item)
    blockers = list(payload.get('blockers') or [])
    if action == 'blocker' and isinstance(payload.get('blocker'), dict):
        blockers.append(payload['blocker'])
    for raw_blk in blockers:
        blk = dict(raw_blk)
        blk.setdefault('key', fmt.blocker_key(blk.get('title') or 'blocker'))
        updated['blockers'] = _upsert_by_key(updated['blockers'], blk)
    if isinstance(payload.get('next_steps'), list):
        updated['next_steps'] = payload['next_steps']
    for raw_ans in payload.get('selected_answers') or []:
        if isinstance(raw_ans, dict):
            ans = dict(raw_ans)
            if not ans.get('key'):
                ans['key'] = f"ans:{ans.get('stage') or 'run'}:{ans.get('question') or 'choice'}"
            updated['selected_answers'] = _upsert_by_key(updated['selected_answers'], ans)
    return updated


def _select_docs(action, session, payload):
    docs = [fmt.render_parent(session)]
    if action in ('init', 'finalize'):
        return [*docs, *(fmt.render_step(s) for s in session.get('steps', [])),
                *(fmt.render_blocker(b) for b in session.get('blockers', [])),
                *(fmt.render_next_step(n) for n in session.get('next_steps', []))]
    if action == 'step' and payload.get('step'):
        return [*docs, *(fmt.render_step(s) for s in session['steps'] if s.get('key') == payload['step'].get('key'))]
    if action == 'blocker' and payload.get('blocker'):
        bkey = payload['blocker'].get('key') or fmt.blocker_key(payload['blocker'].get('title'))
        return [*docs, *(fmt.render_blocker(b) for b in session['blockers'] if b.get('key') == bkey)]
    return docs


def _build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)
    cfg = sub.add_parser('resolve-config')
    for flag in ('--worktree', '--linear-team', '--linear-project'):
        cfg.add_argument(flag, type=Path if flag == '--worktree' else str)
    prep = sub.add_parser('prepare')
    prep.add_argument('action', choices=('init', 'step', 'blocker', 'finalize', 'rebind'))
    for flag in ('--state-key', '--input'):
        prep.add_argument(flag, required=True)
    for flag in ('--new-key', '--linear-team', '--linear-project'):
        prep.add_argument(flag)
    for flag, default in (('--state-dir', DEFAULT_STATE_DIR), ('--worktree', None)):
        prep.add_argument(flag, type=Path, default=default)
    prep.add_argument('--transport', choices=('mcp', 'graphql'), default='mcp')
    for flag in ('--new-report', '--no-report', '--allow-degraded'):
        prep.add_argument(flag, action='store_true')
    for name, extra in (('record-receipt', ('--receipt',)), ('recover-from-children', ('--parent-id', '--children'))):
        p = sub.add_parser(name)
        p.add_argument('--state-dir', type=Path, default=DEFAULT_STATE_DIR)
        for req in ('--state-key', *extra):
            p.add_argument(req, required=True)
    return parser


def main():
    args = _build_parser().parse_args()
    if args.cmd == 'resolve-config':
        print(json.dumps(_resolve_target(args.worktree, args.linear_team, args.linear_project), sort_keys=True))
        return 0
    if args.cmd == 'record-receipt':
        state, receipt = _load_state(args.state_dir, args.state_key), _load_json_arg(args.receipt)
        state['bindings'].update(receipt.get('bindings') or {})
        state['sync_status'] = receipt.get('sync_status', 'synced')
        if receipt.get('last_error'):
            state['last_error'] = fmt.redact_secrets(receipt['last_error'])
        elif state['sync_status'] == 'synced':
            state.pop('last_error', None)
        path = _save_state(args.state_dir, args.state_key, state)
        print(json.dumps({'status': 'recorded', 'state_path': str(path), 'bindings': state['bindings']}, sort_keys=True))
        return 0
    if args.cmd == 'recover-from-children':
        state, raw_children = _load_state(args.state_dir, args.state_key), _load_json_arg(args.children)
        items = (raw_children.get('issues') or raw_children.get('nodes') or []) if isinstance(raw_children, dict) else (raw_children or [])
        state['bindings']['parent'] = {'id': args.parent_id}
        for child in items:
            marker = isinstance(child, dict) and fmt.extract_marker(child.get('description') or '')
            if marker and child.get('id'):
                state['bindings'][marker] = {'id': child['id'], 'uuid': child.get('uuid')}
        path = _save_state(args.state_dir, args.state_key, state)
        print(json.dumps({'status': 'recovered', 'state_path': str(path), 'bindings': state['bindings']}, sort_keys=True))
        return 0
    payload = _load_json_arg(args.input)
    if args.no_report or str(payload.get('mode') or '').lower() == 'check':
        print(json.dumps({'skipped': True, 'reason': 'opt_out_or_check'}, sort_keys=True))
        return 0
    if args.action == 'rebind':
        if not args.new_key:
            raise SystemExit('rebind requires --new-key')
        new_path = _save_state(args.state_dir, args.new_key, {**_load_state(args.state_dir, args.state_key), 'state_key': args.new_key})
        old_path = _state_path(args.state_dir, args.state_key)
        if old_path.is_file() and old_path != new_path:
            old_path.unlink()
        print(json.dumps({'status': 'rebound', 'state_path': str(new_path)}, sort_keys=True))
        return 0
    state = _load_state(args.state_dir, args.state_key)
    prev_parent = state['bindings'].get('parent') or {}
    related_to = (prev_parent.get('uuid') or prev_parent.get('id')) if args.new_report and args.transport == 'graphql' else (prev_parent.get('id') if args.new_report else None)
    if args.new_report:
        state['bindings'] = {}
    state['session'] = _apply_action(args.action, state['session'], payload)
    target = _resolve_target(args.worktree or state['session'].get('worktree'), args.linear_team, args.linear_project)
    docs = _select_docs(args.action, state['session'], payload)
    if args.transport == 'mcp':
        plan = tx.plan_mcp_operations(docs, state['bindings'], target, related_to=related_to)
        if not plan.get('skipped'):
            _save_state(args.state_dir, args.state_key, state)
        print(json.dumps(plan, sort_keys=True))
        return 0
    try:
        res = tx.execute_graphql_operations(docs, state['bindings'], target, related_to=related_to)
        state.update({'bindings': res['bindings'], 'sync_status': 'synced'})
        state.pop('last_error', None)
        res['state_path'] = str(_save_state(args.state_dir, args.state_key, state))
        print(json.dumps(res, sort_keys=True))
        return 0
    except RuntimeError as err:
        state.update({'sync_status': 'degraded', 'last_error': fmt.redact_secrets(str(err))})
        path = _save_state(args.state_dir, args.state_key, state)
        print(json.dumps({'skipped': False, 'sync_status': 'degraded', 'last_error': state['last_error'], 'state_path': str(path)}, sort_keys=True))
        return 0 if args.allow_degraded else 1


if __name__ == '__main__':
    raise SystemExit(main())
