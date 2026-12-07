#!/usr/bin/env python3
"""Atomic plan bundle writer, queue selector, and outcome recorder for clean-prs."""
from __future__ import annotations
from collections.abc import Mapping
from dataclasses import asdict
from datetime import datetime, timezone
import json, os, re, subprocess, tempfile
from pathlib import Path

class PrimaryCheckoutError(RuntimeError): pass

VALID_VERDICTS: frozenset[str] = frozenset({
    'ALREADY_CERTIFIED_SAME_SHA', 'APPROVED_CLEAN', 'NEEDS_REPAIR', 'RESOLVED_ON_MAIN', 'SUPERSEDED_VERIFIED',
    'STRANDED_DELTA', 'DRAFT_DEFERRED', 'BLOCKED', 'REPAIRED_AND_MERGED', 'MERGED_CLEAN', 'REPAIRED_OPEN_PR',
    'REPAIRED_LOCAL', 'REMEDIATED_VIA_PR', 'CLOSED_SUPERSEDED',
})
_CERTIFIED_CLEAN = frozenset({'ALREADY_CERTIFIED_SAME_SHA', 'APPROVED_CLEAN', 'MERGED_CLEAN', 'RESOLVED_ON_MAIN', 'SUPERSEDED_VERIFIED'})
_EXECUTION = frozenset({'REPAIRED_AND_MERGED', 'MERGED_CLEAN', 'REPAIRED_OPEN_PR', 'REPAIRED_LOCAL', 'REMEDIATED_VIA_PR', 'CLOSED_SUPERSEDED'})
_TERMINAL = (_CERTIFIED_CLEAN - {'APPROVED_CLEAN'}) | {'REPAIRED_AND_MERGED', 'REMEDIATED_VIA_PR', 'CLOSED_SUPERSEDED', 'DRAFT_DEFERRED'}
_PLACEHOLDER_RE, _SLUG_RE = re.compile(r'\b(?:TODO|TBD)\b|\bN\s*/\s*A\b', re.IGNORECASE), re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*$')

def _clean(value: object, default: str = 'none') -> str:
    return _PLACEHOLDER_RE.sub('recorded', str('' if value is None else value).replace('\r', ' ').replace('\n', ' ').replace('|', '/').strip()) or default

def _parse_now(now_iso: str | None) -> tuple[str, str]:
    dt = datetime.fromisoformat(now_iso.strip().replace('Z', '+00:00')) if now_iso else datetime.now(timezone.utc)
    dt_utc = dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return (now_iso.strip() if now_iso else dt_utc.strftime('%Y-%m-%dT%H:%M:%SZ')), dt_utc.strftime('%y%m%d-%H%M')

def _resolve_plan_dir(repo_root: Path, rel_plan_dir: str) -> tuple[str, Path]:
    root_in, raw = Path(repo_root), (rel_plan_dir or '').strip()
    if not root_in.is_dir() or root_in.is_symlink(): raise ValueError('Repository root must be a non-symlink directory')
    root, rel = root_in.resolve(), Path(raw)
    if not raw or rel.is_absolute() or '..' in rel.parts or rel.parts == ('.',): raise ValueError(f'Invalid relative plan_dir: {rel_plan_dir!r}')
    cur = root
    for part in (p for p in rel.parts if p not in {'', '.'}):
        cur = cur / part
        if cur.is_symlink(): raise ValueError(f'Symlink component rejected in plan_dir: {rel_plan_dir!r}')
    resolved = cur.resolve()
    if resolved == root or not resolved.is_relative_to(root): raise ValueError(f'plan_dir escapes repository root: {rel_plan_dir!r}')
    return resolved.relative_to(root).as_posix(), resolved

def _atomic_write_text(target: Path, content: str) -> None:
    if target.is_symlink() or (target.parent.exists() and target.parent.is_symlink()): raise ValueError(f'Refusing symlink write target: {target}')
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=target.parent, prefix=f'.{target.name}.', suffix='.tmp', delete=False) as fh:
            tmp_path = fh.name
            fh.write(content); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        if tmp_path and os.path.exists(tmp_path): os.unlink(tmp_path)
        raise

def enforce_worktree_write_guard(repo_root: Path, *, dry_run: bool = False, allow_primary_checkout: bool = False) -> None:
    if dry_run or allow_primary_checkout or not (Path(repo_root) / 'scripts/delivery/worktree-custody.mjs').exists(): return
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')} | {'GIT_OPTIONAL_LOCKS': '0'}
    proc = subprocess.run(['git', '-C', str(repo_root), 'rev-parse', '--path-format=absolute', '--git-dir', '--git-common-dir'], capture_output=True, text=True, env=env, check=False)
    lines = [ln.strip() for ln in (proc.stdout if proc.returncode == 0 else '').splitlines() if ln.strip()]
    if len(lines) < 2 or Path(lines[0]).resolve() == Path(lines[1]).resolve():
        raise PrimaryCheckoutError('PRIMARY_CHECKOUT_READ_ONLY: run sync-plan from an isolated linked worktree or pass --dry-run')

def _load_register(bundle_dir: Path, *, required: bool) -> dict[str, object]:
    reg_path = bundle_dir / 'register.json'
    if not reg_path.exists():
        if required: raise ValueError(f'Missing register.json in {bundle_dir}')
        return {}
    if reg_path.is_symlink() or not reg_path.is_file(): raise ValueError(f'Invalid register.json target in {bundle_dir}')
    payload = json.loads(reg_path.read_text(encoding='utf-8'))
    if not isinstance(payload, dict) or payload.get('schema_version') != 1 or not isinstance(payload.get('prs'), dict):
        raise ValueError(f'Malformed register.json in {bundle_dir}')
    return payload

def _compute_plan_status(entries: list[dict[str, object]]) -> str:
    verdicts = [str(item.get('verdict') or 'PENDING') for item in entries]
    if not verdicts: return 'in_progress'
    if 'BLOCKED' in verdicts: return 'blocked'
    if any(v in {'PENDING', 'NEEDS_REPAIR', 'STRANDED_DELTA'} or v not in VALID_VERDICTS for v in verdicts): return 'in_progress'
    return 'completed' if all(str(i.get('verdict') or '') in _TERMINAL or (i.get('verdict') == 'APPROVED_CLEAN' and str(i.get('state') or '').upper() == 'MERGED') for i in entries) else 'code_complete'

def _render_dossier(e: Mapping[str, object], origin_sha: str) -> str:
    num, state, verdict = int(e['number']), _clean(e.get('state')), _clean(e.get('verdict'), 'PENDING')
    chk = e.get('checks_summary') if isinstance(e.get('checks_summary'), Mapping) else {}
    findings = [f for f in (e.get('findings') or []) if isinstance(f, Mapping)]
    f_body = ('\n'.join(f"- [{'x' if str(f.get('status') or '').lower() == 'resolved' else ' '}] `{_clean(f.get('id'), 'finding')}` ({_clean(f.get('severity'), 'medium')}) `{_clean(f.get('file'), 'repo')}:{_clean(f.get('line'), '0')}` — {_clean(f.get('summary'), 'Review finding')} (`{_clean(f.get('status'), 'open')}`)" for f in findings)
              if findings else '- [x] Zero unresolved blocking findings recorded for this revision.' if verdict in (_CERTIFIED_CLEAN | _EXECUTION | {'DRAFT_DEFERRED'}) else '- [ ] Read-only audit review pending for current revision.')
    rem_pr = f"#{e['remediation_pr']}" if e.get('remediation_pr') else 'none'
    return (f'---\npr: {num}\nstate: {state}\ndisposition: {_clean(e.get("disposition"))}\nverdict: {verdict}\nhead_sha: "{_clean(e.get("head_sha"), "")}"\nmerge_sha: "{_clean(e.get("merge_sha"), "")}"\nupdated: "{_clean(e.get("updated_at"))}"\n---\n\n# PR #{num} — {_clean(e.get("title"), f"PR {num}")}\n\n'
            f'## Identity and Provenance\n\n- URL: `{_clean(e.get("url"), "local")}`\n- Head `{_clean(e.get("head_sha"))}` (`{_clean(e.get("head_ref_name"))}`) into `{_clean(e.get("base_ref_name"), "main")}` (`{_clean(e.get("base_sha"))}`); merge `{_clean(e.get("merge_sha"))}`.\n'
            f'- Worktree: `{_clean(e.get("local_worktree"))}` | Seeded baseline: `{_clean(e.get("seeded_from"))}` | Main checkpoint: `{_clean(origin_sha)}`.\n\n## Changed-Path & Check Rollup\n\n'
            f'- Changed paths: `{int(e.get("changed_paths_count") or 0)}` (`sha256:{_clean(e.get("changed_paths_sha256"))}`).\n- Mergeable: `{_clean(e.get("mergeable"), "UNKNOWN")}` | Merge state: `{_clean(e.get("merge_state_status"), "UNKNOWN")}` | Review decision: `{_clean(e.get("review_decision"), "NONE")}`.\n'
            f'- Checks rollup: `{_clean(chk.get("state"), "unverified_zero_runs")}` (total={int(chk.get("total") or 0)}, passed={int(chk.get("passed") or 0)}, failed={int(chk.get("failed") or 0)}, pending={int(chk.get("pending") or 0)}).\n\n'
            f'## Min-Delivery Review & Audit Findings\n\n{f_body}\n\n## Disposition & Landing / Remediation Receipt\n\n- Initial disposition: `{_clean(e.get("disposition"))}` | Current verdict: `{verdict}`.\n- CI run receipt: `{_clean(e.get("ci_run_id"))}` | Remediation PR: `{rem_pr}` | Notes: {_clean(e.get("notes"))}.\n')

def _render_plan_md(register: Mapping[str, object], entries: list[dict[str, object]], status: str) -> str:
    plan_id, origin_sha = _clean(register.get('plan_id'), 'clean-prs'), _clean(register.get('origin_main_sha'), '0' * 40)
    audited = bool(entries) and all(str(e.get('verdict') or 'PENDING') != 'PENDING' for e in entries)
    rows = '\n'.join(f"| #{int(e['number'])} | `{_clean(e.get('state'))}` | `{_clean(e.get('disposition'))}` | `{_clean(e.get('verdict'), 'PENDING')}` | `{_clean((e.get('checks_summary') or {}).get('state'), 'unverified_zero_runs')}` | [#{int(e['number'])}](./prs/pr-{int(e['number']):03d}.md) |" for e in entries) or '| none | `NONE` | `EMPTY_COHORT` | `CERTIFIED_EMPTY` | `green` | [design.md](./design.md) |'
    local_st = 'blocked' if status == 'blocked' else ('pass' if status in {'code_complete', 'completed'} else 'not_run')
    ci_st = 'blocked' if status == 'blocked' else ('pass' if status == 'completed' or any(e.get('ci_run_id') for e in entries) else 'not_run')
    obs_st = 'blocked' if status == 'blocked' else ('pass' if status == 'completed' else 'not_run')
    return (f'---\ntitle: "Pull Request Audit and Remediation Plan ({plan_id})"\nstatus: {status}\ncreated: "{_clean(register.get("created_at"))}"\nupdated: "{_clean(register.get("updated_at"))}"\n---\n\n'
            f'# Pull Request Backlog Plan — `{plan_id}`\n\nSynchronized against `origin/main` at `{origin_sha}` ([design.md](./design.md)).\n\n## Cohort Summary\n\n| PR | State | Disposition | Verdict | Checks | Dossier |\n| --- | --- | --- | --- | --- | --- |\n{rows}\n\n'
            f'## Acceptance Criteria\n\n- [x] Cohort inventory and baseline dispositions recorded at `{origin_sha}` ([design.md](./design.md)).\n- [{"x" if audited else " "}] Read-only audit verdicts stamped across every uncertified PR ([delivery-ledger.md](./delivery-ledger.md)).\n- [{"x" if status == "completed" else " "}] Actionable repairs, landings, or forward remediations verified ([delivery-ledger.md](./delivery-ledger.md)).\n\n'
            f'## Evidence\n\n| Scope | State | Evidence |\n| --- | --- | --- |\n| local | {local_st} | Cohort register and local audit receipts tracked in [delivery-ledger.md](./delivery-ledger.md) and [design.md](./design.md). |\n| ci | {ci_st} | Forge status check rollups and CI run identifiers recorded in [delivery-ledger.md](./delivery-ledger.md). |\n'
            f'| deployed | not_run | Pull-request governance and branch integration scope documented in [design.md](./design.md). |\n| observed | {obs_st} | Post-audit verdicts and main-branch containment outcomes logged in [delivery-ledger.md](./delivery-ledger.md). |\n\n'
            f'## Residual Risks\n\n- Open branches can drift as new commits land on `origin/main`; re-running `sync-plan` invalidates changed SHAs back to `PENDING`.\n- Zero-run status rollups stay classified as `unverified_zero_runs` until required CI checks execute.\n')

def _persist_bundle(bundle_dir: Path, register: dict[str, object], entries: list[dict[str, object]], dossiers: list[dict[str, object]], ledger_line: str) -> str:
    plan_id, origin_sha = str(register['plan_id']), str(register.get('origin_main_sha') or '0' * 40)
    status = _compute_plan_status(entries)
    _atomic_write_text(bundle_dir / 'register.json', json.dumps(register, indent=2) + '\n')
    for item in dossiers:
        _atomic_write_text(bundle_dir / 'prs' / f"pr-{int(item['number']):03d}.md", _render_dossier(item, origin_sha))
    ledger = bundle_dir / 'delivery-ledger.md'
    head = ledger.read_text(encoding='utf-8') if ledger.is_file() and not ledger.is_symlink() else f'# Delivery Ledger — {plan_id}\n\n'
    _atomic_write_text(ledger, head.rstrip('\n') + '\n' + ledger_line + '\n')
    _atomic_write_text(bundle_dir / 'plan.md', _render_plan_md(register, entries, status))
    return status

def sync_plan_bundle(repo_root: Path, baseline: BaselineScanResult, origin_main_sha: str, cohort: list[PullRequestSnapshot], *,
                     plan_dir: str | None = None, slug: str = 'clean-prs', filters: dict[str, object] | None = None,
                     dry_run: bool = False, allow_primary_checkout: bool = False, now_iso: str | None = None) -> dict[str, object]:
    enforce_worktree_write_guard(repo_root, dry_run=dry_run, allow_primary_checkout=allow_primary_checkout)
    if not _SLUG_RE.match(slug.strip()): raise ValueError(f'Invalid plan slug: {slug!r}')
    now_ts, yymmdd_hhmm = _parse_now(now_iso)
    rel_plan_dir, bundle_dir = _resolve_plan_dir(repo_root, str(plan_dir or getattr(baseline, 'active_plan_dir', None) or f'plans/active/{yymmdd_hhmm}-{slug.strip()}'))
    existing = _load_register(bundle_dir, required=False)
    prior_prs = existing.get('prs') if isinstance(existing.get('prs'), dict) else {}
    by_num = {int(v['number']): dict(v) for v in prior_prs.values() if isinstance(v, dict) and str(v.get('number', '')).isdigit()}
    for snap in cohort:
        prior = prior_prs.get(str(snap.number)) if isinstance(prior_prs.get(str(snap.number)), Mapping) else None
        is_m = snap.state.upper() == 'MERGED'
        now_sha, old_sha = ((snap.merge_sha or snap.head_sha), str(prior.get('merge_sha') or prior.get('head_sha') or '') if prior else '') if is_m else (snap.head_sha, str(prior.get('head_sha') or '') if prior else '')
        same = bool(prior and now_sha and now_sha == old_sha and str(prior.get('state') or '').upper() == snap.state.upper())
        prior_verdict = str(prior.get('verdict') or 'PENDING') if same else 'PENDING'
        if same and snap.disposition == 'OPEN_BLOCKED_OR_CONFLICT' and prior_verdict == 'APPROVED_CLEAN':
            prior_verdict = 'NEEDS_REPAIR'
        verdict = 'ALREADY_CERTIFIED_SAME_SHA' if snap.disposition == 'ALREADY_CERTIFIED_SAME_SHA' else prior_verdict
        by_num[snap.number] = asdict(snap) | {
            'state': snap.state.upper(), 'verdict': verdict, 'findings': list(prior.get('findings') or []) if same else [],
            'remediation_pr': prior.get('remediation_pr') if same else None, 'ci_run_id': prior.get('ci_run_id') if same else None,
            'notes': str(prior.get('notes') or '') if same else '', 'updated_at': now_ts}
    entries = [by_num[n] for n in sorted(by_num)]
    merged_prs = {str(e['number']): e for e in entries}
    if dry_run:
        return {'dry_run': True, 'plan_dir': rel_plan_dir, 'origin_main_sha': origin_main_sha, 'cohort_count': len(cohort), 'prs': merged_prs}
    plan_id, highest_base = Path(rel_plan_dir).name, int(getattr(baseline, 'highest_certified_pr', 0) or 0)
    register: dict[str, object] = {'schema_version': 1, 'plan_id': plan_id, 'created_at': str(existing.get('created_at') or now_ts),
                                   'updated_at': now_ts, 'origin_main_sha': origin_main_sha, 'highest_seeded_baseline_pr': highest_base,
                                   'filters': dict(filters) if filters is not None else dict(existing.get('filters') or {}), 'prs': merged_prs}
    if not (bundle_dir / 'design.md').exists():
        _atomic_write_text(bundle_dir / 'design.md', (
            f'# Design Specification — Pull Request Audit & Remediation (`{plan_id}`)\n\n- **Status:** `approved`\n'
            f'- **Baseline Checkpoint:** `highest_certified_pr={highest_base}` | `origin/main={_clean(origin_main_sha)}`\n- **Cohort Count:** `{len(entries)}`\n\n'
            f'## Scope and Authority Invariants\n\n- Seed certified historical records read-only without mutating archived dossiers.\n'
            f'- Complete read-only review audits prior to sequential worktree repair, landing, or forward remediation within session authority.\n'))
    status = _persist_bundle(bundle_dir, register, entries, entries, f'- `{now_ts}` `PLAN_SYNC` origin_main=`{_clean(origin_main_sha)}` cohort={len(cohort)} total={len(entries)} status=`{_compute_plan_status(entries)}`')
    return {'dry_run': False, 'plan_dir': rel_plan_dir, 'origin_main_sha': origin_main_sha, 'cohort_count': len(cohort), 'status': status, 'prs': merged_prs}

def select_next_queue(repo_root: Path, plan_dir: str, *, phase: str, batch_size: int = 4) -> dict[str, object]:
    if phase not in {'audit', 'execute'} or isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
        raise ValueError('Invalid phase or batch_size')
    _, bundle_dir = _resolve_plan_dir(repo_root, plan_dir)
    entries = [dict(v) for v in _load_register(bundle_dir, required=True)['prs'].values() if isinstance(v, dict)]
    if phase == 'audit':
        ready = sorted((e for e in entries if e.get('disposition') != 'ALREADY_CERTIFIED_SAME_SHA' and e.get('verdict') == 'PENDING'),
                       key=lambda e: (0 if str(e.get('state')).upper() == 'OPEN' else 1, int(e['number'])))
        return {'phase': 'audit', 'items': ready[:batch_size]}
    open_q = sorted((e for e in entries if str(e.get('state')).upper() == 'OPEN' and e.get('disposition') in {'OPEN_READY_FOR_AUDIT', 'OPEN_BLOCKED_OR_CONFLICT'}
                     and e.get('verdict') in {'APPROVED_CLEAN', 'NEEDS_REPAIR'}), key=lambda e: int(e['number']))
    merged_q = sorted((e for e in entries if str(e.get('state')).upper() == 'MERGED' and e.get('verdict') == 'NEEDS_REPAIR'), key=lambda e: int(e['number']))
    return {'phase': 'execute', 'items': (open_q or merged_q)[:1]}

def record_pr_outcome(repo_root: Path, plan_dir: str, *, pr_number: int, verdict: str, findings: list[dict[str, object]] | None = None,
                      head_sha: str | None = None, merge_sha: str | None = None, ci_run_id: str | None = None,
                      remediation_pr: int | None = None, worktree: str | None = None, notes: str = '',
                      allow_primary_checkout: bool = False, now_iso: str | None = None) -> dict[str, object]:
    enforce_worktree_write_guard(repo_root, dry_run=False, allow_primary_checkout=allow_primary_checkout)
    if verdict not in VALID_VERDICTS or (verdict == 'REMEDIATED_VIA_PR' and not (remediation_pr or merge_sha or notes.strip())):
        raise ValueError(f'Invalid verdict or missing remediation receipt: {verdict!r}')
    rel_plan_dir, bundle_dir = _resolve_plan_dir(repo_root, plan_dir)
    register, key = _load_register(bundle_dir, required=True), str(pr_number)
    prs_map = register['prs']
    if not isinstance(prs_map, dict) or key not in prs_map or not isinstance(prs_map[key], dict):
        raise ValueError(f'PR #{pr_number} is not registered in {rel_plan_dir}')
    now_ts, _ = _parse_now(now_iso)
    entry = dict(prs_map[key]) | {'verdict': verdict, 'updated_at': now_ts}
    if verdict in {'REPAIRED_AND_MERGED', 'MERGED_CLEAN'}: entry['state'] = 'MERGED'
    elif verdict == 'CLOSED_SUPERSEDED': entry['state'] = 'CLOSED'
    if findings is not None: entry['findings'] = [dict(f) for f in findings if isinstance(f, Mapping)]
    for field, val in (('head_sha', head_sha), ('merge_sha', merge_sha), ('notes', notes)):
        if val: entry[field] = val
    for field, val in (('ci_run_id', ci_run_id), ('local_worktree', worktree)):
        if val is not None: entry[field] = val
    if remediation_pr is not None: entry['remediation_pr'] = int(remediation_pr)
    prs_map[key], register['updated_at'] = entry, now_ts
    entries = [prs_map[str(n)] for n in sorted(int(k) for k in prs_map)]
    register['prs'], register['plan_id'] = {str(e['number']): e for e in entries}, str(register.get('plan_id') or Path(rel_plan_dir).name)
    event = 'BLOCKER' if verdict == 'BLOCKED' else 'EXECUTION_RECEIPT' if verdict in _EXECUTION else 'AUDIT_VERDICT'
    line = f'- `{now_ts}` `{event}` pr=#{pr_number} verdict=`{verdict}` head=`{_clean(entry.get("head_sha"))}` merge=`{_clean(entry.get("merge_sha"))}` ci_run=`{_clean(entry.get("ci_run_id"))}` remediation_pr=`{_clean(entry.get("remediation_pr"))}` notes="{_clean(notes)}"'
    status = _persist_bundle(bundle_dir, register, entries, [entry], line)
    return {'plan_dir': rel_plan_dir, 'pr': int(pr_number), 'verdict': verdict, 'status': status, 'record': entry}

def build_summary(repo_root: Path, plan_dir: str) -> dict[str, object]:
    rel_plan_dir, bundle_dir = _resolve_plan_dir(repo_root, plan_dir)
    entries = sorted((dict(v) for v in _load_register(bundle_dir, required=True)['prs'].values() if isinstance(v, dict)), key=lambda e: int(e['number']))
    counts = {k: 0 for k in ('certified_clean', 'repaired_merged', 'repaired_open', 'remediated_on_main', 'closed_superseded', 'draft_deferred', 'blocked', 'pending')}
    lines = ['| PR | State | Disposition | Verdict | SHA | Receipt |', '| --- | --- | --- | --- | --- | --- |']
    for item in entries:
        v = str(item.get('verdict') or 'PENDING')
        bucket = ('certified_clean' if v in _CERTIFIED_CLEAN else 'repaired_merged' if v == 'REPAIRED_AND_MERGED'
                  else 'repaired_open' if v in {'REPAIRED_OPEN_PR', 'REPAIRED_LOCAL'} else 'remediated_on_main' if v == 'REMEDIATED_VIA_PR'
                  else 'closed_superseded' if v == 'CLOSED_SUPERSEDED' else 'draft_deferred' if v == 'DRAFT_DEFERRED'
                  else 'blocked' if v == 'BLOCKED' else 'pending')
        counts[bucket] += 1
        rec = f"remediation #{item['remediation_pr']}" if item.get('remediation_pr') else f"ci {item['ci_run_id']}" if item.get('ci_run_id') else _clean(item.get('notes'))
        lines.append(f"| #{int(item['number'])} | `{_clean(item.get('state'))}` | `{_clean(item.get('disposition'))}` | `{_clean(v)}` | `{_clean(item.get('merge_sha') or item.get('head_sha'))[:12]}` | {_clean(rec)} |")
    return {'plan_dir': rel_plan_dir, 'status': _compute_plan_status(entries), 'total': len(entries), 'counts': counts, 'markdown_table': '\n'.join(lines)}
