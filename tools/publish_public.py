#!/usr/bin/env python3
"""Export the public tree of this repository.

    python3.11 tools/publish_public.py --out DIR [--ref HEAD] [--scan RELEASE_SCAN.py] [--compare CHECKOUT]
        [--commit-to CHECKOUT --message TEXT --author-name N --author-email E]

The export is the committed tree of --ref, copied as it is, without ``private/`` and without the paths listed under
``exclude`` and the files of the ``blocks`` in ``private/publish.json``. Nothing is patched; uncommitted edits are not exported. --scan runs a release
scan on the export (``python3 SCAN DIR [--allow DIR/.oss-allow]``); a finding fails the publish. --compare lists the
files that differ from another checkout. --commit-to replaces the content of another clean git checkout with the export
and commits there. Nothing is ever pushed.
"""
import argparse
import fnmatch
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = 'private/publish.json'


def _git(*args, cwd=ROOT, binary=False):
    out = subprocess.run(['git', *args], cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True).stdout
    return out if binary else out.decode('utf-8')


def tree(ref='HEAD'):
    """{path: git mode} of the committed tree."""
    rows = (line.partition('\t') for line in _git('ls-tree', '-r', '-z', ref).split('\0') if line)
    return {name: meta.split()[0] for meta, _, name in rows}


def block_files(name):
    """The files of one block other than the VCO (``vco_tbgen/blocks.py``): it can be left out as a whole."""
    return ['vco_tbgen/suite_%s.py' % name, 'vco_tbgen/resources/%s_*.va' % name, 'tests/test_%s.py' % name,
            'examples/%s-request.json' % name]


def excludes(ref='HEAD'):
    """``private/``, the manifest's list at ``ref`` and the files of its ``blocks``. A public checkout has no manifest and
    exports everything."""
    if MANIFEST not in tree(ref):
        return ['private/']
    data = json.loads(_git('show', ref + ':' + MANIFEST))
    return ['private/'] + [str(x) for x in data['exclude']] + [f for name in data.get('blocks', ()) for f in block_files(name)]


def excluded(name, patterns):
    return any(name.startswith(p) if p.endswith('/') else name == p or fnmatch.fnmatch(name, p) for p in patterns)


def export(out, ref='HEAD'):
    """Write the public files into the empty folder ``out``; returns their paths."""
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise SystemExit('output folder %s is not empty' % out)
    out.mkdir(parents=True, exist_ok=True)
    patterns = excludes(ref)
    files = {name: mode for name, mode in tree(ref).items() if not excluded(name, patterns)}
    for name, mode in files.items():
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        data = _git('show', ref + ':' + name, binary=True)
        if mode == '120000':
            os.symlink(data.decode('utf-8'), str(path))
        else:
            path.write_bytes(data)
            path.chmod(0o755 if mode == '100755' else 0o644)
    return sorted(files)


def files_of(folder):
    folder = Path(folder)
    return {p.relative_to(folder).as_posix() for p in folder.rglob('*') if (p.is_file() or p.is_symlink())
            and not {'.git', '__pycache__'} & set(p.relative_to(folder).parts)}


def compare(out, other):
    a, b = files_of(out), files_of(other)
    return {'only_export': sorted(a - b), 'only_other': sorted(b - a),
            'changed': sorted(f for f in a & b if (Path(out) / f).read_bytes() != (Path(other) / f).read_bytes())}


def commit_to(out, target, message, name, email):
    """Commit the export in ``target``; None when it already holds the same files."""
    target = Path(target)
    if not (target / '.git').exists():
        raise SystemExit('%s is not a git checkout' % target)
    if _git('status', '--porcelain', cwd=target).strip():
        raise SystemExit('%s has uncommitted changes' % target)
    for row in _git('ls-files', '-z', cwd=target).split('\0'):
        if row:
            (target / row).unlink()
    for row in sorted(files_of(out)):
        (target / row).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(Path(out) / row), str(target / row), follow_symlinks=False)
    _git('add', '-A', '.', cwd=target)
    if not _git('status', '--porcelain', cwd=target).strip():
        return None
    _git('-c', 'user.name=' + name, '-c', 'user.email=' + email, 'commit', '-q', '-m', message, cwd=target)
    return _git('rev-parse', 'HEAD', cwd=target).strip()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--out', required=True, help='new or empty folder')
    ap.add_argument('--ref', default='HEAD')
    ap.add_argument('--scan', help='release scan script')
    ap.add_argument('--compare', metavar='CHECKOUT')
    ap.add_argument('--commit-to', metavar='CHECKOUT')
    ap.add_argument('--message', default='Publish')
    ap.add_argument('--author-name')
    ap.add_argument('--author-email')
    a = ap.parse_args(argv)
    if a.commit_to and not (a.author_name and a.author_email):
        ap.error('--commit-to needs --author-name and --author-email')
    out = Path(a.out).resolve()
    report = {'ref': _git('rev-parse', a.ref).strip(), 'out': str(out), 'excluded': excludes(a.ref), 'files': len(export(out, a.ref))}
    status = 0
    if a.scan:
        command = [sys.executable, a.scan, str(out)]
        if (out / '.oss-allow').is_file():       # reviewed false positives, shipped with the tree
            command += ['--allow', str(out / '.oss-allow')]
        scan = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        report['scan'] = {'exit': scan.returncode, 'tail': scan.stdout.decode('utf-8', 'replace')[-2000:]}
        status = 1 if scan.returncode else 0
    if a.compare:
        report['compare'] = compare(out, a.compare)
    if a.commit_to and not status:
        report['commit'] = commit_to(out, a.commit_to, a.message, a.author_name, a.author_email)
    print(json.dumps(report, indent=2))
    return status


if __name__ == '__main__':
    sys.exit(main())
