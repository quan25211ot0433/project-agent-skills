#!/usr/bin/env python3
"""Canonical Git plan, phase, merge-status scanner, and path/secret redactor."""
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import fnmatch
import json
import os
from pathlib import Path
import re
import subprocess

CONTAINER_DIRS = frozenset({'active', 'proposals', 'reports', 'journals', 'archive', 'templates'})
NON_FEATURE_BRANCHES = frozenset({'', '-', 'main', 'master', 'HEAD'})
MAX_SUMMARY_LEN = 240
MAX_TZ_OFFSET = timedelta(hours=14)

_STATUS_TOKEN_MAP: dict[str, str] = {
    # pending
    'pending': 'pending',
    'todo': 'pending',
    'backlog': 'pending',
    'planned': 'pending',
    'draft': 'pending',
    # blocked
    'blocked': 'blocked',
    'hold': 'blocked',
    'on_hold': 'blocked',
    'on-hold': 'blocked',
    'on hold': 'blocked',
    # in_progress
    'in_progress': 'in_progress',
    'in-progress': 'in_progress',
    'in progress': 'in_progress',
    'active': 'in_progress',
    'partial': 'in_progress',
    'scout': 'in_progress',
    'source-verified-live-unobserved': 'in_progress',
    'wip': 'in_progress',
    # code_complete
    'code_complete': 'code_complete',
    'code-complete': 'code_complete',
    'code complete': 'code_complete',
    'in_review': 'code_complete',
    'in-review': 'code_complete',
    'in review': 'code_complete',
    'review': 'code_complete',
    # completed
    'completed': 'completed',
    'complete': 'completed',
    'done': 'completed',
    'merged': 'completed',
    'retained': 'completed',
    # cancelled
    'cancelled': 'cancelled',
    'canceled': 'cancelled',
    'superseded': 'cancelled',
    'retired': 'cancelled',
    'abandoned': 'cancelled',
    'deleted': 'cancelled',
}

_PRIORITY_MAP: dict[str, str] = {
    'p0': 'P0',
    'p1': 'P1',
    'p2': 'P2',
    'p3': 'P3',
    'urgent': 'P0',
    'high': 'P1',
    'medium': 'P2',
    'low': 'P3',
}

_FRONTMATTER_RE = re.compile(r'\A---[ \t]*\r?\n(.*?)\r?\n---(?:[ \t]*\r?\n|[ \t]*\Z)', re.DOTALL)
_KV_LINE_RE = re.compile(r'^([A-Za-z0-9_-]+)[ \t]*:[ \t]*(.*)$')
_FENCE_OPEN_RE = re.compile(r'^[ \t]*(`{3,}|~{3,})(.*)$')
_HEADING_RE = re.compile(r'^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$')
_CHECKBOX_RE = re.compile(r'^[ \t]*(?:[-*+]|\d+[.)])[ \t]+\[([ xX])\][ \t]+(.*)$')
_INLINE_STATUS_RE = re.compile(
    r'^(?:[-*+>|][ \t]*)?\*{0,2}(delivery[\s_]+state|status)\*{0,2}[ \t]*:\*{0,2}[ \t]*(.+)$',
    re.IGNORECASE,
)
_INLINE_GOAL_RE = re.compile(r'^\*{0,2}goal\*{0,2}[ \t]*:\*{0,2}[ \t]*(.+)$', re.IGNORECASE)
_PHASE_STEM_RE = re.compile(r'^phase-(\d+)(?:$|[-_].*)', re.IGNORECASE)
_MD_LINK_RE = re.compile(r'\[([^\]]+)\]\(([^)]+)\)')
_TABLE_SEP_CELL_RE = re.compile(r'^:?-{2,}:?$')

_WS_PATH_RE = re.compile(r'/(?:Users|home|private/var|var/folders)/[^\s`\'")\],;]+')
_LIN_API_RE = re.compile(r'lin_api_[A-Za-z0-9_]+')
_GH_TOK_RE = re.compile(r'gh[pousr]_[A-Za-z0-9_]+')
_GH_PAT_RE = re.compile(r'github_pat_[A-Za-z0-9_]+')
_AKIA_RE = re.compile(r'AKIA[0-9A-Z]{16}')
_SK_RE = re.compile(r'\bsk-[A-Za-z0-9_-]+')
_BEARER_RE = re.compile(r'\b(Bearer\s+)[A-Za-z0-9._~+/=-]+')
_URL_USERINFO_RE = re.compile(r'(://[^/\s:@]+:)[^/\s@`\'")\]]+(@)')
_SECRET_ASSIGN_RE = re.compile(
    r'(\b[A-Z0-9_]*(?:DATABASE_URL|API_KEY|SECRET|TOKEN|PASSWORD)[A-Z0-9_]*\s*[:=]\s*)(["\']?)([^\s,;\'"`)\]]+)'
)


@dataclass(frozen=True)
class PhaseRecord:
    phase_id: str
    phase_num: str
    title: str
    rel_path: str
    effective_status: str
    tasks_checked: int
    tasks_total: int
    summary_line: str


@dataclass(frozen=True)
class CanonicalPlan:
    repo_key: str
    plan_id: str
    title: str
    rel_path: str
    is_archived: bool
    declared_status: str
    effective_status: str
    priority_code: str
    branch: str
    pr_number: int | None
    tasks_checked: int
    tasks_total: int
    criteria_checked: int
    criteria_total: int
    summary_line: str
    phases: tuple[PhaseRecord, ...] = ()
    parent_only: bool = False


def normalize_status_token(raw: str) -> str | None:
    """Normalize repository status dialects into canonical status tokens."""
    if not raw:
        return None
    prefix = re.split(r'[—–(;.:,]', str(raw), maxsplit=1)[0]
    cleaned = prefix.strip().strip('`*"\' \t')
    cleaned = re.sub(r'\s+', ' ', cleaned).lower()
    if not cleaned:
        return None
    return _STATUS_TOKEN_MAP.get(cleaned)


def _replace_trailing_dot_match(replacement: str):
    def _repl(match: re.Match[str]) -> str:
        raw = match.group(0)
        trailing = ''
        while raw.endswith('.') and len(raw) > 1:
            trailing = '.' + trailing
            raw = raw[:-1]
        return f'{replacement}{trailing}'

    return _repl


def _replace_bearer(match: re.Match[str]) -> str:
    prefix = match.group(1)
    token = match.group(0)[len(prefix):]
    trailing = ''
    while token.endswith('.') and len(token) > 1:
        trailing = '.' + trailing
        token = token[:-1]
    return f'Bearer <redacted>{trailing}'


def _replace_secret_assign(match: re.Match[str]) -> str:
    key_part, quote_char, val = match.group(1), match.group(2), match.group(3)
    trailing = ''
    if not quote_char:
        while val.endswith('.') and len(val) > 1:
            trailing = '.' + trailing
            val = val[:-1]
    return f'{key_part}{quote_char}<redacted>{trailing}'


def redact_sensitive(text: str, repo_root: Path | None = None) -> str:
    """Strip repo-root prefixes, workstation paths, and credentials while keeping delimiters."""
    if not text:
        return ''
    out = str(text)
    if repo_root is not None:
        root_path = Path(repo_root)
        resolved_prefix = str(root_path.resolve()).rstrip('/') + '/'
        out = out.replace(resolved_prefix, '')
        if root_path.is_absolute():
            raw_prefix = str(root_path).rstrip('/') + '/'
            if raw_prefix != resolved_prefix:
                out = out.replace(raw_prefix, '')

    out = _WS_PATH_RE.sub(_replace_trailing_dot_match('<redacted-path>'), out)
    out = _URL_USERINFO_RE.sub(r'\1<redacted>\2', out)
    out = _LIN_API_RE.sub('<redacted>', out)
    out = _GH_TOK_RE.sub('<redacted>', out)
    out = _GH_PAT_RE.sub('<redacted>', out)
    out = _AKIA_RE.sub('<redacted>', out)
    out = _SK_RE.sub('<redacted>', out)
    out = _BEARER_RE.sub(_replace_bearer, out)
    out = _SECRET_ASSIGN_RE.sub(_replace_secret_assign, out)
    return out


def _normalize_priority(raw: str) -> str:
    if not raw:
        return ''
    head = re.split(r'[\s—–(:-]', raw.strip(), maxsplit=1)[0].strip('`*"\'').lower()
    return _PRIORITY_MAP.get(head, '')


def _split_frontmatter(content: str) -> tuple[dict[str, str], str]:
    match = _FRONTMATTER_RE.match(content)
    if not match:
        return {}, content
    fm_block = match.group(1)
    body = content[match.end():]
    meta: dict[str, str] = {}
    for line in fm_block.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        kv = _KV_LINE_RE.match(line)
        if not kv:
            continue
        key = kv.group(1).strip()
        val = kv.group(2).strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
            quote = val[0]
            val = val[1:-1]
            if quote == '"':
                val = val.replace('\\"', '"')
            else:
                val = val.replace("''", "'")
        else:
            val = re.sub(r'\s+#.*$', '', val).strip()
        meta[key] = val
    return meta, body


def _strip_fenced_code_blocks(markdown_body: str) -> str:
    out_lines: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in markdown_body.splitlines():
        if fence_char is None:
            m = _FENCE_OPEN_RE.match(line)
            if m:
                marker, rest = m.group(1), m.group(2)
                if not (marker[0] == '`' and '`' in rest):
                    fence_char = marker[0]
                    fence_len = len(marker)
                    out_lines.append('')
                    continue
            out_lines.append(line)
        else:
            close_re = re.compile(rf'^[ \t]*{re.escape(fence_char)}{{{fence_len},}}[ \t]*$')
            if close_re.match(line):
                fence_char = None
                fence_len = 0
            out_lines.append('')
    return '\n'.join(out_lines)


def _extract_h1_title(stripped_body: str) -> str:
    for line in stripped_body.splitlines():
        m = _HEADING_RE.match(line)
        if m and len(m.group(1)) == 1:
            return m.group(2).strip()
    return ''


def _collect_sections(stripped_body: str) -> tuple[list[str], list[str], list[str], list[str]]:
    """Return (non_acceptance_lines, acceptance_lines, evidence_lines, phases_lines)."""
    non_acceptance: list[str] = []
    acceptance: list[str] = []
    evidence: list[str] = []
    phases: list[str] = []

    acc_level = 0
    ev_level = 0
    ph_level = 0

    for line in stripped_body.splitlines():
        hm = _HEADING_RE.match(line)
        if hm:
            lvl = len(hm.group(1))
            title_low = hm.group(2).strip().lower()

            if acc_level and lvl <= acc_level:
                acc_level = 0
            if ev_level and lvl <= ev_level:
                ev_level = 0
            if ph_level and lvl <= ph_level:
                ph_level = 0

            if re.match(r'^acceptance(?:\s+criteria)?\b', title_low):
                acc_level = lvl
                continue
            if re.match(r'^evidence\b', title_low):
                ev_level = lvl
                continue
            if re.search(r'\bphases\b', title_low):
                ph_level = lvl
                continue

        if acc_level:
            acceptance.append(line)
        else:
            non_acceptance.append(line)
        if ev_level:
            evidence.append(line)
        if ph_level:
            phases.append(line)

    return non_acceptance, acceptance, evidence, phases


def _count_checkboxes(lines: Sequence[str]) -> tuple[int, int, str]:
    checked = 0
    total = 0
    first_unchecked = ''
    for line in lines:
        m = _CHECKBOX_RE.match(line)
        if not m:
            continue
        total += 1
        if m.group(1).lower() == 'x':
            checked += 1
        elif not first_unchecked:
            first_unchecked = m.group(2).strip()
    return checked, total, first_unchecked


def _split_table_row(line: str) -> list[str]:
    inner = line.strip()
    if inner.startswith('|'):
        inner = inner[1:]
    if inner.endswith('|') and not inner.endswith('\\|'):
        inner = inner[:-1]
    return [c.replace('\\|', '|').strip() for c in re.split(r'(?<!\\)\|', inner)]


def _parse_tables(lines: Sequence[str]) -> list[tuple[list[str], list[list[str]]]]:
    tables: list[tuple[list[str], list[list[str]]]] = []
    block: list[str] = []
    for line in list(lines) + ['']:
        s = line.strip()
        if '|' in s and (s.startswith('|') or s.endswith('|')):
            block.append(s)
        else:
            if len(block) >= 2:
                headers = _split_table_row(block[0])
                sep = _split_table_row(block[1])
                if sep and all(_TABLE_SEP_CELL_RE.match(c) for c in sep if c != '') and any(sep):
                    rows = [_split_table_row(r) for r in block[2:]]
                    tables.append((headers, rows))
            block = []
    return tables


def _parse_evidence_blocked(evidence_lines: Sequence[str]) -> tuple[bool, str]:
    for headers, rows in _parse_tables(evidence_lines):
        low_headers = [h.lower().strip('`*_ ') for h in headers]
        state_idx = next(
            (i for i, h in enumerate(low_headers) if h in {'state', 'status'}),
            1 if len(headers) >= 2 else 0,
        )
        ev_idx = next(
            (i for i, h in enumerate(low_headers) if h in {'evidence', 'details', 'notes', 'reason'}),
            2 if len(headers) >= 3 else len(headers) - 1,
        )
        for row in rows:
            if state_idx < len(row) and normalize_status_token(row[state_idx]) == 'blocked':
                detail = row[ev_idx].strip() if 0 <= ev_idx < len(row) else ''
                return True, detail
    return False, ''


@dataclass(frozen=True)
class _PhaseTableEntry:
    num: int | None
    links: tuple[str, ...]
    plain_title: str
    status: str | None


def _parse_phase_table_entries(phases_lines: Sequence[str]) -> list[_PhaseTableEntry]:
    entries: list[_PhaseTableEntry] = []
    for headers, rows in _parse_tables(phases_lines):
        low_headers = [h.lower().strip('`*_ ') for h in headers]
        status_idx = next(
            (
                i
                for i, h in enumerate(low_headers)
                if h in {'status', 'state', 'delivery state', 'delivery_state', 'lifecycle'}
            ),
            None,
        )
        if status_idx is None:
            continue
        num_idx = next(
            (i for i, h in enumerate(low_headers) if h in {'#', 'no', 'no.', 'num', 'phase #'}),
            None,
        )
        phase_idx = next(
            (i for i, h in enumerate(low_headers) if h in {'phase', 'stage', 'name'}),
            1 if (num_idx == 0 and len(headers) >= 2) else 0,
        )
        for row in rows:
            if status_idx >= len(row) or phase_idx >= len(row):
                continue
            status_tok = normalize_status_token(row[status_idx])
            phase_cell = row[phase_idx]
            links: list[str] = []
            for lm in _MD_LINK_RE.finditer(phase_cell):
                target_part = lm.group(2).split('#', 1)[0].strip()
                if target_part:
                    links.append(Path(target_part).name)
                    links.append(Path(target_part).stem)
            plain = _MD_LINK_RE.sub(r'\1', phase_cell).strip().strip('`*_ ')

            parsed_num: int | None = None
            if num_idx is not None and num_idx < len(row):
                nm = re.search(r'(\d+)', row[num_idx])
                if nm:
                    parsed_num = int(nm.group(1))
            if parsed_num is None:
                pm = re.match(r'^(?:phase\s+)?(\d+)\b', plain, re.IGNORECASE)
                if pm:
                    parsed_num = int(pm.group(1))

            entries.append(
                _PhaseTableEntry(
                    num=parsed_num,
                    links=tuple(links),
                    plain_title=plain,
                    status=status_tok,
                )
            )
    return entries


def _resolve_declared_status_from_meta_or_inline(
    meta: dict[str, str],
    stripped_body: str,
    checked: int,
    total: int,
) -> str:
    norm_status = normalize_status_token(meta.get('status', ''))
    norm_delivery = normalize_status_token(
        meta.get('delivery_state', '') or meta.get('deliveryState', '')
    )
    if norm_delivery == 'code_complete' and norm_status in {'in_progress', 'completed', None}:
        return 'code_complete'
    if norm_status is not None:
        return norm_status
    if norm_delivery is not None:
        return norm_delivery

    inline_status: str | None = None
    inline_delivery: str | None = None
    for line in stripped_body.splitlines()[:30]:
        im = _INLINE_STATUS_RE.match(line.strip())
        if not im:
            continue
        kind = im.group(1).lower().replace('_', ' ')
        tok = normalize_status_token(im.group(2))
        if tok is None:
            continue
        if 'delivery' in kind:
            if inline_delivery is None:
                inline_delivery = tok
        elif inline_status is None:
            inline_status = tok

    if inline_delivery == 'code_complete' and inline_status in {'in_progress', 'completed', None}:
        return 'code_complete'
    if inline_status is not None:
        return inline_status
    if inline_delivery is not None:
        return inline_delivery

    if total <= 0 or checked <= 0:
        return 'pending'
    if checked < total:
        return 'in_progress'
    return 'code_complete'


def _clean_git_env() -> dict[str, str]:
    env = os.environ.copy()
    env['GIT_OPTIONAL_LOCKS'] = '0'
    env['GIT_TERMINAL_PROMPT'] = '0'
    for key in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE'):
        env.pop(key, None)
    return env


def _git_out(repo_root: Path, *args: str) -> str:
    try:
        proc = subprocess.run(
            ['git', '-C', str(repo_root), *args],
            env=_clean_git_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=True,
        )
        return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def _git_ok(repo_root: Path, *args: str) -> bool:
    try:
        subprocess.run(
            ['git', '-C', str(repo_root), *args],
            env=_clean_git_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def _resolve_base_ref(repo_root: Path) -> str | None:
    for ref in (
        'refs/remotes/origin/main',
        'origin/main',
        'refs/heads/main',
        'refs/remotes/origin/master',
        'origin/master',
        'refs/heads/master',
    ):
        if _git_out(repo_root, 'rev-parse', '--verify', f'{ref}^{{commit}}'):
            return ref
    return None


def _is_ancestor(repo_root: Path, commit_oid: str, base_ref: str) -> bool:
    if not commit_oid or not base_ref:
        return False
    return _git_ok(repo_root, 'merge-base', '--is-ancestor', commit_oid, base_ref)


def _is_commit_reverted(repo_root: Path, commit_oid: str, base_ref: str) -> bool:
    if not commit_oid or not base_ref:
        return False
    rev = _git_out(
        repo_root,
        'log',
        f'{commit_oid}..{base_ref}',
        f'--grep=This reverts commit {commit_oid}',
        '--format=%H',
        '-n',
        '1',
    )
    if not rev:
        return False
    rerev = _git_out(
        repo_root,
        'log',
        f'{rev}..{base_ref}',
        f'--grep=This reverts commit {rev}',
        '--format=%H',
        '-n',
        '1',
    )
    return not bool(rerev)


def _strip_branch_ref(raw_branch: str) -> str:
    s = (raw_branch or '').strip()
    for prefix in ('refs/remotes/origin/', 'refs/heads/', 'origin/'):
        if s.startswith(prefix):
            return s[len(prefix):]
    return s


def _load_pr_records(
    repo_root: Path,
    base_ref: str | None,
    prs_override: Sequence[dict] | None,
    fetch_prs: bool,
) -> list[dict]:
    if prs_override is not None:
        return list(prs_override)
    if not fetch_prs or not base_ref or not base_ref.startswith(('refs/remotes/origin/', 'origin/')):
        return []
    try:
        proc = subprocess.run(
            [
                'gh',
                'pr',
                'list',
                '--state',
                'all',
                '--limit',
                '1000',
                '--json',
                'number,title,headRefName,state,mergedAt,headRefOid,mergeCommit',
            ],
            cwd=str(repo_root),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=15,
            check=True,
        )
        parsed = json.loads(proc.stdout)
        return parsed if isinstance(parsed, list) else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return []


def _parse_iso_ts(raw: str) -> datetime | None:
    if not raw:
        return None
    s = raw.strip()
    if s.endswith('Z'):
        s = s[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _merged_on_or_after_created(created: str, merged_at: str) -> bool:
    if not created or not merged_at:
        return True
    day = created.strip()[:10]
    if len(day) != 10:
        return True
    created_dt = _parse_iso_ts(f'{day}T00:00:00+00:00')
    merged_dt = _parse_iso_ts(merged_at)
    if created_dt is None or merged_dt is None:
        return merged_at[:10] >= day
    return merged_dt >= (created_dt - MAX_TZ_OFFSET)


def _extract_explicit_pr_number(meta: dict[str, str]) -> int | None:
    for key in ('pr_number', 'prNumber', 'pr'):
        raw = meta.get(key, '').strip()
        if not raw:
            continue
        m = re.search(r'(\d+)', raw)
        if m:
            return int(m.group(1))
    return None


def _resolve_merge_and_pr(
    repo_root: Path,
    base_ref: str | None,
    pr_records: Sequence[dict],
    declared_status: str,
    branch: str,
    head_sha: str,
    created: str,
    has_blocked_evidence: bool,
    criteria_checked: int,
    criteria_total: int,
    explicit_pr: int | None,
    is_git_repo: bool = True,
    rel_path: str = '',
) -> tuple[str, int | None]:
    if not is_git_repo:
        return declared_status, explicit_pr

    stripped_branch = _strip_branch_ref(branch)
    clean_branch = stripped_branch if stripped_branch not in NON_FEATURE_BRANCHES else ''
    clean_head_sha = head_sha.strip()

    base_sha = _git_out(repo_root, 'rev-parse', '--verify', f'{base_ref}^{{commit}}') if base_ref else ''
    live_sha = ''
    if clean_head_sha:
        live_sha = _git_out(repo_root, 'rev-parse', '--verify', f'{clean_head_sha}^{{commit}}') or clean_head_sha
    if not live_sha and clean_branch:
        branch_sha = (
            _git_out(repo_root, 'rev-parse', '--verify', f'refs/heads/{clean_branch}^{{commit}}')
            or _git_out(repo_root, 'rev-parse', '--verify', f'refs/remotes/origin/{clean_branch}^{{commit}}')
        )
        current_branch = _strip_branch_ref(_git_out(repo_root, 'symbolic-ref', '--short', '-q', 'HEAD'))
        uncommitted_active_branch = bool(
            rel_path
            and branch_sha
            and current_branch == clean_branch
            and not _git_ok(repo_root, 'cat-file', '-e', f'{branch_sha}:{rel_path}')
        )
        if branch_sha and not (base_sha and branch_sha == base_sha) and not uncommitted_active_branch:
            live_sha = branch_sha

    live_in_base = bool(live_sha and base_ref and _is_ancestor(repo_root, live_sha, base_ref))

    def _pr_matches_live_sha(pr_branch: str, pr_head: str) -> bool:
        if not (live_sha and pr_head):
            return False
        branch_compatible = not clean_branch or pr_branch == clean_branch
        if pr_head == live_sha and (clean_head_sha or branch_compatible):
            return True
        if branch_compatible and not live_in_base and _is_ancestor(repo_root, live_sha, pr_head):
            return True
        return False

    matched_pr: int | None = explicit_pr
    if matched_pr is None and (clean_branch or live_sha):
        for pr in pr_records:
            if not isinstance(pr, dict) or pr.get('number') is None:
                continue
            pr_state = pr.get('state')
            if pr_state not in {'OPEN', 'MERGED'}:
                continue
            pr_branch = _strip_branch_ref(str(pr.get('headRefName') or ''))
            pr_head = str(pr.get('headRefOid') or '').strip()
            if live_sha:
                sha_matches = _pr_matches_live_sha(pr_branch, pr_head)
                open_branch_matches = bool(pr_state == 'OPEN' and clean_branch and pr_branch == clean_branch)
                if sha_matches or open_branch_matches:
                    matched_pr = int(pr['number'])
                    break
            elif clean_branch and pr_branch == clean_branch:
                matched_pr = int(pr['number'])
                break

    if declared_status != 'code_complete':
        return declared_status, matched_pr

    # Strict Merge Promotion 4-condition gate
    if not (clean_branch or clean_head_sha):
        return 'code_complete', matched_pr
    if has_blocked_evidence:
        return 'code_complete', matched_pr
    if not (criteria_total == 0 or criteria_checked == criteria_total):
        return 'code_complete', matched_pr
    if not base_ref:
        return 'code_complete', matched_pr

    if live_sha:
        if live_in_base and not _is_commit_reverted(repo_root, live_sha, base_ref):
            return 'completed', matched_pr

        sha_merged_candidates: list[dict] = []
        for pr in pr_records:
            if not isinstance(pr, dict) or pr.get('state') != 'MERGED':
                continue
            merge_commit = pr.get('mergeCommit')
            merge_oid = str(merge_commit.get('oid') or '').strip() if isinstance(merge_commit, dict) else ''
            pr_branch = _strip_branch_ref(str(pr.get('headRefName') or ''))
            pr_head = str(pr.get('headRefOid') or '').strip()
            if not (merge_oid and pr_head):
                continue
            if not _pr_matches_live_sha(pr_branch, pr_head):
                continue
            if _is_ancestor(repo_root, merge_oid, base_ref) and not _is_commit_reverted(repo_root, merge_oid, base_ref):
                sha_merged_candidates.append(pr)

        if sha_merged_candidates:
            sha_merged_candidates.sort(
                key=lambda p: (str(p.get('mergedAt') or ''), int(p.get('number') or 0)),
                reverse=True,
            )
            chosen = sha_merged_candidates[0]
            pr_num = int(chosen['number']) if chosen.get('number') is not None else matched_pr
            return 'completed', pr_num

        return 'code_complete', matched_pr

    if clean_branch:
        if any(
            isinstance(pr, dict)
            and pr.get('state') == 'OPEN'
            and _strip_branch_ref(str(pr.get('headRefName') or '')) == clean_branch
            for pr in pr_records
        ):
            return 'code_complete', matched_pr

        branch_merged_candidates: list[dict] = []
        for pr in pr_records:
            if not isinstance(pr, dict) or pr.get('state') != 'MERGED':
                continue
            merge_commit = pr.get('mergeCommit')
            merge_oid = str(merge_commit.get('oid') or '').strip() if isinstance(merge_commit, dict) else ''
            if not merge_oid:
                continue
            pr_branch = _strip_branch_ref(str(pr.get('headRefName') or ''))
            if pr_branch != clean_branch:
                continue
            if not _merged_on_or_after_created(created, str(pr.get('mergedAt') or '')):
                continue
            if _is_ancestor(repo_root, merge_oid, base_ref) and not _is_commit_reverted(repo_root, merge_oid, base_ref):
                branch_merged_candidates.append(pr)

        if branch_merged_candidates:
            branch_merged_candidates.sort(
                key=lambda p: (str(p.get('mergedAt') or ''), int(p.get('number') or 0)),
                reverse=True,
            )
            chosen = branch_merged_candidates[0]
            pr_num = int(chosen['number']) if chosen.get('number') is not None else matched_pr
            return 'completed', pr_num

    return 'code_complete', matched_pr


def _clean_summary_text(raw: str, repo_root: Path) -> str:
    text = _MD_LINK_RE.sub(r'\1', raw)
    text = re.sub(r'\s+', ' ', text).strip()
    redacted = redact_sensitive(text, repo_root=repo_root)
    if len(redacted) > MAX_SUMMARY_LEN:
        return redacted[: MAX_SUMMARY_LEN - 3].rstrip() + '...'
    return redacted


def _derive_summary_line(
    meta: dict[str, str],
    stripped_body: str,
    effective_status: str,
    first_unchecked: str,
    blocked_detail: str,
    repo_root: Path,
) -> str:
    if blocked_detail:
        return _clean_summary_text(f'Blocked: {blocked_detail}', repo_root)
    if effective_status not in {'completed', 'cancelled'} and first_unchecked:
        return _clean_summary_text(first_unchecked, repo_root)
    desc = meta.get('description', '').strip()
    if desc:
        return _clean_summary_text(desc, repo_root)
    for line in stripped_body.splitlines():
        s = line.strip()
        if not s or s.startswith('#') or s.startswith('|') or s.startswith('>'):
            continue
        gm = _INLINE_GOAL_RE.match(s)
        if gm:
            return _clean_summary_text(gm.group(1), repo_root)
        if _CHECKBOX_RE.match(s) or _INLINE_STATUS_RE.match(s):
            continue
        return _clean_summary_text(s, repo_root)
    return _clean_summary_text(f'Status: {effective_status}', repo_root)


def _lookup_table_phase_status(
    phase_path: Path,
    phase_num: str,
    phase_title: str,
    table_entries: Sequence[_PhaseTableEntry],
) -> str | None:
    target_names = {phase_path.name, phase_path.stem}
    num_int = int(phase_num)
    for entry in table_entries:
        if target_names.intersection(entry.links):
            return entry.status
    for entry in table_entries:
        if entry.num is not None and entry.num == num_int:
            return entry.status
    low_title = phase_title.strip().lower()
    if low_title:
        for entry in table_entries:
            if entry.plain_title.lower() == low_title:
                return entry.status
    return None


def _scan_phases(
    plan_dir: Path,
    repo_root: Path,
    parent_effective_status: str,
    table_entries: Sequence[_PhaseTableEntry],
) -> tuple[PhaseRecord, ...]:
    records: list[PhaseRecord] = []
    for phase_path in sorted(plan_dir.glob('phase-*.md'), key=lambda p: p.name):
        if not phase_path.is_file():
            continue
        m = _PHASE_STEM_RE.match(phase_path.stem)
        if not m:
            continue
        phase_id = phase_path.stem
        phase_num = m.group(1).zfill(2)
        raw_content = phase_path.read_text(encoding='utf-8', errors='replace')
        meta, body = _split_frontmatter(raw_content)
        stripped_body = _strip_fenced_code_blocks(body)

        raw_title = meta.get('title', '').strip() or _extract_h1_title(stripped_body) or phase_id
        tasks_checked, tasks_total, first_unchecked = _count_checkboxes(stripped_body.splitlines())

        # Priority (a): explicit frontmatter delivery_state / status
        fm_status = normalize_status_token(meta.get('status', ''))
        fm_delivery = normalize_status_token(
            meta.get('delivery_state', '') or meta.get('deliveryState', '')
        )
        explicit_status: str | None = None
        if fm_delivery == 'code_complete' and fm_status in {'in_progress', 'completed', None}:
            explicit_status = 'code_complete'
        elif fm_status is not None:
            explicit_status = fm_status
        elif fm_delivery is not None:
            explicit_status = fm_delivery

        # Priority (b): parent ## Phases table row
        if explicit_status is None:
            explicit_status = _lookup_table_phase_status(phase_path, phase_num, raw_title, table_entries)

        # Priority (c): derived from phase checkboxes + parent terminal inheritance
        if explicit_status is not None:
            phase_status = explicit_status
            if parent_effective_status == 'completed' and explicit_status == 'code_complete':
                phase_status = 'completed'
            elif parent_effective_status == 'cancelled' and explicit_status in {
                'pending',
                'in_progress',
                'code_complete',
            }:
                phase_status = 'cancelled'
        else:
            if parent_effective_status in {'completed', 'cancelled'}:
                phase_status = parent_effective_status
            elif tasks_total == 0 or tasks_checked == 0:
                phase_status = 'blocked' if parent_effective_status == 'blocked' else 'pending'
            elif tasks_checked < tasks_total:
                phase_status = 'in_progress'
            else:
                phase_status = 'completed' if parent_effective_status == 'completed' else 'code_complete'

        summary_line = _derive_summary_line(
            meta=meta,
            stripped_body=stripped_body,
            effective_status=phase_status,
            first_unchecked=first_unchecked,
            blocked_detail='',
            repo_root=repo_root,
        )
        records.append(
            PhaseRecord(
                phase_id=phase_id,
                phase_num=phase_num,
                title=redact_sensitive(raw_title, repo_root=repo_root),
                rel_path=phase_path.resolve().relative_to(repo_root).as_posix(),
                effective_status=phase_status,
                tasks_checked=tasks_checked,
                tasks_total=tasks_total,
                summary_line=summary_line,
            )
        )
    return tuple(records)


def _find_plan_file(bundle_dir: Path, plan_filenames: Sequence[str]) -> Path | None:
    for filename in plan_filenames:
        name = str(filename).strip()
        if not name or '/' in name or '\\' in name or name in {'.', '..'}:
            continue
        candidate = bundle_dir / name
        if not candidate.is_symlink() and candidate.is_file():
            return candidate
    return None


def _derive_master_plan_id(config, repo_key: str, repo_root: Path) -> str:
    raw_project = str(getattr(config, 'project', '') or '').strip()
    if not raw_project:
        raw_project = repo_key.rsplit('/', 1)[-1] if repo_key else repo_root.name
    slug = re.sub(r'[^a-z0-9]+', '-', raw_project.lower()).strip('-') or 'repo'
    return f'{slug}-master-plan'


def _matches_parent_only_globs(plan_id: str, globs: Sequence[str]) -> bool:
    return any(
        isinstance(pat, str) and pat and fnmatch.fnmatchcase(plan_id, pat)
        for pat in globs
    )


def _scan_single_plan(
    plan_file: Path,
    plan_id: str,
    is_archived: bool,
    repo_root: Path,
    repo_key: str,
    base_ref: str | None,
    pr_records: Sequence[dict],
    is_git_repo: bool = True,
    parent_only: bool = False,
) -> CanonicalPlan:
    raw_content = plan_file.read_text(encoding='utf-8', errors='replace')
    meta, body = _split_frontmatter(raw_content)
    stripped_body = _strip_fenced_code_blocks(body)
    non_acc_lines, acc_lines, ev_lines, ph_lines = _collect_sections(stripped_body)

    body_tasks_checked, body_tasks_total, first_unchecked_task = _count_checkboxes(non_acc_lines)
    criteria_checked, criteria_total, first_unchecked_crit = _count_checkboxes(acc_lines)
    total_cb_checked = body_tasks_checked + criteria_checked
    total_cb_count = body_tasks_total + criteria_total

    declared_status = _resolve_declared_status_from_meta_or_inline(
        meta=meta,
        stripped_body=stripped_body,
        checked=total_cb_checked,
        total=total_cb_count,
    )
    has_blocked_ev, blocked_detail = _parse_evidence_blocked(ev_lines)
    raw_branch = meta.get('branch', '').strip()
    head_sha = (meta.get('head_sha') or meta.get('headSha') or '').strip()
    created = meta.get('created', '').strip()
    explicit_pr = _extract_explicit_pr_number(meta)

    rel_path = plan_file.resolve().relative_to(repo_root).as_posix()
    effective_status, pr_number = _resolve_merge_and_pr(
        repo_root=repo_root,
        base_ref=base_ref,
        pr_records=pr_records,
        declared_status=declared_status,
        branch=raw_branch,
        head_sha=head_sha,
        created=created,
        has_blocked_evidence=has_blocked_ev,
        criteria_checked=criteria_checked,
        criteria_total=criteria_total,
        explicit_pr=explicit_pr,
        is_git_repo=is_git_repo,
        rel_path=rel_path,
    )

    table_entries = _parse_phase_table_entries(ph_lines)
    phases = _scan_phases(
        plan_dir=plan_file.parent,
        repo_root=repo_root,
        parent_effective_status=effective_status,
        table_entries=table_entries,
    )

    if body_tasks_total == 0 and phases:
        tasks_checked = sum(p.tasks_checked for p in phases)
        tasks_total = sum(p.tasks_total for p in phases)
    else:
        tasks_checked = body_tasks_checked
        tasks_total = body_tasks_total

    raw_title = meta.get('title', '').strip() or _extract_h1_title(stripped_body) or plan_id
    first_unchecked = first_unchecked_task or first_unchecked_crit
    summary_line = _derive_summary_line(
        meta=meta,
        stripped_body=stripped_body,
        effective_status=effective_status,
        first_unchecked=first_unchecked,
        blocked_detail=blocked_detail,
        repo_root=repo_root,
    )

    return CanonicalPlan(
        repo_key=repo_key,
        plan_id=plan_id,
        title=redact_sensitive(raw_title, repo_root=repo_root),
        rel_path=plan_file.resolve().relative_to(repo_root).as_posix(),
        is_archived=is_archived,
        declared_status=declared_status,
        effective_status=effective_status,
        priority_code=_normalize_priority(meta.get('priority', '')),
        branch=raw_branch,
        pr_number=pr_number,
        tasks_checked=tasks_checked,
        tasks_total=tasks_total,
        criteria_checked=criteria_checked,
        criteria_total=criteria_total,
        summary_line=summary_line,
        phases=phases,
        parent_only=parent_only,
    )


def _extract_phase_num_fallback(phase_id: str) -> str:
    m = _PHASE_STEM_RE.match(phase_id)
    if m:
        return m.group(1).zfill(2)
    digits = re.search(r'(\d+)', phase_id)
    return digits.group(1).zfill(2) if digits else '01'


def _load_seed_pruned_plans(repo_root: Path, legacy_seed_path: str | None) -> list[dict]:
    if not legacy_seed_path:
        return []
    seed_file = Path(legacy_seed_path)
    if not seed_file.is_absolute():
        seed_file = repo_root / seed_file
    if not seed_file.is_file():
        return []
    try:
        payload = json.loads(seed_file.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    if isinstance(payload, dict) and isinstance(payload.get('pruned_plans'), list):
        return [item for item in payload['pruned_plans'] if isinstance(item, dict)]
    return []


def _build_pruned_canonical_plan(
    entry: dict,
    repo_key: str,
    repo_root: Path,
    parent_only_globs: Sequence[str] = (),
) -> CanonicalPlan | None:
    plan_id = str(entry.get('plan_id') or '').strip()
    if not plan_id:
        return None
    raw_title = str(entry.get('title') or plan_id).strip()
    rel_path = str(entry.get('rel_path') or f'plans/archive/{plan_id}/plan.md').strip()
    is_archived = bool(entry.get('is_archived', True))
    declared_raw = entry.get('declared_status') or entry.get('effective_status') or entry.get('status') or 'completed'
    declared_status = normalize_status_token(str(declared_raw)) or 'completed'
    effective_raw = entry.get('effective_status') or entry.get('status') or declared_status
    effective_status = normalize_status_token(str(effective_raw)) or declared_status
    priority_code = _normalize_priority(str(entry.get('priority_code') or entry.get('priority') or ''))
    branch = str(entry.get('branch') or '')
    pr_val = entry.get('pr_number')
    pr_number = int(pr_val) if pr_val is not None else None
    raw_summary = str(
        entry.get('summary_line') or entry.get('summary') or 'Completed and pruned from Git plans tree.'
    ).strip()

    parent_dir = rel_path.rsplit('/', 1)[0] if '/' in rel_path else f'plans/archive/{plan_id}'
    phases_out: list[PhaseRecord] = []
    for raw_phase in entry.get('phases') or ():
        if isinstance(raw_phase, str):
            p_id = raw_phase.strip()
            if not p_id:
                continue
            phases_out.append(
                PhaseRecord(
                    phase_id=p_id,
                    phase_num=_extract_phase_num_fallback(p_id),
                    title=redact_sensitive(p_id, repo_root=repo_root),
                    rel_path=f'{parent_dir}/{p_id}.md',
                    effective_status=effective_status,
                    tasks_checked=0,
                    tasks_total=0,
                    summary_line=_clean_summary_text(raw_summary, repo_root),
                )
            )
        elif isinstance(raw_phase, dict):
            p_id = str(raw_phase.get('phase_id') or '').strip()
            if not p_id:
                continue
            p_num = str(raw_phase.get('phase_num') or _extract_phase_num_fallback(p_id)).strip()
            p_title = str(raw_phase.get('title') or p_id).strip()
            p_rel = str(raw_phase.get('rel_path') or f'{parent_dir}/{p_id}.md').strip()
            p_stat_raw = raw_phase.get('effective_status') or raw_phase.get('status') or effective_status
            p_status = normalize_status_token(str(p_stat_raw)) or effective_status
            p_summary = str(raw_phase.get('summary_line') or raw_phase.get('summary') or raw_summary).strip()
            phases_out.append(
                PhaseRecord(
                    phase_id=p_id,
                    phase_num=p_num,
                    title=redact_sensitive(p_title, repo_root=repo_root),
                    rel_path=p_rel,
                    effective_status=p_status,
                    tasks_checked=int(raw_phase.get('tasks_checked', 0)),
                    tasks_total=int(raw_phase.get('tasks_total', 0)),
                    summary_line=_clean_summary_text(p_summary, repo_root),
                )
            )

    return CanonicalPlan(
        repo_key=repo_key,
        plan_id=plan_id,
        title=redact_sensitive(raw_title, repo_root=repo_root),
        rel_path=rel_path,
        is_archived=is_archived,
        declared_status=declared_status,
        effective_status=effective_status,
        priority_code=priority_code,
        branch=branch,
        pr_number=pr_number,
        tasks_checked=int(entry.get('tasks_checked', 0)),
        tasks_total=int(entry.get('tasks_total', 0)),
        criteria_checked=int(entry.get('criteria_checked', 0)),
        criteria_total=int(entry.get('criteria_total', 0)),
        summary_line=_clean_summary_text(raw_summary, repo_root),
        phases=tuple(phases_out),
        parent_only=bool(entry.get('parent_only', False)) or _matches_parent_only_globs(plan_id, parent_only_globs),
    )


def scan_repository_plans(
    target,
    include_archive: bool = False,
    bound_plan_ids: Collection[str] = (),
    plan_filter: str | None = None,
    prs_override: Sequence[dict] | None = None,
    fetch_prs: bool = False,
    pruned_plans: Sequence[dict] = (),
) -> list[CanonicalPlan]:
    """Scan active, proposed, root, archive, and pruned plans into CanonicalPlan records."""
    config = getattr(target, 'config', None)
    if config is None:
        return []

    repo_root = Path(target.root).resolve()
    is_git_repo = bool(getattr(target, 'is_git_repo', True))
    repo_key = str(config.repo_key)
    plan_dirs = tuple(config.plan_dirs)
    plan_filenames = tuple(getattr(config, 'plan_filenames', ('plan.md',)) or ('plan.md',))
    parent_only_globs = tuple(getattr(config, 'parent_only_plan_globs', ()) or ())
    archive_dir = str(config.archive_dir or '').strip()
    archive_abs = (repo_root / archive_dir).resolve() if archive_dir else None
    bound_set = set(bound_plan_ids)

    if is_git_repo:
        base_ref = _resolve_base_ref(repo_root)
        pr_records = _load_pr_records(
            repo_root,
            base_ref=base_ref,
            prs_override=prs_override,
            fetch_prs=fetch_prs,
        )
    else:
        base_ref = None
        pr_records = []

    resolved_plan_dirs: list[Path] = []
    for rel_dir in plan_dirs:
        rel_clean = str(rel_dir).strip()
        if not rel_clean:
            continue
        abs_dir = (repo_root / rel_clean).resolve()
        if not abs_dir.is_dir():
            continue
        if archive_abs is not None and abs_dir == archive_abs:
            continue
        if abs_dir not in resolved_plan_dirs:
            resolved_plan_dirs.append(abs_dir)

    resolved_plan_dirs_set = set(resolved_plan_dirs)
    results: list[CanonicalPlan] = []
    seen_ids: set[str] = set()
    seen_bundle_dirs: set[Path] = set()

    for abs_dir in resolved_plan_dirs:
        is_child_plan_bundle = abs_dir.parent in resolved_plan_dirs_set and abs_dir.name != 'plans'
        if (
            abs_dir.name not in CONTAINER_DIRS
            and not is_child_plan_bundle
            and abs_dir not in seen_bundle_dirs
        ):
            root_plan_file = _find_plan_file(abs_dir, plan_filenames)
            if root_plan_file is not None:
                root_plan_id = _derive_master_plan_id(config, repo_key, repo_root)
                seen_bundle_dirs.add(abs_dir)
                if (plan_filter is None or root_plan_id == plan_filter) and root_plan_id not in seen_ids:
                    seen_ids.add(root_plan_id)
                    results.append(
                        _scan_single_plan(
                            plan_file=root_plan_file,
                            plan_id=root_plan_id,
                            is_archived=False,
                            repo_root=repo_root,
                            repo_key=repo_key,
                            base_ref=base_ref,
                            pr_records=pr_records,
                            is_git_repo=is_git_repo,
                            parent_only=_matches_parent_only_globs(root_plan_id, parent_only_globs),
                        )
                    )

        is_root_plans = abs_dir.name == 'plans'
        for entry in sorted(abs_dir.iterdir(), key=lambda p: p.name):
            if not entry.is_dir():
                continue
            plan_id = entry.name
            if is_root_plans and plan_id in CONTAINER_DIRS:
                continue
            resolved_entry = entry.resolve()
            if archive_abs is not None and resolved_entry == archive_abs:
                continue
            if plan_filter is not None and plan_id != plan_filter:
                continue
            if plan_id in seen_ids or resolved_entry in seen_bundle_dirs:
                continue
            plan_file = _find_plan_file(entry, plan_filenames)
            if plan_file is None:
                continue
            seen_bundle_dirs.add(resolved_entry)
            seen_ids.add(plan_id)
            results.append(
                _scan_single_plan(
                    plan_file=plan_file,
                    plan_id=plan_id,
                    is_archived=False,
                    repo_root=repo_root,
                    repo_key=repo_key,
                    base_ref=base_ref,
                    pr_records=pr_records,
                    is_git_repo=is_git_repo,
                    parent_only=_matches_parent_only_globs(plan_id, parent_only_globs),
                )
            )

    if archive_abs is not None and archive_abs.is_dir():
        for entry in sorted(archive_abs.iterdir(), key=lambda p: p.name):
            if not entry.is_dir():
                continue
            plan_id = entry.name
            if plan_filter is not None and plan_id != plan_filter:
                continue
            resolved_entry = entry.resolve()
            if plan_id in seen_ids or resolved_entry in seen_bundle_dirs:
                continue
            if not (include_archive or plan_id in bound_set or plan_filter == plan_id):
                continue
            plan_file = _find_plan_file(entry, plan_filenames)
            if plan_file is None:
                continue
            seen_bundle_dirs.add(resolved_entry)
            seen_ids.add(plan_id)
            results.append(
                _scan_single_plan(
                    plan_file=plan_file,
                    plan_id=plan_id,
                    is_archived=True,
                    repo_root=repo_root,
                    repo_key=repo_key,
                    base_ref=base_ref,
                    pr_records=pr_records,
                    is_git_repo=is_git_repo,
                    parent_only=_matches_parent_only_globs(plan_id, parent_only_globs),
                )
            )

    combined_pruned: list[dict] = [item for item in pruned_plans if isinstance(item, dict)]
    combined_pruned.extend(
        _load_seed_pruned_plans(repo_root, getattr(config, 'legacy_seed_path', None))
    )
    for item in combined_pruned:
        plan_id = str(item.get('plan_id') or '').strip()
        if not plan_id or plan_id in seen_ids:
            continue
        if plan_filter is not None and plan_id != plan_filter:
            continue
        built = _build_pruned_canonical_plan(
            item,
            repo_key=repo_key,
            repo_root=repo_root,
            parent_only_globs=parent_only_globs,
        )
        if built is not None:
            seen_ids.add(plan_id)
            results.append(built)

    return results
