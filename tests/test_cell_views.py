"""Cell view hand-off: config bindings, design variables, MCO rows; a request without it is unchanged."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from vco_tbgen import from_design_lab
from vco_tbgen.cell_views import load
from vco_tbgen.mco import bias_delta, design_variable_id, resolve_variables
from vco_tbgen.request import to_spec
from vco_tbgen.schematic import create_tb
from vco_tbgen.spec import validate

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_delivery import request as design_request  # noqa: E402
from test_mco import variables_doc  # noqa: E402
from test_request import fixture as work_request  # noqa: E402


def document(**changes):
    doc = dict(schema='vco.cell_view.v1', library='WORK', cell='IND_TANK', view='schematic_fit', variables=[
        dict(name='TANK_ID', parameter='inner_diameter', value=256.0, min=220.0, max=300.0, step=2.0, unit='um'),
        dict(name='TANK_W', parameter='width', value=10.0, min=6.0, max=14.0, unit='um'),
        dict(name='TANK_N', parameter='turns', value=2)])
    doc.update(changes)
    return doc


def data_block():
    return document(cell='IND_TAIL', view='schematic_nport', variables=[])


def build(root, views=None, mco=None, level='L-c'):
    return from_design_lab(**design_request(root), completeness=level, mco=mco, cell_views=views)


class LoadTests(unittest.TestCase):
    def test_errors(self):
        good = document()
        self.assertEqual(load(None), [])
        self.assertEqual(load(good)[0]['variables'][0]['step'], 2.0)
        for bad in (document(schema='x'), document(view='a b'), document(variables=[dict(name='1x', value=1)]),
                    document(variables=[dict(name='X', value='1')]), document(variables=[dict(name='X', value=1, min=0)]),
                    document(variables=[dict(name='X', value=5, min=0, max=2)]),
                    document(variables=[dict(name='X', value=1, min=0, max=2, step=0)])):
            with self.assertRaises(ValueError):
                load(bad)
        with self.assertRaises(ValueError):
            load([good, data_block(), good])


class SpecTests(unittest.TestCase):
    def test_absent_option_changes_nothing(self):
        with tempfile.TemporaryDirectory() as work:
            plain = from_design_lab(**design_request(Path(work)), completeness='L-c', mco=variables_doc())
            self.assertEqual(build(Path(work), None, variables_doc()), plain)
            self.assertNotIn('cell_views', plain)
            self.assertNotIn('hdbSetObjBindRule(h list(list("WORK"', create_tb(plain, work)[0])

    def test_config_binding_and_variables(self):
        with tempfile.TemporaryDirectory() as work:
            spec = build(Path(work), [document(), data_block()])
            self.assertEqual(validate(spec), [])
            self.assertEqual((spec['variables']['TANK_ID'], spec['variables']['TANK_N']), (256.0, 2))
            skill = create_tb(spec, work)[0]
            self.assertIn('hdbSetObjBindRule(h list(list("WORK" "IND_TANK" nil nil)) '
                          'list(\'hdbcBindingRule list(nil nil "schematic_fit")))', skill)
            self.assertIn('"IND_TAIL" nil nil)) list(\'hdbcBindingRule list(nil nil "schematic_nport")))', skill)
            broken = copy.deepcopy(spec)
            del broken['variables']['TANK_W']
            self.assertTrue(any('TANK_W' in e for e in validate(broken)))
            taken = document(variables=[dict(name='VDD', value=1.0)])
            with self.assertRaises(ValueError):
                build(Path(work), taken)

    def test_mco_rows(self):
        with tempfile.TemporaryDirectory() as work:
            doc = variables_doc()
            ideal = dict(kind='instance', id='tank.L', path='/Passive_TOP/L_TANK/LDA', master_library='analogLib',
                         master_cell='ind', param='l', value='1e-9', min='5e-10', max='2e-9', value_type='float',
                         cell_library='WORK', cell='IND_TANK')
            doc['variables'].append(ideal)
            spec = build(Path(work), document(), doc)
            rows, skipped = resolve_variables(spec)
            by_id = {r['source'].get('id'): r for r in rows}
            self.assertNotIn('tank.L', by_id)                        # the replaced schematic is not tuned
            self.assertIn('schematic_fit', [s for s in skipped if s['what'] == 'tank.L'][0]['reason'])
            self.assertIn('gm_wr.MN1', by_id)
            m = spec['maestro']
            row = by_id['TANK_ID']
            self.assertEqual(row['parameter_id'], design_variable_id(m['lib'], m['cell'], 'config', m['test'], 'TANK_ID'))
            self.assertEqual((row['config']['minimum'], row['config']['maximum'], row['config']['step']), ('220', '300', '2'))
            self.assertNotIn('TANK_N', by_id)                        # no range: a constant of the test
            self.assertIn('tank.L', {r['source'].get('id') for r in resolve_variables(build(Path(work), None, doc))[0]})

    def test_suite_is_refused(self):
        with tempfile.TemporaryDirectory() as work:
            with self.assertRaises(ValueError):
                build(Path(work), document(), None, 'suite')

    def test_work_request(self):
        with tempfile.TemporaryDirectory() as work:
            request = work_request(Path(work))
            plain = to_spec(copy.deepcopy(request), completeness='L-c')
            spec = to_spec(dict(request, cell_views=[document()]), completeness='L-c')
            self.assertEqual(spec['variables']['TANK_ID'], 256.0)
            self.assertEqual({k: v for k, v in spec.items() if k not in ('cell_views', 'variables')},
                             {k: v for k, v in plain.items() if k != 'variables'})

    def test_cli(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            for i, doc in enumerate((document(), data_block())):
                (root / ('v%d.json' % i)).write_text(json.dumps(doc))
            request = design_request(root)
            (root / 'request.json').write_text(json.dumps(request, default=str))
            done = subprocess.run([sys.executable, '-m', 'vco_tbgen', 'from-design-lab', str(root / 'request.json'),
                                   '--level', 'L-c', '--cell-view', str(root / 'v0.json'), '--cell-view', str(root / 'v1.json')],
                                  cwd=str(Path(__file__).resolve().parents[1]), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(done.returncode, 0, (done.stdout + done.stderr).decode()[-800:])
            self.assertIn('TANK_ID', done.stdout.decode())


class BiasRangeTests(unittest.TestCase):
    def test_window(self):
        self.assertEqual(bias_delta(dict(minimum=-0.06, maximum=0.02)), dict(minimum='-0.06', maximum='0.02', step='0.005'))
        for bad in ({}, dict(minimum=0.01, maximum=0.02), dict(minimum=-1, maximum=1, step=0), dict(minimum=0, maximum=1, x=1)):
            with self.assertRaises(ValueError):
                bias_delta(bad)

    def test_rows_follow_the_window(self):
        with tempfile.TemporaryDirectory() as work:
            for window in (None, dict(minimum=-0.06, maximum=0.02)):
                options = dict(variables=variables_doc())
                if window:
                    options['bias_delta'] = window
                spec = build(Path(work), None, options)
                name = spec['controls'][0]['value']
                spec['variables'][name] = 'MAIN_CODE*0.001+0.4'
                self.assertEqual(validate(spec), [])
                row = [r for r in resolve_variables(spec)[0] if r['source'].get('role') == 'bias.offset'][0]
                self.assertEqual((row['config']['minimum'], row['config']['maximum']),
                                 ('-0.06', '0.02') if window else ('-0.2', '0.2'))


if __name__ == '__main__':
    unittest.main()
