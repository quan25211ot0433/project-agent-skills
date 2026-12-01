"""MCP operation planner and Linear GraphQL transport for [Report] sessions."""
import http.client
import json
import os
import urllib.error
import urllib.request

from linear_report_format import redact_secrets

DEFAULT_GRAPHQL_URL = 'https://api.linear.app/graphql'
STATE_FALLBACK_TYPES = {
    'todo': 'unstarted',
    'in progress': 'started',
    'in review': 'started',
    'done': 'completed',
}
METADATA_QUERY = """
query ReportMetadata {
  teams(first: 50) {
    nodes {
      id key name
      states(first: 50) { nodes { id name type } }
      projects(first: 50) { nodes { id name slugId } }
    }
  }
}
"""
CREATE_MUTATION = """
mutation ReportIssueCreate($input: IssueCreateInput!) {
  issueCreate(input: $input) { success issue { id identifier url } }
}
"""
UPDATE_MUTATION = """
mutation ReportIssueUpdate($id: String!, $input: IssueUpdateInput!) {
  issueUpdate(id: $id, input: $input) { success issue { id identifier url } }
}
"""
RELATION_MUTATION = """
mutation ReportIssueRelation($input: IssueRelationCreateInput!) {
  issueRelationCreate(input: $input) { success }
}
"""


def plan_mcp_operations(docs, bindings, target, related_to=None):
    needs_create = any(not (bindings.get(doc['key']) or {}).get('id') for doc in docs)
    team = (target or {}).get('team')
    project = (target or {}).get('project')
    if needs_create and not team:
        return {'skipped': True, 'reason': 'no_linear_target', 'operations': []}

    parent_id = (bindings.get('parent') or {}).get('id')
    operations = []
    for doc in docs:
        key = doc['key']
        existing_id = (bindings.get(key) or {}).get('id')
        if existing_id:
            args = {
                'id': existing_id,
                'title': doc['title'],
                'description': doc['description'],
                'state': doc['state'],
            }
        else:
            args = {
                'team': team,
                'title': doc['title'],
                'description': doc['description'],
                'state': doc['state'],
            }
            if project:
                args['project'] = project
            if key == 'parent' and related_to:
                args['relatedTo'] = [related_to]
            if key != 'parent':
                args['parentId'] = parent_id or '$PARENT_ID'
        if 'priority' in doc:
            args['priority'] = doc['priority']
        operations.append({'key': key, 'tool': 'save_issue', 'args': args})
    return {'skipped': False, 'transport': 'mcp', 'operations': operations}


def _gql_post(url, auth_header, query, variables=None):
    payload = json.dumps({'query': query, 'variables': variables or {}}).encode('utf-8')
    req = urllib.request.Request(
        url, data=payload, method='POST',
        headers={'Content-Type': 'application/json', 'Authorization': auth_header},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', errors='replace')[:240]
        raise RuntimeError(f'Linear GraphQL HTTP {exc.code}: {redact_secrets(detail)}') from None
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException, ValueError) as exc:
        raise RuntimeError(f'Linear GraphQL transport error: {redact_secrets(exc)}') from None
    if not isinstance(data, dict) or data.get('errors'):
        errs = data.get('errors') if isinstance(data, dict) else [{'message': 'invalid response'}]
        msg = '; '.join(err.get('message', 'error') for err in (errs or []))
        raise RuntimeError(f'Linear GraphQL error: {redact_secrets(msg)}')
    return data.get('data') or {}


def _resolve_team_context(teams, target):
    wanted = ((target or {}).get('team') or '').strip().lower()
    team = None
    if wanted:
        for node in teams:
            if wanted in (node['id'].lower(), node['key'].lower(), node['name'].lower()):
                team = node
                break
    elif len(teams) == 1:
        team = teams[0]
    if not team:
        raise RuntimeError('Unable to resolve Linear team; set Linear Report Target in docs/min-delivery.md')
    proj_wanted = ((target or {}).get('project') or '').strip().lower()
    project_id = None
    if proj_wanted:
        for proj in (team.get('projects') or {}).get('nodes') or []:
            if proj_wanted in (proj['id'].lower(), proj['name'].lower(), (proj.get('slugId') or '').lower()):
                project_id = proj['id']
                break
    return team['id'], project_id, (team.get('states') or {}).get('nodes') or []


def _resolve_state_id(states, state_name):
    wanted = (state_name or '').strip().lower()
    for st in states:
        if st['name'].lower() == wanted:
            return st['id']
    fallback_type = STATE_FALLBACK_TYPES.get(wanted)
    for st in states:
        if fallback_type and st.get('type') == fallback_type:
            return st['id']
    return None


def execute_graphql_operations(docs, bindings, target, related_to=None, api_url=None, api_key=None):
    key = (api_key or os.environ.get('LINEAR_API_KEY') or '').strip()
    if not key:
        raise RuntimeError('Missing LINEAR_API_KEY for graphql transport')
    url = (api_url or os.environ.get('LINEAR_GRAPHQL_URL') or DEFAULT_GRAPHQL_URL).strip()
    auth_header = key if (key.startswith('lin_api_') or key.lower().startswith('bearer ')) else f'Bearer {key}'

    meta = _gql_post(url, auth_header, METADATA_QUERY)
    teams = ((meta.get('teams') or {}).get('nodes')) or []
    team_id, project_id, states = _resolve_team_context(teams, target)

    if bindings is None:
        bindings = {}
    created_parent_uuid = None
    for doc in docs:
        dkey = doc['key']
        existing = bindings.get(dkey) or {}
        state_id = _resolve_state_id(states, doc.get('state'))
        inp = {'title': doc['title'], 'description': doc['description']}
        if state_id:
            inp['stateId'] = state_id
        if 'priority' in doc:
            inp['priority'] = doc['priority']
        target_id = existing.get('uuid') or existing.get('id')
        if target_id:
            res = _gql_post(url, auth_header, UPDATE_MUTATION, {'id': target_id, 'input': inp})
            issue = ((res.get('issueUpdate') or {}).get('issue')) or {}
        else:
            inp['teamId'] = team_id
            if project_id:
                inp['projectId'] = project_id
            if dkey != 'parent':
                parent_ref = (bindings.get('parent') or {}).get('uuid') or (bindings.get('parent') or {}).get('id')
                if parent_ref:
                    inp['parentId'] = parent_ref
            res = _gql_post(url, auth_header, CREATE_MUTATION, {'input': inp})
            issue = ((res.get('issueCreate') or {}).get('issue')) or {}
            if dkey == 'parent':
                created_parent_uuid = issue.get('id')
        bindings[dkey] = {
            'id': issue.get('identifier') or existing.get('id'),
            'uuid': issue.get('id') or existing.get('uuid'),
            'url': issue.get('url') or existing.get('url'),
        }

    if related_to and created_parent_uuid:
        _gql_post(url, auth_header, RELATION_MUTATION, {
            'input': {'issueId': created_parent_uuid, 'relatedIssueId': related_to, 'type': 'related'},
        })
    return {'skipped': False, 'transport': 'graphql', 'sync_status': 'synced', 'bindings': bindings}
