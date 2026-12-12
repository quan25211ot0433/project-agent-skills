#!/usr/bin/env python3
"""Deterministic atomic installer and SHA-256 verifier for .agents/skills/audit-plan."""
from __future__ import annotations
import argparse, hashlib, json, os, re, shutil, stat, tempfile
from collections.abc import Sequence
from pathlib import Path

SKILL_NAME = 'audit-plan'
_IGNORED_NAMES = frozenset({'__pycache__', '.DS_Store'})
_EXECUTABLE_REL_PATHS = frozenset({'scripts/audit_plan.py', 'scripts/install_skill.py'})
_SELF_REL_PATH = 'scripts/install_skill.py'
_SELF_TEMPLATE_SHA256 = '80d263811825bb15ba5366c2a9d50b1d04610d82a354b32887d0de88d4c742aa'
_SELF_LINE_RE = re.compile(rb"^_SELF_TEMPLATE_SHA256 = '[0-9a-f]{64}'$", re.MULTILINE)
_EMBEDDED_DIGESTS: dict[str, str] = {
    'SKILL.md': 'aea0e6a7d3cbe6861771b0c669e33e42dfba77d88d862ef1f107271de1a9cbb3',
    'agents/openai.yaml': '8cd4c67221ba88374f86171a123ce19d0fdfdde63b4513dd0b9bf02d7f516a77',
    'references/workflow-audit-lenses.md': '29f50ec5e646681329b1a87e5db12106a35068c3881f4013c643c7481b6297f8',
    'scripts/audit_plan.py': '93daf2c1a04c916a0c3e7d426d6ba0b99d9bce0fedab240ee499abd96f74c850',
}


class InstallError(RuntimeError):
    """Raised when source/destination validation or skill verification fails."""

def _safe_path(raw_value: Path | str) -> Path:
    raw_path = Path(raw_value)
    if '..' in raw_path.parts:
        raise InstallError(f'Refusing parent traversal in path: {raw_value}')
    abs_path = Path(os.path.abspath(raw_path))
    for candidate in (*reversed(abs_path.parents), abs_path):
        if candidate.is_symlink():
            raise InstallError(f'Refusing symlink in path: {candidate}')
    return abs_path


def _expected_mode_for(rel_posix: str, data: bytes) -> int:
    return 0o755 if (rel_posix in _EXECUTABLE_REL_PATHS and data.startswith(b'#!')) else 0o644

def _self_template_digest(data: bytes) -> str | None:
    if not _SELF_LINE_RE.search(data):
        return None
    return hashlib.sha256(_SELF_LINE_RE.sub(b"_SELF_TEMPLATE_SHA256 = ''", data, count=1)).hexdigest()

def collect_source_files(source_dir: Path) -> dict[str, tuple[bytes, str, int]]:
    """Return {rel_posix: (bytes, sha256_hex, mode)} for all runtime skill files."""
    src = _safe_path(source_dir)
    if not src.exists() or not src.is_dir():
        raise InstallError(f'Source skill directory does not exist: {src}')
    collected: dict[str, tuple[bytes, str, int]] = {}
    for folder, dirnames, filenames in os.walk(src, followlinks=False):
        folder_path = Path(folder)
        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            child_dir = folder_path / dname
            if child_dir.is_symlink():
                raise InstallError(f'Refusing symlink directory in source: {child_dir}')
            if dname not in _IGNORED_NAMES:
                kept_dirs.append(dname)
        dirnames[:] = kept_dirs
        for fname in sorted(filenames):
            child_file = folder_path / fname
            if child_file.is_symlink():
                raise InstallError(f'Refusing symlink file in source: {child_file}')
            if not stat.S_ISREG(child_file.lstat().st_mode):
                raise InstallError(f'Refusing non-regular file in source: {child_file}')
            if fname in _IGNORED_NAMES or fname.endswith('.pyc'):
                continue
            rel_posix = child_file.relative_to(src).as_posix()
            if rel_posix.startswith('scripts/test-') and rel_posix.endswith('.py'):
                continue
            data = child_file.read_bytes()
            collected[rel_posix] = (data, hashlib.sha256(data).hexdigest(), _expected_mode_for(rel_posix, data))
    if 'SKILL.md' not in collected:
        raise InstallError(f'Source skill directory missing SKILL.md: {src}')
    return collected

def _verify_no_symlinks_in_tree(root: Path) -> None:
    if not os.path.lexists(root):
        return
    if root.is_symlink() or not root.is_dir():
        raise InstallError(f'Expected regular directory at destination: {root}')
    for folder, dirnames, filenames in os.walk(root, followlinks=False):
        folder_path = Path(folder)
        for name in (*dirnames, *filenames):
            if (folder_path / name).is_symlink():
                raise InstallError(f'Refusing symlink inside destination: {folder_path / name}')

def apply_install(project_root: Path, source_dir: Path) -> dict[str, object]:
    """Atomically stage and install runtime files into <project>/.agents/skills/audit-plan."""
    src, proj = _safe_path(source_dir), _safe_path(project_root)
    expected = collect_source_files(src)
    if not proj.exists() or not proj.is_dir():
        raise InstallError(f'Target project directory does not exist: {proj}')
    agents_dir, skills_dir = _safe_path(proj / '.agents'), _safe_path(proj / '.agents/skills')
    dest_dir = _safe_path(skills_dir / SKILL_NAME)
    if src == dest_dir:
        raise InstallError('Source and destination directories must differ for --apply')
    _verify_no_symlinks_in_tree(dest_dir)
    skills_dir.mkdir(parents=True, exist_ok=True)
    staging_root = Path(tempfile.mkdtemp(prefix=f'.{SKILL_NAME}-stage-', dir=str(agents_dir)))
    try:
        staged_bundle = staging_root / SKILL_NAME
        staged_bundle.mkdir(mode=0o755)
        for rel_posix, (data, _digest, mode) in sorted(expected.items()):
            out_file = staged_bundle / rel_posix
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_bytes(data)
            os.chmod(out_file, mode)
        if dest_dir.exists():
            backup_dir = staging_root / 'previous'
            os.replace(dest_dir, backup_dir)
            try:
                os.replace(staged_bundle, dest_dir)
            except Exception:
                if not dest_dir.exists() and backup_dir.exists():
                    os.replace(backup_dir, dest_dir)
                raise
        else:
            os.replace(staged_bundle, dest_dir)
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)
    return {'ok': True, 'status': 'installed', 'mode': 'apply', 'installed_files': len(expected)}


def check_install(project_root: Path, source_dir: Path) -> dict[str, object]:
    """Verify exact SHA-256, mode, and zero extra files in <project>/.agents/skills/audit-plan."""
    src, proj = _safe_path(source_dir), _safe_path(project_root)
    if not proj.exists() or not proj.is_dir():
        raise InstallError(f'Target project directory does not exist: {proj}')
    dest_dir = _safe_path(_safe_path(_safe_path(proj / '.agents') / 'skills') / SKILL_NAME)
    if not dest_dir.exists() or not dest_dir.is_dir():
        return {'ok': False, 'status': 'missing_destination', 'mode': 'check', 'reason': 'missing_destination', 'destination': str(dest_dir)}
    actual: dict[str, tuple[bytes, str, int]] = {}
    actual_dirs: set[str] = set()
    for folder, dirnames, filenames in os.walk(dest_dir, followlinks=False):
        folder_path = Path(folder)
        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            child_dir = folder_path / dname
            if child_dir.is_symlink():
                raise InstallError(f'Refusing symlink directory in destination: {child_dir}')
            if dname not in _IGNORED_NAMES:
                kept_dirs.append(dname)
                actual_dirs.add(child_dir.relative_to(dest_dir).as_posix())
        dirnames[:] = kept_dirs
        for fname in sorted(filenames):
            child_file = folder_path / fname
            if child_file.is_symlink():
                raise InstallError(f'Refusing symlink file in destination: {child_file}')
            st = child_file.lstat()
            if not stat.S_ISREG(st.st_mode):
                raise InstallError(f'Refusing non-regular file in destination: {child_file}')
            if fname not in _IGNORED_NAMES:
                data = child_file.read_bytes()
                actual[child_file.relative_to(dest_dir).as_posix()] = (data, hashlib.sha256(data).hexdigest(), st.st_mode & 0o777)
    if src != dest_dir:
        expected_meta = {rel: (digest, mode) for rel, (_d, digest, mode) in collect_source_files(src).items()}
    else:
        expected_meta = {rel: (sha, 0o755 if rel in _EXECUTABLE_REL_PATHS else 0o644) for rel, sha in _EMBEDDED_DIGESTS.items()}
        self_entry = actual.get(_SELF_REL_PATH)
        ok_self = self_entry is not None and self_entry[0].startswith(b'#!') and _self_template_digest(self_entry[0]) == _SELF_TEMPLATE_SHA256
        expected_meta[_SELF_REL_PATH] = (self_entry[1], 0o755) if ok_self and self_entry is not None else ('0' * 64, 0o755)
    expected_dirs = {p.as_posix() for rel in expected_meta for p in Path(rel).parents if p.as_posix() != '.'}
    missing = sorted(set(expected_meta) - set(actual))
    extra = sorted(set(actual) - set(expected_meta)) + [f'{d}/' for d in sorted(actual_dirs - expected_dirs)]
    mismatched = sorted(rel for rel in (set(expected_meta) & set(actual)) if expected_meta[rel] != (actual[rel][1], actual[rel][2]))
    if missing or extra or mismatched:
        return {'ok': False, 'status': 'drift', 'mode': 'check', 'missing': missing, 'extra': extra, 'mismatched': mismatched}
    return {'ok': True, 'status': 'verified', 'mode': 'check', 'verified_files': len(expected_meta)}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog='install_skill.py', description='Install or verify .agents/skills/audit-plan in a target project.')
    parser.add_argument('--project', required=True, type=Path, help='Target repository root path')
    mode_group = parser.add_mutually_exclusive_group(required=True)
    mode_group.add_argument('--apply', action='store_true', help='Stage and atomically install skill files')
    mode_group.add_argument('--check', action='store_true', help='Verify installed skill files match source')
    parser.add_argument('--source', '--source-dir', dest='source', type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument('--json', action='store_true', help='Emit structured JSON output')
    return parser

def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.apply:
            print(json.dumps(apply_install(args.project, args.source)))
            return 0
        result = check_install(args.project, args.source)
        print(json.dumps(result))
        return 0 if bool(result.get('ok')) else 1
    except InstallError as exc:
        print(json.dumps({'ok': False, 'status': 'error', 'error': str(exc)}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
