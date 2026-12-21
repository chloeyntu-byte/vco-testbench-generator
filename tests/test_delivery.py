"""L-e delivery level: outputs, independent corners, plan sealing and run summary."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from vco_tbgen import from_design_lab, materialize, plan
from vco_tbgen.delivery import delivery_options, summarize, summary_csv
from vco_tbgen.effective import expected_conditions, verify_coverage
from vco_tbgen.maestro import test_setup as maestro_setup

ROOT = Path(__file__).resolve().parents[1]
OPTIONS = dict(lut={str(c): {'aux': 15 - c} for c in range(16)},
               frequency_hints_hz={'0': 8.2e9, '8': 9.49e9, '15': 11.8e9},
               temperatures_c=[-40, 27, 125], vdd_factors=[0.95, 1.0, 1.05])


def generated(root):
    ports = [{'name': name, 'direction': 'inputOutput'} for name in
             ['VDD', 'VDC', 'VSS', 'OUTP', 'OUTN'] + ['main_B%d' % i for i in range(4)] + ['aux_B%d' % i for i in range(4)]]
    files = dict(manifest={}, graph=dict(ports=ports, parameters=dict(vdd=0.75, vdc=0.5, frequency_guess_ghz=9.49)),
                 binding=dict(model_includes=[]),
                 registers=[dict(name='main', bits=4, pins_msb_first=['main_B%d' % i for i in (3, 2, 1, 0)], default=8),
                            dict(name='aux', bits=4, pins_msb_first=['aux_B%d' % i for i in (3, 2, 1, 0)], default=8)])
    for name, value in files.items():
        (root / f'{name}.json').write_text(json.dumps(value))
    return root


def request(root):
    return dict(generated_dir=str(generated(root)), dut=dict(lib='DUT', cell='VCO', view='schematic'),
                workspace=str(root), cds_lib=str(root / 'cds.lib'), library_path=str(root / 'OWNED'),
                maestro=dict(lib='OWNED', cell='TB', view='maestro', test='DELIVERY'))


def delivery_spec(root, options=OPTIONS):
    return from_design_lab(**request(root), completeness='L-e', delivery=options)


class DeliveryLevelTests(unittest.TestCase):
    def test_level_adds_outputs_and_independent_corners(self):
        with tempfile.TemporaryDirectory() as work:
            spec = delivery_spec(Path(work))
            self.assertEqual(spec['completeness'], 'L-e')
            self.assertEqual(['hb', 'hbnoise'], [a['kind'] for a in spec['analyses']])
            self.assertEqual(plan(spec)['status'], 'ready')
            names = {row['name'] for row in spec['required']['outputs']}
            for name in ('VCO_HB_F0_Hz', 'VCO_HB_PDC_TOTAL_W', 'VCO_HB_DIFF_VPP_V', 'VCO_HB_H2_RATIO',
                         'VCO_HB_H3_RATIO', 'VCO_HB_SE_H2_RATIO', 'VCO_HB_CM_H2_V', 'VCO_HB_P_DC_V',
                         'VCO_CODE_MAIN_CODE', 'VCO_CODE_AUX_CODE', 'VCO_HB_VDD_SRC_PDC_W'):
                self.assertIn(name, names)
            for offset in ('10000', '100000', '1000000', '10000000'):
                self.assertIn('VCO_HBNOISE_PN_' + offset + 'Hz_dBc_Hz', names)
                self.assertIn('VCO_HBNOISE_FOM_' + offset + 'Hz_dB', names)
            corners = {c['name']: c['variables'] for c in spec['corners']}
            self.assertEqual(len(corners), 16 + 3 + 3)
            self.assertEqual(corners['CODE_03'], {'MAIN_CODE': 3, 'AUX_CODE': 12, 'VCO_F_GUESS': corners['CODE_03']['VCO_F_GUESS']})
            self.assertAlmostEqual(float(corners['CODE_04']['VCO_F_GUESS']), 8.2e9 + (9.49e9 - 8.2e9) * 4 / 8)
            self.assertEqual(corners['PUSH_08']['VDD'], '0.7125 0.75 0.7875')
            self.assertEqual(corners['TEMP_15']['temperature'], '-40 27 125')
            self.assertEqual(corners['TEMP_15']['AUX_CODE'], 0)
            hb = spec['analyses'][0]['parameters']
            self.assertEqual(hb['fundfreqs'], ['VCO_F_GUESS'])
            self.assertEqual(spec['variables']['VCO_F_GUESS'], '9490000000')
            # 16 code points + 3 codes x 3 supplies + 3 codes x 3 temperatures, no cross product.
            self.assertEqual(len(expected_conditions(spec)), 16 + 9 + 9)

    def test_level_c_and_d_are_unchanged(self):
        with tempfile.TemporaryDirectory() as work:
            spec = from_design_lab(**request(Path(work)), completeness='L-c')
            self.assertEqual(spec['completeness'], 'L-c')
            self.assertNotIn('delivery', spec)
            self.assertEqual(spec['corners'], [])
            self.assertEqual(spec['analyses'][0]['parameters']['fundfreqs'], ['9.49G'])
            self.assertFalse(any(o['name'] == 'VCO_HB_PDC_TOTAL_W' for o in spec['outputs']))
            with self.assertRaisesRegex(ValueError, 'belong to L-e'):
                from_design_lab(**request(Path(work)), completeness='L-c', delivery={})
            spec['delivery'] = {}
            self.assertEqual(plan(spec)['status'], 'needs_input')

    def test_plan_is_sealed(self):
        with tempfile.TemporaryDirectory() as work:
            spec = delivery_spec(Path(work))
            spec['corners'][0]['variables']['MAIN_CODE'] = 5
            reasons = [o['reason'] for o in plan(spec)['operations'] if o['op'] == 'ask']
            self.assertTrue(any('delivery plan' in r for r in reasons), reasons)
            spec = delivery_spec(Path(work))
            spec['sweeps'] = [dict(variable='VDC', values=[0.4, 0.5])]
            self.assertEqual(plan(spec)['status'], 'needs_input')
            spec = delivery_spec(Path(work))
            spec['required']['outputs'] = [r for r in spec['required']['outputs'] if r['name'] != 'VCO_HB_H2_RATIO']
            self.assertEqual(plan(spec)['status'], 'needs_input')
            spec = delivery_spec(Path(work))
            with patch('vco_tbgen.completion._locked') as native:
                materialize(spec)
                self.assertEqual(native.call_args.args[0], 'materialize')

    def test_options_without_lut_or_hints(self):
        with tempfile.TemporaryDirectory() as work:
            spec = delivery_spec(Path(work), dict(codes=[0, 5, 15], push_codes=[5], temp_codes=[],
                                                  vdd_values=[0.7, 0.8], offsets_hz=[1e6]))
            self.assertEqual([c['name'] for c in spec['corners']], ['CODE_00', 'CODE_05', 'CODE_15', 'PUSH_05'])
            self.assertEqual(spec['corners'][0]['variables'], {'MAIN_CODE': 0})
            self.assertEqual(spec['analyses'][0]['parameters']['fundfreqs'], ['9.49G'])
            self.assertEqual(plan(spec)['status'], 'ready')
            with self.assertRaisesRegex(ValueError, 'integers'):
                delivery_spec(Path(work), dict(codes=[16]))
            with self.assertRaisesRegex(ValueError, 'two supply'):
                delivery_spec(Path(work), dict(vdd_values=[0.75]))

    def test_coverage_accepts_native_sub_corners_only_for_multi_valued_corners(self):
        with tempfile.TemporaryDirectory() as work:
            spec = delivery_spec(Path(work), dict(codes=[0, 1], push_codes=[1], temp_codes=[], vdd_values=[0.7, 0.8]))
            expected = expected_conditions(spec)
            base = dict(VDC=0.5, AUX_CODE=8, VCO_F_GUESS=None)
            def p(corner, **values):
                variables = dict(VDD=0.75, VDC=0.5, MAIN_CODE=values.pop('code'), AUX_CODE=8)
                variables.update(values)
                return dict(point_id=1, corner=corner, test='DELIVERY', variables=variables)
            points = [p('CODE_00', code=0), p('CODE_01', code=1), p('PUSH_01_0', code=1, VDD=0.7), p('PUSH_01_1', code=1, VDD=0.8)]
            coverage, issues = verify_coverage(points, expected, 'DELIVERY')
            self.assertEqual(issues, [])
            self.assertEqual(coverage['matched'], 4)
            for bad in (p('PUSH_01_2', code=1, VDD=0.8), p('PUSH_01_x', code=1, VDD=0.8), p('PUSH_01', code=1, VDD=0.8)):
                self.assertEqual(verify_coverage(points[:3] + [bad], expected, 'DELIVERY')[0]['matched'],
                                 4 if bad['corner'] == 'PUSH_01' else 3)
            self.assertTrue(verify_coverage([p('CODE_00_0', code=0)] + points[1:], expected, 'DELIVERY')[1])

    def test_native_emission_creates_corners_with_temperature(self):
        with tempfile.TemporaryDirectory() as work:
            spec = delivery_spec(Path(work))
            body = maestro_setup(spec, work)
            self.assertIn('maeSetCorner("CODE_00"', body)
            self.assertIn('maeSetVar("temperature" "-40 27 125" ?typeName "corner" ?typeValue list("TEMP_08")', body)
            self.assertIn('maeSetVar("VDD" "0.7125 0.75 0.7875" ?typeName "corner" ?typeValue list("PUSH_00")', body)
            self.assertIn('"fundfreqs" list("VCO_F_GUESS")', body)


def point(corner, main, f, p=4e-3, vdd=0.75, temp=None, state='completed', aux=None, legacy=False):
    variables = {'MAIN_CODE': main, 'VDD': vdd}
    if aux is not None:
        variables['AUX_CODE'] = aux
    if temp is not None:
        variables['temperature'] = temp
    outputs = {'VCO_HB_F0_Hz': f, 'VCO_HB_PDC_TOTAL_W': p, 'VCO_HB_DIFF_PEAK_V': 1.2, 'VCO_HB_DIFF_VPP_V': 2.4,
               'VCO_HB_H2_RATIO': 1e-3, 'VCO_HB_H3_RATIO': .05, 'VCO_HB_VDD_SRC_PDC_W': p,
               'VCO_HBNOISE_PN_1000000Hz_dBc_Hz': -115 - main * .1, 'VCO_HBNOISE_FOM_1000000Hz_dB': (-1 if legacy else 1) * (188 - main * .1)}
    return dict(corner=corner, variables=variables, completion=dict(state=state),
                outputs={k: dict(type='expr', value=v) for k, v in outputs.items()})


class DeliverySummaryTests(unittest.TestCase):
    def run_fixture(self):
        points = [point('CODE_%02d' % c, c, 8e9 + c * 0.2e9, aux=15 - c) for c in range(4)]
        # IC618 runs multi-valued corners as <corner>_<index> sub-corners.
        points += [point('PUSH_01_%d' % i, 1, f, vdd=v) for i, (v, f) in enumerate([(0.7, 8.19e9), (0.75, 8.2e9), (0.8, 8.21e9)])]
        points += [point('TEMP_01_%d' % i, 1, f, temp=t) for i, (t, f) in enumerate([(-40, 8.21e9), (27, 8.2e9), (125, 8.18e9)])]
        return dict(schema='vco-tbgen.run.v1', status='completed', history='Interactive.0', rdb='/x.rdb', points=points)

    def test_tables(self):
        spec = dict(delivery=dict(main_variable='MAIN_CODE', other_variables=['AUX_CODE'], vdd_variable='VDD',
                                  offsets_hz=[1e6], codes=[0, 1, 2, 3]))
        result = summarize(self.run_fixture(), spec)
        self.assertEqual(result['issues'], [])
        codes = result['codes']
        self.assertEqual([r['main'] for r in codes], [0, 1, 2, 3])
        self.assertEqual(codes[2]['AUX_CODE'], 13)
        self.assertIsNone(codes[0]['step_hz'])
        self.assertAlmostEqual(codes[3]['kvco_hz_per_lsb'], 0.2e9)
        self.assertTrue(result['summary']['monotonic'])
        self.assertEqual(result['summary']['direction'], 'increasing')
        self.assertAlmostEqual(result['summary']['pn_worst_1000000'], -115)
        self.assertAlmostEqual(codes[1]['fom_1000000'], 187.9)
        self.assertAlmostEqual(result['summary']['fom_worst_1000000'], 187.7)
        self.assertAlmostEqual(result['pushing'][0]['pushing_mhz_per_v'], 200, places=6)
        self.assertAlmostEqual(result['drift'][0]['drift_hz_per_c'], (8.18e9 - 8.21e9) / 165, delta=1e4)
        self.assertLess(result['drift'][0]['drift_ppm_per_c'], 0)
        # Results written before 1.2.2 hold the signed FoM; the summary still reports it positive.
        legacy = self.run_fixture()
        legacy['points'] = [point('CODE_%02d' % c, c, 8e9 + c * 0.2e9, aux=15 - c, legacy=True) for c in range(4)]
        self.assertAlmostEqual(summarize(legacy, spec)['codes'][1]['fom_1000000'], 187.9)
        text = summary_csv(result)
        self.assertTrue(text.startswith('corner,kind,state,main'))
        self.assertEqual(len(text.strip().splitlines()), 5)

    def test_non_monotonic_and_missing_temperature(self):
        run = self.run_fixture()
        run['points'][2]['outputs']['VCO_HB_F0_Hz']['value'] = 7.9e9
        for p in run['points']:
            p['variables'].pop('temperature', None)
        result = summarize(run)
        self.assertFalse(result['summary']['monotonic'])
        self.assertTrue(any('temperature drift' in issue for issue in result['issues']))

    def test_cli_round_trip(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / 'request.json').write_text(json.dumps(request(root)))
            (root / 'options.json').write_text(json.dumps(dict(codes=[0, 1], push_codes=[0], temp_codes=[0])))
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', TBGEN_PYTHON=sys.executable)
            out = subprocess.run([str(ROOT / 'vco-tbgen'), 'from-design-lab', str(root / 'request.json'), '--level', 'L-e',
                                  '--delivery', str(root / 'options.json'), '--output', str(root / 'spec.json')],
                                 stdout=subprocess.PIPE, env=env, check=True)
            spec = json.loads((root / 'spec.json').read_text())
            self.assertEqual(spec['completeness'], 'L-e')
            self.assertEqual(len(spec['corners']), 4)
            (root / 'run.json').write_text(json.dumps(self.run_fixture()))
            subprocess.run([str(ROOT / 'vco-tbgen'), 'delivery-summary', str(root / 'run.json'), '--spec', str(root / 'spec.json'),
                            '--csv', str(root / 'codes.csv'), '--output', str(root / 'summary.json')],
                           stdout=subprocess.PIPE, env=env, check=True)
            summary = json.loads((root / 'summary.json').read_text())
            self.assertEqual(summary['schema'], 'vco-tbgen.delivery-summary.v1')
            self.assertTrue((root / 'codes.csv').read_text().startswith('corner,'))


if __name__ == '__main__':
    unittest.main()
