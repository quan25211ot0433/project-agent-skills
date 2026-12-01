#!/usr/bin/env python3
"""Repository discovery, config validation, and linked-worktree deduplication."""
from collections.abc import Collection, Sequence
from dataclasses import dataclass
import json, os, re, subprocess, urllib.parse
from pathlib import Path
from typing import Any

DEFAULT_PLAN_DIRS: tuple[str, ...] = ('plans/active', 'plans/proposals', 'plans')
DEFAULT_ARCHIVE_DIR: str = 'plans/archive'
DEFAULT_PLAN_FILENAMES: tuple[str, ...] = ('plan.md',)
_SKIP_SCAN_DIRS = frozenset({'.git', 'node_modules', '.turbo', '__pycache__', 'dist', 'build', '.next'})
_ALLOWED_CONFIG_KEYS = frozenset({
    'schema_version', 'enabled', 'repo_key', 'team_key', 'project',
    'plan_dirs', 'archive_dir', 'legacy_seed_path', 'plan_filenames', 'parent_only_plan_globs',
})
_GIT_TIMEOUT = 10


class ConfigError(ValueError):
    """Raised when repository discovery flags or .agents/plans-linear.json are invalid."""


@dataclass(frozen=True)
class RepoConfig:
    schema_version: int
    enabled: bool
    repo_key: str
    team_key: str
    project: str
    plan_dirs: tuple[str, ...] = DEFAULT_PLAN_DIRS
    archive_dir: str = DEFAULT_ARCHIVE_DIR
    legacy_seed_path: str | None = None
    plan_filenames: tuple[str, ...] = DEFAULT_PLAN_FILENAMES
    parent_only_plan_globs: tuple[str, ...] = ()


@dataclass(frozen=True)
class RepoTarget:
    root: Path
    common_git_dir: Path
    config: RepoConfig | None
    skipped_reason: str | None = None
    is_git_repo: bool = True


def _run_git(repo_dir: Path, args: Sequence[str]) -> str | None:
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_OPTIONAL_LOCKS='0', GIT_TERMINAL_PROMPT='0', GIT_CEILING_DIRECTORIES=str(repo_dir.parent), LC_ALL='C')
    try:
        proc = subprocess.run(['git', '-c', 'core.fsmonitor=false', '-C', str(repo_dir), *args],
                              env=env, capture_output=True, text=True, timeout=_GIT_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def _parse_origin_remote(repo_root: Path) -> tuple[str | None, str | None]:
    if not os.path.lexists(repo_root / '.git') or not (raw := _run_git(repo_root, ['remote', 'get-url', 'origin'])):
        return None, None
    url = raw.strip().rstrip('/')
    if '://' in url:
        path = urllib.parse.urlsplit(url).path.strip('/')
    elif '@' in url and ':' in url.split('@', 1)[1]:
        path = url.split(':', 1)[1].strip('/')
    else:
        name = Path(url).name.removesuffix('.git')
        return (name or None, name or None)
    parts = [p for p in path.removesuffix('.git').split('/') if p]
    return (f'{parts[-2]}/{parts[-1]}', parts[-1]) if len(parts) >= 2 else ((parts[0], parts[0]) if parts else (None, None))


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ConfigError(f'Duplicate key in plans-linear.json: {key!r}')
        obj[key] = value
    return obj


def _require_nonempty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f'{field} must be a non-empty string')
    return value.strip()


def _validate_rel_path(value: Any, field: str, repo_root: Path) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip() or '\x00' in value or '\\' in value:
        raise ConfigError(f'{field} must be a clean relative path')
    if value.startswith(('/', '~')) or Path(value).is_absolute():
        raise ConfigError(f'{field} must be relative: {value!r}')
    segments = value.rstrip('/').split('/') if value.rstrip('/') else []
    if not segments or any(seg in ('', '.', '..') for seg in segments):
        raise ConfigError(f'{field} must not traverse parent or empty segments: {value!r}')
    normalized = '/'.join(segments)
    if not (repo_root / normalized).resolve().is_relative_to(repo_root):
        raise ConfigError(f'{field} escapes repository root: {value!r}')
    return normalized


def _validate_plan_filename(value: Any) -> str:
    if (
        not isinstance(value, str) or not value.strip() or value != value.strip()
        or '\x00' in value or '/' in value or '\\' in value or '..' in value
        or not value.endswith('.md') or len(value) <= 3 or Path(value).name != value
    ):
        raise ConfigError(f'plan_filenames entries must be clean .md basenames: {value!r}')
    return value


def _validate_plan_glob(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip() or '\x00' in value or '/' in value or '\\' in value:
        raise ConfigError(f'parent_only_plan_globs entries must be non-empty basename globs: {value!r}')
    return value


def _match_known_project(candidates: Sequence[str], known_linear_projects: Collection[str]) -> str | None:
    projects = sorted({p.strip() for p in known_linear_projects if isinstance(p, str) and p.strip()})
    norm = lambda s: re.sub(r'[-_.\s]+', '', s.lower())

    def strip_alias(text: str) -> str:
        val = norm(text)
        val = val[8:] if val.startswith('monorepo') and len(val) > 8 else val
        for suffix in ('claude', 'kit'):
            val = val[:-len(suffix)] if val.endswith(suffix) and len(val) > len(suffix) else val
        return val

    def word_spans(text: str) -> set[str]:
        decamel = re.sub(r'([A-Z]+)([A-Z][a-z])', r'\1 \2', text)
        decamel = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', decamel)
        words = [w for w in re.split(r'[-_.\s]+', decamel.lower()) if w]
        return {''.join(words[i:j]) for i in range(len(words)) for j in range(i + 1, len(words) + 1)}

    for matcher in (lambda p, c: norm(p) == norm(c), lambda p, c: norm(p) == strip_alias(c), lambda p, c: len(norm(p)) >= 3 and norm(p) in word_spans(c)):
        if matched := [p for p in projects if any(matcher(p, c) for c in candidates)]:
            return matched[0] if len(matched) == 1 else None
    return None


def load_repo_config(repo_root: Path, default_team_key: str = 'INA', known_linear_projects: Collection[str] = (), create_missing_project: bool = False) -> tuple[RepoConfig | None, str | None]:
    root = Path(repo_root).expanduser().resolve()
    agents_dir = root / '.agents'
    config_path = agents_dir / 'plans-linear.json'
    remote_slug, remote_basename = _parse_origin_remote(root)
    if agents_dir.is_symlink() and os.path.lexists(config_path):
        raise ConfigError(f'Invalid config directory symlink: {agents_dir}')
    if os.path.lexists(config_path):
        if config_path.is_symlink() or not config_path.is_file():
            raise ConfigError(f'Invalid config file: {config_path}')
        try:
            raw = json.loads(config_path.read_text(encoding='utf-8'), object_pairs_hook=_no_duplicate_keys)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ConfigError(f'Malformed JSON in {config_path}: {exc}') from exc
        if type(raw) is not dict:
            raise ConfigError(f'{config_path} root must be a JSON object')
        if unknown := sorted(set(raw) - _ALLOWED_CONFIG_KEYS):
            raise ConfigError(f'Unknown keys in {config_path}: {", ".join(unknown)}')
        if type(raw.get('schema_version')) is not int or raw['schema_version'] != 1:
            raise ConfigError('schema_version must be integer 1')
        if type(raw.get('enabled')) is not bool:
            raise ConfigError('enabled must be a boolean')
        plan_dirs = DEFAULT_PLAN_DIRS
        if 'plan_dirs' in raw:
            if not isinstance(raw['plan_dirs'], list) or not raw['plan_dirs']:
                raise ConfigError('plan_dirs must be a non-empty list of relative paths')
            plan_dirs = tuple(dict.fromkeys(_validate_rel_path(d, 'plan_dirs', root) for d in raw['plan_dirs']))
        archive_dir = _validate_rel_path(raw['archive_dir'], 'archive_dir', root) if 'archive_dir' in raw else DEFAULT_ARCHIVE_DIR
        seed_path = _validate_rel_path(raw['legacy_seed_path'], 'legacy_seed_path', root) if raw.get('legacy_seed_path') is not None else None
        plan_filenames = DEFAULT_PLAN_FILENAMES
        if 'plan_filenames' in raw:
            if not isinstance(raw['plan_filenames'], list) or not raw['plan_filenames']:
                raise ConfigError('plan_filenames must be a non-empty list of .md basenames')
            plan_filenames = tuple(dict.fromkeys(_validate_plan_filename(f) for f in raw['plan_filenames']))
        parent_only_globs: tuple[str, ...] = ()
        if 'parent_only_plan_globs' in raw:
            if not isinstance(raw['parent_only_plan_globs'], list):
                raise ConfigError('parent_only_plan_globs must be a list of glob strings')
            parent_only_globs = tuple(dict.fromkeys(_validate_plan_glob(g) for g in raw['parent_only_plan_globs']))
        if not raw['enabled']:
            return None, 'SKIPPED_DISABLED'
        team_key, project = _require_nonempty_str(raw.get('team_key'), 'team_key'), _require_nonempty_str(raw.get('project'), 'project')
        repo_key = _require_nonempty_str(raw['repo_key'], 'repo_key') if 'repo_key' in raw else (remote_slug or root.name)
        return RepoConfig(1, True, repo_key, team_key, project, plan_dirs, archive_dir, seed_path, plan_filenames, parent_only_globs), None

    team = _require_nonempty_str(default_team_key, 'default_team_key')
    matched = _match_known_project([c for c in (root.name, remote_basename) if c], known_linear_projects)
    if matched is None and not create_missing_project:
        return None, 'SKIPPED_UNCONFIGURED'
    return RepoConfig(1, True, remote_slug or root.name, team, matched or remote_basename or root.name), None


def _has_regular_config_file(candidate: Path) -> bool:
    agents_dir = candidate / '.agents'
    cfg_file = agents_dir / 'plans-linear.json'
    return not agents_dir.is_symlink() and agents_dir.is_dir() and not cfg_file.is_symlink() and cfg_file.is_file()


def _has_enclosing_git_checkout(candidate: Path, stop_before: Path | None = None) -> bool:
    for anc in candidate.parents:
        if stop_before is not None and anc == stop_before:
            break
        if os.path.lexists(anc / '.git'):
            if stop_before is None and anc == candidate.parent and not (anc / 'plans').is_dir() and not (anc / '.agents').is_dir():
                continue
            return True
    return False


def _inspect_target(candidate: Path, stop_before: Path | None = None) -> tuple[Path, bool, bool] | None:
    if not os.path.lexists(candidate / '.git'):
        if not _has_regular_config_file(candidate) or _has_enclosing_git_checkout(candidate, stop_before=stop_before):
            return None
        return candidate.resolve(), True, False
    lines = (_run_git(candidate, ['rev-parse', '--show-toplevel', '--git-common-dir']) or '').splitlines()
    if len(lines) != 2 or Path(lines[0]).resolve() != candidate:
        return None
    raw_common = Path(lines[1])
    common_dir = (raw_common if raw_common.is_absolute() else (candidate / raw_common)).resolve()
    return common_dir, (_run_git(candidate, ['symbolic-ref', '--quiet', '--short', 'HEAD']) or '') in ('main', 'master'), True


def _scan_workspace(ws_root: Path, max_depth: int = 3) -> list[Path]:
    found: list[Path] = []

    def visit(current: Path, depth: int) -> None:
        try:
            entries = sorted(os.scandir(current), key=lambda e: e.name)
        except OSError:
            return
        for entry in entries:
            try:
                if entry.name in _SKIP_SCAN_DIRS or entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            child, next_depth = Path(entry.path), depth + 1
            has_cfg = _has_regular_config_file(child)
            if (os.path.lexists(child / '.git') and ((child / 'plans').is_dir() or has_cfg)) or has_cfg:
                found.append(child.resolve())
            if next_depth < max_depth:
                visit(child, next_depth)

    visit(ws_root, 0)
    return found


def discover_repos(root: Path | None = None, workspace_dirs: Sequence[Path] = (), all_repos: bool = False, default_team_key: str = 'INA', known_linear_projects: Collection[str] = (), create_missing_project: bool = False) -> list[RepoTarget]:
    if root is not None and (workspace_dirs or all_repos):
        raise ConfigError('Cannot combine root with workspace_dirs or all_repos')
    if bool(workspace_dirs) != bool(all_repos):
        raise ConfigError('workspace_dirs and all_repos=True must be used together')
    if not all_repos:
        target = (Path(root) if root is not None else Path.cwd()).expanduser().resolve()
        if not target.is_dir() or (inspected := _inspect_target(target)) is None:
            raise ConfigError(f'Not a Git repository root or opted-in directory: {target}')
        cfg, skipped = load_repo_config(target, default_team_key, known_linear_projects, create_missing_project)
        return [RepoTarget(root=target, common_git_dir=inspected[0], config=cfg, skipped_reason=skipped, is_git_repo=inspected[2])]

    by_common: dict[Path, list[tuple[tuple[int, int, str], Path, bool]]] = {}
    seen: set[Path] = set()
    for ws in workspace_dirs:
        ws_path = Path(ws).expanduser().resolve()
        if not ws_path.is_dir():
            raise ConfigError(f'Workspace directory does not exist: {ws_path}')
        for candidate in _scan_workspace(ws_path):
            if candidate in seen or (inspected := _inspect_target(candidate, stop_before=ws_path)) is None:
                continue
            seen.add(candidate)
            common_dir, on_default, is_git = inspected
            has_cfg = _has_regular_config_file(candidate)
            by_common.setdefault(common_dir, []).append(((0 if has_cfg else 1, 0 if on_default else 1, str(candidate)), candidate, is_git))

    results = [
        RepoTarget(winner, common_dir, *load_repo_config(winner, default_team_key, known_linear_projects, create_missing_project), is_git_repo=is_git)
        for common_dir, items in by_common.items() for _, winner, is_git in (min(items, key=lambda item: item[0]),)
    ]
    return sorted(results, key=lambda t: str(t.root))
