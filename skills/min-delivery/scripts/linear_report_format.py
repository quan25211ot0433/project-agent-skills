"""Deterministic Markdown templates, config parsing, and redaction for Linear [Report]."""
import hashlib
import re

MARKER_PREFIX = '<!-- min-delivery-report: key='
MARKER_REGEX = re.compile(r'<!--\s*min-delivery-report:\s*key=([A-Za-z0-9:._-]+)\s*-->')
TARGET_LINE_REGEX = re.compile(r'Linear\s+Report\s+Target[`*\s]*:\s*([^\n]+)', re.IGNORECASE)
FIELD_REGEX = lambda name: re.compile(rf'\b{name}\s*[:=]\s*([A-Za-z0-9._-]+)', re.IGNORECASE)

SECRET_PATTERNS = (
    (re.compile(r'\b(?:lin_api|ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{8,}\b'), '[REDACTED]'),
    (re.compile(r'\bgithub_pat_[A-Za-z0-9_]{12,}\b'), '[REDACTED]'),
    (re.compile(r'\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{10,}\b'), '[REDACTED]'),
    (re.compile(r'\bAKIA[0-9A-Z]{16}\b'), '[REDACTED]'),
    (re.compile(r'\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\b'), '[REDACTED]'),
    (re.compile(r'(?i)(Authorization\s*:\s*(?:Bearer\s+)?)[^\s"\',;]+'), r'\1[REDACTED]'),
    (re.compile(r'(?i)\b(Bearer\s+)(?!\[REDACTED\])[A-Za-z0-9._~+/=-]{8,}'), r'\1[REDACTED]'),
    (re.compile(r'([a-zA-Z][a-zA-Z0-9+.-]*://[^/\s:@]+:)[^@\s/]+(@)'), r'\1[REDACTED]\2'),
    (re.compile(r'(?i)\b([A-Z0-9_]*(?:KEY|SECRET|TOKEN|PASSWORD|PASSWD|PWD)\s*=\s*)(?:"[^"\n]*"|\'[^\'\n]*\'|[^\s"\',;]+)'), r'\1[REDACTED]'),
    (re.compile(r'/(?:Users|home)/[^/\s"\')\]>`,;:]+'), '~'),
)


def redact_secrets(value):
    text = '' if value is None else str(value)
    for pattern, replacement in SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def parse_guide_target(guide_text):
    match = TARGET_LINE_REGEX.search(guide_text or '')
    if not match:
        return {'team': None, 'project': None}
    cleaned = match.group(1).replace('`', '').replace('*', '')
    team_match = FIELD_REGEX('team').search(cleaned)
    proj_match = FIELD_REGEX('project').search(cleaned)
    return {
        'team': team_match.group(1) if team_match else None,
        'project': proj_match.group(1) if proj_match else None,
    }


def embed_marker(description, key):
    clean = MARKET_STRIP(description)
    return f'{clean.rstrip()}\n\n{MARKER_PREFIX}{key} -->\n'


def MARKET_STRIP(description):
    return MARKER_REGEX.sub('', description or '').strip()


def extract_marker(description):
    match = MARKER_REGEX.search(description or '')
    return match.group(1) if match else None


def blocker_key(gate_or_title):
    digest = hashlib.sha256((gate_or_title or 'unknown').encode('utf-8')).hexdigest()[:8]
    return f'blocker:{digest}'


def _truncate(text, limit=120):
    single = ' '.join((text or '').split())
    return single if len(single) <= limit else single[: limit - 1].rstrip() + '…'


def _parent_state(session):
    outcome = (session.get('outcome') or 'in_progress').lower()
    open_blockers = [b for b in session.get('blockers', []) if b.get('state', 'In Progress') != 'Done']
    req_next = [n for n in session.get('next_steps', [])
                if n.get('required', True) and n.get('state', 'Todo') != 'Done']
    if open_blockers or outcome in ('blocked', 'interrupted', 'in_progress', 'plan_only'):
        return 'In Progress'
    if outcome == 'in_review':
        return 'In Review'
    if outcome == 'completed' and not req_next:
        return 'Done'
    return 'In Progress'


def render_parent(session):
    goal = redact_secrets(session.get('goal') or 'Delivery session')
    scope = redact_secrets(session.get('scope_label') or session.get('branch') or 'session')
    title = _truncate(f'[Report] {goal} ({scope})', 120)
    state = _parent_state(session)
    steps = session.get('steps') or []
    blockers = session.get('blockers') or []
    next_steps = session.get('next_steps') or []
    open_blockers = [b for b in blockers if b.get('state', 'In Progress') != 'Done']
    done_steps = [s for s in steps if s.get('state') == 'Done']
    rem_steps = [s for s in steps if s.get('state') != 'Done']
    alert = '[!WARNING]' if (open_blockers or session.get('outcome') in ('blocked', 'degraded')) else '[!NOTE]'
    meta = [
        f'> {alert}',
        f'> **Outcome:** `{redact_secrets(session.get("outcome", "in_progress"))}` | '
        f'**Progress:** `{len(done_steps)}/{len(steps)}` steps | '
        f'**Authority:** `{redact_secrets(session.get("authority", "local-edit"))}`',
        f'> **Runtime:** `{redact_secrets(session.get("runtime", "unknown"))}` | '
        f'**Branch:** `{redact_secrets(session.get("branch", "none"))}` | '
        f'**Worktree:** `{redact_secrets(session.get("worktree", "none"))}`',
    ]
    if session.get('plan'):
        meta.append(f'> **Plan:** `{redact_secrets(session["plan"])}`')
    if session.get('pr_url'):
        meta.append(f'> **Publication:** {redact_secrets(session["pr_url"])}')

    done_lines = [f'- [x] **{redact_secrets(s.get("title") or s.get("key") or "Step")}** — {redact_secrets(s.get("summary") or "Completed")}'
                  for s in done_steps] or ['- None completed yet.']
    rem_lines = [f'- [ ] **{redact_secrets(s.get("title") or s.get("key") or "Step")}** (`{s.get("state", "Todo")}`) — '
                 f'{redact_secrets(s.get("summary") or "Pending")}'
                 for s in rem_steps] or ['- None remaining.']
    blk_lines = [
        f'- **[{b.get("state", "In Progress")}] {redact_secrets(b.get("title") or "Issue")}** '
        f'(repairs `{b.get("attempts", 0)}/3`' + (', HARD STOP' if b.get('hard_stop') else '') + f'): '
        f'{redact_secrets(b.get("error") or "No error detail")} → Next: {redact_secrets(b.get("action") or "Inspect")}'
        for b in blockers
    ] or ['- None.']
    ans_lines = [
        f'- **[{redact_secrets(a.get("source") or "auto-recommended")}] '
        f'{redact_secrets((str(a.get("stage")) + " — ") if a.get("stage") else "")}'
        f'{redact_secrets(a.get("question") or "Decision")}:** '
        f'`{redact_secrets(a.get("answer") or "Recommended")}`'
        + (f' ({redact_secrets(a["rationale"])})' if a.get('rationale') else '')
        for a in (session.get('selected_answers') or [])
    ] or ['- None recorded.']
    nxt_lines = [
        f'- [{"x" if n.get("state") == "Done" else " "}] '
        f'**{"Required" if n.get("required", True) else "Optional"}:** {redact_secrets(n.get("title") or "Follow-up")} '
        f'(Owner: `{redact_secrets(n.get("owner", "controller"))}`, '
        f'Prerequisite: {redact_secrets(n.get("prerequisite", "None"))})'
        for n in next_steps
    ] or ['- **No required follow-up**.']

    body = '\n'.join([
        *meta, '',
        '## What Has Been Done', *done_lines, '',
        '## Remaining Work & Progress', *rem_lines, '',
        '## Issues / Problems / Blockers', *blk_lines, '',
        '## Selected Answers', *ans_lines, '',
        '## Next Steps', *nxt_lines,
    ])
    return {'key': 'parent', 'title': title, 'state': state, 'description': embed_marker(body, 'parent')}


def render_step(step):
    idx = int(step.get('index') or 1)
    key = step.get('key') or f'step:{idx:02d}'
    title = _truncate(f'[Report][Step {idx:02d}] {redact_secrets(step.get("title") or key)}', 120)
    state = step.get('state') or 'Todo'
    body = (
        f'> [!NOTE]\n> **Step Status:** `{state}`\n\n'
        f'### Progress & Evidence\n{redact_secrets(step.get("summary") or "Scheduled step.")}'
    )
    return {'key': key, 'title': title, 'state': state, 'description': embed_marker(body, key)}


def render_blocker(blocker):
    key = blocker.get('key') or blocker_key(blocker.get('title') or 'blocker')
    title = _truncate(f'[Report][Blocker] {redact_secrets(blocker.get("title") or "Issue")}', 120)
    state = blocker.get('state') or 'In Progress'
    priority = 2 if (blocker.get('hard_stop') or state != 'Done' and blocker.get('severity') == 'high') else 3
    body = (
        f'> [!WARNING]\n> **Blocker State:** `{state}` | **Repair Attempts:** `{blocker.get("attempts", 0)}/3`'
        + (' | **HARD STOP**' if blocker.get('hard_stop') else '') + '\n\n'
        f'### Error & Evidence\n{redact_secrets(blocker.get("error") or "Unspecified verification failure.")}\n\n'
        f'### Unblock Action\n{redact_secrets(blocker.get("action") or "Diagnose and repair within scope.")}'
    )
    return {'key': key, 'title': title, 'state': state, 'priority': priority, 'description': embed_marker(body, key)}


def render_next_step(item):
    key = item.get('key') or f'next:{hashlib.sha256((item.get("title") or "").encode()).hexdigest()[:8]}'
    owner = redact_secrets(item.get('owner') or 'controller')
    title = _truncate(f'[Report][Next Step] {redact_secrets(item.get("title") or "Follow-up")} (Owner: {owner})', 120)
    state = item.get('state') or 'Todo'
    kind = 'Required' if item.get('required', True) else 'Optional'
    body = (
        f'> [!NOTE]\n> **Kind:** `{kind}` | **Owner:** `{owner}` | **State:** `{state}`\n\n'
        f'### Prerequisite\n{redact_secrets(item.get("prerequisite") or "None")}'
    )
    return {'key': key, 'title': title, 'state': state, 'description': embed_marker(body, key)}
