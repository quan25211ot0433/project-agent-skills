#!/usr/bin/env python3
"""Deterministic atomic installer and SHA-256 verifier for .agents/skills/ship-and-clean."""
from __future__ import annotations
import argparse, hashlib, json, os, re, shutil, stat, tempfile
from collections.abc import Sequence
from pathlib import Path

SKILL_NAME = 'ship-and-clean'
_IGNORED_NAMES = frozenset({'__pycache__', '.DS_Store'})
_EXECUTABLE_REL_PATHS = frozenset({'scripts/install_skill.py'})
_SELF_REL_PATH = 'scripts/install_skill.py'
_SELF_TEMPLATE_SHA256 = 'aeb2fa9587a80cae42013e0bad9ee8924e9b3921c8fb037932ba0aae7d09e37f'
_SELF_LINE_RE = re.compile(rb"^_SELF_TEMPLATE_SHA256 = '[0-9a-f]{64}'$", re.MULTILINE)
_EMBEDDED_DIGESTS: dict[str, str] = {
    'SKILL.md': '05ee1b5381590d869cd51bc436fc6302ad4fe7a2caf5fa99ec4b918f76ce5fab',
    'agents/openai.yaml': 'cf7e83075177ab4509a77c5713742941c1dfe1e01af50b3b31571f7ffece4fd7',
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
            st = child_file.lstat()
            if not stat.S_ISREG(st.st_mode):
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
            child = folder_path / name
            if child.is_symlink():
                raise InstallError(f'Refusing symlink inside destination: {child}')


def apply_install(project_root: Path, source_dir: Path) -> dict[str, object]:
    """Atomically stage and install runtime files into <project>/.agents/skills/ship-and-clean."""
    src = _safe_path(source_dir)
    expected = collect_source_files(src)
    proj = _safe_path(project_root)
    if not proj.exists() or not proj.is_dir():
        raise InstallError(f'Target project directory does not exist: {proj}')
    agents_dir = _safe_path(proj / '.agents')
    skills_dir = _safe_path(agents_dir / 'skills')
    dest_dir = _safe_path(skills_dir / SKILL_NAME)
    if src == dest_dir:
        raise InstallError('Source and destination directories must differ for --apply')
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
    return {'ok': True, 'status': 'installed', 'mode': 'apply', 'installed_files': len(expected)}


def check_install(project_root: Path, source_dir: Path) -> dict[str, object]:
    """Verify exact SHA-256, mode, and zero extra files in <project>/.agents/skills/ship-and-clean."""
    src, proj = _safe_path(source_dir), _safe_path(project_root)
    if not proj.exists() or not proj.is_dir():
        raise InstallError(f'Target project directory does not exist: {proj}')
    agents_dir = _safe_path(proj / '.agents')
    skills_dir = _safe_path(agents_dir / 'skills')
    dest_dir = _safe_path(skills_dir / SKILL_NAME)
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
            if fname in _IGNORED_NAMES:
                continue
            data = child_file.read_bytes()
            actual[child_file.relative_to(dest_dir).as_posix()] = (data, hashlib.sha256(data).hexdigest(), st.st_mode & 0o777)

    if src != dest_dir:
        expected_meta = {rel: (digest, mode) for rel, (_d, digest, mode) in collect_source_files(src).items()}
    else:
        expected_meta = {rel: (sha, 0o755 if rel in _EXECUTABLE_REL_PATHS else 0o644) for rel, sha in _EMBEDDED_DIGESTS.items()}
        self_entry = actual.get(_SELF_REL_PATH)
        if self_entry is not None and self_entry[0].startswith(b'#!') and _self_template_digest(self_entry[0]) == _SELF_TEMPLATE_SHA256:
            expected_meta[_SELF_REL_PATH] = (self_entry[1], 0o755)
        else:
            expected_meta[_SELF_REL_PATH] = ('0' * 64, 0o755)

    expected_dirs = {p.as_posix() for rel in expected_meta for p in Path(rel).parents if p.as_posix() != '.'}
    missing = sorted(set(expected_meta) - set(actual))
    extra = sorted(set(actual) - set(expected_meta)) + [f'{d}/' for d in sorted(actual_dirs - expected_dirs)]
    mismatched = sorted(rel for rel in (set(expected_meta) & set(actual)) if expected_meta[rel] != (actual[rel][1], actual[rel][2]))
    if missing or extra or mismatched:
        return {'ok': False, 'status': 'drift', 'mode': 'check', 'missing': missing, 'extra': extra, 'mismatched': mismatched}
    return {'ok': True, 'status': 'verified', 'mode': 'check', 'verified_files': len(expected_meta)}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog='install_skill.py', description='Install or verify .agents/skills/ship-and-clean in a target project.')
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
