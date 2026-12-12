#!/usr/bin/env python3
"""Atomic SHA-256 installer, updater, and offline verifier for global user skills."""
from __future__ import annotations
import argparse, hashlib, json, os, re, shutil, stat, subprocess, sys, tempfile
from pathlib import Path

ALL_SKILLS = ('min-delivery', 'next-step', 'ship-to-main', 'clean-worktree', 'plans-linear-sync', 'clean-prs', 'one-gate', 'ship-and-clean', 'audit-plan', 'auto-deliver-plan')
RECEIPT_NAME = '.project-agent-skills-global.json'
DISCOVERY_DIRS = ('.agents/skills', '.codex/skills', '.gemini/skills', '.gemini/config/skills', '.gemini/antigravity-cli/skills', '.agent/skills', '.claude/skills')
EXPECTED_ALIASES = {f'.gemini/config/skills/{n}': f'.codex/skills/{n}' for n in ALL_SKILLS}

class GlobalSkillsError(RuntimeError): pass

def require(condition: object, message: str) -> None:
    if not condition: raise GlobalSkillsError(message)

def safe_path(raw_value: Path | str) -> Path:
    raw, expanded = Path(raw_value), Path(raw_value).expanduser()
    require('..' not in raw.parts and '..' not in expanded.parts, f'Refusing parent traversal in path: {raw_value}')
    abs_path = Path(os.path.abspath(expanded))
    for candidate in (*reversed(abs_path.parents), abs_path):
        require(not candidate.is_symlink(), f'Refusing symlink in path: {candidate}')
    return abs_path

def decode_json(text: str) -> object:
    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        out: dict[str, object] = {}
        for k, v in pairs:
            require(k not in out, f'Duplicate JSON key: {k}'); out[k] = v
        return out
    return json.loads(text, object_pairs_hook=unique)

def resolve_home_dirs(raw_home: Path | str) -> tuple[Path, Path, Path, tuple[Path, ...]]:
    home = safe_path(raw_home)
    require(home.exists() and home.is_dir(), f'Home directory does not exist: {home}')
    parents = tuple(safe_path(home / rel) for rel in ('.codex', '.codex/skills', '.gemini', '.gemini/config', '.gemini/config/skills'))
    for d in parents:
        require(not os.path.lexists(d) or (d.is_dir() and not d.is_symlink()), f'Expected regular directory: {d}')
    return home, parents[1], parents[4], parents

def run_git(source: Path, *args: str) -> bytes:
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_SYSTEM=os.devnull, GIT_CONFIG_GLOBAL=os.devnull,
               GIT_OPTIONAL_LOCKS='0', GIT_TERMINAL_PROMPT='0', LC_ALL='C', GIT_CEILING_DIRECTORIES=str(source.parent))
    cmd = ['git', '--no-pager', '-c', f'core.hooksPath={os.devnull}', '-c', 'core.fsmonitor=false', '-c', 'submodule.recurse=false', *args]
    proc = subprocess.run(cmd, cwd=source, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    require(proc.returncode == 0, f'Git command failed in {source}: {" ".join(args)}')
    return proc.stdout

def read_source_payload(raw_source: Path | str, home: Path) -> tuple[Path, str, dict[str, dict[str, tuple[bytes, str]]]]:
    source = safe_path(raw_source)
    require(source.exists() and source.is_dir(), f'Source directory missing: {source}')
    require(source != home and not home.is_relative_to(source), 'Home must not reside inside source')
    require(not any(anc.as_posix().endswith('/' + loc) for anc in (source, *source.parents) for loc in DISCOVERY_DIRS), f'Refusing discovery source: {source}')
    require(run_git(source, 'rev-parse', '--show-toplevel').decode().strip() == str(source), 'Source must be a Git root')
    rev = run_git(source, 'rev-parse', '--verify', 'HEAD^{commit}').decode().strip()
    require(bool(re.fullmatch(r'[0-9a-f]{40}', rev)), 'Invalid source HEAD commit SHA')
    combined = run_git(source, 'ls-tree', '-r', '-z', 'HEAD') + run_git(source, 'ls-files', '--stage', '-z')
    require(not any(e.startswith(b'160000 ') for e in combined.split(b'\0')), 'Refusing embedded gitlink in source')
    require(not run_git(source, 'status', '--porcelain=v1', '--untracked-files=all'), 'Refusing dirty source checkout')
    require(not run_git(source, 'status', '--porcelain=v1', '--untracked-files=all', '--ignored=matching', '--', 'skills', 'project-skills-source.json'), 'Refusing ignored artifacts in source skills')
    m_entry = [e for e in run_git(source, 'ls-tree', '-z', 'HEAD', '--', 'project-skills-source.json').split(b'\0') if e]
    require(len(m_entry) == 1, 'Source missing committed project-skills-source.json')
    manifest = decode_json(run_git(source, 'cat-file', 'blob', m_entry[0].split(b'\t', 1)[0].decode().split()[2]).decode())
    require(isinstance(manifest, dict) and type(manifest.get('schema_version')) is int and manifest['schema_version'] == 1, 'Incompatible project-skills-source.json schema_version')
    bundles: dict[str, dict[str, tuple[bytes, str]]] = {name: {} for name in ALL_SKILLS}
    for item in filter(None, run_git(source, 'ls-tree', '-r', '-z', 'HEAD', '--', *(f'skills/{n}' for n in ALL_SKILLS)).split(b'\0')):
        hdr, raw_rel = item.split(b'\t', 1)
        fmode, kind, oid = hdr.decode().split()
        rel_str, parts = raw_rel.decode('utf-8'), raw_rel.decode('utf-8').split('/')
        require(kind == 'blob' and fmode in ('100644', '100755') and len(parts) > 2 and parts[0] == 'skills'
                and parts[1] in ALL_SKILLS and all(p not in ('', '.', '..') for p in parts), f'Invalid entry: {rel_str}')
        safe_path(source / rel_str)
        bundles[parts[1]]['/'.join(parts[2:])] = (run_git(source, 'cat-file', 'blob', oid), fmode)
    require(all('SKILL.md' in files for files in bundles.values()), 'Incomplete source skill bundle')
    return source, rev, bundles

def verify_installation(raw_home: Path | str, allow_subset: bool = False) -> dict[str, object]:
    _, codex_skills, gemini_skills, _ = resolve_home_dirs(raw_home)
    require(codex_skills.is_dir() and gemini_skills.is_dir(), 'Global skills not installed')
    receipt_path = codex_skills / RECEIPT_NAME
    require(os.path.lexists(receipt_path) and not receipt_path.is_symlink(), 'Missing global receipt')
    rst = receipt_path.lstat()
    require(stat.S_ISREG(rst.st_mode) and (rst.st_mode & 0o777) == 0o600, 'Global receipt must be a 0600 regular file')
    receipt = decode_json(receipt_path.read_text(encoding='utf-8'))
    req_keys = {'schema_version', 'mode', 'source_revision', 'source', 'skills', 'aliases', 'files'}
    require(isinstance(receipt, dict) and set(receipt) == req_keys and type(receipt['schema_version']) is int
            and receipt['schema_version'] == 1 and receipt['mode'] == 'global' and isinstance(receipt['source_revision'], str)
            and bool(re.fullmatch(r'[0-9a-f]{40}', receipt['source_revision'])) and isinstance(receipt['skills'], list) and bool(receipt['skills']), 'Invalid global receipt metadata')
    active = tuple(n for n in ALL_SKILLS if n in receipt['skills']) if allow_subset else ALL_SKILLS
    require(receipt['skills'] == list(active) and receipt['aliases'] == {f'.gemini/config/skills/{n}': f'.codex/skills/{n}' for n in active}, 'Invalid global receipt metadata')
    src, files_meta = receipt['source'], receipt['files']
    require(isinstance(src, dict) and set(src) == {'kind', 'location'} and src['kind'] == 'local'
            and isinstance(src['location'], str) and Path(src['location']).is_absolute()
            and '..' not in Path(src['location']).parts and isinstance(files_meta, dict) and bool(files_meta), 'Invalid receipt')
    expected: dict[str, dict[str, tuple[str, int]]] = {n: {} for n in active}
    for rel_key, desc in files_meta.items():
        parts = rel_key.split('/') if isinstance(rel_key, str) else []
        require(len(parts) > 3 and parts[:2] == ['.codex', 'skills'] and parts[2] in active
                and all(p not in ('', '.', '..') for p in parts) and isinstance(desc, dict) and set(desc) == {'sha256', 'mode'}
                and isinstance(desc['sha256'], str) and bool(re.fullmatch(r'[0-9a-f]{64}', desc['sha256']))
                and desc['mode'] in ('100644', '100755'), f'Invalid receipt file descriptor: {rel_key}')
        expected[parts[2]]['/'.join(parts[3:])] = (desc['sha256'], 0o755 if desc['mode'] == '100755' else 0o644)
    for name in active:
        sdir, alias = codex_skills / name, gemini_skills / name
        require('SKILL.md' in expected[name] and os.path.lexists(sdir) and not sdir.is_symlink() and sdir.is_dir(), f'Missing {sdir}')
        actual, actual_dirs = {}, set()
        for folder, dnames, fnames in os.walk(sdir, followlinks=False):
            fp = Path(folder)
            for dn in dnames:
                require(not (fp / dn).is_symlink() and (fp / dn).is_dir(), f'Invalid directory: {fp / dn}')
                actual_dirs.add((fp / dn).relative_to(sdir).as_posix())
            for fn in fnames:
                cf = fp / fn
                require(not cf.is_symlink() and stat.S_ISREG(cf.lstat().st_mode), f'Invalid file: {cf}')
                actual[cf.relative_to(sdir).as_posix()] = (hashlib.sha256(cf.read_bytes()).hexdigest(), cf.lstat().st_mode & 0o777)
        exp_dirs = {p.as_posix() for r in expected[name] for p in Path(r).parents if p.as_posix() != '.'}
        require(actual == expected[name] and actual_dirs == exp_dirs, f'Managed skill drift in {name}')
        require(os.path.lexists(alias) and alias.is_symlink() and alias.exists() and Path(os.readlink(alias)) in (sdir, sdir.resolve(strict=True)) and alias.resolve(strict=True) == sdir.resolve(strict=True), f'Invalid alias: {alias}')
    return receipt

def install_or_update(mode: str, raw_home: Path | str, raw_source: Path | str | None) -> dict[str, object]:
    home, codex_skills, gemini_skills, parents = resolve_home_dirs(raw_home)
    receipt_path, prev_rev = codex_skills / RECEIPT_NAME, None
    if mode == 'update':
        current = verify_installation(home, allow_subset=True)
        prev_rev = current['source_revision']
        conflicts = [str(p) for n in ALL_SKILLS if n not in current['skills'] for p in (codex_skills / n, gemini_skills / n) if os.path.lexists(p)]  # type: ignore[operator]
        require(not conflicts, f'Refusing pre-existing unmanaged targets: {", ".join(conflicts)}')
        source, rev, bundles = read_source_payload(raw_source or current['source']['location'], home)  # type: ignore[index]
    else:
        require(raw_source is not None, '--from is required for install')
        source, rev, bundles = read_source_payload(raw_source, home)
        if os.path.lexists(receipt_path):
            current = verify_installation(home)
            require(current['source_revision'] == rev, 'Existing global installation at different revision; use update')
            return {'mode': 'install', 'status': 'installed', 'changed': False, 'source_revision': rev, 'skills': len(ALL_SKILLS)}
        conflicts = [str(p) for n in ALL_SKILLS for p in (codex_skills / n, gemini_skills / n) if os.path.lexists(p)]
        require(not conflicts, f'Refusing pre-existing unmanaged targets: {", ".join(conflicts)}')
    created_dirs = [d for d in parents if not d.exists()]
    for d in created_dirs: d.mkdir()
    staging = Path(tempfile.mkdtemp(prefix='.staging-', dir=str(codex_skills)))
    staged_next, backups = staging / 'next', staging / 'backup'
    staged_next.mkdir(mode=0o700); backups.mkdir(mode=0o700)
    files_record, swapped, backed_up, temp_links = {}, [], [], []
    try:
        for name in ALL_SKILLS:
            (staged_next / name).mkdir(mode=0o755)
            for rel, (data, fmode) in sorted(bundles[name].items()):
                out = staged_next / name / rel
                out.parent.mkdir(parents=True, exist_ok=True); out.write_bytes(data)
                os.chmod(out, 0o755 if fmode == '100755' else 0o644)
                files_record[f'.codex/skills/{name}/{rel}'] = {'sha256': hashlib.sha256(data).hexdigest(), 'mode': fmode}
        staged_receipt = staged_next / RECEIPT_NAME
        staged_receipt.write_text(json.dumps({'schema_version': 1, 'mode': 'global', 'source_revision': rev, 'source': {'kind': 'local', 'location': str(source)}, 'skills': list(ALL_SKILLS), 'aliases': EXPECTED_ALIASES, 'files': files_record}, indent=2, sort_keys=True) + '\n')
        os.chmod(staged_receipt, 0o600)
        if os.path.lexists(receipt_path): shutil.copy2(receipt_path, backups / RECEIPT_NAME)
        for name in ALL_SKILLS:
            dest, tmp_link = codex_skills / name, gemini_skills / f'.staging-{name}-{os.getpid()}'
            if os.path.lexists(dest): os.replace(dest, backups / name); backed_up.append(name)
            os.replace(staged_next / name, dest); swapped.append(name)
            temp_links.append(tmp_link); tmp_link.symlink_to(dest.resolve(strict=True), target_is_directory=True)
            os.replace(tmp_link, gemini_skills / name)
        os.replace(staged_receipt, receipt_path)
        verify_installation(home)
    except Exception:
        for name in reversed(swapped):
            shutil.rmtree(codex_skills / name, ignore_errors=True)
            if name not in backed_up and os.path.lexists(gemini_skills / name): (gemini_skills / name).unlink()
        for name in reversed(backed_up):
            if (backups / name).exists(): os.replace(backups / name, codex_skills / name)
        if (backups / RECEIPT_NAME).exists(): os.replace(backups / RECEIPT_NAME, receipt_path)
        elif mode == 'install' and os.path.lexists(receipt_path): receipt_path.unlink()
        raise
    finally:
        for tl in temp_links:
            if os.path.lexists(tl): tl.unlink()
        shutil.rmtree(staging, ignore_errors=True)
        if mode == 'install' and not os.path.lexists(receipt_path):
            for d in reversed(created_dirs):
                if d.exists() and not any(d.iterdir()): d.rmdir()
    return {'mode': mode, 'status': 'installed', 'changed': prev_rev != rev, 'source_revision': rev, 'skills': len(ALL_SKILLS), 'files': len(files_record)}

def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog='global-skills.py', description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    for cmd in ('install', 'update', 'check'):
        sp = sub.add_parser(cmd); sp.add_argument('--home', type=Path, default=Path.home())
        if cmd != 'check': sp.add_argument('--from', dest='source', required=(cmd == 'install'), default=None, type=Path)
    args = p.parse_args(argv)
    try:
        res = verify_installation(args.home) if args.command == 'check' else install_or_update(args.command, args.home, getattr(args, 'source', None))
        out = {'mode': 'check', 'status': 'verified', 'source_revision': res['source_revision'], 'skills': len(ALL_SKILLS), 'files': len(res['files'])} if args.command == 'check' else res
        print(json.dumps(out, sort_keys=True)); return 0
    except (GlobalSkillsError, OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f'Refused: {exc}', file=sys.stderr); return 1

if __name__ == '__main__':
    raise SystemExit(main())
