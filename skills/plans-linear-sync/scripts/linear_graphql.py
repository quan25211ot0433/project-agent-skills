#!/usr/bin/env python3
"""Zero-dependency Linear GraphQL client, paginated reader, executor, and readback verifier."""
from collections.abc import Callable, Mapping, Sequence
import json
from pathlib import Path
import re
import sys
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import reconciler  # noqa: E402

DEFAULT_LINEAR_ENDPOINT = 'https://api.linear.app/graphql'
_LOOPBACK_HOSTS = frozenset({'127.0.0.1', '::1', 'localhost'})
_RETRYABLE_STATUS_CODES = frozenset({429, 502, 503, 504})
_LIN_TOKEN_RE = re.compile(r'lin_api_[A-Za-z0-9_]+')
_BEARER_TOKEN_RE = re.compile(r'\b(Bearer\s+)[A-Za-z0-9._~+/=-]+')
_MCP_TRUNCATED_DESC_RE = re.compile(r'\(truncated,\s*use\s+`?get_issue`?\b', re.IGNORECASE)

_TEAM_PROJECTS_QUERY = """
query FetchTeamProjects($teamKey: String!, $cursor: String) {
  teams(filter: { key: { eq: $teamKey } }, first: 2) {
    nodes {
      id
      key
      name
      states(first: 100) {
        nodes {
          id
          name
          type
        }
      }
      projects(first: 100, after: $cursor) {
        nodes {
          id
          name
          slugId
        }
        pageInfo {
          hasNextPage
          endCursor
        }
      }
    }
  }
}
""".strip()

_SNAPSHOT_FIRST_PAGE_QUERY = """
query FetchProjectSnapshot($teamKey: String!, $projectName: String!, $cursor: String) {
  teams(filter: { key: { eq: $teamKey } }, first: 2) {
    nodes {
      id
      key
      name
      states(first: 100) {
        nodes {
          id
          name
          type
        }
      }
      projects(first: 100) {
        nodes {
          id
          name
          slugId
        }
        pageInfo {
          hasNextPage
          endCursor
        }
      }
    }
  }
  issues(first: 100, after: $cursor, includeArchived: true, filter: {project: {name: {eqIgnoreCase: $projectName}}}) {
    nodes {
      id
      identifier
      title
      description
      priority
      state {
        id
        name
        type
      }
      parent {
        id
        identifier
      }
      comments(last: 50) {
        nodes {
          body
        }
      }
    }
    pageInfo {
      hasNextPage
      endCursor
    }
  }
}
""".strip()

_SNAPSHOT_NEXT_PAGE_QUERY = """
query FetchProjectIssuesPage($projectName: String!, $cursor: String) {
  issues(first: 100, after: $cursor, includeArchived: true, filter: {project: {name: {eqIgnoreCase: $projectName}}}) {
    nodes {
      id
      identifier
      title
      description
      priority
      state {
        id
        name
        type
      }
      parent {
        id
        identifier
      }
      comments(last: 50) {
        nodes {
          body
        }
      }
    }
    pageInfo {
      hasNextPage
      endCursor
    }
  }
}
""".strip()

_ISSUE_CREATE_MUTATION = """
mutation IssueCreate($input: IssueCreateInput!) {
  issueCreate(input: $input) {
    success
    issue {
      id
      identifier
    }
  }
}
""".strip()

_ISSUE_UPDATE_MUTATION = """
mutation IssueUpdate($id: String!, $input: IssueUpdateInput!) {
  issueUpdate(id: $id, input: $input) {
    success
    issue {
      id
      identifier
    }
  }
}
""".strip()

_COMMENT_CREATE_MUTATION = """
mutation CommentCreate($input: CommentCreateInput!) {
  commentCreate(input: $input) {
    success
    comment {
      id
    }
  }
}
""".strip()

_PROJECT_CREATE_MUTATION = """
mutation ProjectCreate($input: ProjectCreateInput!) {
  projectCreate(input: $input) {
    success
    project {
      id
      name
      slugId
    }
  }
}
""".strip()


def scrub_api_key(message: str, api_key: str = '') -> str:
    """Remove raw API keys and Linear/Bearer credentials from error text."""
    text = str(message or '')
    cleaned_key = (api_key or '').strip()
    if cleaned_key:
        raw_token = cleaned_key[7:].strip() if cleaned_key.lower().startswith('bearer ') else cleaned_key
        for candidate in {cleaned_key, raw_token, urllib.parse.quote(raw_token, safe='')}:
            if candidate:
                text = text.replace(candidate, '<redacted>')
    text = _LIN_TOKEN_RE.sub('<redacted>', text)
    text = _BEARER_TOKEN_RE.sub(r'\1<redacted>', text)
    return text


class LinearGraphQLError(RuntimeError):
    """Raised when Linear GraphQL validation, transport, or mutation execution fails."""

    def __init__(self, message: str, api_key: str = '') -> None:
        super().__init__(scrub_api_key(message, api_key))


def _origin_tuple(parsed: urllib.parse.SplitResult) -> tuple[str, str, int | None]:
    scheme = (parsed.scheme or '').lower()
    host = (parsed.hostname or '').lower()
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port is None:
        port = 443 if scheme == 'https' else 80 if scheme == 'http' else None
    return (scheme, host, port)


def _validate_endpoint_split(parsed: urllib.parse.SplitResult, api_key: str = '') -> None:
    scheme = (parsed.scheme or '').lower()
    host = (parsed.hostname or '').lower()
    if not host or parsed.username is not None or parsed.password is not None:
        raise LinearGraphQLError('Invalid Linear GraphQL endpoint URL', api_key=api_key)
    try:
        _ = parsed.port
    except ValueError as exc:
        raise LinearGraphQLError('Invalid port in Linear GraphQL endpoint URL', api_key=api_key) from exc
    if scheme == 'https':
        return
    if scheme == 'http' and host in _LOOPBACK_HOSTS:
        return
    raise LinearGraphQLError(
        f'Linear GraphQL endpoint must use https:// (got {scheme or "empty"}://{host})',
        api_key=api_key,
    )


class _SameOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuses cross-origin redirects so Authorization headers never leak."""

    def __init__(self, allowed_origin: tuple[str, str, int | None], api_key: str) -> None:
        super().__init__()
        self._allowed_origin = allowed_origin
        self._api_key = api_key

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved_url = urllib.parse.urljoin(req.full_url, newurl)
        target = urllib.parse.urlsplit(resolved_url)
        try:
            _validate_endpoint_split(target, api_key=self._api_key)
        except LinearGraphQLError:
            self._strip_auth(req)
            raise
        if _origin_tuple(target) != self._allowed_origin:
            self._strip_auth(req)
            raise LinearGraphQLError(
                f'Refusing cross-origin redirect to {target.scheme}://{target.hostname}',
                api_key=self._api_key,
            )
        return super().redirect_request(req, fp, code, msg, headers, resolved_url)

    @staticmethod
    def _strip_auth(req: urllib.request.Request) -> None:
        for hdrs in (req.headers, req.unredirected_hdrs):
            for key in list(hdrs):
                if key.lower() == 'authorization':
                    hdrs.pop(key, None)


def _extract_comments(raw_comments: Any) -> tuple[str, ...]:
    if isinstance(raw_comments, Mapping):
        nodes = raw_comments.get('nodes') or ()
    elif isinstance(raw_comments, Sequence) and not isinstance(raw_comments, (str, bytes)):
        nodes = raw_comments
    else:
        return ()

    bodies: list[str] = []
    for entry in nodes:
        if isinstance(entry, str):
            bodies.append(entry)
        elif isinstance(entry, Mapping) and entry.get('body') is not None:
            bodies.append(str(entry['body']))
    return tuple(bodies)


def normalize_snapshot_dict(
    data: Mapping[str, Any],
) -> tuple[dict[str, Any], list[reconciler.LinearIssue], list[dict[str, str]], bool]:
    """Normalize either a linear_graphql.py snapshot or a Linear MCP list_issues snapshot."""
    if not isinstance(data, Mapping):
        raise ValueError('Snapshot root must be a JSON object')

    raw_states = data.get('workflow_states') or data.get('statuses') or data.get('states') or ()
    if not isinstance(raw_states, Sequence) or isinstance(raw_states, (str, bytes)):
        raise ValueError('Snapshot workflow_states must be a list')

    workflow_states: list[dict[str, str]] = []
    state_by_name: dict[str, dict[str, str]] = {}
    state_by_id: dict[str, dict[str, str]] = {}
    for item in raw_states:
        if not isinstance(item, Mapping):
            continue
        st = {
            'id': str(item.get('id') or '').strip(),
            'name': str(item.get('name') or '').strip(),
            'type': str(item.get('type') or '').strip(),
        }
        workflow_states.append(st)
        if st['name']:
            state_by_name.setdefault(st['name'].lower(), st)
        if st['id']:
            state_by_id.setdefault(st['id'], st)

    if 'complete' in data:
        complete = bool(data['complete']) and (data.get('hasNextPage') is not True)
    else:
        complete = data.get('hasNextPage') is False

    raw_issues = data.get('issues') if 'issues' in data else data.get('nodes', ())
    if not isinstance(raw_issues, Sequence) or isinstance(raw_issues, (str, bytes)):
        raise ValueError('Snapshot issues must be a list')

    issues: list[reconciler.LinearIssue] = []
    for item in raw_issues:
        if not isinstance(item, Mapping):
            raise ValueError('Each snapshot issue must be an object')
        raw_id = str(item.get('id') or '').strip()
        raw_uuid = str(item.get('uuid') or '').strip()
        if not raw_id and not raw_uuid:
            raise ValueError('Snapshot issue missing id/uuid')

        issue_id = raw_uuid or raw_id
        identifier = raw_id if raw_uuid else str(item.get('identifier') or raw_id).strip()

        state_field = item.get('state')
        if isinstance(state_field, Mapping):
            state_id = str(state_field.get('id') or '').strip()
            state_name = str(state_field.get('name') or '').strip()
            state_type = str(state_field.get('type') or '').strip()
        else:
            state_id = str(item.get('stateId') or item.get('state_id') or '').strip()
            state_name = str(
                item.get('status')
                or (state_field if isinstance(state_field, str) else '')
                or item.get('state_name')
                or ''
            ).strip()
            state_type = str(item.get('statusType') or item.get('state_type') or '').strip()

        if not state_id and state_name:
            matched_st = state_by_name.get(state_name.lower())
            if matched_st is not None:
                state_id = matched_st['id']
                if not state_type:
                    state_type = matched_st['type']
        elif state_id and not state_name:
            matched_st = state_by_id.get(state_id)
            if matched_st is not None:
                state_name = matched_st['name']
                if not state_type:
                    state_type = matched_st['type']

        parent_field = item.get('parent')
        if isinstance(parent_field, Mapping):
            parent_id = str(parent_field.get('id') or parent_field.get('identifier') or '').strip() or None
        else:
            raw_parent = item.get('parentId') if 'parentId' in item else item.get('parent_id')
            parent_id = str(raw_parent).strip() or None if raw_parent is not None else None

        raw_priority = item.get('priority', 0)
        if isinstance(raw_priority, Mapping):
            priority = int(raw_priority.get('value') or 0)
        elif raw_priority is None or isinstance(raw_priority, bool):
            priority = 0
        else:
            priority = int(raw_priority)

        description = str(item.get('description') or '')
        if _MCP_TRUNCATED_DESC_RE.search(description):
            raise ValueError(
                f'Issue {identifier} has a truncated MCP list_issues description; '
                'hydrate full descriptions via get_issue before running mcp-plan or mcp-verify'
            )

        issues.append(
            reconciler.LinearIssue(
                id=issue_id,
                identifier=identifier,
                title=str(item.get('title') or ''),
                description=description,
                state_id=state_id,
                state_name=state_name,
                state_type=state_type,
                priority=priority,
                parent_id=parent_id,
                comments=_extract_comments(item.get('comments')),
            )
        )

    meta = {
        'schema_version': int(data.get('schema_version', 1)) if isinstance(data.get('schema_version'), int) else 1,
        'include_archived': bool(data.get('include_archived', data.get('includeArchived', False))),
        'project_exists': bool(data.get('project_exists', True)),
        'team': dict(data['team']) if isinstance(data.get('team'), Mapping) else {},
        'project': dict(data['project']) if isinstance(data.get('project'), Mapping) else {},
    }
    return meta, issues, workflow_states, complete


class LinearGraphQLClient:
    """Paginated Linear GraphQL transport with retry backoff, redirect guard, and readback check."""

    def __init__(
        self,
        api_key: str,
        endpoint: str = DEFAULT_LINEAR_ENDPOINT,
        timeout: float = 15.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        max_retries: int = 3,
    ) -> None:
        cleaned_key = (api_key or '').strip()
        if not cleaned_key:
            raise LinearGraphQLError('LINEAR_API_KEY must be a non-empty string')
        parsed = urllib.parse.urlsplit((endpoint or '').strip())
        _validate_endpoint_split(parsed, api_key=cleaned_key)

        self._api_key = cleaned_key
        self._endpoint = parsed.geturl()
        self._timeout = float(timeout)
        self._sleep_fn = sleep_fn
        self._max_retries = max(0, int(max_retries))
        self._opener = urllib.request.build_opener(
            _SameOriginRedirectHandler(_origin_tuple(parsed), api_key=cleaned_key)
        )

    def _execute(self, query: str, variables: Mapping[str, Any] | None = None) -> dict[str, Any]:
        body_bytes = json.dumps(
            {'query': query, 'variables': dict(variables or {})},
            separators=(',', ':'),
        ).encode('utf-8')

        for attempt in range(self._max_retries + 1):
            req = urllib.request.Request(
                self._endpoint,
                data=body_bytes,
                method='POST',
                headers={
                    'Content-Type': 'application/json',
                    'Accept': 'application/json',
                },
            )
            req.add_unredirected_header('Authorization', self._api_key)

            try:
                with self._opener.open(req, timeout=self._timeout) as resp:
                    raw_text = resp.read().decode('utf-8', errors='replace')
            except LinearGraphQLError:
                raise
            except urllib.error.HTTPError as exc:
                err_body = ''
                try:
                    err_body = exc.read().decode('utf-8', errors='replace')
                except OSError:
                    pass
                finally:
                    exc.close()
                if exc.code in _RETRYABLE_STATUS_CODES and attempt < self._max_retries:
                    self._sleep_fn(1.0 * (2 ** attempt))
                    continue
                detail = err_body.strip()[:400] or str(exc.reason or '')
                raise LinearGraphQLError(
                    f'Linear GraphQL HTTP {exc.code}: {detail}',
                    api_key=self._api_key,
                ) from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                reason = getattr(exc, 'reason', None)
                if isinstance(reason, LinearGraphQLError):
                    raise reason from exc
                raise LinearGraphQLError(
                    f'Linear GraphQL transport failure: {exc}',
                    api_key=self._api_key,
                ) from exc

            try:
                payload = json.loads(raw_text)
            except ValueError as exc:
                raise LinearGraphQLError(
                    'Malformed JSON response from Linear GraphQL endpoint',
                    api_key=self._api_key,
                ) from exc

            if not isinstance(payload, dict):
                raise LinearGraphQLError(
                    'Unexpected non-object GraphQL response from Linear',
                    api_key=self._api_key,
                )
            errors = payload.get('errors')
            if isinstance(errors, list) and errors:
                messages = [
                    str(err.get('message') or err) if isinstance(err, Mapping) else str(err)
                    for err in errors
                ]
                raise LinearGraphQLError(
                    f'Linear GraphQL error: {"; ".join(messages)}',
                    api_key=self._api_key,
                )
            data = payload.get('data')
            if not isinstance(data, dict):
                raise LinearGraphQLError(
                    'Linear GraphQL response missing data object',
                    api_key=self._api_key,
                )
            return data

        raise LinearGraphQLError('Linear GraphQL retries exhausted', api_key=self._api_key)

    def fetch_team_context(
        self,
        team_key: str,
    ) -> tuple[dict[str, str], list[dict[str, str]], dict[str, dict[str, Any]]]:
        """Query team metadata, workflow states, and all paginated projects keyed by lower-case name."""
        cursor: str | None = None
        seen_cursors: set[str] = set()
        team_meta: dict[str, str] | None = None
        workflow_states: list[dict[str, str]] = []
        projects_by_lower: dict[str, dict[str, Any]] = {}

        while True:
            data = self._execute(_TEAM_PROJECTS_QUERY, {'teamKey': team_key, 'cursor': cursor})
            nodes = ((data.get('teams') or {}).get('nodes')) or []
            if not nodes or not isinstance(nodes[0], Mapping):
                raise LinearGraphQLError(f'Linear team not found: {team_key!r}', api_key=self._api_key)
            team_node = nodes[0]
            if team_meta is None:
                team_meta = {
                    'id': str(team_node.get('id') or ''),
                    'key': str(team_node.get('key') or team_key),
                    'name': str(team_node.get('name') or ''),
                }
                raw_states = ((team_node.get('states') or {}).get('nodes')) or []
                workflow_states = [
                    {
                        'id': str(s.get('id') or ''),
                        'name': str(s.get('name') or ''),
                        'type': str(s.get('type') or ''),
                    }
                    for s in raw_states
                    if isinstance(s, Mapping)
                ]

            proj_conn = team_node.get('projects') or {}
            for proj in proj_conn.get('nodes') or ():
                if not isinstance(proj, Mapping):
                    continue
                name = str(proj.get('name') or '').strip()
                if not name:
                    continue
                projects_by_lower[name.lower()] = {
                    'id': str(proj.get('id') or ''),
                    'name': name,
                    'slugId': str(proj.get('slugId') or ''),
                    'team': dict(team_meta),
                    'workflow_states': list(workflow_states),
                }

            page_info = proj_conn.get('pageInfo') or {}
            has_next = bool(page_info.get('hasNextPage'))
            if not has_next:
                break
            end_cursor = str(page_info.get('endCursor') or '').strip()
            if not end_cursor or end_cursor in seen_cursors:
                raise LinearGraphQLError(
                    'Incomplete project pagination: hasNextPage without advancing endCursor',
                    api_key=self._api_key,
                )
            seen_cursors.add(end_cursor)
            cursor = end_cursor

        assert team_meta is not None
        return team_meta, workflow_states, projects_by_lower

    def fetch_known_projects(self, team_key: str) -> dict[str, dict[str, Any]]:
        """Query team, workflow states, and all paginated projects for team_key."""
        _team_meta, _workflow_states, projects_by_lower = self.fetch_team_context(team_key)
        return {info['name']: info for info in projects_by_lower.values()}

    def fetch_project_snapshot(self, team_key: str, project_name: str) -> dict[str, Any]:
        """Paginate all issues (includeArchived: true) for project_name into a v1 snapshot."""
        cursor: str | None = None
        seen_cursors: set[str] = set()
        team_meta: dict[str, str] = {'id': '', 'key': team_key, 'name': ''}
        project_meta: dict[str, str] = {'id': '', 'name': project_name}
        workflow_states: list[dict[str, str]] = []
        projects_need_more = False
        normalized_issues: list[dict[str, Any]] = []

        while True:
            if cursor is None:
                data = self._execute(
                    _SNAPSHOT_FIRST_PAGE_QUERY,
                    {'teamKey': team_key, 'projectName': project_name, 'cursor': None},
                )
                team_nodes = ((data.get('teams') or {}).get('nodes')) or []
                if not team_nodes or not isinstance(team_nodes[0], Mapping):
                    raise LinearGraphQLError(
                        f'Linear team not found: {team_key!r}',
                        api_key=self._api_key,
                    )
                t_node = team_nodes[0]
                team_meta = {
                    'id': str(t_node.get('id') or ''),
                    'key': str(t_node.get('key') or team_key),
                    'name': str(t_node.get('name') or ''),
                }
                workflow_states = [
                    {
                        'id': str(s.get('id') or ''),
                        'name': str(s.get('name') or ''),
                        'type': str(s.get('type') or ''),
                    }
                    for s in (((t_node.get('states') or {}).get('nodes')) or ())
                    if isinstance(s, Mapping)
                ]
                proj_conn = t_node.get('projects') or {}
                for p_node in proj_conn.get('nodes') or ():
                    if (
                        isinstance(p_node, Mapping)
                        and str(p_node.get('name') or '').strip().lower() == project_name.strip().lower()
                    ):
                        project_meta = {
                            'id': str(p_node.get('id') or ''),
                            'name': str(p_node.get('name') or project_name),
                        }
                        break
                else:
                    projects_need_more = bool((proj_conn.get('pageInfo') or {}).get('hasNextPage'))
            else:
                data = self._execute(
                    _SNAPSHOT_NEXT_PAGE_QUERY,
                    {'projectName': project_name, 'cursor': cursor},
                )

            issues_conn = data.get('issues')
            if not isinstance(issues_conn, Mapping):
                raise LinearGraphQLError(
                    'Linear GraphQL response missing issues connection',
                    api_key=self._api_key,
                )

            for node in issues_conn.get('nodes') or ():
                if not isinstance(node, Mapping):
                    continue
                st = node.get('state') if isinstance(node.get('state'), Mapping) else {}
                parent = node.get('parent') if isinstance(node.get('parent'), Mapping) else None
                normalized_issues.append({
                    'id': str(node.get('id') or ''),
                    'identifier': str(node.get('identifier') or node.get('id') or ''),
                    'title': str(node.get('title') or ''),
                    'description': str(node.get('description') or ''),
                    'priority': int(node.get('priority') or 0),
                    'state': {
                        'id': str(st.get('id') or ''),
                        'name': str(st.get('name') or ''),
                        'type': str(st.get('type') or ''),
                    },
                    'parent': (
                        {
                            'id': str(parent.get('id') or ''),
                            'identifier': str(parent.get('identifier') or ''),
                        }
                        if parent and (parent.get('id') or parent.get('identifier'))
                        else None
                    ),
                    'comments': list(_extract_comments(node.get('comments'))),
                })

            page_info = issues_conn.get('pageInfo') or {}
            has_next = bool(page_info.get('hasNextPage'))
            if not has_next:
                break
            end_cursor = str(page_info.get('endCursor') or '').strip()
            if not end_cursor or end_cursor in seen_cursors:
                raise LinearGraphQLError(
                    'Incomplete issue pagination: hasNextPage without advancing endCursor',
                    api_key=self._api_key,
                )
            seen_cursors.add(end_cursor)
            cursor = end_cursor

        if not project_meta['id'] and projects_need_more:
            all_projects = self.fetch_known_projects(team_key)
            for name, info in all_projects.items():
                if name.lower() == project_name.strip().lower():
                    project_meta = {'id': str(info['id']), 'name': name}
                    break

        return {
            'schema_version': 1,
            'complete': True,
            'include_archived': True,
            'project_exists': bool(project_meta['id']),
            'team': team_meta,
            'project': project_meta,
            'workflow_states': workflow_states,
            'issues': normalized_issues,
        }

    def create_project(self, team_id: str, project_name: str) -> dict[str, str]:
        """Create a missing Linear project when explicitly authorized via --create-missing-projects."""
        data = self._execute(
            _PROJECT_CREATE_MUTATION,
            {'input': {'name': project_name, 'teamIds': [team_id]}},
        )
        res = data.get('projectCreate') or {}
        proj = res.get('project') if isinstance(res, Mapping) else None
        if not res.get('success') or not isinstance(proj, Mapping) or not proj.get('id'):
            raise LinearGraphQLError(
                f'Failed to create Linear project {project_name!r}',
                api_key=self._api_key,
            )
        return {
            'id': str(proj['id']),
            'name': str(proj.get('name') or project_name),
            'slugId': str(proj.get('slugId') or ''),
        }

    def ensure_project(self, team_key: str, project_name: str) -> tuple[dict[str, Any], bool]:
        """Ensure project_name exists in team_key (case-insensitive), returning (project_meta, created_bool)."""
        cleaned_name = (project_name or '').strip()
        if not cleaned_name:
            raise LinearGraphQLError('Linear project name must be a non-empty string', api_key=self._api_key)
        team_meta, _workflow_states, projects_by_lower = self.fetch_team_context(team_key)
        existing = projects_by_lower.get(cleaned_name.lower())
        if existing is not None and existing.get('id'):
            return (
                {
                    'id': str(existing['id']),
                    'name': str(existing['name']),
                    'slugId': str(existing.get('slugId') or ''),
                    'team': dict(team_meta),
                },
                False,
            )
        team_id = str(team_meta.get('id') or '').strip()
        if not team_id:
            raise LinearGraphQLError(f'Linear team {team_key!r} missing id', api_key=self._api_key)
        created = self.create_project(team_id, cleaned_name)
        return ({**created, 'team': dict(team_meta)}, True)

    def apply_sync_plan(
        self,
        team_id: str,
        project_id: str,
        plan: reconciler.SyncPlan,
    ) -> dict[str, Any]:
        """Execute ordered parent creates -> child creates -> updates + transition comments."""
        created_parent_ids: dict[str, str] = {}
        failed_parent_keys: set[str] = set()
        created: list[dict[str, str]] = []
        updated: list[dict[str, str]] = []
        commented: list[dict[str, str]] = []
        skipped_children: list[str] = []
        errors: list[str] = list(plan.conflicts)

        if plan.conflicts:
            return {
                'ok': False,
                'created': created,
                'updated': updated,
                'commented': commented,
                'skipped_children': skipped_children,
                'created_parent_ids': created_parent_ids,
                'errors': errors,
            }

        parent_creates = [a for a in plan.actions if a.kind == 'create_parent']
        child_creates = [a for a in plan.actions if a.kind == 'create_child']
        updates = [a for a in plan.actions if a.kind == 'update']

        for action in parent_creates:
            inp: dict[str, Any] = {
                'teamId': team_id,
                'projectId': project_id,
                'title': action.title,
                'description': action.description,
            }
            if action.state_id:
                inp['stateId'] = action.state_id
            if action.priority is not None:
                inp['priority'] = int(action.priority)
            try:
                data = self._execute(_ISSUE_CREATE_MUTATION, {'input': inp})
                res = data.get('issueCreate') or {}
                issue = res.get('issue') if isinstance(res, Mapping) else None
                issue_uuid = str(issue.get('id') or '').strip() if isinstance(issue, Mapping) else ''
                issue_ident = str(issue.get('identifier') or issue_uuid).strip() if isinstance(issue, Mapping) else ''
                if not res.get('success') or not issue_uuid:
                    raise LinearGraphQLError(f'issueCreate returned unsuccessful for {action.key}')
            except LinearGraphQLError as exc:
                failed_parent_keys.add(action.key)
                errors.append(f'{action.key}: {exc}')
                continue

            created_parent_ids[action.key] = issue_uuid
            created.append({
                'key': action.key,
                'kind': action.kind,
                'id': issue_uuid,
                'identifier': issue_ident,
            })
            if action.comment_body:
                self._post_comment(action.key, issue_uuid, action.comment_body, commented, errors)

        for action in child_creates:
            if action.parent_key and action.parent_key in failed_parent_keys:
                skipped_children.append(action.key)
                errors.append(
                    f'Skipped child {action.key}: parent {action.parent_key} create failed'
                )
                continue
            parent_id = action.parent_issue_id or (
                created_parent_ids.get(action.parent_key) if action.parent_key else None
            )
            if not parent_id:
                skipped_children.append(action.key)
                errors.append(f'Missing parentId for child {action.key}')
                continue

            inp = {
                'teamId': team_id,
                'projectId': project_id,
                'parentId': parent_id,
                'title': action.title,
                'description': action.description,
            }
            if action.state_id:
                inp['stateId'] = action.state_id
            if action.priority is not None:
                inp['priority'] = int(action.priority)
            try:
                data = self._execute(_ISSUE_CREATE_MUTATION, {'input': inp})
                res = data.get('issueCreate') or {}
                issue = res.get('issue') if isinstance(res, Mapping) else None
                issue_uuid = str(issue.get('id') or '').strip() if isinstance(issue, Mapping) else ''
                issue_ident = str(issue.get('identifier') or issue_uuid).strip() if isinstance(issue, Mapping) else ''
                if not res.get('success') or not issue_uuid:
                    raise LinearGraphQLError(f'issueCreate returned unsuccessful for {action.key}')
            except LinearGraphQLError as exc:
                errors.append(f'{action.key}: {exc}')
                continue

            created.append({
                'key': action.key,
                'kind': action.kind,
                'id': issue_uuid,
                'identifier': issue_ident,
            })
            if action.comment_body:
                self._post_comment(action.key, issue_uuid, action.comment_body, commented, errors)

        for action in updates:
            target_id = action.issue_id or action.issue_identifier
            if not target_id:
                errors.append(f'Missing target issue_id for update {action.key}')
                continue
            inp = {
                'title': action.title,
                'description': action.description,
            }
            if action.state_id:
                inp['stateId'] = action.state_id
            if action.priority is not None:
                inp['priority'] = int(action.priority)
            if action.phase_id != 'root':
                resolved_parent = action.parent_issue_id or (
                    created_parent_ids.get(action.parent_key) if action.parent_key else None
                )
                if resolved_parent:
                    inp['parentId'] = resolved_parent

            try:
                data = self._execute(_ISSUE_UPDATE_MUTATION, {'id': target_id, 'input': inp})
                res = data.get('issueUpdate') or {}
                issue = res.get('issue') if isinstance(res, Mapping) else None
                issue_uuid = str(issue.get('id') or target_id).strip() if isinstance(issue, Mapping) else target_id
                issue_ident = (
                    str(issue.get('identifier') or action.issue_identifier or issue_uuid).strip()
                    if isinstance(issue, Mapping)
                    else (action.issue_identifier or target_id)
                )
                if not res.get('success'):
                    raise LinearGraphQLError(f'issueUpdate returned unsuccessful for {action.key}')
            except LinearGraphQLError as exc:
                errors.append(f'{action.key}: {exc}')
                continue

            updated.append({
                'key': action.key,
                'kind': action.kind,
                'id': issue_uuid,
                'identifier': issue_ident,
            })
            if action.comment_body:
                self._post_comment(action.key, issue_uuid, action.comment_body, commented, errors)

        return {
            'ok': len(errors) == 0,
            'created': created,
            'updated': updated,
            'commented': commented,
            'skipped_children': skipped_children,
            'created_parent_ids': created_parent_ids,
            'errors': errors,
        }

    def _post_comment(
        self,
        action_key: str,
        issue_id: str,
        body: str,
        commented: list[dict[str, str]],
        errors: list[str],
    ) -> None:
        try:
            data = self._execute(
                _COMMENT_CREATE_MUTATION,
                {'input': {'issueId': issue_id, 'body': body}},
            )
            res = data.get('commentCreate') or {}
            if not res.get('success'):
                raise LinearGraphQLError(f'commentCreate returned unsuccessful for {action_key}')
            commented.append({'key': action_key, 'issue_id': issue_id})
        except LinearGraphQLError as exc:
            errors.append(f'{action_key} comment: {exc}')

    def verify_readback(
        self,
        team_key: str,
        project_name: str,
        repo_key: str,
        plans: Sequence[Any],
        seed_map: Mapping[str, str] | None = None,
        sync_titles: bool = False,
    ) -> tuple[bool, reconciler.SyncPlan]:
        """Re-fetch complete Linear snapshot and confirm 0 remaining actions and 0 conflicts."""
        fresh_snapshot = self.fetch_project_snapshot(team_key, project_name)
        _meta, live_issues, workflow_states, complete = normalize_snapshot_dict(fresh_snapshot)
        post_plan = reconciler.reconcile_project(
            repo_key=repo_key,
            project=project_name,
            team_key=team_key,
            plans=plans,
            live_issues=live_issues,
            workflow_states=workflow_states,
            seed_map=seed_map or {},
            snapshot_complete=complete,
            sync_titles=sync_titles,
            comment_checkpoints=False,
        )
        converged = complete and len(post_plan.actions) == 0 and len(post_plan.conflicts) == 0
        return converged, post_plan
