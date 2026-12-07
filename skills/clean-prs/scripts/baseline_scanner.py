#!/usr/bin/env python3
"""Read-only scanner for historical pull-request dossiers and clean-prs registers."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re

CERTIFIED_VERDICTS: frozenset[str] = frozenset({
    'ALREADY_CERTIFIED_SAME_SHA', 'APPROVED_CLEAN', 'MERGED_CLEAN', 'REPAIRED_AND_MERGED',
    'RESOLVED_ON_MAIN', 'SUPERSEDED_VERIFIED', 'REMEDIATED_VIA_PR', 'CLOSED_SUPERSEDED',
})
_TERMINAL_STATUSES = frozenset({'completed', 'cancelled', 'canceled'})
_BLOCKING_SEVERITIES = frozenset({'critical', 'high', 'p0', 'p1'})
_KV_RE = re.compile(r'^([A-Za-z0-9_-]+)[ \t]*:[ \t]*(.*)$')
_PR_FILE_RE = re.compile(r'^pr-(\d+)\.md$')
_HEAD_SHA_RE = re.compile(r'\bhead\s+`([0-9a-fA-F]{40})`', re.IGNORECASE)
_MERGE_SHA_RE = re.compile(r'\bmerge\s+`([0-9a-fA-F]{40})`', re.IGNORECASE)
_UNCHECKED_FINDINGS_RE = re.compile(r'^[ \t]*-\s*\[\s*\]\s+.*confirmed\s+findings', re.IGNORECASE | re.MULTILINE)
_OPEN_BLOCKING_CHECKBOX_RE = re.compile(r'^[ \t]*-\s*\[\s*\].*\((?:critical|high|p0|p1)\)', re.IGNORECASE | re.MULTILINE)
_CHECKED_BOX_RE = re.compile(r'^[ \t]*-\s*\[[xX]\]\s+', re.MULTILINE)


@dataclass(frozen=True)
class CertifiedRecord:
    pr: int
    state: str
    head_sha: str
    merge_sha: str
    verdict: str
    certified: bool
    source_path: str


@dataclass(frozen=True)
class BaselineScanResult:
    active_plan_dir: str | None
    highest_certified_pr: int
    records: dict[int, CertifiedRecord]


def _read_safe_text(path: Path) -> str | None:
    if path.is_symlink() or not path.is_file():
        return None
    try:
        return path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None


def _split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != '---':
        return {}, text
    meta: dict[str, str] = {}
    for idx in range(1, len(lines)):
        if lines[idx].strip() == '---':
            return meta, '\n'.join(lines[idx + 1:])
        match = _KV_RE.match(lines[idx])
        if match:
            val = match.group(2).strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'", '`'}:
                val = val[1:-1].strip()
            elif val.lower() in {'null', '~'}:
                val = ''
            meta[match.group(1).lower()] = val
    return {}, text


def _positive_int(raw: object) -> int:
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw if raw > 0 else 0
    return int(raw.strip()) if isinstance(raw, str) and raw.strip().isdigit() else 0


def _walk_zone(zone_dir: Path):
    if not zone_dir.exists() or zone_dir.is_symlink() or not zone_dir.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(zone_dir, topdown=True, followlinks=False):
        current = Path(dirpath)
        if current.is_symlink():
            dirnames[:] = []
            continue
        dirnames[:] = sorted(d for d in dirnames if not (current / d).is_symlink())
        yield current, [f for f in sorted(filenames) if not (current / f).is_symlink()]


def _parse_register_file(root: Path, reg_path: Path) -> list[CertifiedRecord]:
    text = _read_safe_text(reg_path)
    try:
        payload = json.loads(text) if text is not None else None
    except json.JSONDecodeError:
        return []
    if not isinstance(payload, dict) or payload.get('schema_version') != 1:
        return []
    raw_prs = payload.get('prs')
    items = list(raw_prs.items()) if isinstance(raw_prs, dict) else [(None, x) for x in raw_prs] if isinstance(raw_prs, list) else []
    rel_source = reg_path.relative_to(root).as_posix()
    parsed: list[CertifiedRecord] = []
    for key, entry in items:
        pr_num = _positive_int(entry.get('number', key)) if isinstance(entry, dict) else 0
        if pr_num <= 0:
            continue
        verdict = str(entry.get('verdict') or '').strip().upper()
        if not verdict and str(entry.get('disposition') or '').strip().upper() == 'ALREADY_CERTIFIED_SAME_SHA':
            verdict = 'ALREADY_CERTIFIED_SAME_SHA'
        findings = entry.get('findings') if isinstance(entry.get('findings'), list) else []
        has_blocking = any(
            str(f.get('severity') or '').strip().lower() in _BLOCKING_SEVERITIES
            and str(f.get('status') or '').strip().lower() != 'resolved' for f in findings if isinstance(f, dict)
        )
        state_up = str(entry.get('state') or '').strip().upper()
        parsed.append(CertifiedRecord(
            pr_num, state_up,
            str(entry.get('head_sha') or '').strip(), str(entry.get('merge_sha') or '').strip(),
            verdict, state_up in {'MERGED', 'CLOSED'} and (verdict in CERTIFIED_VERDICTS) and not has_blocking, rel_source,
        ))
    return parsed


def _parse_dossier_file(root: Path, md_path: Path) -> CertifiedRecord | None:
    text = _read_safe_text(md_path)
    if text is None:
        return None
    meta, body = _split_frontmatter(text)
    file_match = _PR_FILE_RE.match(md_path.name)
    pr_num = _positive_int(meta.get('pr')) or (int(file_match.group(1)) if file_match else 0)
    if pr_num <= 0:
        return None
    state = meta.get('state', '').strip().upper()
    verdict_raw = (meta.get('verdict') or meta.get('review_status') or '').strip()
    verdict_upper = verdict_raw.upper()
    m_head, m_merge = _HEAD_SHA_RE.search(body), _MERGE_SHA_RE.search(body)
    head_sha = meta.get('head_sha', '').strip() or (m_head.group(1).lower() if m_head else '')
    merge_sha = meta.get('merge_sha', '').strip() or (m_merge.group(1).lower() if m_merge else '')
    no_open_blocking = not _OPEN_BLOCKING_CHECKBOX_RE.search(body) and not _UNCHECKED_FINDINGS_RE.search(body)
    certified = state in {'MERGED', 'CLOSED'} and no_open_blocking and ((verdict_upper in CERTIFIED_VERDICTS) or (
        state == 'MERGED' and bool(verdict_raw) and bool(_CHECKED_BOX_RE.search(body))
    ))
    return CertifiedRecord(
        pr_num, state, head_sha, merge_sha,
        verdict_upper if verdict_upper in CERTIFIED_VERDICTS else verdict_raw,
        certified, md_path.relative_to(root).as_posix(),
    )


def scan_baselines(repo_root: Path) -> BaselineScanResult:
    root = Path(repo_root)
    plans_dir = root / 'plans'
    if not plans_dir.exists() or plans_dir.is_symlink() or not plans_dir.is_dir():
        return BaselineScanResult(active_plan_dir=None, highest_certified_pr=0, records={})
    active_zone = plans_dir / 'active'
    active_candidates: list[str] = []
    dossiers: list[tuple[str, int, str, Path]] = []
    registers: list[tuple[str, int, str, Path]] = []
    for rank, zone_name in enumerate(('archive', 'active')):
        for current, filenames in _walk_zone(plans_dir / zone_name):
            if current.parent == active_zone and current.name.endswith('-clean-prs') and 'plan.md' in filenames:
                plan_text = _read_safe_text(current / 'plan.md')
                if plan_text is not None and _split_frontmatter(plan_text)[0].get('status', '').strip().lower() not in _TERMINAL_STATUSES:
                    active_candidates.append(current.relative_to(root).as_posix())
            if current.name == 'prs':
                sibling_reg = current.parent / 'register.json'
                if sibling_reg.exists() and not sibling_reg.is_symlink() and sibling_reg.is_file():
                    continue
                for fname in (f for f in filenames if f.startswith('pr-') and f.endswith('.md')):
                    fpath = current / fname
                    dossiers.append((current.parent.name, rank, fpath.relative_to(root).as_posix(), fpath))
            if 'register.json' in filenames:
                registers.append((current.name, rank, current.relative_to(root).as_posix(), current / 'register.json'))
    active_plan_dir = sorted(active_candidates)[-1] if active_candidates else None
    records: dict[int, CertifiedRecord] = {}
    for _, _, _, md_path in sorted(dossiers):
        rec = _parse_dossier_file(root, md_path)
        if rec is not None and (rec.pr not in records or rec.certified or not records[rec.pr].certified):
            records[rec.pr] = rec
    for _, _, rel_dir, reg_path in sorted(registers):
        if rel_dir != active_plan_dir:
            for rec in _parse_register_file(root, reg_path):
                records[rec.pr] = rec
    if active_plan_dir is not None:
        for rec in _parse_register_file(root, root / active_plan_dir / 'register.json'):
            records[rec.pr] = rec
    highest = max((r.pr for r in records.values() if r.certified), default=0)
    return BaselineScanResult(active_plan_dir=active_plan_dir, highest_certified_pr=highest, records=records)
