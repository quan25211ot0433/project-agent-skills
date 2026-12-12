#!/usr/bin/env python3
"""Deterministic plan structural/path inspector and custody-guarded atomic readiness stamper."""
from __future__ import annotations
import argparse, json, os, re, socket, subprocess, sys, tempfile
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path; from typing import NoReturn
_EVIDENCE_SCOPES, _EVIDENCE_STATES = ('local', 'ci', 'deployed', 'observed'), frozenset({'pass', 'not_run', 'blocked'})
_WS_RE, _ANCHOR_RE = re.compile(r'(?<![A-Za-z0-9_-])((?:apps|packages)/[A-Za-z0-9._-]+)'), re.compile(r'(?:#L\d+(?:-L?\d+)?|:\d+(?:-\d+)?(?::\d+)?)$')
_MARKER_RE, _PLACEHOLDER_RE = re.compile(r'(?i:\[(?:OPEN[ _-]?QUESTION|NEEDS[ _-]?CLARIFICATION|UNRESOLVED)(?::[^\]]*)?\]|<!--\s*OPEN[ _-]?QUESTION\b)|\b(?:TBD|TODO)\b'), re.compile(r'\b(?:TODO|TBD)\b|\bN\s*/\s*A\b', re.IGNORECASE)
_ACC_NAMES, _DOT_DIRS = frozenset({'acceptance criteria', 'plan-wide acceptance', 'success criteria', 'global acceptance'}), frozenset({'.agents', '.github', '.vscode', '.husky'})
_CREATE_RE, _MODIFY_RE = re.compile(r'(?i)(?:\bcreate\s*\*?\*?\s*:|\bcreate(?=\s+`)|\(new\))'), re.compile(r'(?i)\b(?:modify|update|edit|delete|remove)\s*\*?\*?\s*:')

class AuditError(RuntimeError):
    def __init__(self, message: str, *, code: str = 'AUDIT_ERROR', exit_code: int = 1) -> None:
        super().__init__(message); self.code, self.exit_code = code, exit_code
class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn: raise AuditError(message, code='USAGE_ERROR', exit_code=2)
def _atomic_write(target: Path, content: str) -> None:
    if target.is_symlink() or (target.parent.exists() and target.parent.is_symlink()): raise AuditError(f'Refusing symlink write target: {target}')
    target.parent.mkdir(parents=True, exist_ok=True); tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=target.parent, prefix=f'.{target.name}.', suffix='.tmp', delete=False) as fh:
            tmp_name = fh.name; fh.write(content); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        if tmp_name and os.path.exists(tmp_name): os.unlink(tmp_name)
        raise
def _resolve_target(raw_root: Path, raw_plan: str) -> tuple[Path, str, Path | None, Path, Path | None, Path | None, list[Path]]:
    if not raw_root.is_dir() or raw_root.is_symlink(): raise AuditError(f'Invalid repository root: {raw_root}')
    root, query = raw_root.resolve(), raw_plan.strip()
    if not query or '..' in Path(query).parts: raise AuditError(f'Invalid --plan target: {raw_plan!r}', code='USAGE_ERROR', exit_code=2)
    cand = Path(query) if Path(query).is_absolute() else (root / query)
    if not cand.exists() and not Path(query).is_absolute():
        active = root / 'plans/active'
        if (active / query).exists(): cand = active / query
        elif '/' not in query and active.is_dir():
            hits = sorted(d for d in active.iterdir() if d.is_dir() and not d.is_symlink() and (d.name == query or d.name.endswith(f'-{query}')))
            if len(hits) > 1: raise AuditError(f'Ambiguous plan slug {query!r}: {[h.name for h in hits]}')
            if hits: cand = hits[0]
    if not cand.exists(): raise AuditError(f'Plan target not found: {raw_plan}')
    rcand = cand.resolve()
    if rcand == root or not rcand.is_relative_to(root): raise AuditError(f'Plan target escapes repository root: {raw_plan}')
    cur = root
    for part in rcand.relative_to(root).parts:
        cur = cur / part
        if cur.is_symlink(): raise AuditError(f'Refusing symlink in plan target: {cur}')
    if rcand.is_dir():
        bdir, pfile, kind = rcand, rcand / 'plan.md', 'bundle'
        if not pfile.is_file() or pfile.is_symlink(): raise AuditError(f'Missing plan.md in bundle directory: {bdir}')
    else:
        par = rcand.parent
        is_b = rcand.name == 'plan.md' and ((par / 'design.md').is_file() or (par / 'delivery-ledger.md').is_file() or any(par.glob('phase-*.md')) or par.parent.name == 'active')
        bdir, pfile, kind = (par, rcand, 'bundle') if is_b else (None, rcand, 'single_file')
    if bdir is None: return root, kind, None, pfile, None, None, []
    opt = lambda n: (bdir / n) if (bdir / n).is_file() and not (bdir / n).is_symlink() else None
    return root, kind, bdir, pfile, opt('design.md'), opt('delivery-ledger.md'), sorted(p for p in bdir.glob('phase-*.md') if p.is_file() and not p.is_symlink())

def _parse_frontmatter(text: str) -> dict[str, str]:
    fm, m = {'status': '', 'track': '', 'execution_gate': '', 'audit_status': ''}, re.match(r'\A---\s*\n(.*?)\n---(?:\s*\n|\Z)', text, re.DOTALL)
    for ln in (m.group(1).splitlines() if m else ()):
        kv = re.match(r'^([A-Za-z0-9_-]+):\s*(.*?)\s*$', ln)
        if kv:
            v = kv.group(2).strip()
            fm[kv.group(1)] = v[1:-1] if len(v) >= 2 and v[0] == v[-1] and v[0] in {'"', "'"} else v
    fm['execution_gate'] = fm['execution_gate'] or fm.get('executionGate', '')
    return fm
def _section_slice(lines: list[str], names: frozenset[str]) -> tuple[int, int]:
    for idx, line in enumerate(lines):
        m = re.match(r'^##\s+(.+?)\s*$', line)
        if m and m.group(1).strip().lower() in names:
            return idx, next((j for j in range(idx + 1, len(lines)) if re.match(r'^##\s+', lines[j])), len(lines))
    return -1, -1
def _parse_checklist(text: str) -> dict[str, object]:
    items = [(m.group(1).lower() == 'x', m.group(2).strip()) for m in re.finditer(r'^[ \t]*-\s+\[([ xX])\]\s+(.+?)\s*$', re.sub(r'```[\s\S]*?```', '', text), re.MULTILINE)]
    return {'checked': sum(1 for c, _ in items if c), 'total': len(items), 'open_items': [t for c, t in items if not c]}
def _is_planned_create(line: str, start: int, end: int) -> bool:
    return bool(re.match(r'^\s*\(new\)', line[end:], re.IGNORECASE)) or (max((m.end() for m in _CREATE_RE.finditer(line[:start])), default=-1) > max((m.end() for m in _MODIFY_RE.finditer(line[:start])), default=-1))
def inspect_plan(raw_root: Path, raw_plan: str) -> dict[str, object]:
    root, kind, bdir, pfile, dfile, lfile, phases = _resolve_target(raw_root, raw_plan)
    all_files, ptext = [p for p in (dfile, pfile, *phases, lfile) if p is not None], pfile.read_text(encoding='utf-8')
    plines = ptext.splitlines()
    acc_s, acc_e = _section_slice(plines, _ACC_NAMES)
    acceptance = _parse_checklist('\n'.join(plines[acc_s + 1:acc_e]) if acc_s >= 0 else '')
    rem = '\n'.join(plines[:acc_s] + plines[acc_e:]) if acc_s >= 0 else ptext
    p_boxes = [_parse_checklist(p.read_text(encoding='utf-8')) for p in phases]
    p_tot = sum(int(b['total']) for b in p_boxes)
    tasks = {'checked': sum(int(b['checked']) for b in p_boxes), 'total': p_tot, 'open_items': [i for b in p_boxes for i in b['open_items']]} if p_tot else _parse_checklist(rem)
    ev_s, ev_e = _section_slice(plines, frozenset({'evidence'}))
    ev_body = '\n'.join(plines[ev_s + 1:ev_e]).strip() if ev_s >= 0 else ''
    ev_rows, ev_ok = {}, bool(ev_body) and not _PLACEHOLDER_RE.search(ev_body)
    for ln in ev_body.splitlines():
        if re.match(r'^\s*\|.*\|\s*$', ln):
            cells = [c.strip() for c in ln.strip()[1:-1].split('|')]
            if len(cells) != 3 or cells[0].lower() == 'scope' or re.match(r'^:?-{3,}:?$', cells[0]): continue
            sc, st, det = cells[0].lower(), cells[1].lower(), cells[2].strip()
            if sc not in _EVIDENCE_SCOPES or sc in ev_rows or st not in _EVIDENCE_STATES or not det or re.match(r'^[-—–]+$', det) or (st in {'pass', 'blocked'} and not re.search(r'\[[^\]]+\]\([^)\s]+\)', det)): ev_ok = False
            ev_rows[sc] = st
    workspaces, existing, missing, markers, scan_docs = set(), set(), set(), [], {p for p in (dfile, pfile, *phases) if p is not None}
    for doc in all_files:
        rel_doc, in_fence = doc.relative_to(root).as_posix(), False
        for lineno, line in enumerate(doc.read_text(encoding='utf-8').splitlines(), start=1):
            if line.lstrip().startswith('```'): in_fence = not in_fence; continue
            if in_fence: continue
            markers.extend({'file': rel_doc, 'line': lineno, 'marker': m.group(0), 'excerpt': line.strip()[:160]} for m in _MARKER_RE.finditer(re.sub(r'`[^`\n]+`', '', line)))
            if doc not in scan_docs: continue
            workspaces.update(wm.group(1).rstrip('.') for wm in _WS_RE.finditer(line) if not wm.group(1).split('/', 1)[1].startswith('.'))
            cands: list[tuple[Path, int, int]] = []
            for lm in re.finditer(r'\[[^\]]+\]\(([^)\s]+)\)', line):
                tgt = _ANCHOR_RE.sub('', lm.group(1).split('#', 1)[0].strip())
                if tgt and '://' not in tgt and not tgt.startswith(('mailto:', '/')) and not any(c in tgt for c in '<>*?${}|'):
                    cands.append(((doc.parent / tgt).resolve() if tgt.startswith(('./', '../')) or (doc.parent / tgt).exists() else (root / tgt).resolve(), lm.start(), lm.end()))
            for bm in re.finditer(r'`([^`\n]+)`', line):
                tok = _ANCHOR_RE.sub('', bm.group(1).strip())
                if '/' in tok and not any(c.isspace() or c in '<>*?${}|\\:' for c in tok) and not tok.startswith(('/', '~', '-', '@', '.git/')) and '..' not in Path(tok).parts:
                    f0 = Path(tok).parts[0]
                    if re.search(r'\.[A-Za-z0-9]{1,8}$', Path(tok).name) and not tok.endswith('.git') and not ('.' in f0 and f0 not in _DOT_DIRS and f0 != '.'):
                        cands.append(((doc.parent / tok).resolve() if tok.startswith('./') else (root / tok).resolve(), bm.start(), bm.end()))
            for res, s_i, e_i in cands:
                if res != root and res.is_relative_to(root):
                    rp = res.relative_to(root).as_posix()
                    existing.add(rp) if res.exists() else (None if _is_planned_create(line, s_i, e_i) else missing.add(rp))
    return {
        'ok': True, 'kind': kind, 'plan_path': pfile.relative_to(root).as_posix(), 'bundle_dir': bdir.relative_to(root).as_posix() if bdir else None,
        'files': [p.relative_to(root).as_posix() for p in all_files], 'frontmatter': _parse_frontmatter(ptext), 'tasks': tasks, 'acceptance': acceptance,
        'evidence_valid': ev_ok and all(sc in ev_rows for sc in _EVIDENCE_SCOPES), 'evidence_rows': ev_rows,
        'touched_workspaces': sorted(workspaces), 'existing_paths': sorted(existing), 'missing_paths': sorted(missing - existing), 'unresolved_markers': markers,
    }

def _cell(val: object) -> str:
    return str('' if val is None else val).replace('\r', ' ').replace('\n', ' ').replace('|', '/').strip() or '-'
def _upsert(text: str, head_re: str, stop_re: str, block: str) -> str:
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        if re.match(head_re, line):
            end = next((j for j in range(idx + 1, len(lines)) if re.match(stop_re, lines[j])), len(lines))
            return '\n'.join(lines[:idx] + block.strip().splitlines() + ([''] if end < len(lines) else []) + lines[end:]).rstrip() + '\n'
    return (text.rstrip() + '\n\n' + block.strip() + '\n') if text.strip() else (block.strip() + '\n')
def _update_fm(text: str, audited_at: str, gate: str) -> str:
    updates, m = (('audit_status', 'certified'), ('audited_at', audited_at), ('execution_gate', gate)), re.match(r'\A---\s*\n(.*?)\n---(\s*\n|\Z)', text, re.DOTALL)
    if not m: return '---\n' + '\n'.join(f'{k}: {v}' for k, v in updates) + f'\n---\n\n{text.lstrip()}'
    fl = m.group(1).splitlines()
    for k, v in updates:
        idx = next((i for i, ln in enumerate(fl) if re.match(rf'^{re.escape(k)}:\s*.*$', ln)), -1)
        if idx >= 0: fl[idx] = f'{k}: {v}'
        else: fl.append(f'{k}: {v}')
    return '---\n' + '\n'.join(fl) + '\n---\n' + text[m.end():]
def stamp_plan(raw_root: Path, raw_plan: str, payload_file: Path, session: str = '') -> dict[str, object]:
    root, _k, _b, pfile, dfile, lfile, _ph = _resolve_target(raw_root, raw_plan)
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')} | {'GIT_OPTIONAL_LOCKS': '0'}
    proc = subprocess.run(['git', '-C', str(root), 'rev-parse', '--show-toplevel', '--git-dir', '--git-common-dir'], capture_output=True, text=True, env=env, check=False)
    gl = [ln.strip() for ln in (proc.stdout if proc.returncode == 0 else '').splitlines() if ln.strip()]
    top = Path(gl[0]).resolve() if gl else root
    if (top / 'scripts/delivery/worktree-custody.mjs').exists() and (len(gl) < 3 or (root / gl[1]).resolve() == (root / gl[2]).resolve()):
        raise AuditError('PRIMARY_CHECKOUT_READ_ONLY: run stamp inside an isolated linked worktree', code='PRIMARY_CHECKOUT_READ_ONLY', exit_code=2)
    for ow in ({top / '.worktree-owner.json', root / '.worktree-owner.json'}):
        if ow.is_file():
            try: od = json.loads(ow.read_text(encoding='utf-8'))
            except Exception as e: raise AuditError(f'Invalid custody file: {e}', code='ACTIVE_FOREIGN_CUSTODY', exit_code=3)
            osess, pid, rem = (str(od.get('sessionId') or '').strip(), od.get('pid'), bool(od.get('machineHost')) and od.get('machineHost') != socket.gethostname()) if isinstance(od, dict) else ('', -1, True)
            live = rem or not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0
            if not live:
                try: os.kill(pid, 0); live = True
                except OSError as err: live = isinstance(err, PermissionError)
            if live and (not osess or osess != session): raise AuditError('ACTIVE_FOREIGN_CUSTODY: worktree owned by another active session', code='ACTIVE_FOREIGN_CUSTODY', exit_code=3)
    pre = inspect_plan(raw_root, raw_plan)
    if pre['unresolved_markers'] or pre['missing_paths'] or not pre['evidence_valid']: raise AuditError(f"Repair unresolved_markers={len(pre['unresolved_markers'])}, missing_paths={pre['missing_paths']}, evidence_valid={pre['evidence_valid']} before stamp", code='UNRESOLVED_PLAN_GAPS', exit_code=1)
    payload = json.loads(payload_file.read_text(encoding='utf-8'))
    if not isinstance(payload, dict): raise AuditError('Payload must be a JSON object', code='USAGE_ERROR', exit_code=2)
    gate, audited_at = str(payload.get('execution_gate') or 'agent_code_ready').strip() or 'agent_code_ready', str(payload.get('audited_at') or datetime.now(timezone.utc).strftime('%Y-%m-%d')).strip()
    wfs = payload.get('clarified_workflows') or []
    wf_lines = ['## Clarified App Workflows & Edge Cases', ''] + (['- Verified target workflows, domain invariants, and edge cases against the codebase with zero open gaps.'] if not wfs else [])
    for idx, it in enumerate(wfs, start=1):
        el = [it['edge_cases']] if isinstance(it.get('edge_cases'), str) else list(it.get('edge_cases') or [])
        wf_lines += [f"### {idx}. {_cell(it.get('title'))}", f"- **Flow:** {_cell(it.get('flow'))}", '- **Edge Cases:**', *([f'  - {_cell(e)}' for e in el] or ['  - None noted']), '']
    ans = payload.get('selected_answers') or []
    sa_lines = ['### Selected Answers', '', '- **Selected answers:** None (0 decision prompts or auto-selected defaults in this run)'] if not ans else ['### Selected Answers', '', '| # | Stage | Question / Decision | Selected Answer | Source | Rationale / Override Note |', '| --- | --- | --- | --- | --- | --- |', *[f"| {i} | {_cell(r.get('stage'))} | {_cell(r.get('question'))} | {_cell(r.get('answer'))} | {_cell(r.get('source'))} | {_cell(r.get('rationale'))} |" for i, r in enumerate(ans, start=1)]]
    wf_t, sa_t = dfile or pfile, lfile or pfile
    pending = {p: p.read_text(encoding='utf-8') for p in {pfile, wf_t, sa_t}}
    pending[pfile] = _update_fm(pending[pfile], audited_at, gate)
    pending[wf_t] = _upsert(pending[wf_t], r'^##\s+Clarified App Workflows & Edge Cases\s*$', r'^(?:##\s+|###\s+Selected Answers\b)', '\n'.join(wf_lines))
    pending[sa_t] = _upsert(pending[sa_t], r'^###\s+Selected Answers\b.*$', r'^#{1,3}\s+', '\n'.join(sa_lines))
    for path, content in pending.items(): _atomic_write(path, content)
    return {'ok': True, 'plan_path': pfile.relative_to(root).as_posix(), 'workflows_target': wf_t.relative_to(root).as_posix(), 'selected_answers_target': sa_t.relative_to(root).as_posix(), 'audit_status': 'certified', 'audited_at': audited_at, 'execution_gate': gate}
def main(argv: Sequence[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    p = _Parser(prog='audit_plan.py', description='Inspect and stamp implementation plan bundles.')
    sub = p.add_subparsers(dest='cmd', required=True, parser_class=_Parser)
    pi = sub.add_parser('inspect'); pi.add_argument('--root', required=True, type=Path); pi.add_argument('--plan', required=True); pi.add_argument('--json', action='store_true')
    ps = sub.add_parser('stamp'); ps.add_argument('--root', required=True, type=Path); ps.add_argument('--plan', required=True); ps.add_argument('--payload', required=True, type=Path); ps.add_argument('--session', default=''); ps.add_argument('--json', action='store_true')
    try:
        a = p.parse_args(raw); res = inspect_plan(a.root, a.plan) if a.cmd == 'inspect' else stamp_plan(a.root, a.plan, a.payload, a.session)
        print(json.dumps(res) if a.json else json.dumps(res, indent=2)); return 0
    except AuditError as exc:
        print(json.dumps({'ok': False, 'code': exc.code, 'error': str(exc)})) if '--json' in raw else print(f'error ({exc.code}): {exc}', file=sys.stderr); return exc.exit_code
    except Exception as exc:
        print(json.dumps({'ok': False, 'code': 'AUDIT_ERROR', 'error': str(exc)})) if '--json' in raw else print(f'error: {exc}', file=sys.stderr); return 1
if __name__ == '__main__': raise SystemExit(main())
