#!/usr/bin/env python3
"""Run the offline tests, one process per test file, in parallel.

    python3.11 tools/run_tests.py [-j N]

The shared tests run without a site file, so they check the neutral defaults on every machine. ``private/tests``, where
it exists, runs with the site file of this checkout.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def run(path):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    if path.parent == ROOT / 'tests':
        env['TBGEN_SITE'] = ''
    else:
        env.pop('TBGEN_SITE', None)
    done = subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', str(path.parent), '-p', path.name],
                          cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return path, done.returncode, done.stdout.decode('utf-8', 'replace')


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('-j', type=int, default=min(8, os.cpu_count() or 1))
    jobs = ap.parse_args().j
    files = [p for folder in ('tests', 'private/tests') for p in sorted((ROOT / folder).glob('test_*.py'))]
    failed = count = 0
    with ThreadPoolExecutor(jobs) as pool:
        for path, code, text in pool.map(run, files):
            ran = re.search(r'^Ran (\d+) tests?', text, re.M)
            count += int(ran[1]) if ran else 0
            print('%-50s %s' % (path.relative_to(ROOT), ' '.join(text.split('\n')[-4:]).strip()))
            if code or not ran:
                failed += 1
                print(text)
    print('%d files, %d tests, %d files failed' % (len(files), count, failed))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
