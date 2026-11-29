#!/usr/bin/env python3
"""Deterministic atomic installer and SHA-256 verifier for .agents/skills/plans-linear-sync."""
import argparse
from collections.abc import Sequence
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile

SKILL_NAME = 'plans-linear-sync'
_IGNORED_NAMES = frozenset({'__pycache__', '.DS_Store'})
_EXECUTABLE_REL_PATHS = frozenset({
    'scripts/sync_plans_linear.py',
    'scripts/install_skill.py',
})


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
    if rel_posix in _EXECUTABLE_REL_PATHS and data.startswith(b'#!'):
        return 0o755
    return 0o644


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
            if dname in _IGNORED_NAMES:
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            child_file = folder_path / fname
            if child_file.is_symlink():
                raise InstallError(f'Refusing symlink file in source: {child_file}')
            st = child_file.lstat()
            if not stat.S_ISREG(st.st_mode):
                raise InstallError(f'Refusing non-regular file in source: {child_file}')
            if fname in _IGNORED_NAMES or fname.endswith('.pyc'):
                continue
            rel_posix = child_file.relative_to(src).as_posix()
            if rel_posix.startswith('scripts/test-') and rel_posix.endswith('.py'):
                continue
            data = child_file.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            mode = _expected_mode_for(rel_posix, data)
            collected[rel_posix] = (data, digest, mode)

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
            child = folder_path / name
            if child.is_symlink():
                raise InstallError(f'Refusing symlink inside destination: {child}')


def apply_install(project_root: Path, source_dir: Path) -> dict[str, object]:
    """Atomically stage and install runtime files into <project>/.agents/skills/plans-linear-sync."""
    expected = collect_source_files(source_dir)
    proj = _safe_path(project_root)
    if not proj.exists() or not proj.is_dir():
        raise InstallError(f'Target project directory does not exist: {proj}')

    agents_dir = _safe_path(proj / '.agents')
    skills_dir = _safe_path(agents_dir / 'skills')
    dest_dir = _safe_path(skills_dir / SKILL_NAME)
    _verify_no_symlinks_in_tree(dest_dir)

    agents_dir.mkdir(parents=True, exist_ok=True)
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

    return {'ok': True, 'mode': 'apply', 'installed_files': len(expected)}


def check_install(project_root: Path, source_dir: Path) -> tuple[bool, dict[str, object]]:
    """Verify exact SHA-256, mode, and zero extra files in <project>/.agents/skills/plans-linear-sync."""
    expected = collect_source_files(source_dir)
    proj = _safe_path(project_root)
    if not proj.exists() or not proj.is_dir():
        raise InstallError(f'Target project directory does not exist: {proj}')

    agents_dir = _safe_path(proj / '.agents')
    skills_dir = _safe_path(agents_dir / 'skills')
    dest_dir = _safe_path(skills_dir / SKILL_NAME)

    if not dest_dir.exists() or not dest_dir.is_dir():
        return False, {
            'ok': False,
            'mode': 'check',
            'reason': 'missing_destination',
            'destination': str(dest_dir),
        }

    actual: dict[str, tuple[str, int]] = {}
    actual_dirs: set[str] = set()
    for folder, dirnames, filenames in os.walk(dest_dir, followlinks=False):
        folder_path = Path(folder)
        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            child_dir = folder_path / dname
            if child_dir.is_symlink():
                raise InstallError(f'Refusing symlink directory in destination: {child_dir}')
            if dname in _IGNORED_NAMES:
                continue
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
            if fname in _IGNORED_NAMES:
                continue
            rel_posix = child_file.relative_to(dest_dir).as_posix()
            digest = hashlib.sha256(child_file.read_bytes()).hexdigest()
            actual[rel_posix] = (digest, st.st_mode & 0o777)

    expected_meta = {rel: (digest, mode) for rel, (_data, digest, mode) in expected.items()}
    expected_dirs = {
        parent.as_posix()
        for rel in expected_meta
        for parent in Path(rel).parents
        if parent.as_posix() != '.'
    }

    missing = sorted(set(expected_meta) - set(actual))
    extra = sorted(set(actual) - set(expected_meta))
    extra_dirs = sorted(actual_dirs - expected_dirs)
    mismatched = sorted(
        rel for rel in (set(expected_meta) & set(actual)) if expected_meta[rel] != actual[rel]
    )

    if missing or extra or extra_dirs or mismatched:
        return False, {
            'ok': False,
            'mode': 'check',
            'missing': missing,
            'extra': extra + [f'{d}/' for d in extra_dirs],
            'mismatched': mismatched,
        }

    return True, {'ok': True, 'mode': 'check', 'verified_files': len(expected_meta)}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='install_skill.py',
        description='Install or verify .agents/skills/plans-linear-sync in a target project.',
    )
    parser.add_argument('--project', required=True, type=Path, help='Target repository root path')
    mode_group = parser.add_mutually_exclusive_group(required=True)
    mode_group.add_argument('--apply', action='store_true', help='Stage and atomically install skill files')
    mode_group.add_argument('--check', action='store_true', help='Verify installed skill files match source')
    parser.add_argument(
        '--source-dir',
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help='Source skill directory (defaults to skills/plans-linear-sync)',
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.apply:
            result = apply_install(args.project, args.source_dir)
            print(json.dumps(result))
            return 0
        ok, result = check_install(args.project, args.source_dir)
        print(json.dumps(result))
        return 0 if ok else 1
    except InstallError as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
