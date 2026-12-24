"""MCO profile: code corners, outputs, metric map, MCO 3.2.2 identities and both sidecars."""
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from vco_tbgen import from_design_lab, plan
from vco_tbgen.effective import expected_conditions
from vco_tbgen.maestro import test_setup as maestro_setup
from vco_tbgen.mco import (design_variable_id, master_parameter_id, semantic_fingerprint, fom_targets, install_mco, load_options, metrics, parameter_id,
                           physical_codes, resolve_variables, valid_instance_path, write_sidecars)
from vco_tbgen.request import to_spec
from vco_tbgen.spec import validate

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_delivery import request as design_request  # noqa: E402
from test_request import fixture as work_request  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SDB = '<setupdb version="6">maestro<active>Active Setup<tests/></active></setupdb>'


def variables_doc(**spec):
    limits = dict(f_lo_hz=8.0e9, f_hi_hz=10.0e9, p_max_w=6e-3, swing_min_v=0.8,
                  pn_targets_dbc_hz={'100000': None, '1000000': -112.0, '10000000': None},
                  fom_targets_db={'100000': 180.0, '1000000': None, '10000000': None})
    limits.update(spec)
    mos = dict(kind='instance', cell='TOP_GM', master_library='demo_pdk', master_cell='demo_nmos', param='wr',
               value='2e-06', min='1e-06', max='4e-06', step='1e-08', value_type='real', link_group='gm_wr')
    return dict(schema='ds.mco_variables.v1', generator=dict(tool='test'),
                design=dict(family='hegazi', variant='tail'),
                registers=[dict(name='main', bits=4, variable='MAIN_CODE', all_caps_on_code=0, all_caps_off_code=15,
                                center_code=8, lut={str(c): {'AUX_CODE': 15 - c} for c in range(16)}),
                           dict(name='aux', bits=4, variable='AUX_CODE', follows='main')],
                spec=limits,
                variables=[dict(mos, id='gm_wr.MN1', path='/Active_TOP/GM/MN1', instance='MN1'),
                           dict(mos, id='gm_wr.MN2', path='/Active_TOP/GM/MN2', instance='MN2'),
                           dict(kind='instance', id='cap', path='/Active_TOP/C0', master_library='demo_pdk',
                                master_cell='demo_mom', param='nv', value='10', min='6', max='21', step='2',
                                value_type='int'),
                           dict(kind='design_variable', id='VDC', name='VDC', value='0.5', min='0.3', max='0.9',
                                step='0.005')],
                skipped=[], warnings=[])


def lc(root, mco=None):
    return from_design_lab(**design_request(root), completeness='L-c', mco=mco or variables_doc())


class IdentityTests(unittest.TestCase):
    def test_parameter_ids_follow_mco_322(self):
        # Vectors: MCO 3.2.2 hierarchy._identifier, and the native MCO probe-hierarchy catalog row of
        # /DUT/Active_TOP/GM/MN1 wr in a materialized L-c TB (library MCOTB_LC1).
        self.assertEqual(parameter_id('VCO_TB', 'tb_vco', 'schematic', '/I0/M1', 'w'), '69dc19933d1068b5095c')
        self.assertEqual(parameter_id('MCOTB_LC1', 'VCO_TB', 'config', '/DUT/Active_TOP/GM/MN1', 'wr'),
                         '1a1dae920569642b1a1b')
        self.assertEqual(design_variable_id('L', 'TB', 'config', 'T', 'VDC'), 'design_variable:L:TB:config:T:VDC')

    def test_instance_path_grammar(self):
        self.assertTrue(valid_instance_path('/DUT/Active_TOP/CT_MAIN/IB0<3>/CP'))
        for bad in ('DUT/X', '/DUT/', '/DUT/I<0:3>', '/DUT//X', '/'):
            self.assertFalse(valid_instance_path(bad), bad)


class CodeTests(unittest.TestCase):
    def test_physical_codes(self):
        self.assertEqual(physical_codes(4), {'MCO_FMIN': 0, 'MCO_FMID': 8, 'MCO_FMAX': 15})
        self.assertEqual(physical_codes(5), {'MCO_FMIN': 0, 'MCO_FMID': 16, 'MCO_FMAX': 31})
        self.assertEqual(physical_codes(4, options=dict(center_code=7))['MCO_FMID'], 7)
        with self.assertRaises(ValueError):
            physical_codes(4, options=dict(fmax_code=16))

    def test_inverted_register_follows_capacitor_connection(self):
        with tempfile.TemporaryDirectory() as work:
            base = from_design_lab(**design_request(Path(work)), completeness='L-c')
            for reg in base['registers']:
                reg['invert'] = 1
            spec = install_mco(base, variables_doc())
            corners = {c['name']: c['variables'] for c in spec['corners']}
            # TB code = physical ^ 15: all-on 0 -> 15, centre 8 -> 7, all-off 15 -> 0.
            self.assertEqual([corners[r]['MAIN_CODE'] for r in ('MCO_FMIN', 'MCO_FMID', 'MCO_FMAX')], [15, 7, 0])
            # DS LUT: physical main 0 -> physical aux 15 -> TB aux 0.
            self.assertEqual(corners['MCO_FMIN']['AUX_CODE'], 0)
            self.assertEqual(corners['MCO_FMAX']['AUX_CODE'], 15)
            self.assertEqual(validate(spec), [])


class LevelCTests(unittest.TestCase):
    def test_corners_outputs_and_offsets(self):
        with tempfile.TemporaryDirectory() as work:
            spec = lc(Path(work))
            self.assertEqual(plan(spec)['status'], 'ready')
            corners = {c['name']: c['variables'] for c in spec['corners']}
            self.assertEqual(corners['MCO_FMIN'], {'MAIN_CODE': 0, 'AUX_CODE': 15, 'VCO_F_GUESS': '8000000000'})
            self.assertEqual(corners['MCO_FMID'], {'MAIN_CODE': 8, 'AUX_CODE': 7, 'VCO_F_GUESS': '9000000000'})
            self.assertEqual(corners['MCO_FMAX']['MAIN_CODE'], 15)
            hb = spec['analyses'][0]['parameters']
            self.assertEqual(hb['fundfreqs'], ['VCO_F_GUESS'])
            self.assertEqual(spec['variables']['VCO_F_GUESS'], '9490000000')
            noise = spec['analyses'][1]['parameters']
            self.assertEqual([float(v) for v in noise['values']], [1e4, 1e5, 1e6, 1e7])
            names = {o['name'] for o in spec['outputs']}
            required = {o['name'] for o in spec['required']['outputs']}
            for name in ('VCO_HB_F0_Hz', 'VCO_HB_PDC_TOTAL_W', 'VCO_HB_DIFF_VPP_V', 'VCO_HBNOISE_FOM_100000Hz_dB',
                         'VCO_HBNOISE_FOM_1000000Hz_dB', 'VCO_HBNOISE_FOM_10000000Hz_dB', 'VCO_HBNOISE_PN_10000Hz_dBc_Hz'):
                self.assertIn(name, names)
                self.assertIn(name, required)
            # Nominal stays enabled beside the three corners.
            self.assertTrue(spec['mco']['keep_nominal'])
            self.assertEqual([r['corner'] for r in expected_conditions(spec)], ['nominal', 'MCO_FMIN', 'MCO_FMID', 'MCO_FMAX'])
            script = maestro_setup(spec)
            self.assertIn('list("MCO_FMIN" "MCO_FMID" "MCO_FMAX" "_default")', script)

    def test_without_variables_still_builds_corners(self):
        with tempfile.TemporaryDirectory() as work:
            spec = from_design_lab(**design_request(Path(work)), completeness='L-c', mco=True)
            self.assertEqual(validate(spec), [])
            corners = {c['name']: c['variables'] for c in spec['corners']}
            # No LUT: follower codes keep the TB default; no hints: HB keeps the literal guess.
            self.assertEqual(corners['MCO_FMIN'], {'MAIN_CODE': 0, 'AUX_CODE': 8})
            self.assertEqual(spec['analyses'][0]['parameters']['fundfreqs'], ['9.49G'])
            # No limits: three FoM objectives and the default swing constraint (0.8 x VDD).
            self.assertEqual([r['id'] for r in metrics(spec)], ['FoM_100k', 'FoM_1M', 'FoM_10M', 'swing'])

    def test_tampered_corner_is_rejected(self):
        with tempfile.TemporaryDirectory() as work:
            spec = lc(Path(work))
            spec['corners'][1]['variables']['MAIN_CODE'] = 9
            self.assertTrue(any('MCO_FMID' in e for e in validate(spec)))
            spec = lc(Path(work))
            spec['corners'] = spec['corners'][:2]
            self.assertTrue(any('MCO_FMAX' in e for e in validate(spec)))

    def test_options(self):
        self.assertEqual(load_options(None), {})
        self.assertIsNone(load_options(False))
        self.assertEqual(load_options(variables_doc())['variables']['schema'], 'ds.mco_variables.v1')
        with self.assertRaisesRegex(ValueError, 'unknown mco options'):
            load_options(dict(bogus=1))
        with tempfile.TemporaryDirectory() as work:
            with self.assertRaisesRegex(ValueError, 'L-c or L-e'):
                from_design_lab(**design_request(Path(work)), completeness='L-b', mco=True)


class LevelETests(unittest.TestCase):
    def test_reuses_code_corners(self):
        with tempfile.TemporaryDirectory() as work:
            spec = from_design_lab(**design_request(Path(work)), completeness='L-e',
                                   delivery=dict(codes=[2, 5], push_codes=[], temp_codes=[], offsets_hz=[1e4]),
                                   mco=variables_doc())
            self.assertEqual(plan(spec)['status'], 'ready')
            names = [c['name'] for c in spec['corners']]
            self.assertEqual(names, ['CODE_00', 'CODE_02', 'CODE_05', 'CODE_08', 'CODE_15'])
            self.assertFalse(any(n.startswith('MCO_') for n in names))
            self.assertEqual({r: c['name'] for r, c in spec['mco']['corners'].items()},
                             {'MCO_FMIN': 'CODE_00', 'MCO_FMID': 'CODE_08', 'MCO_FMAX': 'CODE_15'})
            # The DS LUT fills the delivery LUT; offsets gain 1e5..1e7.
            self.assertEqual(spec['corners'][0]['variables']['AUX_CODE'], 15)
            self.assertEqual(spec['delivery']['offsets_hz'], [1e4, 1e5, 1e6, 1e7])
            self.assertFalse(spec['mco']['keep_nominal'])
            rows = metrics(spec)
            fom = [r for r in rows if r['kind'] == 'objective']
            self.assertEqual(fom[0]['corners'], ['CODE_00', 'CODE_08', 'CODE_15'])


class MetricTests(unittest.TestCase):
    def test_metric_map(self):
        with tempfile.TemporaryDirectory() as work:
            spec = lc(Path(work))
            rows = {r['id']: r for r in metrics(spec)}
            self.assertEqual(set(rows), {'FoM_100k', 'FoM_1M', 'FoM_10M', 'f0_max_cover', 'f0_min_cover', 'power',
                                         'swing', 'FoM_100k_target', 'FoM_1M_target'})
            self.assertEqual((rows['f0_max_cover']['corners'], rows['f0_max_cover']['operator'], rows['f0_max_cover']['limit']),
                             (['MCO_FMAX'], '>=', 10e9))
            self.assertEqual((rows['f0_min_cover']['corners'], rows['f0_min_cover']['operator']), (['MCO_FMIN'], '<='))
            self.assertEqual((rows['power']['corners'], rows['power']['operator'], rows['power']['output']),
                             (['MCO_FMID'], '<=', 'VCO_HB_PDC_TOTAL_W'))
            self.assertEqual((rows['swing']['corners'], rows['swing']['output']), (['MCO_FMIN'], 'VCO_HB_DIFF_VPP_V'))
            self.assertEqual((rows['FoM_1M']['aggregation'], rows['FoM_1M']['direction'], rows['FoM_1M']['corners']),
                             ('min', 'maximize', ['MCO_FMIN', 'MCO_FMID', 'MCO_FMAX']))
            self.assertEqual(rows['FoM_100k']['target'], 180.0)
            self.assertTrue(all(r['operator'] in ('<=', '>=') for r in rows.values() if r['kind'] == 'constraint'))

    def test_fom_target_from_pn(self):
        targets, notes = fom_targets(dict(f_lo_hz=8e9, f_hi_hz=10e9, p_max_w=6e-3,
                                          pn_targets_dbc_hz={'1000000': -112.0}, fom_targets_db={}))
        # 20log10(9e9/1e6) + 112 - 10log10(6) = 79.085 + 112 - 7.782
        self.assertAlmostEqual(targets['1000000'], 183.303, places=3)
        self.assertIn('PN', notes['1000000'])


class SidecarTests(unittest.TestCase):
    def test_configuration_and_profile(self):
        with tempfile.TemporaryDirectory() as work:
            spec = lc(Path(work))
            setup = Path(work) / 'OWNED' / 'TB' / 'maestro'
            setup.mkdir(parents=True)
            (setup / 'maestro.sdb').write_text(SDB)
            info = write_sidecars(spec, setup)
            self.assertEqual((info['parameters'], info['objectives'], info['constraints']), (4, 3, 6))
            config = json.loads((setup / 'MCO_TB_DS.json').read_text())
            profile = json.loads((setup / 'vco_mco_profile.json').read_text())
            self.assertEqual(config['schema_version'], 'mco.configuration.v1')
            self.assertEqual(config['execution_selection'], {'tests': ['DELIVERY']})
            self.assertEqual(config['source_setup']['tests'], [dict(name='DELIVERY', library='OWNED', cell='TB', view='config')])
            # no saved path: MCO would warn "refers to another setup" for a copied or moved TB
            self.assertNotIn('path', config['source_setup'])
            self.assertNotIn('path', config['settings']['setup'])
            self.assertEqual(config['source_setup']['identity'], dict(library='OWNED', cell='TB', view='maestro'))
            params = {p['evidence']['hierarchy_path'] + ':' + p['evidence']['name']: p for p in config['settings']['parameters']}
            mn1 = params['/DUT/Active_TOP/GM/MN1:wr']
            self.assertEqual(mn1['parameter_id'], parameter_id('OWNED', 'TB', 'config', '/DUT/Active_TOP/GM/MN1', 'wr'))
            self.assertEqual(mn1['evidence']['master_cell'], 'demo_nmos')
            self.assertEqual(mn1['config']['link_group'], 'gm_wr')
            self.assertEqual(params['/DUT/Active_TOP/C0:nv']['config']['value_type'], 'integer')
            # (21-6)/2 is not whole: the maximum snaps onto the step grid, with a recorded warning.
            self.assertEqual(params['/DUT/Active_TOP/C0:nv']['config']['maximum'], '20')
            self.assertTrue(any('snapped' in s['reason'] for s in profile['skipped']))
            vdc = params['$design_variables/DELIVERY:VDC']
            self.assertEqual(vdc['parameter_id'], 'design_variable:OWNED:TB:config:DELIVERY:VDC')
            self.assertEqual(config['instance_path_selection']['scopes'][0]['design']['view'], 'config')
            for row in config['settings']['objectives'] + config['settings']['constraints']:
                self.assertTrue(row['corners'])
                self.assertTrue(row['output_key'].startswith('DELIVERY::'))
            self.assertEqual(config['settings']['optimization']['algorithm'], 'nsga2')
            self.assertEqual(profile['schema'], 'vco.mco_profile.v1')
            self.assertEqual(profile['mco_configuration'], 'MCO_TB_DS.json')
            self.assertEqual(profile['corners']['MCO_FMID']['physical_code'], 8)
            self.assertEqual(profile['mco_variables']['variables'][0]['tb_path'], '/DUT/Active_TOP/GM/MN1')
            self.assertEqual(len(profile['fingerprint']['value']), 64)

    def test_default_swing_selection_and_derived(self):
        with tempfile.TemporaryDirectory() as work:
            doc = variables_doc(swing_min_v=None)
            doc['variables'][0]['derived'] = ['totalW']
            doc['variables'][2]['default_selected'] = False
            spec = lc(Path(work), doc)
            swing = next(r for r in metrics(spec) if r['id'] == 'swing')
            self.assertEqual(swing['limit'], 0.6)  # 0.8 x VDD (0.75 V)
            self.assertIn('tbgen default', swing['limit_source'])
            setup = Path(work) / 'OWNED' / 'TB' / 'maestro'
            setup.mkdir(parents=True)
            (setup / 'maestro.sdb').write_text(SDB)
            write_sidecars(spec, setup)
            config = json.loads((setup / 'MCO_TB_DS.json').read_text())
            profile = json.loads((setup / 'vco_mco_profile.json').read_text())
            selected = {p['evidence']['hierarchy_path']: p['config']['selected'] for p in config['settings']['parameters']}
            self.assertFalse(selected['/DUT/Active_TOP/C0'])
            self.assertTrue(selected['/DUT/Active_TOP/GM/MN1'])
            self.assertEqual(profile['parameters'][0]['derived'], ['totalW'])
            self.assertTrue(profile['notes'])
            self.assertEqual(next(m for m in profile['metrics'] if m['id'] == 'swing')['limit_source'], swing['limit_source'])

    def test_expression_bias_is_skipped(self):
        with tempfile.TemporaryDirectory() as work:
            spec = lc(Path(work))
            spec['variables']['VDC'] = '0.5-0.01*MAIN_CODE'
            rows, skipped = resolve_variables(spec)
            self.assertNotIn('VDC', [r['evidence']['name'] for r in rows])
            self.assertTrue(any(s['what'] == 'VDC' and 'expression' in s['reason'] for s in skipped))

    def test_link_group_step_mismatch_is_reported(self):
        with tempfile.TemporaryDirectory() as work:
            doc = variables_doc()
            doc['variables'][1]['max'] = '6e-06'
            rows, skipped = resolve_variables(lc(Path(work), doc))
            self.assertTrue(any(s['what'] == 'link_group gm_wr' for s in skipped))


class FollowUpTests(unittest.TestCase):
    def test_master_scope_parameter(self):
        # Vector from MCO 3.2.2 (master_parameter_id).
        self.assertEqual(master_parameter_id('VCODS_094934a6', 'VCO_DUT_CTU_MAIN', 'schematic', 'CP', 'nv'),
                         'm_a434083dcd595e300eac1ad15f4ed765f900457d')
        with tempfile.TemporaryDirectory() as work:
            doc = variables_doc()
            doc['variables'].append(dict(kind='master', id='unit.CP.nv', cell_library='LIB', cell='TOP_CTU_MAIN',
                                         instance='CP', param='nv', value='40', min='20', max='80', step='2',
                                         value_type='int', link_group='unit_cap',
                                         occurrence_paths=['/Active_TOP/CT_MAIN/U0_0', '/Active_TOP/CT_MAIN/U1_0']))
            spec = lc(Path(work), doc)
            rows, skipped = resolve_variables(spec)
            row = next(r for r in rows if r.get('scope') == 'master')
            self.assertEqual(row['parameter_id'], master_parameter_id('LIB', 'TOP_CTU_MAIN', 'schematic', 'CP', 'nv'))
            self.assertEqual(row['evidence'], dict(implementation_library='LIB', implementation_cell='TOP_CTU_MAIN',
                                                   implementation_view='schematic', implementation_instance='CP', name='nv'))
            self.assertEqual(row['occurrence_paths'], ['/DUT/Active_TOP/CT_MAIN/U0_0', '/DUT/Active_TOP/CT_MAIN/U1_0'])
            setup = Path(work) / 'OWNED' / 'TB' / 'maestro'
            setup.mkdir(parents=True)
            (setup / 'maestro.sdb').write_text('<setupdb version="6">x<active>a<tests/></active></setupdb>')
            write_sidecars(spec, setup)
            config = json.loads((setup / 'MCO_TB_DS.json').read_text())
            self.assertNotIn('instance_path_selection', config)
            # A master row has no path: the owning cells are saved (MCO applies direct devices of selected cells).
            self.assertEqual(config['selection'], {'provided': True})
            cells = {c['evidence']['hierarchy_path']: c for c in config['settings']['cells']}
            self.assertEqual(sorted(cells), ['/DUT/Active_TOP/CT_MAIN/U0_0', '/DUT/Active_TOP/GM'])  # the fixture C0 has no owning cell
            unit = cells['/DUT/Active_TOP/CT_MAIN/U0_0']
            self.assertTrue(unit['selected'])
            self.assertEqual(unit['evidence'], dict(design=dict(library='OWNED', cell='TB', view='config'),
                                                    hierarchy_path='/DUT/Active_TOP/CT_MAIN/U0_0', library='LIB',
                                                    cell='TOP_CTU_MAIN', view='schematic', master_library='LIB',
                                                    master_cell='TOP_CTU_MAIN', master_view='schematic'))
            # MCO cell_scope_records: sha1(lib, cell, view, path)[:20]
            self.assertEqual(unit['scope_id'], 'cell_scope:' + hashlib.sha1(
                '\x1f'.join(('OWNED', 'TB', 'config', '/DUT/Active_TOP/CT_MAIN/U0_0')).encode()).hexdigest()[:20])
            self.assertEqual(cells['/DUT/Active_TOP/GM']['evidence']['cell'], 'TOP_GM')
            profile = json.loads((setup / 'vco_mco_profile.json').read_text())
            self.assertTrue(any('scope master' in n for n in profile['notes']))

    def test_semantic_fingerprint_ignores_history(self):
        with tempfile.TemporaryDirectory() as work:
            setup = Path(work)
            base = ('<setupdb version="6">maestro<active>Active Setup<corners><corner enabled="1">C1<vars><var>MAIN_CODE'
                    '<value>0</value></var></vars></corner></corners><tests><test>T<tooloptions><option>lib<value>L</value>'
                    '</option></tooloptions></test></tests><vars><var>MAIN_CODE<value>8</value></var></vars></active>%s</setupdb>')
            (setup / 'maestro.sdb').write_text(base % '<history>History</history>')
            first = semantic_fingerprint(setup)
            (setup / 'maestro.sdb').write_text(base % '<history>History<historyentry>Interactive.0</historyentry></history>')
            self.assertEqual(semantic_fingerprint(setup), first)
            (setup / 'maestro.sdb').write_text((base % '').replace('<value>0</value>', '<value>15</value>'))
            self.assertNotEqual(semantic_fingerprint(setup), first)

    def test_nominal_follows_lut(self):
        with tempfile.TemporaryDirectory() as work:
            spec = lc(Path(work))
            # Default main code 8 -> LUT aux 15-8 = 7 for the nominal point too.
            self.assertEqual(spec['variables']['AUX_CODE'], 7)
            self.assertEqual(spec['mco']['nominal_codes'], {'MAIN_CODE': 8, 'AUX_CODE': 7})
            spec = from_design_lab(**design_request(Path(work)), completeness='L-c', mco=True)
            self.assertEqual(spec['variables']['AUX_CODE'], 8)

    def test_bias_expression_gets_global_offset(self):
        with tempfile.TemporaryDirectory() as work:
            spec = lc(Path(work))
            self.assertNotIn('VCO_VDC_DELTA', maestro_setup(spec))  # constant VDC: plain design variable
            expression = '0.43683-0.00210375*(min(max(MAIN_CODE,0),8)-0)'
            spec['variables']['VDC'] = expression
            script = maestro_setup(spec)
            self.assertIn('maeSetVar("VCO_VDC_DELTA" "0" ?session s)', script)
            self.assertIn('maeSetVar("VDC" "(' + expression + ')+VCO_VDC_DELTA" ?typeValue', script)
            rows, skipped = resolve_variables(spec)
            delta = next(r for r in rows if r['evidence']['name'] == 'VCO_VDC_DELTA')
            self.assertEqual(delta['parameter_id'], 'design_variable:OWNED:TB:config:DELIVERY:VCO_VDC_DELTA')
            self.assertEqual((delta['config']['minimum'], delta['config']['maximum'], delta['config']['step']),
                             ('-0.2', '0.2', '0.005'))
            self.assertTrue(any(s['what'] == 'VDC' for s in skipped))
            setup = Path(work) / 'OWNED' / 'TB' / 'maestro'
            setup.mkdir(parents=True)
            (setup / 'maestro.sdb').write_text(SDB)
            write_sidecars(spec, setup)
            profile = json.loads((setup / 'vco_mco_profile.json').read_text())
            self.assertEqual(profile['bias_offsets']['VDC']['tb_value'], '(' + expression + ')+VCO_VDC_DELTA')
            self.assertIn('[0.2 V, VDD]', profile['bias_offsets']['VDC']['note'])

    @staticmethod
    def _bank(spec, register='main'):
        sw = dict(kind='instance', cell_library='L', master_library='demo_pdk', master_cell='demo_switch',
                  role='bank.%s.switch' % register, device_role='bank_switch_lvt', instance='MSW')
        rows = []
        for bit, (w, nf) in enumerate(spec):
            path = '/Active_TOP/CT_%s/IB%d/MSW' % (register.upper(), bit)
            b = dict(register=register, bit=bit, factor=2 ** bit)
            rows.append(dict(sw, id=path + ':w', path=path, cell='C%d' % bit, param='w', canonical='w', value=str(w),
                             min=str(w / 2), max=str(w * 1.1), link_group=register + '.MSW.w', bank=b,
                             limits=['2e-07', '6e-06'], derived=['ad', 'wf']))
            rows.append(dict(sw, id=path + ':fingers', path=path, cell='C%d' % bit, param='fingers', canonical='nf',
                             value=str(nf), min='1', max=str(nf), link_group=register + '.MSW.fingers', bank=b,
                             limits=['1', '32'], default_selected=False, derived=['wf']))
        return rows

    SPLIT_BANK = [(3.8e-6, 17), (4.04e-6, 32), (4.04e-6, 32), (5.38e-6, 32)]   # multipliers 1, 1, 2, 3

    def test_switch_linked_default(self):
        from vco_tbgen.mco import rewrite_bank_switches, switch_requirements
        main = self._bank(self.SPLIT_BANK)
        cap = dict(kind='instance', id='cap', path='/Active_TOP/C0', param='nv', value='10')
        out, notes = rewrite_bank_switches(main + [cap], {})
        note = notes[0]
        self.assertEqual((note['status'], note['mode']), ('linked', 'linked'))
        self.assertEqual(out, [v for v in main if v['param'] == 'w'] + [cap])   # exported w rows, fingers removed
        self.assertAlmostEqual(note['upsizing_limit'], 6 / 5.38, places=4)
        self.assertIn('+11.5%', note['reason'])
        self.assertEqual(switch_requirements(notes), {})
        with tempfile.TemporaryDirectory() as work:
            doc = variables_doc()
            doc['variables'] = main
            rows, skipped = resolve_variables(lc(Path(work), doc))
            self.assertEqual({r['config']['selected'] for r in rows}, {True})   # w selected (MCO >= 3.2.4)

    def test_switch_multiplier_mode(self):
        from vco_tbgen.mco import rewrite_bank_switches, switch_requirements
        main = self._bank(self.SPLIT_BANK)
        plan = dict(switch_mode='multiplier', switch_multipliers={'bank_switch_lvt': dict(name='simM', limits=None)})
        out, notes = rewrite_bank_switches(main, plan)
        note = notes[0]
        self.assertEqual((note['status'], note['mode']), ('rewritten', 'multiplier'))
        self.assertEqual(note['before']['multiplier_inferred'], [1, 1, 2, 3])
        self.assertEqual([(v['min'], v['max'], v['step']) for v in out if v['param'] == 'simM'],
                         [('1', '2', '1'), ('2', '4', '2'), ('4', '8', '4'), ('8', '16', '8')])
        self.assertEqual({(v['min'], v['max'], v['link_group']) for v in out if v['param'] == 'w'},
                         {('1.9e-06', '6e-06', 'main.switch.w')})
        self.assertEqual({(v['min'], v['max'], v['default_selected']) for v in out if v['param'] == 'fingers'}, {('9', '32', True)})
        span = note['after']['unit_width_span']
        self.assertTrue(span[0] <= 0.5 and span[1] >= 4.0)
        self.assertEqual(switch_requirements(notes), {'native_cdf_callbacks': True})
        # Without a multiplier name the group stays linked, with the reason.
        out, notes = rewrite_bank_switches(main, dict(switch_mode='multiplier'))
        self.assertEqual(notes[0]['status'], 'linked')
        self.assertIn('not applied', notes[0]['reason'])

    def test_switch_mode_in_profile_and_options(self):
        with tempfile.TemporaryDirectory() as work:
            with self.assertRaisesRegex(ValueError, 'switch_mode'):
                lc(Path(work), dict(variables=variables_doc(), switch_mode='bogus'))
            doc = variables_doc()
            doc['variables'] = self._bank(self.SPLIT_BANK)
            spec = lc(Path(work), dict(variables=doc, switch_mode='multiplier', switch_multiplier='simM'))
            self.assertEqual(spec['mco']['switch_mode'], 'multiplier')
            setup = Path(work) / 'OWNED' / 'TB' / 'maestro'
            setup.mkdir(parents=True)
            (setup / 'maestro.sdb').write_text(SDB)
            write_sidecars(spec, setup)
            profile = json.loads((setup / 'vco_mco_profile.json').read_text())
            config = json.loads((setup / 'MCO_TB_DS.json').read_text())
            self.assertEqual(profile['requirements'], {'native_cdf_callbacks': True})
            self.assertEqual(profile['requires_mco'], '>=3.2.7')
            self.assertNotIn('requires_mco', config)   # MCO warns about unknown keys
            self.assertNotIn('runtime', config)
            self.assertTrue(any('+24 s' in w for w in profile['warnings']))
            self.assertIn('simM', {p['evidence']['name'] for p in config['settings']['parameters']})
            spec = lc(Path(work), dict(variables=doc))
            setup2 = Path(work) / 'second'
            setup2.mkdir()
            (setup2 / 'maestro.sdb').write_text(SDB)
            write_sidecars(spec, setup2)
            profile = json.loads((setup2 / 'vco_mco_profile.json').read_text())
            self.assertEqual((profile['switch_mode'], profile['requirements']), ('linked', {}))
            self.assertEqual(profile['requires_mco'], '>=3.2.6')

    def test_mco_compat_policy(self):
        with tempfile.TemporaryDirectory() as work:
            doc = variables_doc()
            mom = dict(kind='instance', master_library='demo_pdk', master_cell='demo_mom', device_role='cap_mom',
                       value_type='int', step='2', min='6', max='20', value='10')
            doc['variables'] += [dict(mom, id='c0nv', path='/Active_TOP/C9', param='nv'),
                                 dict(mom, id='c0nh', path='/Active_TOP/C9', param='nh', max='76', value='38')]
            res = dict(kind='instance', master_library='demo_pdk', master_cell='demo_res', device_role='res', param='w',
                       value_type='real', limits=['4e-07', '1e-05'], link_group='main.RBP.w', step=None)
            for bit, r in enumerate([1.0, 1.94, 3.825, 7.59]):
                doc['variables'].append(dict(res, id='rb%d' % bit, path='/Active_TOP/CT_MAIN/IB%d/RBP' % bit,
                                             value=format(1e-6 * r, '.6g'), min=format(5e-7 * r, '.6g'),
                                             max=format(1.3e-6 * r, '.6g'), link_ratio=r))
            spec = lc(Path(work), dict(variables=doc, mco_compat=True))
            spec['variables']['VDC'] = '0.5-0.01*MAIN_CODE'
            rows, skipped = resolve_variables(spec)
            state = {r['source']['id']: r['config']['selected'] for r in rows}
            self.assertFalse(state['c0nv'] or state['c0nh'])
            self.assertFalse(any(state['rb%d' % b] for b in range(4)))
            self.assertTrue(state['gm_wr.MN1'] and state['VCO_VDC_DELTA'])
            self.assertTrue(any('ADE-6029' in x['reason'] for x in skipped))
            self.assertTrue(any('链接组' in x['reason'] for x in skipped))
            setup = Path(work) / 'OWNED' / 'TB' / 'maestro'
            setup.mkdir(parents=True)
            (setup / 'maestro.sdb').write_text(SDB)
            write_sidecars(spec, setup)
            profile = json.loads((setup / 'vco_mco_profile.json').read_text())
            config = json.loads((setup / 'MCO_TB_DS.json').read_text())
            self.assertEqual(profile['mco_compat']['applies_to_mco'], '<=3.2.5')
            self.assertEqual(len(profile['mco_compat']['deselected']), 7)   # + the fixture's MOM C0 nv
            listed = {p['evidence']['hierarchy_path'] for p in config['settings']['parameters'] if not p['config']['selected']}
            self.assertIn('/DUT/Active_TOP/C9', listed)                  # listed, not ticked
            self.assertTrue(any('MAIN_CODE is unbound' in w for w in profile['warnings']))
            # A switch w group with the same shape (continuous, limits, non-integer ratios) stays ticked.
            sw = dict(kind='instance', master_library='demo_pdk', master_cell='demo_switch', device_role='bank_switch_lvt',
                      role='bank.main.switch', param='w', value_type='real', limits=['2e-07', '6e-06'],
                      link_group='main.MSW.w', step=None)
            doc2 = copy.deepcopy(doc)
            for bit, r in enumerate([1.0, 1.063, 1.063, 1.416]):
                doc2['variables'].append(dict(sw, id='sw%d' % bit, path='/Active_TOP/CT_MAIN/IB%d/MSW' % bit,
                                              value=format(3.8e-6 * r, '.6g'), min=format(1.9e-6 * r, '.6g'),
                                              max=format(4.2e-6 * r, '.6g'), link_ratio=r))
            rows, _ = resolve_variables(lc(Path(work), dict(variables=doc2, mco_compat=True)))
            state = {r['source']['id']: r['config']['selected'] for r in rows}
            self.assertTrue(all(state['sw%d' % b] for b in range(4)))
            self.assertFalse(any(state['rb%d' % b] for b in range(4)))
            # Rules are configurable: an empty list disables the link rule only.
            rows, _ = resolve_variables(lc(Path(work), dict(variables=doc, mco_compat=dict(gridded_noninteger_links=[]))))
            state = {r['source']['id']: r['config']['selected'] for r in rows}
            self.assertTrue(state['rb0'] and not state['c0nv'])
            # The policy is off by default (MCO 3.2.6 runs these parameters) and can be switched off explicitly.
            for options in (dict(variables=doc), dict(variables=doc, mco_compat=False)):
                spec = lc(Path(work), options)
                spec['variables']['VDC'] = '0.5-0.01*MAIN_CODE'
                rows, skipped = resolve_variables(spec)
                self.assertTrue(all(r['config']['selected'] for r in rows))
                self.assertFalse(any(x.get('compat') for x in skipped))
                write_sidecars(spec, setup)
                profile = json.loads((setup / 'vco_mco_profile.json').read_text())
                self.assertEqual((profile['mco_compat']['enabled'], profile['mco_compat']['deselected']), (False, []))
                self.assertFalse(any('MAIN_CODE is unbound' in w for w in profile['warnings']))

    def test_cli_switch_mode(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / 'request.json').write_text(json.dumps(design_request(root)))
            (root / 'mco.json').write_text(json.dumps(variables_doc()))
            out = subprocess.run([sys.executable, '-B', '-m', 'vco_tbgen', 'from-design-lab', str(root / 'request.json'),
                                  '--level', 'L-c', '--mco', str(root / 'mco.json'), '--mco-switch-mode', 'multiplier',
                                  '--output', str(root / 'spec.json')], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertEqual(json.loads((root / 'spec.json').read_text())['mco']['switch_mode'], 'multiplier')

    def test_default_lock_holder(self):
        import os
        from unittest.mock import patch
        from vco_tbgen.native import lock_environment
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / 'site.json'
            path.write_text(json.dumps(dict(schema='vco-tbgen.site.v1', environment_defaults={'LOCK_HOLDER': 'tbgen-{pid}'})))
            with patch.dict(os.environ, {'TBGEN_SITE': str(path)}):
                os.environ.pop('LOCK_HOLDER', None)
                self.assertEqual(lock_environment()['LOCK_HOLDER'], 'tbgen-%d' % os.getpid())
                os.environ['LOCK_HOLDER'] = 'someone'
                self.assertEqual(lock_environment()['LOCK_HOLDER'], 'someone')
                os.environ.pop('LOCK_HOLDER')
                os.environ['TBGEN_SITE'] = ''
                self.assertNotIn('LOCK_HOLDER', lock_environment())


class EntryTests(unittest.TestCase):
    def test_work_library_request(self):
        with tempfile.TemporaryDirectory() as work:
            data = work_request(Path(work))
            data['mco'] = dict(spec=dict(f_lo_hz=7e9, f_hi_hz=9e9))
            spec = to_spec(data)
            self.assertEqual(plan(spec)['status'], 'ready')
            # A 2-bit register: all on 0, centre 2, all off 3.
            self.assertEqual(spec['mco']['codes'], {'MCO_FMIN': 0, 'MCO_FMID': 2, 'MCO_FMAX': 3})
            self.assertEqual({c['name'] for c in spec['corners']}, {'MCO_FMIN', 'MCO_FMID', 'MCO_FMAX'})
            with self.assertRaisesRegex(ValueError, 'L-c or L-e'):
                to_spec(data, completeness='L-b')

    def test_cli_option(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / 'request.json').write_text(json.dumps(design_request(root)))
            (root / 'mco.json').write_text(json.dumps(variables_doc()))
            out = subprocess.run([sys.executable, '-B', '-m', 'vco_tbgen', 'from-design-lab', str(root / 'request.json'),
                                  '--level', 'L-c', '--mco', str(root / 'mco.json'), '--output', str(root / 'spec.json')],
                                 cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            spec = json.loads((root / 'spec.json').read_text())
            self.assertEqual(spec['mco']['schema'], 'vco-tbgen.mco.v1')
            self.assertEqual(validate(spec), [])


if __name__ == '__main__':
    unittest.main()
