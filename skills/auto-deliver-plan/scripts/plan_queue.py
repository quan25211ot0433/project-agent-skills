#!/usr/bin/env python3
"""Read-only deterministic plan selector for auto-deliver-plan."""
from __future__ import annotations
import argparse, json, os, re, shutil, socket, subprocess
from collections.abc import Sequence
from pathlib import Path

READY_STATUSES = frozenset({'pending', 'in_progress'})
BLOCKED_GATES = frozenset({'needs_live_runtime_or_device', 'needs_operator_or_credentials', 'no_git_mutations_stop', 'paused_recurrence_stop'})
WAVE_RANK = {'P0': 0, 'P1': 1, 'P2': 2, 'P3': 3, 'Separate': 4, 'Formal 1': 5, 'Formal 2': 6, 'Formal 3': 7, 'Formal 4': 8, 'Formal 5': 9, 'Retain': 99}
_FM_RE = re.compile(r'\A---\s*\n(.*?)\n---(?:\s*\n|\Z)', re.DOTALL)
_FENCE_RE, _INLINE_CODE_RE = re.compile(r'```[\s\S]*?```'), re.compile(r'`[^`\n]+`')
_UNCHECKED_RE, _PHASE_FILE_RE = re.compile(r'^\s*-\s+\[\s\]', re.MULTILINE), re.compile(r'^phase-[\w-]+\.md$')
_ACC_SECTION_RE = re.compile(r'^##\s+(?:Global\s+Acceptance|Acceptance\s+Criteria|Plan-Wide\s+Acceptance|Success\s+Criteria)\s*$([\s\S]*?)(?=^##\s+|\Z)', re.I | re.M)
_OPEN_Q_MARKER_RE = re.compile(r'\[(?:OPEN[ _-]?QUESTION|NEEDS[ _-]?CLARIFICATION|TBD|UNRESOLVED)(?::[^\]]*)?\]|<!--\s*OPEN[ _-]?QUESTION\b', re.I)
_OPEN_Q_SECTION_RE = re.compile(r'^#{2,3}\s+Open\s+Questions\b[^\n]*$([\s\S]*?)(?=^#{1,3}\s+|\Z)', re.I | re.M)
_CLOSED_TOKENS = frozenset({'none', 'n/a', 'na', 'resolved', '0', '(none)', 'no open questions'})


class QueueError(RuntimeError): pass

def _parse_frontmatter(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (m.group(1).splitlines() if (m := _FM_RE.match(text)) else ()):
        if kv := re.match(r'^([A-Za-z0-9_-]+):\s*(.*?)\s*$', line):
            v = kv.group(2); out[kv.group(1)] = (v[1:-1] if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'") else v).strip()
    return out

def _has_open_questions(texts: Sequence[str]) -> bool:
    for raw in texts:
        prose = _INLINE_CODE_RE.sub('', _FENCE_RE.sub('', raw))
        if _OPEN_Q_MARKER_RE.search(prose): return True
        for sec in _OPEN_Q_SECTION_RE.finditer(prose):
            if any((s := rl.strip()) and not re.match(r'^-\s+\[[xX]\]', s) and re.sub(r'^[-*]\s+', '', s).rstrip('.').strip().lower() not in _CLOSED_TOKENS for rl in re.sub(r'<!--[\s\S]*?-->', '', sec.group(1)).splitlines()): return True
    return False

def _ensure_safe_in_root(root: Path, cand: Path) -> Path:
    rcand = cand.resolve()
    if rcand == root or not rcand.is_relative_to(root): raise QueueError(f'Path escapes repository root: {cand}')
    cur = root
    for part in rcand.relative_to(root).parts:
        cur = cur / part
        if cur.is_symlink(): raise QueueError(f'Refusing symlink in plan path: {cur}')
    return rcand

def _inspect_plan(root: Path, plan_file: Path, *, check_root: Path | None = None) -> dict[str, object]:
    abs_root, abs_file = root.resolve(), _ensure_safe_in_root((check_root or root).resolve(), plan_file)
    pdir = abs_file.parent
    rel_file = abs_file.relative_to(abs_root).as_posix() if abs_file.is_relative_to(abs_root) else abs_file.as_posix()
    rel_dir = pdir.relative_to(abs_root).as_posix() if pdir.is_relative_to(abs_root) else pdir.as_posix()
    content = abs_file.read_text(encoding='utf-8')
    fm, clean = _parse_frontmatter(content), _FENCE_RE.sub('', content)
    acc_m = _ACC_SECTION_RE.search(clean)
    phases = sorted(p for p in pdir.iterdir() if not p.is_symlink() and p.is_file() and _PHASE_FILE_RE.match(p.name)) if abs_file.name == 'plan.md' else []
    phase_texts = [p.read_text(encoding='utf-8') for p in phases]
    rest = (clean[:acc_m.start()] + clean[acc_m.end():]) if acc_m else clean
    open_tasks = sum(len(_UNCHECKED_RE.findall(_FENCE_RE.sub('', t))) for t in phase_texts) if phase_texts else len(_UNCHECKED_RE.findall(rest))
    d_path = pdir / 'design.md'
    bundle = [content, *phase_texts, *([d_path.read_text(encoding='utf-8')] if abs_file.name == 'plan.md' and not d_path.is_symlink() and d_path.is_file() else [])]
    return {
        'id': pdir.name if abs_file.name == 'plan.md' else abs_file.stem, 'plan_path': rel_file, 'plan_dir': rel_dir,
        'status': (fm.get('status') or 'unknown').lower(), 'execution_gate': (fm.get('execution_gate') or fm.get('executionGate') or '').lower(),
        'audit_certified': (fm.get('audit_status') or fm.get('auditStatus') or '').lower() == 'certified',
        'has_open_questions': _has_open_questions(bundle), 'open_tasks': open_tasks,
        'open_acceptance': len(_UNCHECKED_RE.findall(acc_m.group(1))) if acc_m else 0,
    }


def _foreign_owned_refs(root: Path, session: str) -> set[str]:
    rroot, refs, wts = root.resolve(), set(), {root.resolve()}
    if (rroot / '.tmp/worktrees').is_dir(): wts.update(p for p in (rroot / '.tmp/worktrees').iterdir() if p.is_dir() and not p.is_symlink())
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')} | {'GIT_OPTIONAL_LOCKS': '0'}
    gp = subprocess.run(['git', '-C', str(rroot), 'worktree', 'list', '--porcelain'], capture_output=True, text=True, env=env)
    for ln in (gp.stdout.splitlines() if gp.returncode == 0 else ()):
        if ln.startswith('worktree '):
            wp = Path(ln[9:].strip())
            if wp.is_dir() and not wp.is_symlink():
                wts.add(wp.resolve())
                if (wp / '.tmp/worktrees').is_dir(): wts.update(p.resolve() for p in (wp / '.tmp/worktrees').iterdir() if p.is_dir() and not p.is_symlink())
    for wt in sorted(wts):
        owner_file = wt / '.worktree-owner.json'
        if not owner_file.exists(): continue
        if owner_file.is_symlink() or not owner_file.is_file(): refs.add('*'); continue
        try: owner = json.loads(owner_file.read_text(encoding='utf-8'))
        except Exception: refs.add('*'); continue
        if not isinstance(owner, dict): refs.add('*'); continue
        owner_sess = str(owner.get('sessionId') or '').strip()
        plan_ref = str(owner.get('planPath') or '').strip().replace('\\', '/').rstrip('/') or ('*' if wt == rroot else '')
        if not plan_ref or (session and owner_sess and owner_sess == session): continue
        pid, remote = owner.get('pid'), bool(owner.get('machineHost')) and owner.get('machineHost') != socket.gethostname()
        if not remote and owner_sess:
            if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0: refs.add(plan_ref); continue
            try: os.kill(pid, 0)
            except OSError as err:
                if not isinstance(err, PermissionError): continue
        refs.add(plan_ref)
    return refs

def _is_foreign(base: dict[str, object], root: Path, refs: set[str]) -> bool:
    if '*' in refs: return True
    pid, ppath, pdir, abs_plan = str(base['id']), str(base['plan_path']), str(base['plan_dir']), (root.resolve() / str(base['plan_path'])).resolve()
    return any(ref in (ppath, pdir) or ref.endswith((f'/{pid}/plan.md', f'/{pid}')) or (Path(ref).is_absolute() and Path(ref).resolve() in (abs_plan, abs_plan.parent)) for ref in refs)


def _finalize(base: dict[str, object], *, foreign: bool, require_certified: bool, roadmap_skip: str | None = None) -> dict[str, object]:
    st, gate = str(base['status']), str(base['execution_gate'])
    reason = ('ACTIVE_FOREIGN_CUSTODY' if (foreign or roadmap_skip == 'ACTIVE_FOREIGN_CUSTODY')
              else f'STATUS_{st.upper()}' if st not in READY_STATUSES
              else f'EXECUTION_GATE_{gate.upper()}' if gate in BLOCKED_GATES
              else roadmap_skip if roadmap_skip
              else 'OPEN_QUESTIONS' if bool(base['has_open_questions'])
              else 'AUDIT_NOT_CERTIFIED' if (require_certified and not bool(base['audit_certified'])) else None)
    return {**base, 'eligible': reason is None, 'skip_reason': reason}


def _resolve_plan_target(root: Path, raw: str) -> Path:
    q = raw.strip()
    if not q or '..' in Path(q).parts: raise QueueError(f'Invalid --plan target: {raw}')
    rroot = root.resolve()
    direct = Path(q) if Path(q).is_absolute() else (rroot / q)
    cands = [direct / 'plan.md' if (direct.exists() and not direct.is_symlink() and direct.is_dir()) else direct, rroot / 'plans/active' / q / 'plan.md', rroot / 'plans/active' / f'{q}.md', rroot / 'plans' / q / 'plan.md', rroot / 'plans/archive' / q / 'plan.md']
    if '/' not in q and not Path(q).is_absolute() and (rroot / 'plans/active').is_dir() and not any(c.exists() for c in cands):
        hits = sorted(d / 'plan.md' for d in (rroot / 'plans/active').iterdir() if not d.is_symlink() and d.is_dir() and d.name.endswith(f'-{q}') and (d / 'plan.md').exists())
        if len(hits) > 1: raise QueueError(f'Ambiguous --plan slug {q!r}: {[h.parent.name for h in hits]}')
        cands.extend(hits)
    for c in cands:
        if os.path.lexists(c):
            return _ensure_safe_in_root(rroot, c)
    raise QueueError(f'Plan target not found: {raw}')


def _delegate_roadmap_loop(root: Path, script: Path, session: str, refs: set[str], require_certified: bool, include_unindexed: bool) -> list[dict[str, object]]:
    if not shutil.which('node'): raise QueueError('node runtime is required to execute roadmap-loop.mjs')
    env = {**os.environ, **({'ORCA_DISPATCH_ID': session} if session else {})}
    proc = subprocess.run(['node', str(script), '--root', str(root), '--list', '--json', *(['--include-unindexed'] if include_unindexed else [])], capture_output=True, text=True, env=env)
    if proc.returncode != 0: raise QueueError(f'roadmap-loop.mjs failed ({proc.returncode}): {proc.stderr.strip()}')
    payload = json.loads(proc.stdout)
    if isinstance(payload, dict) and 'queue' in payload:
        q = [it for it in (payload.get('queue') or []) if isinstance(it, dict)]
        q_ids = {str(it.get('id') or '') for it in q}
        s_map = {str(s['id']): str(s.get('reason') or s.get('executionClass') or 'SKIPPED') for s in (payload.get('skipped') or []) if isinstance(s, dict) and s.get('id')}
        rest = [it for it in (payload.get('items') or payload.get('skipped') or []) if isinstance(it, dict) and str(it.get('id') or '') not in q_ids]
        entries = [(it, None) for it in q] + [(it, s_map.get(str(it.get('id') or ''), 'SKIPPED')) for it in rest]
    else:
        raw_items = payload if isinstance(payload, list) else (payload.get('candidates') or [] if isinstance(payload, dict) else [])
        dicts = sorted([it for it in raw_items if isinstance(it, dict)], key=lambda it: WAVE_RANK.get(str(it.get('wave') or ''), 50))
        entries = [(it, (str(it.get('skip_reason') or it.get('reason') or '') or (ec if (ec := str(it.get('executionClass') or it.get('execution_gate') or '').strip().lower()) and ec != 'agent_code_ready' else '')) or None) for it in dicts]
    records: list[dict[str, object]] = []
    for it, raw_skip in entries:
        norm_skip = ('ACTIVE_FOREIGN_CUSTODY' if raw_skip.lower() in ('active_in_other_session', 'active_foreign_custody') else raw_skip.upper()) if raw_skip else None
        rel = str(it.get('path') or it.get('plan_path') or f"plans/active/{it.get('id')}/plan.md").replace('\\', '/')
        wt = it.get('worktreePath')
        use_wt = bool(wt and not Path(wt).is_symlink() and (Path(wt) / rel).exists())
        pfile = (Path(wt) / rel) if use_wt else (root / rel)
        if os.path.lexists(pfile):
            base = {**_inspect_plan(root, pfile, check_root=Path(wt) if use_wt else root), 'plan_path': rel, 'plan_dir': Path(rel).parent.as_posix()}
            if not base['execution_gate'] and it.get('executionClass'):
                base['execution_gate'] = str(it['executionClass']).strip().lower()
        else:
            tasks, acc = it.get('tasks') or {}, it.get('acceptance') or {}
            base = {'id': str(it.get('id') or Path(rel).parent.name), 'plan_path': rel, 'plan_dir': Path(rel).parent.as_posix(), 'status': str(it.get('status') or 'unknown').lower(), 'execution_gate': str(it.get('executionClass') or '').lower(), 'audit_certified': bool(it.get('audit_certified', False)), 'has_open_questions': bool(it.get('has_open_questions', False)), 'open_tasks': max(0, int(tasks.get('total', 0)) - int(tasks.get('checked', 0))), 'open_acceptance': max(0, int(acc.get('total', 0)) - int(acc.get('checked', 0)))}
        records.append(_finalize(base, foreign=bool(it.get('activeInOtherSession')) or _is_foreign(base, root, refs), require_certified=require_certified, roadmap_skip=norm_skip))
    return records


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='plan_queue.py')
    sel = parser.add_subparsers(dest='cmd', required=True).add_parser('select')
    sel.add_argument('--root', type=Path, default=Path('.'))
    grp = sel.add_mutually_exclusive_group(required=True)
    grp.add_argument('--plan', type=str)
    grp.add_argument('--all-ready', action='store_true')
    for flag, kw in (('--max-plans', {'type': int, 'default': None}), ('--require-certified', {'action': 'store_true'}), ('--include-unindexed', {'action': 'store_true'}), ('--session', {'type': str, 'default': ''}), ('--json', {'action': 'store_true'})):
        sel.add_argument(flag, **kw)
    args = parser.parse_args(argv)
    try:
        if args.root.is_symlink() or not args.root.is_dir() or (args.max_plans is not None and args.max_plans < 1):
            raise QueueError('Invalid or symlinked --root directory or --max-plans < 1')
        root = args.root.resolve()
        refs = _foreign_owned_refs(root, args.session)
        if args.plan:
            base = _inspect_plan(root, _resolve_plan_target(root, args.plan))
            rec = _finalize(base, foreign=_is_foreign(base, root, refs), require_certified=args.require_certified)
            out = {'ok': True, 'mode': 'plan', 'source': 'portable', 'plan': rec, 'selected': [rec] if rec['eligible'] else [], 'candidates': [rec], 'skipped': [] if rec['eligible'] else [rec]}
        else:
            rm_script, active_dir = root / 'scripts/delivery/roadmap-loop.mjs', root / 'plans/active'
            source, records = ('roadmap-loop', _delegate_roadmap_loop(root, rm_script, args.session, refs, args.require_certified, args.include_unindexed)) if rm_script.is_file() else (
                'portable', [_finalize(b := _inspect_plan(root, f), foreign=_is_foreign(b, root, refs), require_certified=args.require_certified) for f in (sorted(p for p in active_dir.glob('*/plan.md') if not p.parent.is_symlink() and not p.is_symlink()) if active_dir.is_dir() and not active_dir.is_symlink() else [])]
            )
            eligible = [r for r in records if r['eligible']]
            out = {'ok': True, 'mode': 'all-ready', 'source': source, 'plan': None, 'selected': eligible[:args.max_plans] if args.max_plans is not None else eligible, 'candidates': records, 'skipped': [r for r in records if not r['eligible']]}
        print(json.dumps(out)); return 0
    except QueueError as exc:
        print(json.dumps({'ok': False, 'error': str(exc)})); return 1

if __name__ == '__main__': raise SystemExit(main())
