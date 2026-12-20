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


@unittest.skipUnless(os.environ.get('DISPLAY'), 'Requires an X11 display')
class WindowTests(unittest.TestCase):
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
