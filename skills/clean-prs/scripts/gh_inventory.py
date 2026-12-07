#!/usr/bin/env python3
"""Forge PR inventory fetcher, check-rollup normalizer, path hasher, and worktree mapper."""
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib, json, os, subprocess, time
from pathlib import Path
from typing import Protocol

ChecksSummary = dict[str, int | str]
_FAILED_CONCLUSIONS = frozenset({'FAILURE', 'TIMED_OUT', 'CANCELLED', 'ACTION_REQUIRED', 'STARTUP_FAILURE', 'STALE'})
_PASSED_CONCLUSIONS = frozenset({'SUCCESS', 'NEUTRAL', 'SKIPPED'})
_FAILED_STATES = frozenset({'FAILURE', 'ERROR'})
_BLOCKED_MERGE_STATES = frozenset({'DIRTY', 'BEHIND', 'BLOCKED'})
_GH_LIST_FIELDS = ('number,title,url,state,isDraft,headRefName,headRefOid,baseRefName,baseRefOid,'
                   'mergeCommit,mergeable,mergeStateStatus,reviewDecision')
_TRANSIENT_MARKERS = ('HTTP 502', 'HTTP 503', 'HTTP 504', '502 Bad Gateway', '503 Service', '504 Gateway')

class CertifiedRecordLike(Protocol):
    pr: int; state: str; head_sha: str; merge_sha: str; verdict: str; certified: bool; source_path: str

class BaselineScanLike(Protocol):
    highest_certified_pr: int
    records: Mapping[int, CertifiedRecordLike]

@dataclass(frozen=True)
class PullRequestSnapshot:
    number: int
    title: str
    url: str
    state: str
    is_draft: bool
    head_ref_name: str
    head_sha: str
    base_ref_name: str
    base_sha: str
    merge_sha: str
    mergeable: str
    merge_state_status: str
    review_decision: str
    checks_summary: ChecksSummary
    changed_paths_count: int
    changed_paths_sha256: str
    local_worktree: str | None
    seeded_from: str | None
    disposition: str

def _git_run(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str] | None:
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env['GIT_OPTIONAL_LOCKS'] = '0'
    try:
        return subprocess.run(['git', '-C', str(repo_root), *args],
                              capture_output=True, text=True, env=env, check=False)
    except OSError:
        return None

def summarize_checks(rollup: list[dict[str, object]] | None) -> ChecksSummary:
    if not rollup:
        return {'total': 0, 'passed': 0, 'failed': 0, 'pending': 0, 'state': 'unverified_zero_runs'}
    total = passed = failed = pending = skipped = 0
    for item in rollup:
        if not isinstance(item, dict):
            continue
        total += 1
        status = str(item.get('status') or '').strip().upper()
        conclusion = str(item.get('conclusion') or '').strip().upper()
        ctx_state = str(item.get('state') or '').strip().upper()
        if conclusion in _FAILED_CONCLUSIONS or ctx_state in _FAILED_STATES:
            failed += 1
        elif (status == 'COMPLETED' and conclusion in _PASSED_CONCLUSIONS) or ctx_state == 'SUCCESS':
            passed += 1
            if status == 'COMPLETED' and conclusion == 'SKIPPED' and ctx_state != 'SUCCESS':
                skipped += 1
        else:
            pending += 1
    overall = ('failing' if failed > 0 else 'pending' if pending > 0
               else 'green' if (passed > 0 and skipped < total) else 'unverified_zero_runs')
    return {'total': total, 'passed': passed, 'failed': failed, 'pending': pending, 'state': overall}

def compute_changed_paths_digest(entries: list[dict[str, object]]) -> tuple[int, str]:
    records = sorted(
        f"{str(item.get('status') or item.get('changeType') or 'modified').strip().lower() or 'modified'}\t"
        f"{str(item.get('previous_filename') or item.get('previousFilename') or '')}\t"
        f"{str(item.get('filename') or item.get('path') or '')}\n"
        for item in entries if isinstance(item, dict)
    )
    return len(records), hashlib.sha256(''.join(records).encode('utf-8')).hexdigest()

def parse_worktree_porcelain(output: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    current_path: str | None = None
    for line in output.splitlines():
        if not line.strip():
            current_path = None
        elif line.startswith('worktree '):
            current_path = line[len('worktree '):]
        elif current_path and line.startswith('branch refs/heads/'):
            branch = line[len('branch refs/heads/'):].strip()
            if branch:
                mapping[branch] = current_path
    return mapping

def map_local_worktrees(repo_root: Path) -> dict[str, str]:
    proc = _git_run(repo_root, 'worktree', 'list', '--porcelain')
    return parse_worktree_porcelain(proc.stdout) if (proc and proc.returncode == 0) else {}

def _extract_state_and_shas(pr_raw: dict[str, object]) -> tuple[str, str, str]:
    state = str(pr_raw.get('state') or '').upper()
    head_sha = str(pr_raw.get('headRefOid') or pr_raw.get('head_sha') or '')
    merge_obj = pr_raw.get('mergeCommit')
    merge_oid = merge_obj.get('oid') if isinstance(merge_obj, dict) else None
    return state, head_sha, str(merge_oid or pr_raw.get('merge_sha') or '')

def _matches_certified_baseline(state: str, head_sha: str, merge_sha: str, rec: object | None) -> bool:
    if rec is None or not bool(getattr(rec, 'certified', False)) or state not in {'MERGED', 'CLOSED'}:
        return False
    rec_state = str(getattr(rec, 'state', '') or '').upper()
    if rec_state and rec_state != state:
        return False
    rec_head, rec_merge = str(getattr(rec, 'head_sha', '') or ''), str(getattr(rec, 'merge_sha', '') or '')
    if state == 'MERGED':
        return (merge_sha == rec_merge) if (merge_sha and rec_merge) else (bool(head_sha) and head_sha == rec_head)
    return bool(head_sha) and head_sha == rec_head

def classify_initial_disposition(
    pr_raw: dict[str, object], checks: ChecksSummary, baseline_record: CertifiedRecordLike | object | None
) -> tuple[str, str | None]:
    state, head_sha, merge_sha = _extract_state_and_shas(pr_raw)
    if _matches_certified_baseline(state, head_sha, merge_sha, baseline_record):
        return 'ALREADY_CERTIFIED_SAME_SHA', getattr(baseline_record, 'source_path', None)
    if state == 'OPEN':
        if bool(pr_raw.get('isDraft') or pr_raw.get('is_draft')):
            return 'OPEN_DRAFT', None
        mergeable = str(pr_raw.get('mergeable') or '').upper()
        merge_state = str(pr_raw.get('mergeStateStatus') or pr_raw.get('merge_state_status') or '').upper()
        review = str(pr_raw.get('reviewDecision') or pr_raw.get('review_decision') or '').upper()
        if (mergeable == 'CONFLICTING' or merge_state in _BLOCKED_MERGE_STATES
                or review == 'CHANGES_REQUESTED' or checks.get('state') in {'failing', 'unverified_zero_runs'}):
            return 'OPEN_BLOCKED_OR_CONFLICT', None
        return 'OPEN_READY_FOR_AUDIT', None
    return ('MERGED_NEEDS_POSTMERGE_AUDIT', None) if state == 'MERGED' else ('CLOSED_UNMERGED_AUDIT', None)

def _resolve_origin_main_sha(repo_root: Path) -> str:
    for ref in ('refs/remotes/origin/main', 'HEAD'):
        proc = _git_run(repo_root, 'rev-parse', '--verify', ref)
        if proc and proc.returncode == 0 and len(proc.stdout.strip()) == 40:
            return proc.stdout.strip()
    return '0' * 40

def _gh_json(repo_root: Path, *args: str) -> object:
    for attempt in range(2):
        proc = subprocess.run(['gh', *args], cwd=str(repo_root), capture_output=True, text=True, check=False)
        if proc.returncode == 0:
            return json.loads(proc.stdout)
        err = (proc.stderr or proc.stdout).strip()
        if attempt == 0 and any(tok in err for tok in _TRANSIENT_MARKERS):
            time.sleep(0.05)
            continue
        raise RuntimeError(f"gh {' '.join(args[:2])} failed: {err}")
    raise RuntimeError('gh command failed')

def _load_raw_prs(repo_root: Path, fixture_prs: Path | None, *, state_filter: str = 'all') -> list[dict[str, object]]:
    raw = (json.loads(Path(fixture_prs).read_text(encoding='utf-8')) if fixture_prs is not None
           else _gh_json(repo_root, 'pr', 'list', '--state', state_filter, '--limit', '500', '--json', _GH_LIST_FIELDS))
    if not isinstance(raw, list):
        raise ValueError('Expected JSON list of pull requests')
    items = [entry for entry in raw if isinstance(entry, dict)]
    if fixture_prs is None and state_filter == 'all' and len(items) >= 500:
        open_raw = _gh_json(repo_root, 'pr', 'list', '--state', 'open', '--limit', '200', '--json', _GH_LIST_FIELDS)
        seen = {int(e['number']) for e in items if 'number' in e}
        items.extend(e for e in (open_raw if isinstance(open_raw, list) else []) if isinstance(e, dict) and int(e.get('number', 0)) not in seen)
    return items

def _hydrate_details(repo_root: Path, pr_raw: dict[str, object], *, allow_network: bool = True) -> dict[str, object]:
    if not allow_network or ('statusCheckRollup' in pr_raw and 'files' in pr_raw):
        return pr_raw
    detail = _gh_json(repo_root, 'pr', 'view', str(int(pr_raw['number'])), '--json', 'statusCheckRollup,files')
    return (dict(pr_raw) | detail) if isinstance(detail, dict) else pr_raw

def collect_cohort(
    repo_root: Path, baseline: BaselineScanLike | object, *, open_only: bool = False,
    pr_range: tuple[int, int] | None = None, explicit_prs: list[int] | None = None,
    fixture_prs: Path | None = None,
) -> tuple[str, list[PullRequestSnapshot]]:
    origin_main_sha = _resolve_origin_main_sha(repo_root)
    gh_state = 'open' if (open_only and not explicit_prs and pr_range is None) else 'all'
    raw_prs, worktrees = _load_raw_prs(repo_root, fixture_prs, state_filter=gh_state), map_local_worktrees(repo_root)
    records = getattr(baseline, 'records', None) or {}
    highest_certified = int(getattr(baseline, 'highest_certified_pr', 0) or 0)
    explicit_set = set(explicit_prs) if explicit_prs else None
    included: list[tuple[dict[str, object], object | None]] = []
    for pr_raw in raw_prs:
        number = int(pr_raw['number'])
        state, head_sha, merge_sha = _extract_state_and_shas(pr_raw)
        rec = records.get(number) if isinstance(records, Mapping) else None
        include = ((number in explicit_set) if explicit_set is not None
                   else (pr_range[0] <= number <= pr_range[1]) if pr_range is not None
                   else (state == 'OPEN') if open_only
                   else (state == 'OPEN' or number > highest_certified
                         or (rec is not None and not _matches_certified_baseline(state, head_sha, merge_sha, rec))))
        if include:
            included.append((pr_raw, rec))
    allow_net = fixture_prs is None
    with ThreadPoolExecutor(max_workers=6) as pool:
        hydrated = list(pool.map(lambda pair: (_hydrate_details(repo_root, pair[0], allow_network=allow_net), pair[1]), included))
    snapshots: list[PullRequestSnapshot] = []
    for pr_raw, rec in hydrated:
        number = int(pr_raw['number'])
        state, head_sha, merge_sha = _extract_state_and_shas(pr_raw)
        rollup_raw, files_raw = pr_raw.get('statusCheckRollup'), pr_raw.get('files')
        checks = summarize_checks(rollup_raw if isinstance(rollup_raw, list) else None)
        file_entries = [f for f in files_raw if isinstance(f, dict)] if isinstance(files_raw, list) else []
        paths_count, paths_sha = compute_changed_paths_digest(file_entries)
        disposition, seeded_from = classify_initial_disposition(pr_raw, checks, rec)
        head_ref = str(pr_raw.get('headRefName') or pr_raw.get('head_ref_name') or '')
        snapshots.append(PullRequestSnapshot(
            number=number, title=str(pr_raw.get('title') or ''), url=str(pr_raw.get('url') or ''), state=state,
            is_draft=bool(pr_raw.get('isDraft') or pr_raw.get('is_draft')), head_ref_name=head_ref, head_sha=head_sha,
            base_ref_name=str(pr_raw.get('baseRefName') or pr_raw.get('base_ref_name') or ''),
            base_sha=str(pr_raw.get('baseRefOid') or pr_raw.get('base_sha') or ''), merge_sha=merge_sha,
            mergeable=str(pr_raw.get('mergeable') or '').upper(),
            merge_state_status=str(pr_raw.get('mergeStateStatus') or pr_raw.get('merge_state_status') or '').upper(),
            review_decision=str(pr_raw.get('reviewDecision') or pr_raw.get('review_decision') or '').upper(),
            checks_summary=checks, changed_paths_count=paths_count, changed_paths_sha256=paths_sha,
            local_worktree=worktrees.get(head_ref) if head_ref else None, seeded_from=seeded_from,
            disposition=disposition))
    return origin_main_sha, sorted(snapshots, key=lambda item: item.number)
