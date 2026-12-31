"""Noise sweep, saved DC operating point and model group file of a testbench request."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_request import fixture

from vco_tbgen import model_groups, oscillator
from vco_tbgen.maestro import test_setup as setup_body
from vco_tbgen.request import to_spec
from vco_tbgen.spectre import analysis_statement

SWEEP = dict(start_hz=1e5, stop_hz=1e7, scale='log', points=1)
SDB = '''<?xml version="1.0"?>
<setupdb version="6">maestro<active>Active Setup
 <corners><corner enabled="1">C_HOT</corner></corners>
 <modelgroups>%s</modelgroups></active></setupdb>
'''
GROUP = '<modelgroup>%s<models><model>m0<modelfile>/example/top.txt</modelfile><modelsection>tt</modelsection></model></models></modelgroup>'


def request(root, sweep=SWEEP, **analysis):
    data = fixture(root)
    data['analysis'] = dict(frequency_hz=8e9, harmonics=9, noise_sweep=dict(sweep), **analysis)
    return data


def noise_of(spec):
    return next(a['parameters'] for a in spec['analyses'] if a['kind'] == 'hbnoise')


def noise_outputs(spec):
    return [o['name'] for o in spec['outputs'] if o['name'].startswith('VCO_HBNOISE_')]


class SweepTests(unittest.TestCase):
    def spec(self, **sweep):
        with TemporaryDirectory() as tmp:
            return to_spec(request(Path(tmp), dict(SWEEP, **sweep)))

    def test_default_sweep_reports_three_offsets(self):
        spec = self.spec()
        noise = noise_of(spec)
        self.assertEqual([noise[k] for k in ('start', 'stop', 'incrType', 'stepTypeLog', 'dec', 'useDiscrete')],
                         ['100000', '10000000', 'Logarithmic', 'Points Per Decade', '1', False])
        self.assertEqual(noise_outputs(spec), [
            'VCO_HBNOISE_%s_%dHz_%s' % (kind, offset, unit) for offset in (100000, 1000000, 10000000)
            for kind, unit in (('PN', 'dBc_Hz'), ('FOM', 'dB'))])
        self.assertEqual(oscillator.computed_offsets(noise), {1e5, 1e6, 1e7})
        self.assertIn(' start=100000 stop=10000000 dec=1 maxsideband=', analysis_statement(dict(kind='hbnoise', parameters=noise)))

    def test_linear_points_are_steps_plus_one_and_reports_are_computed(self):
        spec = self.spec(scale='linear', points=11)
        noise = noise_of(spec)
        self.assertEqual((noise['incrType'], noise['stepTypeLin'], noise['lin']), ('Linear', 'Number of Steps', '10'))
        # 1 MHz lies between two points of the sweep: computed as an extra point, not interpolated
        self.assertEqual((noise['useDiscrete'], noise['values']), (True, ['1000000']))
        self.assertIn(' lin=10 values=[1000000] ', analysis_statement(dict(kind='hbnoise', parameters=noise)))

    def test_only_covered_offsets_are_reported(self):
        self.assertEqual({n.split('_')[3] for n in noise_outputs(self.spec(start_hz=3e5, stop_hz=2e6))}, {'1000000Hz'})
        self.assertEqual({n.split('_')[3] for n in noise_outputs(self.spec(start_hz=1e3, stop_hz=2e4))}, {'1000Hz', '20000Hz'})

    def test_invalid_sweeps_are_refused(self):
        for bad in (dict(start_hz=0), dict(start_hz=1e7), dict(points=0), dict(points=1.5), dict(scale='dec'),
                    dict(scale='linear', points=1), dict(step=1)):
            with self.assertRaisesRegex(ValueError, '[Nn]oise.sweep'):
                self.spec(**bad)

    def test_offset_lists_keep_their_form(self):
        with TemporaryDirectory() as tmp:
            spec = to_spec(fixture(Path(tmp)))
            noise = noise_of(spec)
            self.assertEqual((noise['start'], noise['useDiscrete'], noise['values']), ('', True, ['10000.0', '100000.0']))
            self.assertEqual([a['kind'] for a in spec['analyses']], ['hb', 'hbnoise'])
            self.assertNotIn('model_group_file', spec)

    def test_mco_profile_adds_what_the_sweep_lacks(self):
        with TemporaryDirectory() as tmp:
            data = request(Path(tmp), dict(SWEEP, stop_hz=2e6))
            data['mco'] = {}
            spec = to_spec(data)
            noise = noise_of(spec)
            self.assertEqual((noise['stop'], noise['values']), ('2000000', ['10000000.0']))
            self.assertEqual({n.split('_')[3] for n in noise_outputs(spec) if '_FOM_' in n}, {'100000Hz', '1000000Hz', '10000000Hz'})

    def test_suite_takes_the_covered_offsets(self):
        with TemporaryDirectory() as tmp:
            spec = to_spec(dict(request(Path(tmp)), delivery=dict(vdd_variable='RAIL')), completeness='L-e')
            self.assertEqual(spec['delivery']['offsets_hz'], [1e5, 1e6, 1e7])


class OperatingPointTests(unittest.TestCase):
    def test_dc_runs_first_and_saves_the_operating_point(self):
        with TemporaryDirectory() as tmp:
            spec = to_spec(request(Path(tmp), dc_operating_point=True))
            self.assertEqual(spec['analyses'][-1], dict(kind='dc', parameters={'saveOppoint': True}))
            body = setup_body(spec, Path(tmp))
            order = body[body.index('"analysisOrder"'):][:60]
            self.assertLess(order.index('"dc"'), order.index('"hb"'))
            self.assertIn('"dc" ?enable t', body)
            self.assertIn('"saveOppoint"', body)
            self.assertEqual(analysis_statement(spec['analyses'][-1]), 'dc dc oppoint=rawfile annotate=status')


class SpectreNetlistTests(unittest.TestCase):
    def spec(self, root, **extra):
        (root/'circuit.scs').write_text('subckt VCO_TOP OUTN OUTP\nends VCO_TOP\n')
        spec = to_spec(request(root, dc_operating_point=True))
        spec.update(extra)
        return spec

    def test_dc_is_listed_before_hb(self):
        from vco_tbgen.spectre import _run_order
        rows = [dict(kind=k) for k in ('tran', 'hb', 'hbnoise', 'dc', 'ac')]
        self.assertEqual([a['kind'] for a in _run_order(rows)], ['tran', 'dc', 'hb', 'hbnoise', 'ac'])
        self.assertEqual([a['kind'] for a in _run_order(rows[::3])], ['tran', 'dc'])
        self.assertEqual(_run_order([dict(kind='dc', enabled=False), dict(kind='hb')]), [dict(kind='hb')])

    def test_model_group_file_without_models_is_warned_about(self):
        from vco_tbgen.spectre import _model_warnings
        view = dict(model_group_file='/x/groups.sdb')
        corners = [dict(name='nominal'), dict(name='C1', models=[dict(path='/m.scs')])]
        warning, = _model_warnings(view, corners)
        self.assertIn('corner nominal:', warning)
        self.assertIn('/x/groups.sdb', warning)
        self.assertEqual(_model_warnings(dict(view, models=[['/m.scs', 'tt']]), corners), [])
        self.assertEqual(_model_warnings({}, corners), [])


class ModelGroupTests(unittest.TestCase):
    def file(self, root, *groups):
        path = Path(root)/'groups.sdb'
        path.write_text(SDB % ''.join(GROUP % g for g in groups))
        return path

    def test_groups_are_merged_before_the_corners_of_the_request(self):
        with TemporaryDirectory() as tmp:
            data = request(Path(tmp))
            data['corners'] = [dict(name='C1', variables={'RAIL': .8})]
            data['model_group_file'] = str(self.file(tmp, 'G_TT', 'G_SS'))
            spec = to_spec(data)
            body = setup_body(spec, Path(tmp))
            load = body.index('maeLoadCorners(')
            self.assertIn('?operation "merge" ?session s', body[load:load + 300])
            self.assertLess(load, body.index('maeSetCorner("C1"'))
            self.assertIn('"G_TT" "G_SS"', body)
            self.assertIn('MODEL_GROUPS', body)

    def test_unusable_files_are_named(self):
        with TemporaryDirectory() as tmp:
            for text, message in ((None, 'not found'), ('no xml', 'cannot be read'), ('<a/>', 'Not a Maestro setup'),
                                  (SDB % '', 'No model group')):
                path = Path(tmp)/'x.sdb'
                if text is not None:
                    path.write_text(text)
                with self.assertRaisesRegex(ValueError, message):
                    model_groups.read(path)

    def test_default_comes_first_and_bare_names_are_beside_the_program(self):
        with TemporaryDirectory() as tmp:
            for name in ('a.sdb', model_groups.DEFAULT, 'z.sdb', 'note.txt'):
                (Path(tmp)/name).write_text('')
            self.assertEqual(model_groups.files(tmp), [model_groups.DEFAULT, 'a.sdb', 'z.sdb'])
        self.assertEqual(model_groups.resolve('a.sdb'), model_groups.FOLDER/'a.sdb')
        self.assertEqual(model_groups.resolve('/x/a.sdb'), Path('/x/a.sdb'))
        self.assertIsNone(model_groups.resolve(' '))


@unittest.skipUnless(os.environ.get('DISPLAY'), 'Requires an X11 display')
class WindowTests(unittest.TestCase):
    def window(self, root_path, data):
        import tkinter as tk
        from vco_tbgen.ui import GeneratorWindow
        path = root_path/'request.json'
        path.write_text(json.dumps(data))
        root = tk.Tk()
        self.addCleanup(root.destroy)
        return GeneratorWindow(root, path)

    def test_defaults_of_an_older_request(self):
        with TemporaryDirectory() as tmp, patch.object(model_groups, 'FOLDER', Path(tmp)/'empty'):
            app = self.window(Path(tmp), fixture(Path(tmp)))
            data = app._snapshot()
            self.assertEqual(data['analysis']['noise_sweep'], SWEEP)
            self.assertTrue(data['analysis']['dc_operating_point'])
            self.assertNotIn('model_group_file', data)
            self.assertIn('generated without model groups', app.group_note.get())
            self.assertIn('single noise offsets (10000, 100000 Hz)', app.log.get('1.0', 'end'))
            to_spec(data)

    def test_edited_sweep_and_chosen_file_reach_the_request(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/'mine.sdb'
            path.write_text(SDB % (GROUP % 'G_TT'))
            app = self.window(Path(tmp), fixture(Path(tmp)))
            app.noise_scale.set('Linear')
            self.assertEqual(app.noise_points.get(), '101')
            app.noise_start.set('200k')
            app.noise_stop.set('5M')
            app.noise_points.set('49')
            self.assertEqual(app.noise_note.get(), 'PN and FoM outputs at 1 MHz')
            app.save_dc.set(False)
            with patch('vco_tbgen.ui.filedialog.askopenfilename', return_value=str(path)):
                app.group_button.invoke()
            self.assertIn('1 model groups: G_TT', app.group_note.get())
            data = app._snapshot()
            self.assertEqual(data['analysis']['noise_sweep'], dict(start_hz=2e5, stop_hz=5e6, scale='linear', points=49))
            self.assertFalse(data['analysis']['dc_operating_point'])
            self.assertEqual(data['model_group_file'], str(path))

    def test_model_group_file_does_not_carry_over_to_another_request(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            named = root/'named.sdb'
            mine = root/'mine.sdb'
            for path in (named, mine):
                path.write_text(SDB % (GROUP % 'G_TT'))
            data = fixture(root)
            app = self.window(root, dict(data, model_group_file=str(named)))
            self.assertEqual(app.group_file.get(), str(named))
            plain = root/'plain.json'
            plain.write_text(json.dumps(data))
            app.load_request(plain)
            self.assertEqual(app.group_file.get(), model_groups.DEFAULT)
            # chosen by hand: stays when the same DUT is opened again, not for another one
            app.group_file.set(str(mine))
            app.load_request(plain, keep_edits=True)
            self.assertEqual(app.group_file.get(), str(mine))
            data['dut'] = dict(data['dut'], cell='OTHER')
            plain.write_text(json.dumps(data))
            app.load_request(plain, keep_edits=True)
            self.assertEqual(app.group_file.get(), model_groups.DEFAULT)

    def test_a_block_that_is_not_installed_is_named(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = self.window(root, fixture(root))
            path = root/'block.json'
            path.write_text(json.dumps(dict(schema=app.request['schema'], block='pll')))
            with self.assertRaisesRegex(ValueError, r"block 'pll' is not installed \(installed: "):
                app.load_request(path)


if __name__ == '__main__':
    unittest.main()
