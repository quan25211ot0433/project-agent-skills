#!/usr/bin/env python3
"""Pure Plans-to-Linear reconciler, 3-tier binding lookup, and description fence engine."""
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
import re
from types import MappingProxyType
from typing import Any

FENCE_START = '<!-- plans-linear:start -->'
FENCE_END = '<!-- plans-linear:end -->'

_FENCE_START_LINE_RE = re.compile(r'(?m)^[ \t]*<!-- plans-linear:start -->[ \t]*(?=\r?$)')
_FENCE_END_LINE_RE = re.compile(r'(?m)^[ \t]*<!-- plans-linear:end -->[ \t]*(?=\r?$)')
_MARKER_RE = re.compile(r'<!--\s*plans-linear-sync:v1\s+(\{.*?\})\s*-->', re.DOTALL)
_RECEIPT_RE = re.compile(r'<!--\s*plans-linear-receipt:v1\s+(\{.*?\})\s*-->', re.DOTALL)
_PLAN_TOKEN_RE = re.compile(r'\(([0-9]{6}-[A-Za-z0-9_-]+)\)')
_PRIORITY_MAP = {'P0': 1, 'P1': 2, 'P2': 3, 'P3': 4}

_STATE_RULES: dict[str, tuple[tuple[str, ...], tuple[str, ...], str]] = {
    'pending': (('Backlog',), ('backlog',), 'Backlog'),
    'blocked': (('Todo',), ('unstarted',), 'Todo'),
    'in_progress': (('In Progress',), ('started',), 'In Progress'),
    'code_complete': (('In Review', 'In Progress'), ('started',), 'In Review'),
    'completed': (('Done',), ('completed',), 'Done'),
    'cancelled': (('Canceled', 'Cancelled'), ('canceled', 'cancelled'), 'Canceled'),
    'canceled': (('Canceled', 'Cancelled'), ('canceled', 'cancelled'), 'Canceled'),
}


@dataclass(frozen=True)
class LinearIssue:
    id: str
    identifier: str
    title: str
    description: str
    state_id: str
    state_name: str
    state_type: str
    priority: int = 0
    parent_id: str | None = None
    comments: tuple[str, ...] = ()


@dataclass(frozen=True)
class SyncAction:
    kind: str
    key: str
    plan_id: str
    phase_id: str
    title: str
    description: str
    state_id: str
    state_name: str
    priority: int | None
    parent_issue_id: str | None
    parent_key: str | None
    issue_id: str | None
    issue_identifier: str | None
    comment_body: str | None
    digest: str


@dataclass(frozen=True)
class SyncPlan:
    repo_key: str
    project: str
    team_key: str
    actions: tuple[SyncAction, ...]
    noop_keys: tuple[str, ...]
    preserved_unmapped_ids: tuple[str, ...]
    conflicts: tuple[str, ...]


def parse_fence_marker(description: str) -> dict | None:
    """Extract JSON dict from <!-- plans-linear-sync:v1 {...} --> inside standalone FENCE_START..FENCE_END."""
    if not isinstance(description, str) or not description:
        return None
    start_match = _FENCE_START_LINE_RE.search(description)
    if start_match is None:
        return None
    end_match = _FENCE_END_LINE_RE.search(description, start_match.end())
    if end_match is None:
        return None
    span = description[start_match.end() : end_match.start()]
    match = _MARKER_RE.search(span)
    if match is None:
        return None
    try:
        parsed = json.loads(match.group(1))
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def merge_description_fence(
    existing_description: str,
    marker: dict,
    body_lines: Sequence[str],
) -> str:
    """Insert or replace ONLY the managed standalone FENCE_START..FENCE_END span byte-for-byte."""
    marker_json = json.dumps(marker, sort_keys=True, separators=(',', ':'), ensure_ascii=True)
    sanitized_body = [str(line).replace('<!-- plans-linear:', '<!- - plans-linear:') for line in body_lines]
    fenced_block = '\n'.join([
        FENCE_START,
        f'<!-- plans-linear-sync:v1 {marker_json} -->',
        '',
        '### Canonical Plan Sync',
        '',
        *sanitized_body,
        '',
        FENCE_END,
    ])
    existing = existing_description or ''
    if existing == '':
        return fenced_block
    start_match = _FENCE_START_LINE_RE.search(existing)
    if start_match is not None:
        end_match = _FENCE_END_LINE_RE.search(existing, start_match.end())
        if end_match is not None:
            return f'{existing[:start_match.start()]}{fenced_block}{existing[end_match.end():]}'
    return f'{existing}\n\n{fenced_block}'


def compute_sync_digest(payload: Mapping[str, Any]) -> str:
    """Return deterministic 12-hex SHA-256 digest of canonical sorted-key JSON."""
    canonical = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=True)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:12]


def extract_bound_plan_ids(
    repo_key: str,
    live_issues: Sequence[LinearIssue],
    seed_map: Mapping[str, str] = MappingProxyType({}),
) -> set[str]:
    """Return union of bound plan_ids across Tier 1 markers, Tier 2 seed_map, and Tier 3 title tokens."""
    bound: set[str] = set()
    live_refs: set[str] = set()
    for issue in live_issues:
        if issue.id:
            live_refs.add(issue.id)
        if issue.identifier:
            live_refs.add(issue.identifier)
        marker = parse_fence_marker(issue.description)
        if marker is not None:
            if marker.get('repo') == repo_key:
                plan_id = marker.get('plan')
                if isinstance(plan_id, str) and plan_id:
                    bound.add(plan_id)
            elif marker.get('repo'):
                continue
        for token in _PLAN_TOKEN_RE.findall(issue.title or ''):
            bound.add(token)

    for seed_key, target_ref in (seed_map or {}).items():
        if isinstance(seed_key, str) and isinstance(target_ref, str) and target_ref in live_refs:
            plan_id = seed_key.split('#', 1)[0]
            if plan_id:
                bound.add(plan_id)
    return bound


def resolve_workflow_state(
    effective_status: str,
    workflow_states: Sequence[Mapping[str, str]],
) -> tuple[str, str]:
    """Resolve canonical effective_status to Linear (state_id, state_name)."""
    normalized = (effective_status or '').strip().lower()
    rule = _STATE_RULES.get(normalized)
    if rule is None:
        raise ValueError(f'Unsupported effective_status: {effective_status!r}')
    preferred_names, fallback_types, default_name = rule
    if not workflow_states:
        return ('', default_name)

    for pref_name in preferred_names:
        target = pref_name.lower()
        for state in workflow_states:
            if (state.get('name') or '').strip().lower() == target:
                return (state.get('id', ''), state.get('name', pref_name))

    for fb_type in fallback_types:
        target_type = fb_type.lower()
        for state in workflow_states:
            if (state.get('type') or '').strip().lower() == target_type:
                return (state.get('id', ''), state.get('name', default_name))

    raise ValueError(f'No workflow state matching effective_status={effective_status!r}')


def _has_tier1_identity(marker: dict | None) -> bool:
    return (
        isinstance(marker, dict)
        and bool(marker.get('repo'))
        and bool(marker.get('plan'))
        and bool(marker.get('phase'))
    )


def _has_foreign_tier1(marker: dict | None, repo_key: str, plan_id: str, phase_id: str) -> bool:
    if not _has_tier1_identity(marker):
        return False
    assert marker is not None
    return not (
        marker.get('repo') == repo_key
        and marker.get('plan') == plan_id
        and marker.get('phase') == phase_id
    )


def _initial_priority(plan: Any, phase: Any = None) -> int:
    raw = (getattr(phase, 'priority_code', '') if phase is not None else '') or getattr(
        plan, 'priority_code', ''
    )
    code = (raw or '').strip().upper()
    return _PRIORITY_MAP.get(code, 0)


def _render_plan_fence_body(plan: Any) -> list[str]:
    """Render canonical Markdown bullet lines inside a root plan's description fence."""
    branch = getattr(plan, 'branch', '') or ''
    pr_number = getattr(plan, 'pr_number', None)
    summary_line = getattr(plan, 'summary_line', '') or ''
    phases = tuple(getattr(plan, 'phases', ()) or ())
    body_lines = [
        f'- **Source:** `{plan.rel_path}`',
        (
            f'- **Lifecycle:** `{plan.effective_status}` | '
            f'**Tasks:** `{plan.tasks_checked}/{plan.tasks_total}` | '
            f'**Acceptance:** `{plan.criteria_checked}/{plan.criteria_total}`'
        ),
    ]
    if bool(getattr(plan, 'parent_only', False)) and phases:
        done_phases = sum(1 for ph in phases if ph.effective_status == 'completed')
        body_lines.append(f'* **Phases:** `{done_phases}/{len(phases)} completed`')
    if branch and pr_number is not None:
        body_lines.append(f'- **Branch / PR:** `{branch}` | PR `#{pr_number}`')
    elif branch:
        body_lines.append(f'- **Branch:** `{branch}`')
    elif pr_number is not None:
        body_lines.append(f'- **PR:** `#{pr_number}`')
    if summary_line:
        body_lines.append(f'- **Summary / Next:** {summary_line}')
    return body_lines


def _build_item_spec(
    repo_key: str,
    plan: Any,
    phase: Any | None,
) -> tuple[str, str, dict[str, str], list[str], str]:
    """Return (desired_title, digest, marker, body_lines, effective_status) for root or phase."""
    if phase is None:
        desired_title = f'[Plan] {plan.title} ({plan.plan_id})'
        branch = getattr(plan, 'branch', '') or ''
        pr_number = getattr(plan, 'pr_number', None)
        summary_line = getattr(plan, 'summary_line', '') or ''
        phases = tuple(getattr(plan, 'phases', ()) or ())
        body_lines = _render_plan_fence_body(plan)
        digest_payload: dict[str, Any] = {
            'effective_status': plan.effective_status,
            'rel_path': plan.rel_path,
            'tasks_checked': int(plan.tasks_checked),
            'tasks_total': int(plan.tasks_total),
            'criteria_checked': int(plan.criteria_checked),
            'criteria_total': int(plan.criteria_total),
            'branch': branch,
            'pr_number': pr_number,
            'summary_line': summary_line,
        }
        if bool(getattr(plan, 'parent_only', False)) and phases:
            done_phases = sum(1 for ph in phases if ph.effective_status == 'completed')
            digest_payload['phases_rollup'] = f'{done_phases}/{len(phases)} completed'
        digest = compute_sync_digest(digest_payload)
        marker = {'repo': repo_key, 'plan': plan.plan_id, 'phase': 'root', 'digest': digest}
        return desired_title, digest, marker, body_lines, plan.effective_status

    desired_title = f'[Phase {phase.phase_num}] {phase.title} ({plan.plan_id})'
    summary_line = getattr(phase, 'summary_line', '') or ''
    digest = compute_sync_digest({
        'effective_status': phase.effective_status,
        'rel_path': phase.rel_path,
        'tasks_checked': int(phase.tasks_checked),
        'tasks_total': int(phase.tasks_total),
        'summary_line': summary_line,
    })
    body_lines = [
        f'- **Source:** `{phase.rel_path}`',
        f'- **Lifecycle:** `{phase.effective_status}` | **Tasks:** `{phase.tasks_checked}/{phase.tasks_total}`',
    ]
    if summary_line:
        body_lines.append(f'- **Summary / Next:** {summary_line}')
    marker = {'repo': repo_key, 'plan': plan.plan_id, 'phase': phase.phase_id, 'digest': digest}
    return desired_title, digest, marker, body_lines, phase.effective_status


def _comment_has_receipt(
    comments: Sequence[str],
    receipt_marker: str,
    digest: str,
    target_state_name: str,
) -> bool:
    for raw in comments:
        text = raw or ''
        if receipt_marker in text:
            return True
        for match in _RECEIPT_RE.finditer(text):
            try:
                parsed = json.loads(match.group(1))
            except (json.JSONDecodeError, TypeError, ValueError):
                continue
            if (
                isinstance(parsed, dict)
                and parsed.get('digest') == digest
                and parsed.get('to_state') == target_state_name
            ):
                return True
    return False


def _build_transition_comment(
    issue: LinearIssue,
    existing_marker: dict | None,
    target_state_id: str,
    target_state_name: str,
    effective_status: str,
    rel_path: str,
    digest: str,
    comment_checkpoints: bool,
) -> str | None:
    if issue.state_name:
        state_changed = issue.state_name != target_state_name
    else:
        state_changed = bool(issue.state_id and target_state_id) and issue.state_id != target_state_id

    existing_digest = existing_marker.get('digest') if isinstance(existing_marker, dict) else None
    checkpoint_changed = bool(comment_checkpoints and existing_digest != digest)
    if not (state_changed or checkpoint_changed):
        return None

    receipt_json = json.dumps(
        {'digest': digest, 'to_state': target_state_name},
        sort_keys=True,
        separators=(',', ':'),
        ensure_ascii=True,
    )
    receipt_marker = f'<!-- plans-linear-receipt:v1 {receipt_json} -->'
    if _comment_has_receipt(issue.comments, receipt_marker, digest, target_state_name):
        return None

    if state_changed:
        from_label = issue.state_name or issue.state_id or 'Unknown'
        headline = (
            f'Plan sync transition: `{from_label}` -> `{target_state_name}` '
            f'(`{effective_status}`, `{rel_path}`).'
        )
    else:
        headline = f'Plan sync checkpoint: `{target_state_name}` (`{effective_status}`, `{rel_path}`).'
    return f'{headline}\n{receipt_marker}'


def reconcile_project(
    repo_key: str,
    project: str,
    team_key: str,
    plans: Sequence[Any],
    live_issues: Sequence[LinearIssue],
    workflow_states: Sequence[Mapping[str, str]],
    seed_map: Mapping[str, str] = MappingProxyType({}),
    snapshot_complete: bool = True,
    sync_titles: bool = False,
    comment_checkpoints: bool = False,
) -> SyncPlan:
    """Reconcile canonical plans and phases against live Linear issues without I/O."""
    seeds = seed_map or {}
    issue_markers = [parse_fence_marker(issue.description) for issue in live_issues]

    items: list[tuple[Any, Any | None, str, str]] = []
    for plan in plans:
        items.append((plan, None, f'{plan.plan_id}#root', 'root'))
        if not bool(getattr(plan, 'parent_only', False)):
            for phase in getattr(plan, 'phases', ()):
                items.append((plan, phase, f'{plan.plan_id}#{phase.phase_id}', phase.phase_id))

    bound_idx_by_key: dict[str, int] = {}
    ambiguous_keys: set[str] = set()
    conflicts_by_key: dict[str, str] = {}
    matched_indices: set[int] = set()
    conflicted_indices: set[int] = set()

    # Pass 1 — Tier 1: embedded fence marker
    for plan, _phase, key, phase_id in items:
        matches = [
            idx
            for idx, marker in enumerate(issue_markers)
            if isinstance(marker, dict)
            and marker.get('repo') == repo_key
            and marker.get('plan') == plan.plan_id
            and marker.get('phase') == phase_id
        ]
        if len(matches) == 1 and matches[0] not in matched_indices and matches[0] not in conflicted_indices:
            bound_idx_by_key[key] = matches[0]
            matched_indices.add(matches[0])
        elif len(matches) > 1 or (len(matches) == 1 and (matches[0] in matched_indices or matches[0] in conflicted_indices)):
            ambiguous_keys.add(key)
            conflicts_by_key[key] = f'CONFLICT_AMBIGUOUS_BINDING:{key}'
            conflicted_indices.update(matches)

    # Pass 2 — Tier 2: legacy seed_map by identifier or UUID
    for plan, _phase, key, phase_id in items:
        if key in bound_idx_by_key or key in ambiguous_keys:
            continue
        seed_ref = seeds.get(key)
        if not isinstance(seed_ref, str) or not seed_ref:
            continue
        candidates = [
            idx
            for idx, issue in enumerate(live_issues)
            if (issue.identifier == seed_ref or issue.id == seed_ref)
            and not _has_foreign_tier1(issue_markers[idx], repo_key, plan.plan_id, phase_id)
        ]
        if any(idx in matched_indices or idx in conflicted_indices for idx in candidates) or len(candidates) > 1:
            ambiguous_keys.add(key)
            conflicts_by_key[key] = f'CONFLICT_AMBIGUOUS_BINDING:{key}'
            conflicted_indices.update(candidates)
        elif len(candidates) == 1:
            bound_idx_by_key[key] = candidates[0]
            matched_indices.add(candidates[0])

    # Pass 3A — Tier 3: root title token (<plan_id>), excluding '[Phase ' child titles
    for plan, phase, key, _phase_id in items:
        if phase is not None or key in bound_idx_by_key or key in ambiguous_keys:
            continue
        token = f'({plan.plan_id})'
        matches = [
            idx
            for idx, issue in enumerate(live_issues)
            if idx not in matched_indices
            and idx not in conflicted_indices
            and not _has_tier1_identity(issue_markers[idx])
            and token in (issue.title or '')
            and '[Phase ' not in (issue.title or '')
        ]
        if len(matches) > 1 and getattr(phase, 'title', ''):
            title_needle = phase.title.strip().lower()
            narrowed = [
                idx for idx in matches
                if title_needle and title_needle in (live_issues[idx].title or '').lower()
            ]
            if len(narrowed) == 1:
                matches = narrowed
        if len(matches) == 1:
            bound_idx_by_key[key] = matches[0]
            matched_indices.add(matches[0])
        elif len(matches) > 1:
            ambiguous_keys.add(key)
            conflicts_by_key[key] = f'CONFLICT_AMBIGUOUS_BINDING:{key}'
            conflicted_indices.update(matches)

    # Pass 3B — Tier 3: child phases under an already-bound parent_issue
    for plan, phase, key, phase_id in items:
        if (
            phase is None
            or bool(getattr(plan, 'parent_only', False))
            or key in bound_idx_by_key
            or key in ambiguous_keys
        ):
            continue
        root_key = f'{plan.plan_id}#root'
        if root_key not in bound_idx_by_key:
            continue
        parent_issue = live_issues[bound_idx_by_key[root_key]]
        parent_refs = {ref for ref in (parent_issue.id, parent_issue.identifier) if ref}
        if not parent_refs:
            continue
        phase_tokens = (f'[Phase {phase.phase_num}]', f'[{phase.phase_num}.', f'({phase_id})')
        matches = [
            idx
            for idx, issue in enumerate(live_issues)
            if idx not in matched_indices
            and idx not in conflicted_indices
            and not _has_tier1_identity(issue_markers[idx])
            and issue.parent_id is not None
            and issue.parent_id in parent_refs
            and any(tok in (issue.title or '') for tok in phase_tokens)
        ]
        if len(matches) > 1 and getattr(phase, 'title', ''):
            title_needle = phase.title.strip().lower()
            narrowed = [
                idx for idx in matches
                if title_needle and title_needle in (live_issues[idx].title or '').lower()
            ]
            if len(narrowed) == 1:
                matches = narrowed
        if len(matches) == 1:
            bound_idx_by_key[key] = matches[0]
            matched_indices.add(matches[0])
        elif len(matches) > 1:
            ambiguous_keys.add(key)
            conflicts_by_key[key] = f'CONFLICT_AMBIGUOUS_BINDING:{key}'
            conflicted_indices.update(matches)

    for bound_key, bound_idx in list(bound_idx_by_key.items()):
        if bound_idx in conflicted_indices:
            del bound_idx_by_key[bound_key]
            ambiguous_keys.add(bound_key)
            conflicts_by_key.setdefault(bound_key, f'CONFLICT_AMBIGUOUS_BINDING:{bound_key}')

    create_parents: list[SyncAction] = []
    create_children: list[SyncAction] = []
    updates: list[SyncAction] = []
    noop_keys: list[str] = []
    ordered_conflicts: list[str] = []

    for plan, phase, key, phase_id in items:
        root_key = f'{plan.plan_id}#root'
        if key in conflicts_by_key:
            ordered_conflicts.append(conflicts_by_key[key])
            continue
        if phase is not None and root_key in ambiguous_keys:
            continue

        if key not in bound_idx_by_key:
            if not snapshot_complete:
                ordered_conflicts.append(f'CONFLICT_INCOMPLETE_SNAPSHOT:{key}')
                continue
            desired_title, digest, marker, body_lines, eff_status = _build_item_spec(repo_key, plan, phase)
            target_state_id, target_state_name = resolve_workflow_state(eff_status, workflow_states)
            description = merge_description_fence('', marker, body_lines)
            priority = _initial_priority(plan, phase)
            if phase is None:
                create_parents.append(SyncAction(
                    kind='create_parent',
                    key=key,
                    plan_id=plan.plan_id,
                    phase_id='root',
                    title=desired_title,
                    description=description,
                    state_id=target_state_id,
                    state_name=target_state_name,
                    priority=priority,
                    parent_issue_id=None,
                    parent_key=None,
                    issue_id=None,
                    issue_identifier=None,
                    comment_body=None,
                    digest=digest,
                ))
            else:
                parent_issue = live_issues[bound_idx_by_key[root_key]] if root_key in bound_idx_by_key else None
                parent_issue_id = (parent_issue.id or parent_issue.identifier) if parent_issue is not None else None
                create_children.append(SyncAction(
                    kind='create_child',
                    key=key,
                    plan_id=plan.plan_id,
                    phase_id=phase_id,
                    title=desired_title,
                    description=description,
                    state_id=target_state_id,
                    state_name=target_state_name,
                    priority=priority,
                    parent_issue_id=parent_issue_id,
                    parent_key=root_key,
                    issue_id=None,
                    issue_identifier=None,
                    comment_body=None,
                    digest=digest,
                ))
            continue

        issue_idx = bound_idx_by_key[key]
        issue = live_issues[issue_idx]
        existing_marker = issue_markers[issue_idx]
        desired_title, digest, marker, body_lines, eff_status = _build_item_spec(repo_key, plan, phase)
        target_state_id, target_state_name = resolve_workflow_state(eff_status, workflow_states)

        if phase is None:
            parent_issue_id = None
            parent_key = None
            parent_matches = True
        else:
            parent_key = root_key
            parent_issue = live_issues[bound_idx_by_key[root_key]] if root_key in bound_idx_by_key else None
            if parent_issue is not None:
                parent_issue_id = parent_issue.id or parent_issue.identifier
                valid_parent_refs = {ref for ref in (parent_issue.id, parent_issue.identifier) if ref}
                parent_matches = bool(issue.parent_id and issue.parent_id in valid_parent_refs)
            elif not snapshot_complete:
                parent_issue_id = issue.parent_id
                parent_matches = bool(issue.parent_id)
            else:
                parent_issue_id = None
                parent_matches = False

        if issue.state_id and target_state_id:
            state_matches = issue.state_id == target_state_id
        else:
            state_matches = issue.state_name == target_state_name

        marker_matches = (
            isinstance(existing_marker, dict)
            and existing_marker.get('repo') == repo_key
            and existing_marker.get('plan') == plan.plan_id
            and existing_marker.get('phase') == phase_id
            and existing_marker.get('digest') == digest
        )
        title_matches = not sync_titles or issue.title == desired_title

        if state_matches and marker_matches and title_matches and parent_matches:
            noop_keys.append(key)
            continue

        rel_path = plan.rel_path if phase is None else phase.rel_path
        comment_body = _build_transition_comment(
            issue=issue,
            existing_marker=existing_marker,
            target_state_id=target_state_id,
            target_state_name=target_state_name,
            effective_status=eff_status,
            rel_path=rel_path,
            digest=digest,
            comment_checkpoints=comment_checkpoints,
        )
        updates.append(SyncAction(
            kind='update',
            key=key,
            plan_id=plan.plan_id,
            phase_id=phase_id,
            title=desired_title if sync_titles else issue.title,
            description=merge_description_fence(issue.description, marker, body_lines),
            state_id=target_state_id,
            state_name=target_state_name,
            priority=None,
            parent_issue_id=parent_issue_id,
            parent_key=parent_key,
            issue_id=issue.id,
            issue_identifier=issue.identifier,
            comment_body=comment_body,
            digest=digest,
        ))

    preserved_unmapped_ids = tuple(sorted(
        issue.identifier or issue.id
        for idx, issue in enumerate(live_issues)
        if idx not in matched_indices
        and idx not in conflicted_indices
        and (issue.identifier or issue.id)
    ))

    return SyncPlan(
        repo_key=repo_key,
        project=project,
        team_key=team_key,
        actions=tuple([*create_parents, *create_children, *updates]),
        noop_keys=tuple(noop_keys),
        preserved_unmapped_ids=preserved_unmapped_ids,
        conflicts=tuple(ordered_conflicts),
    )
