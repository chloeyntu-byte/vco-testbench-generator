"""Site settings: neutral without a file, taken from the file when there is one."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from vco_tbgen import native, site, spectre
from vco_tbgen.mco import compat_policy

ROOT = Path(__file__).resolve().parents[1]
VARIABLES = ('TBGEN_SITE', 'TBGEN_VIRTUOSO', 'TBGEN_ENVIRONMENT_SCRIPT', 'TBGEN_RUN_ROOT', 'TBGEN_COMMAND_TEMPLATE', 'TBGEN_SPECTRE_WRAPPER')


class SiteTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        clean = patch.dict(os.environ)
        clean.start()
        self.addCleanup(clean.stop)
        for name in VARIABLES:
            os.environ.pop(name, None)
        os.environ['TBGEN_SITE'] = ''

    def use(self, **settings):
        path = self.work / 'site.json'
        path.write_text(json.dumps(dict(schema=site.SCHEMA, **settings)))
        os.environ['TBGEN_SITE'] = str(path)

    def child(self, name, runtime=None, locked=False):
        """child.sh text and command of a native call whose process is replaced."""
        def done(command, **kwargs):
            if kwargs.get('cwd'):
                (Path(kwargs['cwd']) / 'job.ok').write_text('OK')
                self.command = command
            return subprocess.CompletedProcess(command, 0)
        folder = self.work / name
        with patch('vco_tbgen.native.subprocess.run', done):
            native.execute('t', folder, '/path/to/cds.lib', 'LIB', runtime=dict(runtime or {}), locked=locked)
        return (folder / 'child.sh').read_text()

    def test_neutral_without_a_file(self):
        self.assertEqual(site.settings(), {})
        self.assertEqual(native.default_runtime(), dict(virtuoso='virtuoso', environment_script='', timeout_seconds=1800,
                                                        min_free_bytes=2147483648))
        self.assertEqual(native.DEFAULT_RUNTIME, native.default_runtime())
        self.assertEqual(site.run_root(), Path.home() / '.cache' / 'vco-tbgen')
        self.assertEqual(native.wrap_command(['bash', 'child.sh'], 'LIB'), ['bash', 'child.sh'])
        self.assertEqual(spectre.default_wrapper({}), [])
        self.assertEqual(site.child_environment({'A': '1'}), {'A': '1'})
        self.assertEqual(compat_policy(True)['gridded_noninteger_links'], [{'device_role': 'res'}])
        text = self.child('neutral')
        self.assertNotIn('source ', text)
        self.assertIn(' virtuoso -nograph', text)
        self.assertEqual(self.command, ['bash', str(self.work / 'neutral' / 'child.sh')])

    def test_file_settings(self):
        self.use(_note='text', virtuoso='/path/to/virtuoso', environment_script='/path/to/env.sh', timeout_seconds=60,
                 run_root='/path/to/runs', command_template=['lock', 'lib:{library}', '--', '{command}'],
                 spectre_command_prefix=[sys.executable, 'slot'], environment_defaults={'HOLDER': 'tbgen-{pid}'},
                 mco_compat_resistor_cells=['demo_res'])
        text = self.child('site')
        self.assertIn('\nsource /path/to/env.sh\n', text)
        self.assertIn(' 60 /path/to/virtuoso -nograph', text)
        self.assertEqual(self.command, ['lock', 'lib:LIB', '--', 'bash', str(self.work / 'site' / 'child.sh')])
        self.child('locked', locked=True)               # the transaction already holds the lock
        self.assertEqual(self.command[0], 'bash')
        self.assertIn('source /own.sh', self.child('request', runtime={'environment_script': '/own.sh'}))
        self.assertEqual(site.run_root(), Path('/path/to/runs'))
        self.assertEqual(spectre.default_wrapper({}), [sys.executable, 'slot'])
        self.assertEqual(spectre.default_wrapper({'source': {'lock_command': ['own']}}), ['own'])
        self.assertEqual(site.child_environment({})['HOLDER'], 'tbgen-%d' % os.getpid())
        self.assertIn({'master_cell': 'demo_res'}, compat_policy(True)['gridded_noninteger_links'])
        self.use(spectre_command_prefix=['no-such-program-tbgen'])
        self.assertEqual(spectre.default_wrapper({}), [])

    def test_environment_variables_win(self):
        self.use(virtuoso='/site/virtuoso', environment_script='/site/env.sh', run_root='/site/runs', command_template=['lock', '{command}'])
        os.environ.update(TBGEN_VIRTUOSO='/env/virtuoso', TBGEN_ENVIRONMENT_SCRIPT='', TBGEN_RUN_ROOT='/env/runs', TBGEN_COMMAND_TEMPLATE='')
        runtime = native.default_runtime()
        self.assertEqual((runtime['virtuoso'], runtime['environment_script']), ('/env/virtuoso', ''))
        self.assertEqual(site.run_root(), Path('/env/runs'))
        self.assertEqual(native.wrap_command(['job'], 'LIB'), ['job'])

    def test_wrong_files_are_refused(self):
        for settings in (dict(virtuozo='x'), dict(command_template='lock'), dict(timeout_seconds='60'), dict(environment_defaults=[])):
            self.use(**settings)
            with self.subTest(settings=settings), self.assertRaisesRegex(ValueError, 'site file'):
                site.settings()
        self.use(command_template=['lock'])
        with self.assertRaisesRegex(ValueError, 'command_template requires'):
            native.wrap_command(['job'], 'LIB')
        os.environ['TBGEN_SITE'] = str(self.work / 'missing.json')
        with self.assertRaisesRegex(ValueError, 'missing.json'):
            native.wrap_command(['job'], 'LIB')

    def test_launcher_python(self):
        fake = self.work / 'python'
        fake.write_text('#!/bin/sh\necho "fake $*"\n')
        fake.chmod(0o755)
        path = self.work / 'site.json'
        path.write_text(json.dumps(dict(schema=site.SCHEMA, python=str(fake)), indent=1))
        env = {k: v for k, v in os.environ.items() if k != 'TBGEN_PYTHON'}
        out = subprocess.run([str(ROOT / 'vco-tbgen'), 'plan', 'x'], env=dict(env, TBGEN_SITE=str(path)), stdout=subprocess.PIPE, check=True)
        self.assertEqual(out.stdout.decode().strip(), 'fake -B -m vco_tbgen plan x')


if __name__ == '__main__':
    unittest.main()
