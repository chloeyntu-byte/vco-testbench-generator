"""Exercise the work-library contract with a DUT that has no known topology."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from vco_tbgen.request import to_spec
from vco_tbgen.schematic import create_tb, verify_connectivity
from vco_tbgen.spec import plan
from vco_tbgen.transaction import _target, cell_revision, replace_cell


def fixture(root):
    lib = root/'oa'/'physical-library'
    lib.mkdir(parents=True)
    (root/'cds.lib').write_text('DEFINE Demo ' + json.dumps(str(lib)) + '\n')
    return dict(schema='vco.tb-request.v1', workspace=str(root/'runs'), cds_lib=str(root/'cds.lib'),
                library_path=str(lib), dut=dict(lib='Demo', cell='Invented', view='schematic', symbol_view='symbol'),
                maestro=dict(lib='Demo', cell='Bench', view='maestro', test='OSC'),
                ports=[dict(name=pin, net=pin, direction='inputOutput', role=role) for pin, role in
                       [('railX', 'supply'), ('returnX', 'ground'), ('probeX', 'output_p'), ('probeY', 'output_n'),
                        ('biasX', 'bias'), ('taps<0>', 'register'), ('taps<1>', 'register')]],
                buses=['taps<0:1>'],
                supplies=[dict(name='CORE_SRC', positive='railX', negative='0', value='RAIL', domain='core')],
                controls=[dict(name='BIAS_SRC', positive='biasX', negative='0', value='BIAS', kind='voltage')],
                registers=[dict(name='Digital', width=2, members_lsb_first=['taps<1>', 'taps<0>'],
                                code_variable='CODE', vdd='railX', vss='0', implementation='veriloga')],
                variables=dict(RAIL=.9, BIAS=.42, CODE=2), temperature_c=35, models=[],
                analysis=dict(frequency_hz=8e9, harmonics=21, offsets_hz=[1e4, 1e5]))


class RequestTests(unittest.TestCase):
    def test_invented_ports_and_ascending_bus(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = fixture(root)
            spec = to_spec(data)
            self.assertEqual(plan(spec)['status'], 'ready')
            self.assertEqual(_target(spec), Path(data['library_path'])/'Bench'/'maestro')
            hb = spec['analyses'][0]['parameters']
            self.assertEqual((hb['p'], hb['n'], hb['maxharms']), ('/probeX', '/probeY', ['21']))
            self.assertEqual(spec['simulator_options']['temp'], '35')
            self.assertIn('VCO_HB_CORE_SRC_PDC_W', {row['name'] for row in spec['outputs']})
            body, wired = create_tb(spec, root)
            self.assertIn('"taps<0:1>" "taps<0>,taps<1>"', body)
            self.assertIn('"vco_decimal_register_w2" "symbol" "" "r"', body)
            self.assertIn(['Digital', 'bits<1:0>', 'taps<0>,taps<1>'], wired)
            self.assertNotIn('ddCreateLib', body)
            self.assertIn(['DUT', 'returnX', 'gnd!'], wired)
            (root/'connectivity.tsv').write_text(''.join('\t'.join(row) + '\n' for row in wired).replace(
                'taps<0>,taps<1>', 'taps<0:1>'))
            verify_connectivity(root, wired)

    def test_block_that_is_not_installed(self):
        with self.assertRaisesRegex(ValueError, "block 'pll' is not installed"):
            to_spec(dict(schema='vco.tb-request.v1', block='pll'))


    def test_cli_and_dut_protection(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = fixture(root)
            source = root/'request.json'
            source.write_text(json.dumps(data))
            result = subprocess.run([sys.executable, '-B', '-m', 'vco_tbgen', 'from-design-lab',
                                     str(source), '--level', 'L-c'], capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(result.stdout)['completeness'], 'L-c')
            data['maestro']['cell'] = data['dut']['cell']
            with self.assertRaisesRegex(ValueError, 'distinct TB cell'):
                to_spec(data)

    def test_replace_requires_current_revision_and_rolls_back(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = to_spec(fixture(root))
            cell = _target(spec).parent
            cell.mkdir()
            (cell/'old').write_text('preserve')
            revision = cell_revision(cell)
            attempt = root/'attempt'
            attempt.mkdir()
            with patch('vco_tbgen.native.execute') as execute:
                with self.assertRaisesRegex(FileExistsError, 'changed'):
                    with replace_cell(spec, {'replace_revision': 'stale'}, attempt):
                        self.fail('stale authorization accepted')
                execute.assert_not_called()
                with self.assertRaisesRegex(RuntimeError, 'injected'):
                    with replace_cell(spec, {'replace_revision': revision}, attempt):
                        cell.mkdir()
                        (cell/'partial').touch()
                        raise RuntimeError('injected')
            self.assertEqual((cell/'old').read_text(), 'preserve')
            self.assertTrue((attempt/'failed-cell'/'partial').is_file())


SDB = """<?xml version="1.0"?>
<setupdb version="6">maestro
	<history>History
		<historyentry>Interactive.0
			<psfdir>%s</psfdir>
			<simdir>$AXL_PROJECT_DIR/Demo/Bench/maestro/results/maestro/Interactive.0</simdir>
		</historyentry>
	</history>
</setupdb>
"""


class R17Tests(unittest.TestCase):
    def test_register_codes_are_maestro_globals(self):
        from vco_tbgen.maestro import test_setup
        with TemporaryDirectory() as tmp:
            spec = to_spec(fixture(Path(tmp)))
            body = test_setup(spec, Path(tmp))
            self.assertIn('maeSetVar("CODE" "2" ?session s)', body)
            self.assertIn('maeGetVar("CODE" ?session s)', body)
            self.assertNotIn('maeSetVar("CODE" "2" ?typeValue', body)
            self.assertIn('maeSetVar("RAIL" "0.9" ?typeValue', body)
            # The register instance reads the global variable.
            tb, _ = create_tb(spec, Path(tmp))
            self.assertIn('dbReplaceProp(i "DEC_CODE" "string" "CODE")', tb)

    def test_fom_is_positive(self):
        with TemporaryDirectory() as tmp:
            spec = to_spec(fixture(Path(tmp)))
            rows = {row['name']: row for row in spec['outputs']}
            fom = rows['VCO_HBNOISE_FOM_10000Hz_dB']
            self.assertTrue(fom['expression'].startswith('20*log10('), fom['expression'])
            self.assertIn(')-(10*log10(2)+20*log10(', fom['expression'])
            self.assertIn('-10*log10(1000*', fom['expression'])
            self.assertIn('positive', fom['description'])

    def test_no_source_without_dut_port(self):
        with TemporaryDirectory() as tmp:
            data = fixture(Path(tmp))
            data['ports'] = [port for port in data['ports'] if port['name'] != 'biasX']
            spec = to_spec(data)
            self.assertEqual(spec['controls'], [])
            self.assertNotIn('BIAS', spec['variables'])
            self.assertEqual(spec['source']['dropped_sources'], ['BIAS_SRC'])
            body, wired = create_tb(spec, Path(tmp))
            self.assertNotIn('BIAS_SRC', body)
            self.assertNotIn('biasX', {net for _, _, net in wired})
            # A DUT with the port keeps its source.
            (Path(tmp)/'b').mkdir()
            self.assertEqual(to_spec(fixture(Path(tmp)/'b'))['controls'][0]['name'], 'BIAS_SRC')

    def test_replace_keeps_maestro_history(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = to_spec(fixture(root))
            cell = _target(spec).parent
            results = root/'home'/'simulation'/'Demo'/'Bench'/'maestro'/'results'/'maestro'
            (results/'Interactive.0').mkdir(parents=True)
            (results/'Interactive.0'/'psf').write_text('old run')
            (cell/'maestro').mkdir(parents=True)
            (cell/'maestro'/'maestro.sdb').write_text(SDB % (results/'Interactive.0'))
            revision = cell_revision(cell)
            attempt = root/'attempt'
            attempt.mkdir()
            with patch('vco_tbgen.native.execute'):
                with self.assertRaisesRegex(RuntimeError, 'injected'):
                    with replace_cell(spec, {'replace_revision': revision}, attempt):
                        self.assertFalse(results.exists())
                        raise RuntimeError('injected')
                # Failure restores the results folder.
                self.assertEqual((results/'Interactive.0'/'psf').read_text(), 'old run')
                attempt = root/'attempt2'
                attempt.mkdir()
                with replace_cell(spec, {'replace_revision': revision}, attempt) as backup:
                    (results/'Interactive.0').mkdir(parents=True)  # the new setup's first run
            self.assertTrue(Path(backup, 'maestro', 'maestro.sdb').is_file())
            moves = json.loads((attempt/'history-backups.json').read_text())
            self.assertEqual(moves[0]['from'], str(results))
            self.assertEqual(Path(moves[0]['to'], 'Interactive.0', 'psf').read_text(), 'old run')

    def test_second_launch_reaches_open_window(self):
        from vco_tbgen.ui import Inbox, forward, inbox_path
        with TemporaryDirectory(dir='/tmp') as tmp, patch('tempfile.gettempdir', return_value=tmp):
            path = inbox_path(':99')
            received = []
            self.assertFalse(forward(path, {'request': '/x.json'}, timeout=1))
            inbox = Inbox(path, received.append)
            self.addCleanup(inbox.close)
            self.assertTrue(forward(path, {'request': '/x.json'}, timeout=2))
            self.assertEqual(received, [{'request': '/x.json'}])
            with self.assertRaises(OSError):
                Inbox(path, received.append)  # a live window keeps its socket
            inbox.close()
            import socket
            with socket.socket(socket.AF_UNIX) as dead:  # leftover socket file of a killed window
                dead.bind(str(path))
            self.assertTrue(path.exists())
            again = Inbox(path, received.append)
            self.addCleanup(again.close)


@unittest.skipUnless(os.environ.get('DISPLAY'), 'Requires an X11 display')
class WindowTests(unittest.TestCase):
    def test_reopen_keeps_edited_noise_settings(self):
        import tkinter as tk
        from vco_tbgen.ui import GeneratorWindow

        with TemporaryDirectory() as tmp:
            root_path = Path(tmp)
            request = fixture(root_path)
            path = root_path/'request.json'
            path.write_text(json.dumps(request))
            root = tk.Tk()
            self.addCleanup(root.destroy)
            app = GeneratorWindow(root, path)
            app.noise_start.set('10k')
            app.noise_scale.set('Linear')
            app.noise_points.set('51')
            app.harmonics.set('9')
            request['analysis']['harmonics'] = 25  # the new request changes this default
            request['variables']['CODE'] = 1
            request['ports'] = [port for port in request['ports'] if port['name'] != 'biasX']
            second = root_path/'second.json'
            second.write_text(json.dumps(request))
            app.receive({'request': str(second)})
            app.poll_inbox()
            self.assertEqual((app.noise_start.get(), app.noise_scale.get(), app.noise_points.get()), ('10k', 'Linear', '51'))
            self.assertEqual(app.harmonics.get(), '25')
            self.assertEqual(app.variables['CODE'].get(), '1')
            self.assertNotIn('BIAS', app.variables)
            self.assertNotIn(('controls', 0), app.source_values)
            self.assertIn('Kept edited HB / Noise settings: noise_start, noise_scale, noise_points', app.log.get('1.0', 'end'))


    def test_dut_views_are_preset_and_can_be_changed(self):
        import tkinter as tk
        from vco_tbgen.ui import VIEW_DEFAULT, GeneratorWindow

        with TemporaryDirectory() as tmp:
            request = fixture(Path(tmp))
            lib, top = request['dut']['lib'], request['dut']['cell']
            for cell, views in (('_PASSIVE', ('schematic', 'schematic_lvs', 'schematic_nport_sim', 'symbol')),
                                ('_IND', ('schematic', 'schematic_fit')), ('_GM', ('schematic', 'symbol'))):
                for view in views:
                    (Path(request['library_path'])/(top + cell)/view).mkdir(parents=True)
            request['cell_views'] = [dict(schema='vco.cell_view.v1', library=lib, cell=top + '_PASSIVE',
                                          view='schematic_nport_sim')]
            path = Path(tmp)/'request.json'
            path.write_text(json.dumps(request))
            root = tk.Tk()
            self.addCleanup(root.destroy)
            app = GeneratorWindow(root, path)
            self.assertEqual({c: v.get() for c, v in app.view_vars.items()},
                             {top + '_PASSIVE': 'schematic_nport_sim', top + '_IND': VIEW_DEFAULT})
            self.assertEqual(app._snapshot()['cell_views'][0]['view'], 'schematic_nport_sim')
            app.view_vars[top + '_PASSIVE'].set(VIEW_DEFAULT)
            self.assertNotIn('cell_views', app._snapshot())
            fit = Path(tmp)/'fit.json'
            fit.write_text(json.dumps(dict(schema='vco.cell_view.v1', library=lib, cell=top + '_IND', view='schematic_fit',
                                           variables=[dict(name='IND_ID', value=40, min=30, max=50, unit='um')])))
            with patch('vco_tbgen.ui.filedialog.askopenfilename', return_value=str(fit)):
                app._add_view()
            self.assertEqual(to_spec(app._snapshot())['variables']['IND_ID'], 40)

    def test_wrong_entry_is_named(self):
        import tkinter as tk
        from vco_tbgen.ui import GeneratorWindow

        with TemporaryDirectory() as tmp:
            path = Path(tmp)/'request.json'
            path.write_text(json.dumps(fixture(Path(tmp))))
            root = tk.Tk()
            self.addCleanup(root.destroy)
            app = GeneratorWindow(root, path)
            app.frequency.set('abc')
            app.generate()
            self.assertIn("Frequency guess (GHz): 'abc' is not a number", app.log.get('1.0', 'end'))
            root.geometry('800x500')                         # a low window: the button is still inside
            root.update()
            self.assertLess(app.generate_button.winfo_rooty() + app.generate_button.winfo_height(),
                            root.winfo_rooty() + root.winfo_height() + 1)
            app.receive({'request': None})
            app.poll_inbox()

    def test_one_click_uses_edited_settings(self):
        import tkinter as tk
        from vco_tbgen.ui import GeneratorWindow

        with TemporaryDirectory() as tmp:
            root_path = Path(tmp)
            request = fixture(root_path)
            request['controls'][0]['value'] = '0.42'
            del request['variables']['BIAS']
            path = root_path/'request.json'
            path.write_text(json.dumps(request))
            root = tk.Tk()
            self.addCleanup(root.destroy)
            app = GeneratorWindow(root, path)
            app.temperature.set('42')
            app.variables['CODE'].set('3')
            app.ports.selection_set('2')
            app._select_port()
            self.assertEqual(app.role.get(), 'output_p')
            app.role.set('output_n')
            app._change_role()
            app.ports.selection_set('3')
            app.role.set('output_p')
            app._change_role()
            app.source_values['controls', 0].set('0.5')
            with patch.object(app, '_generate') as generate, patch('vco_tbgen.ui.Thread') as thread:
                app.generate_button.invoke()
                self.assertIsNotNone(thread.call_args, app.log.get('1.0', 'end'))
                spec, frozen, revision = thread.call_args.kwargs['args']
                self.assertIs(thread.call_args.kwargs['target'], generate)
                self.assertEqual(spec['variables']['CODE'], 3)
                self.assertEqual(spec['simulator_options']['temp'], '42.0')
                self.assertEqual(spec['controls'][0]['value'], '0.5')
                self.assertEqual(spec['analyses'][0]['parameters']['p'], '/probeY')
                self.assertEqual(frozen['status'], 'ready')
                self.assertIsNone(revision)


SDB_TWO = """<?xml version="1.0"?>
<setupdb version="6">maestro
	<history>History
		<historyentry>Interactive.0<psfdir>%s</psfdir></historyentry>
		<historyentry>Interactive.1<psfdir>%s</psfdir></historyentry>
	</history>
</setupdb>
"""


class HistoryRootsTests(unittest.TestCase):
    """Old Maestro histories spread over two results roots (review repro)."""

    def setup_roots(self, root):
        spec = to_spec(fixture(root))
        cell = _target(spec).parent
        roots = [root/name/'Demo'/'Bench'/'maestro'/'results'/'maestro' for name in ('one', 'two')]
        for index, results in enumerate(roots):
            (results/'Interactive.0').mkdir(parents=True)
            (results/'Interactive.0'/'psf').write_text('run %d' % index)
        (cell/'maestro').mkdir(parents=True)
        (cell/'maestro'/'maestro.sdb').write_text(SDB_TWO % (roots[0]/'Interactive.0', roots[1]/'Interactive.1'))
        attempt = root/'attempt'
        attempt.mkdir()
        return spec, cell, roots, attempt

    def assert_untouched(self, cell, roots):
        self.assertTrue((cell/'maestro'/'maestro.sdb').is_file())
        for index, results in enumerate(roots):
            self.assertEqual((results/'Interactive.0'/'psf').read_text(), 'run %d' % index)
            self.assertEqual(list(results.parent.glob('maestro-replaced-*')), [])

    def test_lock_in_second_root_moves_nothing(self):
        with TemporaryDirectory() as tmp:
            spec, cell, roots, attempt = self.setup_roots(Path(tmp))
            (roots[1]/'.oa-lock').touch()
            revision = cell_revision(cell)
            body = []
            with patch('vco_tbgen.native.execute'):
                with self.assertRaisesRegex(RuntimeError, 'SETUP_OPEN_OR_LOCKED'):
                    with replace_cell(spec, {'replace_revision': revision}, attempt):
                        body.append('entered')
            self.assertEqual(body, [])
            self.assert_untouched(cell, roots)
            self.assertFalse((attempt/'history-backups.json').exists())

    def test_failed_second_move_restores_first(self):
        import pathlib
        with TemporaryDirectory() as tmp:
            spec, cell, roots, attempt = self.setup_roots(Path(tmp))
            revision = cell_revision(cell)
            rename = pathlib.Path.rename

            def failing(self, target):
                if self == roots[1]:
                    raise OSError('injected rename failure')
                return rename(self, target)

            with patch('vco_tbgen.native.execute'), patch.object(pathlib.Path, 'rename', failing):
                with self.assertRaisesRegex(OSError, 'injected rename failure'):
                    with replace_cell(spec, {'replace_revision': revision}, attempt):
                        self.fail('the body must not run')
            self.assert_untouched(cell, roots)
            # The journal recorded the one completed move that was undone.
            moves = json.loads((attempt/'history-backups.json').read_text())
            self.assertEqual([move['from'] for move in moves], [str(roots[0])])

    def test_failure_in_body_restores_every_root(self):
        with TemporaryDirectory() as tmp:
            spec, cell, roots, attempt = self.setup_roots(Path(tmp))
            revision = cell_revision(cell)
            with patch('vco_tbgen.native.execute'):
                with self.assertRaisesRegex(RuntimeError, 'injected'):
                    with replace_cell(spec, {'replace_revision': revision}, attempt):
                        self.assertFalse(any(results.exists() for results in roots))
                        raise RuntimeError('injected')
            self.assert_untouched(cell, roots)
            moves = json.loads((attempt/'history-backups.json').read_text())
            self.assertEqual(sorted(move['from'] for move in moves), sorted(map(str, roots)))

    def test_restore_reports_every_failure_and_continues(self):
        from vco_tbgen.transaction import restore_history
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'moved-a').mkdir()
            moves = [{'from': str(root/'a'), 'to': str(root/'moved-a')},
                     {'from': str(root/'b'), 'to': str(root/'missing-b')}]
            with self.assertRaisesRegex(RuntimeError, 'missing-b'):
                restore_history(moves)
            self.assertTrue((root/'a').is_dir())


class CodeGlobalsTests(unittest.TestCase):
    """Register codes are Maestro globals for every new TB (review repro)."""

    def standalone(self, tmp):
        spec = to_spec(fixture(Path(tmp)))
        spec.pop('source', None)  # a direct create_new spec, not a Studio request
        return spec

    def test_standalone_create_new_codes_are_globals(self):
        from vco_tbgen.maestro import global_variables, test_setup
        with TemporaryDirectory() as tmp:
            spec = self.standalone(tmp)
            self.assertEqual(spec['mode'], 'create_new')
            self.assertEqual(global_variables(spec), {'CODE': '2'})
            body = test_setup(spec, Path(tmp))
            self.assertIn('maeSetVar("CODE" "2" ?session s)', body)
            self.assertNotIn('maeSetVar("CODE" "2" ?typeValue', body)

    def test_code_sweep_acts_on_the_global_variable(self):
        from vco_tbgen.maestro import global_variables, test_setup
        import copy
        with TemporaryDirectory() as tmp:
            base = self.standalone(tmp)
            for scope in ('test', 'global', None):
                spec = copy.deepcopy(base)
                sweep = dict(variable='CODE', values=[0, 1, 3])
                if scope:
                    sweep['scope'] = scope
                spec['sweeps'] = [sweep, dict(variable='RAIL', values=[0.9, 1.0], scope='test')]
                self.assertEqual(global_variables(spec), {'CODE': '0 1 3'})
                body = test_setup(spec, Path(tmp))
                self.assertEqual(body.count('maeSetVar("CODE" '), 1, scope)
                self.assertIn('maeSetVar("CODE" "0 1 3" ?session s)', body)
                self.assertNotIn('"CODE" "0 1 3" ?typeValue', body)
                # Other sweeps keep their scope.
                self.assertIn('maeSetVar("RAIL" "0.9 1.0" ?typeValue', body)

    def test_added_test_inherits_codes(self):
        from vco_tbgen.maestro import global_variables
        with TemporaryDirectory() as tmp:
            spec = self.standalone(tmp)
            spec['mode'] = 'add_test_to_existing'
            self.assertEqual(global_variables(spec), {})
