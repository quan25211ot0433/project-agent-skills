#!/usr/bin/env python3
"""CLI entrypoint for multi-project Plans-to-Linear synchronization (diff, apply, mcp-plan, mcp-verify)."""
import argparse
from collections.abc import Mapping, Sequence
import json
import os
from pathlib import Path
import sys
from typing import Any

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import discovery  # noqa: E402
import linear_graphql  # noqa: E402
import plan_scanner  # noqa: E402
import reconciler  # noqa: E402


class UsageOrConfigError(ValueError):
    """Raised on CLI usage violations or malformed configuration/snapshot files (exit 2)."""


def _read_json_file(path: Path, label: str) -> Any:
    candidate = Path(path).expanduser()
    if not candidate.exists():
        raise UsageOrConfigError(f'{label} does not exist: {candidate}')
    if candidate.is_symlink() or not candidate.is_file():
        raise UsageOrConfigError(f'{label} must be a regular file: {candidate}')
    try:
        return json.loads(candidate.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UsageOrConfigError(f'Malformed JSON in {label} ({candidate}): {exc}') from exc


def load_normalized_snapshot(
    path: Path,
) -> tuple[dict[str, Any], list[reconciler.LinearIssue], list[dict[str, str]], bool]:
    """Load and normalize either a linear_graphql.py snapshot or a Linear MCP list_issues snapshot."""
    raw = _read_json_file(path, 'snapshot file')
    if not isinstance(raw, Mapping):
        raise UsageOrConfigError(f'Snapshot root must be a JSON object: {path}')
    try:
        return linear_graphql.normalize_snapshot_dict(raw)
    except (TypeError, ValueError) as exc:
        raise UsageOrConfigError(f'Invalid snapshot schema in {path}: {exc}') from exc


def load_seed_data(
    repo_root: Path,
    legacy_seed_path: str | None,
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Load optional .agents/plans-linear-seed.json bindings and pruned_plans."""
    if not legacy_seed_path:
        return {}, []
    resolved_root = repo_root.resolve()
    seed_file = repo_root / legacy_seed_path
    if not os.path.lexists(seed_file):
        return {}, []
    if seed_file.is_symlink() or not seed_file.resolve().is_relative_to(resolved_root) or not seed_file.is_file():
        raise UsageOrConfigError(f'Invalid legacy seed file: {seed_file}')
    raw = _read_json_file(seed_file, 'legacy seed file')
    if not isinstance(raw, dict):
        raise UsageOrConfigError(f'Legacy seed file root must be a JSON object: {seed_file}')
    version = raw.get('schema_version', 1)
    if type(version) is not int or version != 1:
        raise UsageOrConfigError(f'Legacy seed schema_version must be integer 1: {seed_file}')

    raw_bindings = raw.get('bindings', {})
    if not isinstance(raw_bindings, dict):
        raise UsageOrConfigError(f'Legacy seed bindings must be an object: {seed_file}')
    bindings: dict[str, str] = {}
    for key, val in raw_bindings.items():
        if not isinstance(key, str) or not isinstance(val, str) or not key.strip() or not val.strip():
            raise UsageOrConfigError(f'Invalid binding entry in {seed_file}: {key!r} -> {val!r}')
        bindings[key.strip()] = val.strip()

    raw_pruned = raw.get('pruned_plans', [])
    if not isinstance(raw_pruned, list) or not all(isinstance(item, dict) for item in raw_pruned):
        raise UsageOrConfigError(f'Legacy seed pruned_plans must be a list of objects: {seed_file}')
    return bindings, list(raw_pruned)


def _reconcile_repo_target(
    target: discovery.RepoTarget,
    live_issues: Sequence[reconciler.LinearIssue],
    workflow_states: Sequence[Mapping[str, str]],
    snapshot_complete: bool,
    *,
    include_archive: bool,
    plan_filter: str | None,
    sync_titles: bool,
    comment_checkpoints: bool,
    fetch_prs: bool = True,
) -> tuple[list[plan_scanner.CanonicalPlan], dict[str, str], reconciler.SyncPlan]:
    assert target.config is not None
    cfg = target.config
    seed_bindings, seed_pruned_plans = load_seed_data(target.root, cfg.legacy_seed_path)
    bound_ids = reconciler.extract_bound_plan_ids(cfg.repo_key, live_issues, seed_bindings)
    plans = plan_scanner.scan_repository_plans(
        target,
        include_archive=include_archive,
        bound_plan_ids=bound_ids,
        plan_filter=plan_filter,
        fetch_prs=fetch_prs,
        pruned_plans=seed_pruned_plans,
    )
    sync_plan = reconciler.reconcile_project(
        repo_key=cfg.repo_key,
        project=cfg.project,
        team_key=cfg.team_key,
        plans=plans,
        live_issues=live_issues,
        workflow_states=workflow_states,
        seed_map=seed_bindings,
        snapshot_complete=snapshot_complete,
        sync_titles=sync_titles,
        comment_checkpoints=comment_checkpoints,
    )
    return plans, seed_bindings, sync_plan


def _build_mcp_operations(
    team_key: str,
    project_name: str,
    sync_plan: reconciler.SyncPlan,
    live_issues: Sequence[reconciler.LinearIssue],
    *,
    project_exists: bool = True,
    snapshot_complete: bool = True,
) -> list[dict[str, Any]]:
    if not snapshot_complete or sync_plan.conflicts:
        return []
    live_by_ref: dict[str, reconciler.LinearIssue] = {}
    for issue in live_issues:
        if issue.id:
            live_by_ref[issue.id] = issue
        if issue.identifier:
            live_by_ref[issue.identifier] = issue

    operations: list[dict[str, Any]] = []
    if not project_exists:
        operations.append({
            'tool': 'save_project',
            'action_key': f'{project_name}#project',
            'kind': 'create_project',
            'arguments': {
                'name': project_name,
                'addTeams': [team_key],
            },
        })
    for action in sync_plan.actions:
        if action.kind == 'create_parent':
            operations.append({
                'tool': 'save_issue',
                'action_key': action.key,
                'kind': 'create_parent',
                'arguments': {
                    'team': team_key,
                    'project': project_name,
                    'title': action.title,
                    'description': action.description,
                    'state': action.state_name,
                    'priority': action.priority if action.priority is not None else 0,
                },
            })
        elif action.kind == 'create_child':
            parent_ref = action.parent_issue_id or f'$PARENT_UUID:{action.parent_key}'
            operations.append({
                'tool': 'save_issue',
                'action_key': action.key,
                'kind': 'create_child',
                'parent_key': action.parent_key,
                'arguments': {
                    'team': team_key,
                    'project': project_name,
                    'title': action.title,
                    'description': action.description,
                    'state': action.state_name,
                    'priority': action.priority if action.priority is not None else 0,
                    'parentId': parent_ref,
                },
            })
        elif action.kind == 'update':
            issue_ref = action.issue_identifier or action.issue_id
            if not issue_ref:
                raise UsageOrConfigError(f'Update action missing issue identifier/id: {action.key}')
            update_args: dict[str, Any] = {
                'id': issue_ref,
                'title': action.title,
                'description': action.description,
                'state': action.state_name,
            }
            if action.phase_id != 'root':
                existing_issue = live_by_ref.get(action.issue_id or '') or live_by_ref.get(issue_ref)
                parent_issue = live_by_ref.get(action.parent_issue_id or '') if action.parent_issue_id else None
                valid_refs = {
                    r
                    for r in (
                        action.parent_issue_id,
                        parent_issue.id if parent_issue else None,
                        parent_issue.identifier if parent_issue else None,
                    )
                    if r
                }
                has_matching_parent = bool(
                    existing_issue is not None
                    and existing_issue.parent_id
                    and existing_issue.parent_id in valid_refs
                )
                if not has_matching_parent:
                    update_args['parentId'] = action.parent_issue_id or f'$PARENT_UUID:{action.parent_key}'

            operations.append({
                'tool': 'save_issue',
                'action_key': action.key,
                'kind': 'update',
                'arguments': update_args,
            })
            if action.comment_body:
                operations.append({
                    'tool': 'save_comment',
                    'action_key': action.key,
                    'arguments': {
                        'issueId': issue_ref,
                        'body': action.comment_body,
                    },
                })
    return operations


def _action_summary(plans: Sequence[Any], sync_plan: reconciler.SyncPlan) -> dict[str, int]:
    return {
        'scanned_plans': len(plans),
        'create_parent': sum(1 for a in sync_plan.actions if a.kind == 'create_parent'),
        'create_child': sum(1 for a in sync_plan.actions if a.kind == 'create_child'),
        'update': sum(1 for a in sync_plan.actions if a.kind == 'update'),
        'comments': sum(1 for a in sync_plan.actions if a.comment_body),
        'noop': len(sync_plan.noop_keys),
        'preserved_unmapped_count': len(sync_plan.preserved_unmapped_ids),
        'conflicts': len(sync_plan.conflicts),
    }


def _discover_snapshot_dir_projects(snapshot_dir: Path) -> dict[str, Path]:
    directory = Path(snapshot_dir).expanduser().resolve()
    if not directory.is_dir():
        raise UsageOrConfigError(f'Snapshot directory does not exist: {directory}')
    by_lower: dict[str, Path] = {}
    for entry in sorted(directory.glob('linear-snapshot-*.json'), key=lambda p: p.name):
        if entry.is_symlink() or not entry.is_file():
            continue
        proj_slug = entry.stem[len('linear-snapshot-'):].strip()
        if proj_slug:
            by_lower[proj_slug.lower()] = entry
        meta, _, _, _ = load_normalized_snapshot(entry)
        proj_name = str(meta.get('project', {}).get('name') or '').strip()
        if proj_name:
            by_lower[proj_name.lower()] = entry
    return by_lower


def _run_mcp_plan(args: argparse.Namespace) -> int:
    if args.root is None or args.live_snapshot is None:
        raise UsageOrConfigError('mcp-plan requires both --root and --live-snapshot')
    if args.all or args.workspace_dir or args.snapshot_dir:
        raise UsageOrConfigError('mcp-plan operates on a single --root with --live-snapshot')

    meta, live_issues, workflow_states, snapshot_complete = load_normalized_snapshot(args.live_snapshot)
    snap_project = str(meta.get('project', {}).get('name') or '').strip()
    known_projects = (snap_project,) if snap_project else ()

    targets = discovery.discover_repos(
        root=args.root,
        default_team_key=args.team_key,
        known_linear_projects=known_projects,
        create_missing_project=args.create_missing_project,
    )
    target = targets[0]
    if target.config is None:
        if target.skipped_reason == 'SKIPPED_DISABLED':
            envelope = {
                'schema_version': 1,
                'mode': 'mcp-plan',
                'ok': True,
                'skipped_reason': 'SKIPPED_DISABLED',
                'summary': {
                    'scanned_plans': 0,
                    'create_parent': 0,
                    'create_child': 0,
                    'update': 0,
                    'comments': 0,
                    'noop': 0,
                    'preserved_unmapped_count': len(live_issues),
                    'conflicts': 0,
                },
                'preserved_unmapped_count': len(live_issues),
                'conflicts': [],
                'mcp_operations': [],
            }
            print(json.dumps(envelope, indent=2))
            return 0
        raise UsageOrConfigError(
            f'Repository {target.root} is not configured (.agents/plans-linear.json missing)'
        )

    project_exists = bool(meta.get('project_exists', True))
    plans, _seeds, sync_plan = _reconcile_repo_target(
        target,
        live_issues,
        workflow_states,
        snapshot_complete,
        include_archive=args.include_archive,
        plan_filter=args.plan_id,
        sync_titles=args.sync_titles,
        comment_checkpoints=args.comment_checkpoints,
        fetch_prs=(not bool(args.no_fetch_prs)) and bool(target.is_git_repo),
    )
    conflicts = list(sync_plan.conflicts)
    if not snapshot_complete and not any(
        c.startswith('CONFLICT_INCOMPLETE_SNAPSHOT') for c in conflicts
    ):
        conflicts.append(f'CONFLICT_INCOMPLETE_SNAPSHOT:{target.config.project}#snapshot')
    summary = _action_summary(plans, sync_plan)
    summary['conflicts'] = len(conflicts)
    mcp_ops = _build_mcp_operations(
        target.config.team_key,
        target.config.project,
        sync_plan,
        live_issues,
        project_exists=project_exists,
        snapshot_complete=snapshot_complete,
    )
    envelope = {
        'schema_version': 1,
        'mode': 'mcp-plan',
        'ok': snapshot_complete and len(conflicts) == 0,
        'repo_key': target.config.repo_key,
        'team_key': target.config.team_key,
        'project': target.config.project,
        'project_will_be_created': not project_exists,
        'snapshot_complete': snapshot_complete,
        'plan_filter': args.plan_id,
        'include_archive': bool(args.include_archive),
        'sync_titles': bool(args.sync_titles),
        'no_fetch_prs': bool(args.no_fetch_prs),
        'summary': summary,
        'preserved_unmapped_count': len(sync_plan.preserved_unmapped_ids),
        'preserved_unmapped_ids': list(sync_plan.preserved_unmapped_ids),
        'noop_keys': list(sync_plan.noop_keys),
        'conflicts': conflicts,
        'mcp_operations': mcp_ops,
    }
    print(json.dumps(envelope, indent=2))
    return 0 if (snapshot_complete and not conflicts) else 1


def _run_mcp_verify(args: argparse.Namespace) -> int:
    if args.root is None or args.live_snapshot is None:
        raise UsageOrConfigError('mcp-verify requires both --root and --live-snapshot')
    if args.all or args.workspace_dir or args.snapshot_dir:
        raise UsageOrConfigError('mcp-verify operates on a single --root with --live-snapshot')

    plan_filter = args.plan_id
    include_archive = bool(args.include_archive)
    sync_titles = bool(args.sync_titles)
    no_fetch_prs = bool(args.no_fetch_prs)
    expected_keys: list[str] = []
    expected_project_keys: list[str] = []

    if args.expected_plan is not None:
        expected_doc = _read_json_file(args.expected_plan, 'expected-plan file')
        if not isinstance(expected_doc, Mapping):
            raise UsageOrConfigError('expected-plan JSON root must be an object')
        if plan_filter is None and isinstance(expected_doc.get('plan_filter'), str):
            plan_filter = expected_doc['plan_filter']
        if not include_archive and expected_doc.get('include_archive') is True:
            include_archive = True
        if not sync_titles and expected_doc.get('sync_titles') is True:
            sync_titles = True
        if not no_fetch_prs and expected_doc.get('no_fetch_prs') is True:
            no_fetch_prs = True
        raw_ops = expected_doc.get('mcp_operations') or ()
        if isinstance(raw_ops, Sequence) and not isinstance(raw_ops, (str, bytes)):
            seen_keys: set[str] = set()
            for op in raw_ops:
                if isinstance(op, Mapping) and isinstance(op.get('action_key'), str):
                    ak = op['action_key']
                    if not ak or ak in seen_keys:
                        continue
                    seen_keys.add(ak)
                    if op.get('tool') == 'save_project' or op.get('kind') == 'create_project':
                        expected_project_keys.append(ak)
                    else:
                        expected_keys.append(ak)

    meta, live_issues, workflow_states, snapshot_complete = load_normalized_snapshot(args.live_snapshot)
    project_exists = bool(meta.get('project_exists', True))
    snap_project = str(meta.get('project', {}).get('name') or '').strip()
    known_projects = (snap_project,) if snap_project else ()

    targets = discovery.discover_repos(
        root=args.root,
        default_team_key=args.team_key,
        known_linear_projects=known_projects,
        create_missing_project=args.create_missing_project,
    )
    target = targets[0]
    if target.config is None:
        if target.skipped_reason == 'SKIPPED_DISABLED':
            print(json.dumps({'schema_version': 1, 'mode': 'mcp-verify', 'ok': True, 'skipped_reason': 'SKIPPED_DISABLED'}, indent=2))
            return 0
        raise UsageOrConfigError(
            f'Repository {target.root} is not configured (.agents/plans-linear.json missing)'
        )

    plans, _seeds, sync_plan = _reconcile_repo_target(
        target,
        live_issues,
        workflow_states,
        snapshot_complete,
        include_archive=include_archive,
        plan_filter=plan_filter,
        sync_titles=sync_titles,
        comment_checkpoints=False,
        fetch_prs=(not no_fetch_prs) and bool(target.is_git_repo),
    )
    noop_set = set(sync_plan.noop_keys)
    missing_expected = (
        (list(expected_project_keys) if not project_exists else [])
        + [k for k in expected_keys if k not in noop_set]
    )
    verified = (
        project_exists
        and snapshot_complete
        and len(sync_plan.actions) == 0
        and len(sync_plan.conflicts) == 0
        and len(missing_expected) == 0
    )
    envelope = {
        'schema_version': 1,
        'mode': 'mcp-verify',
        'ok': verified,
        'repo_key': target.config.repo_key,
        'team_key': target.config.team_key,
        'project': target.config.project,
        'snapshot_complete': snapshot_complete,
        'scanned_plans': len(plans),
        'noop_count': len(sync_plan.noop_keys),
        'preserved_unmapped_count': len(sync_plan.preserved_unmapped_ids),
        'remaining_actions': [
            {
                'kind': a.kind,
                'key': a.key,
                'title': a.title,
                'state': a.state_name,
            }
            for a in sync_plan.actions
        ],
        'missing_expected_keys': missing_expected,
        'conflicts': list(sync_plan.conflicts),
    }
    print(json.dumps(envelope, indent=2))
    return 0 if verified else 1


def _print_diff_or_apply_report(report: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(report, indent=2))
        return

    mode = report['mode']
    for repo_entry in report['repositories']:
        s = repo_entry['summary']
        line = (
            f"[{mode}] {repo_entry['project']} ({repo_entry['repo_key']}): "
            f"plans={s['scanned_plans']} "
            f"create_parent={s['create_parent']} "
            f"create_child={s['create_child']} "
            f"update={s['update']} "
            f"comments={s['comments']} "
            f"noop={s['noop']} "
            f"unmapped_preserved={s['preserved_unmapped_count']} "
            f"conflicts={s['conflicts']}"
        )
        if repo_entry.get('project_will_be_created'):
            line += ' project_will_be_created=true'
        if repo_entry.get('project_created'):
            line += ' project_created=true'
        if 'readback_ok' in repo_entry:
            line += f" readback={'PASS' if repo_entry['readback_ok'] else 'FAIL'}"
        print(line)
        for conflict in repo_entry.get('conflicts', ()):
            print(f'  CONFLICT: {conflict}')
        for err in repo_entry.get('errors', ()):
            print(f'  ERROR: {err}')

    for skipped in report['skipped_repositories']:
        print(f"[{mode}] {skipped['root']}: {skipped['skipped_reason']}")


def _run_diff(args: argparse.Namespace) -> int:
    if args.live_snapshot is not None and args.snapshot_dir is not None:
        raise UsageOrConfigError('Cannot combine --live-snapshot and --snapshot-dir')
    if args.live_snapshot is not None and args.all:
        raise UsageOrConfigError('Use --snapshot-dir instead of --live-snapshot with --all')

    api_key = os.environ.get('LINEAR_API_KEY', '').strip()
    if args.live_snapshot is None and args.snapshot_dir is None and not api_key:
        raise UsageOrConfigError(
            'diff requires --live-snapshot, --snapshot-dir, or LINEAR_API_KEY in environment'
        )

    single_snap: tuple[dict[str, Any], list[reconciler.LinearIssue], list[dict[str, str]], bool] | None = None
    snap_dir_map: dict[str, Path] = {}
    client: linear_graphql.LinearGraphQLClient | None = None
    known_projects: Sequence[str] = ()
    team_contexts: dict[str, tuple[dict[str, str], list[dict[str, str]], dict[str, dict[str, Any]]]] = {}

    def _get_team_context(
        team_key: str,
    ) -> tuple[dict[str, str], list[dict[str, str]], dict[str, dict[str, Any]]]:
        assert client is not None
        if team_key not in team_contexts:
            team_contexts[team_key] = client.fetch_team_context(team_key)
        return team_contexts[team_key]

    if args.live_snapshot is not None:
        single_snap = load_normalized_snapshot(args.live_snapshot)
        p_name = str(single_snap[0].get('project', {}).get('name') or '').strip()
        known_projects = (p_name,) if p_name else ()
    elif args.snapshot_dir is not None:
        snap_dir_map = _discover_snapshot_dir_projects(args.snapshot_dir)
        known_projects = tuple(snap_dir_map.keys())
    else:
        client = linear_graphql.LinearGraphQLClient(api_key=api_key, endpoint=args.endpoint)
        if args.all or not (
            Path(args.root or Path.cwd()).expanduser().resolve() / '.agents' / 'plans-linear.json'
        ).exists():
            _tm, _ws, projs_lower = _get_team_context(args.team_key)
            known_projects = tuple(info['name'] for info in projs_lower.values())

    targets = discovery.discover_repos(
        root=args.root,
        workspace_dirs=[Path(p) for p in args.workspace_dir],
        all_repos=bool(args.all),
        default_team_key=args.team_key,
        known_linear_projects=known_projects,
        create_missing_project=args.create_missing_project,
    )

    repo_reports: list[dict[str, Any]] = []
    skipped_reports: list[dict[str, str]] = []
    has_failure = False

    for target in targets:
        if target.config is None:
            if not args.all and target.skipped_reason == 'SKIPPED_UNCONFIGURED':
                raise UsageOrConfigError(
                    f'Repository {target.root} is unconfigured (.agents/plans-linear.json missing)'
                )
            skipped_reports.append({
                'root': str(target.root),
                'skipped_reason': target.skipped_reason or 'SKIPPED',
            })
            continue

        cfg = target.config
        if single_snap is not None:
            meta, live_issues, workflow_states, snapshot_complete = single_snap
            project_will_be_created = not bool(meta.get('project_exists', True))
        elif args.snapshot_dir is not None:
            snap_file = snap_dir_map.get(cfg.project.lower())
            if snap_file is None:
                if args.create_missing_project:
                    fallback_states: list[dict[str, str]] = []
                    for other_path in snap_dir_map.values():
                        _, _, st_list, _ = load_normalized_snapshot(other_path)
                        if st_list:
                            fallback_states = st_list
                            break
                    live_issues, workflow_states, snapshot_complete = [], fallback_states, True
                    project_will_be_created = True
                else:
                    has_failure = True
                    repo_reports.append({
                        'root': str(target.root),
                        'repo_key': cfg.repo_key,
                        'team_key': cfg.team_key,
                        'project': cfg.project,
                        'project_will_be_created': False,
                        'snapshot_complete': False,
                        'summary': {
                            'scanned_plans': 0,
                            'create_parent': 0,
                            'create_child': 0,
                            'update': 0,
                            'comments': 0,
                            'noop': 0,
                            'preserved_unmapped_count': 0,
                            'conflicts': 1,
                        },
                        'actions': [],
                        'conflicts': [f'CONFLICT_MISSING_SNAPSHOT:{cfg.project}'],
                    })
                    continue
            else:
                meta, live_issues, workflow_states, snapshot_complete = load_normalized_snapshot(
                    snap_file
                )
                project_will_be_created = not bool(meta.get('project_exists', True))
        else:
            assert client is not None
            _tm, team_states, projs_lower = _get_team_context(cfg.team_key)
            if cfg.project.strip().lower() not in projs_lower:
                live_issues = []
                workflow_states = team_states
                snapshot_complete = True
                project_will_be_created = True
            else:
                snap_dict = client.fetch_project_snapshot(cfg.team_key, cfg.project)
                _meta, live_issues, workflow_states, snapshot_complete = (
                    linear_graphql.normalize_snapshot_dict(snap_dict)
                )
                project_will_be_created = False

        plans, _seeds, sync_plan = _reconcile_repo_target(
            target,
            live_issues,
            workflow_states,
            snapshot_complete,
            include_archive=args.include_archive,
            plan_filter=args.plan_id,
            sync_titles=args.sync_titles,
            comment_checkpoints=args.comment_checkpoints,
            fetch_prs=(not bool(args.no_fetch_prs)) and bool(target.is_git_repo),
        )
        if sync_plan.conflicts:
            has_failure = True
        repo_reports.append({
            'root': str(target.root),
            'repo_key': cfg.repo_key,
            'team_key': cfg.team_key,
            'project': cfg.project,
            'project_will_be_created': project_will_be_created,
            'snapshot_complete': snapshot_complete,
            'summary': _action_summary(plans, sync_plan),
            'actions': [
                {
                    'kind': a.kind,
                    'key': a.key,
                    'title': a.title,
                    'state': a.state_name,
                    'issue_identifier': a.issue_identifier,
                    'has_comment': bool(a.comment_body),
                }
                for a in sync_plan.actions
            ],
            'noop_keys': list(sync_plan.noop_keys),
            'preserved_unmapped_ids': list(sync_plan.preserved_unmapped_ids),
            'conflicts': list(sync_plan.conflicts),
        })

    report = {
        'schema_version': 1,
        'mode': 'diff',
        'ok': not has_failure,
        'repositories': repo_reports,
        'skipped_repositories': skipped_reports,
    }
    _print_diff_or_apply_report(report, as_json=bool(args.json))
    return 1 if has_failure else 0


def _run_apply(args: argparse.Namespace) -> int:
    if args.live_snapshot is not None or args.snapshot_dir is not None:
        raise UsageOrConfigError('apply cannot use offline --live-snapshot or --snapshot-dir flags')
    api_key = os.environ.get('LINEAR_API_KEY', '').strip()
    if not api_key:
        raise UsageOrConfigError('apply requires LINEAR_API_KEY in environment')

    client = linear_graphql.LinearGraphQLClient(api_key=api_key, endpoint=args.endpoint)
    known_projects: Sequence[str] = ()
    if args.all or not (
        Path(args.root or Path.cwd()).expanduser().resolve() / '.agents' / 'plans-linear.json'
    ).exists():
        known_projects = tuple(client.fetch_known_projects(args.team_key).keys())

    targets = discovery.discover_repos(
        root=args.root,
        workspace_dirs=[Path(p) for p in args.workspace_dir],
        all_repos=bool(args.all),
        default_team_key=args.team_key,
        known_linear_projects=known_projects,
        create_missing_project=bool(args.create_missing_project),
    )

    allow_create_projects = bool(
        getattr(args, 'create_missing_projects', False) or args.create_missing_project
    )
    for target in targets:
        if target.config is None:
            if not args.all and target.skipped_reason == 'SKIPPED_UNCONFIGURED':
                raise UsageOrConfigError(
                    f'Repository {target.root} is unconfigured (.agents/plans-linear.json missing)'
                )
            continue
        _pre_seeds, pre_pruned = load_seed_data(target.root, target.config.legacy_seed_path)
        plan_scanner.scan_repository_plans(
            target,
            include_archive=args.include_archive,
            plan_filter=args.plan_id,
            fetch_prs=False,
            pruned_plans=pre_pruned,
        )

    repo_reports: list[dict[str, Any]] = []
    skipped_reports: list[dict[str, str]] = []
    overall_ok = True

    for target in targets:
        if target.config is None:
            if not args.all and target.skipped_reason == 'SKIPPED_UNCONFIGURED':
                raise UsageOrConfigError(
                    f'Repository {target.root} is unconfigured (.agents/plans-linear.json missing)'
                )
            skipped_reports.append({
                'root': str(target.root),
                'skipped_reason': target.skipped_reason or 'SKIPPED',
            })
            continue

        cfg = target.config
        project_created = False
        ensured_project: dict[str, Any] | None = None
        if allow_create_projects:
            ensured_project, project_created = client.ensure_project(cfg.team_key, cfg.project)

        target_project_name = str(ensured_project['name']) if ensured_project else cfg.project
        snap_dict = client.fetch_project_snapshot(cfg.team_key, target_project_name)
        meta, live_issues, workflow_states, snapshot_complete = (
            linear_graphql.normalize_snapshot_dict(snap_dict)
        )
        team_id = str(
            meta.get('team', {}).get('id')
            or (ensured_project.get('team', {}).get('id') if ensured_project else '')
            or ''
        ).strip()
        project_id = str(
            meta.get('project', {}).get('id')
            or (ensured_project.get('id') if ensured_project else '')
            or ''
        ).strip()

        if not project_id:
            overall_ok = False
            repo_reports.append({
                'root': str(target.root),
                'repo_key': cfg.repo_key,
                'team_key': cfg.team_key,
                'project': cfg.project,
                'project_created': False,
                'readback_ok': False,
                'summary': {
                    'scanned_plans': 0,
                    'create_parent': 0,
                    'create_child': 0,
                    'update': 0,
                    'comments': 0,
                    'noop': 0,
                    'preserved_unmapped_count': len(live_issues),
                    'conflicts': 0,
                },
                'conflicts': [],
                'errors': [f'Linear project {cfg.project!r} not found in team {cfg.team_key!r}'],
            })
            continue

        plans, seed_bindings, sync_plan = _reconcile_repo_target(
            target,
            live_issues,
            workflow_states,
            snapshot_complete,
            include_archive=args.include_archive,
            plan_filter=args.plan_id,
            sync_titles=args.sync_titles,
            comment_checkpoints=args.comment_checkpoints,
            fetch_prs=(not bool(args.no_fetch_prs)) and bool(target.is_git_repo),
        )

        if sync_plan.conflicts:
            overall_ok = False
            repo_reports.append({
                'root': str(target.root),
                'repo_key': cfg.repo_key,
                'team_key': cfg.team_key,
                'project': cfg.project,
                'project_created': project_created,
                'readback_ok': False,
                'summary': _action_summary(plans, sync_plan),
                'conflicts': list(sync_plan.conflicts),
                'errors': [],
            })
            continue

        if sync_plan.actions:
            receipt = client.apply_sync_plan(team_id, project_id, sync_plan)
            readback_ok, post_plan = client.verify_readback(
                cfg.team_key,
                target_project_name,
                cfg.repo_key,
                plans,
                seed_bindings,
                sync_titles=args.sync_titles,
            )
            errors = list(receipt['errors'])
            if not readback_ok:
                errors.append(
                    f'Readback verification failed: {len(post_plan.actions)} remaining actions, '
                    f'{len(post_plan.conflicts)} conflicts'
                )
            repo_ok = bool(receipt['ok']) and readback_ok
        else:
            receipt = {
                'ok': True,
                'created': [],
                'updated': [],
                'commented': [],
                'skipped_children': [],
                'errors': [],
            }
            readback_ok = bool(snapshot_complete)
            errors = [] if readback_ok else ['Initial snapshot incomplete']
            repo_ok = readback_ok

        if not repo_ok:
            overall_ok = False

        repo_reports.append({
            'root': str(target.root),
            'repo_key': cfg.repo_key,
            'team_key': cfg.team_key,
            'project': cfg.project,
            'project_created': project_created,
            'readback_ok': readback_ok,
            'summary': _action_summary(plans, sync_plan),
            'receipt': {
                'project_created': project_created,
                'created': receipt['created'],
                'updated': receipt['updated'],
                'commented': receipt['commented'],
                'skipped_children': receipt['skipped_children'],
            },
            'conflicts': [],
            'errors': errors,
        })

    report = {
        'schema_version': 1,
        'mode': 'apply',
        'ok': overall_ok,
        'repositories': repo_reports,
        'skipped_repositories': skipped_reports,
    }
    _print_diff_or_apply_report(report, as_json=bool(args.json))
    return 0 if overall_ok else 1


def _build_parser() -> argparse.ArgumentParser:
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument('--root', type=Path, default=None, help='Single repository root path')
    shared.add_argument(
        '--workspace-dir',
        action='append',
        default=[],
        help='Workspace directory to scan when --all is set (repeatable)',
    )
    shared.add_argument('--all', action='store_true', help='Discover all opted-in repositories')
    shared.add_argument('--plan', dest='plan_id', default=None, help='Scope sync to one plan_id')
    shared.add_argument(
        '--include-archive',
        action='store_true',
        help='Include unbound plans in plans/archive/',
    )
    shared.add_argument(
        '--sync-titles',
        action='store_true',
        help='Overwrite existing bound issue titles with canonical titles',
    )
    shared.add_argument(
        '--comment-checkpoints',
        action='store_true',
        help='Post receipt comments on digest changes even without state transitions',
    )
    shared.add_argument(
        '--create-missing-project',
        action='store_true',
        help='Allow auto-mapping or creating missing Linear projects',
    )
    shared.add_argument(
        '--live-snapshot',
        type=Path,
        default=None,
        help='Saved GraphQL or Linear MCP snapshot JSON path',
    )
    shared.add_argument(
        '--snapshot-dir',
        type=Path,
        default=None,
        help='Directory of linear-snapshot-<project>.json files for offline diff',
    )
    shared.add_argument(
        '--expected-plan',
        type=Path,
        default=None,
        help='Saved mcp-plan output JSON for mcp-verify',
    )
    shared.add_argument(
        '--endpoint',
        default=os.environ.get('LINEAR_GRAPHQL_ENDPOINT', linear_graphql.DEFAULT_LINEAR_ENDPOINT),
        help='Linear GraphQL endpoint URL',
    )
    shared.add_argument(
        '--team-key',
        default='INA',
        help='Default Linear team key for auto-matched repositories',
    )
    shared.add_argument(
        '--no-fetch-prs',
        action='store_true',
        help='Skip gh pr list lookup during plan scanning',
    )
    shared.add_argument('--json', action='store_true', help='Emit machine-readable JSON output')

    parser = argparse.ArgumentParser(
        prog='sync_plans_linear.py',
        description='Synchronize canonical Git plans/ state to Linear.',
    )
    subparsers = parser.add_subparsers(dest='command', required=True)
    subparsers.add_parser('diff', parents=[shared], help='Preview reconciliation diff without mutating Linear')
    apply_parser = subparsers.add_parser(
        'apply',
        parents=[shared],
        help='Apply mutations via GraphQL and verify readback',
    )
    apply_parser.add_argument(
        '--create-missing-projects',
        action='store_true',
        help='Create missing Linear projects via projectCreate for configured repositories',
    )
    subparsers.add_parser('mcp-plan', parents=[shared], help='Emit deterministic Linear MCP action manifest')
    subparsers.add_parser('mcp-verify', parents=[shared], help='Verify post-MCP snapshot readback convergence')
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == 'diff':
            return _run_diff(args)
        if args.command == 'apply':
            return _run_apply(args)
        if args.command == 'mcp-plan':
            return _run_mcp_plan(args)
        if args.command == 'mcp-verify':
            return _run_mcp_verify(args)
        raise UsageOrConfigError(f'Unknown subcommand: {args.command}')
    except (UsageOrConfigError, discovery.ConfigError) as exc:
        print(f'Error: {exc}', file=sys.stderr)
        return 2
    except linear_graphql.LinearGraphQLError as exc:
        print(f'Linear API error: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
