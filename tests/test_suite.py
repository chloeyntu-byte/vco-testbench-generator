"""Multi-test suite: test catalogue by structure, profiles, corner groups, views, native setup emission."""
import copy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from vco_tbgen import suite
from vco_tbgen.effective import expected_conditions
from vco_tbgen.extract import check
from vco_tbgen.native import validate_skill
from vco_tbgen.request import to_spec
from vco_tbgen.spec import plan, validate
from vco_tbgen.suite_maestro import stimulus_text, suite_setup

ROOT = Path(__file__).resolve().parents[1]
REPLICA = dict(device='MB', role='nmos', terminals=['drain', 'gate', 'ground', 'ground'], model='demo_nmos',
               parameters='lr=2.4e-07 wr=2e-06 nr=27', supply_variable='VDD', sweep=dict(start=0, stop=1.4, step=0.002))
STRUCTURES = {
    'current_source': dict(bias=dict(scheme='current_source', variable='VDC', replica=REPLICA),
                           two_f=dict(scheme='aux_per_code', sweep_register='aux'),
                           cm_modes=[dict(name='cm', nodes={'OUTP': .5, 'OUTN': .5}, ref='SN')],
                           core=[dict(instance={'spectre': 'MN1', 'maestro': 'GM.MN1'}, drain='OUTP', terminal='1'),
                                 dict(instance={'spectre': 'MN2', 'maestro': 'GM.MN2'}, drain='OUTN', terminal='1')]),
    'self_biased': dict(bias=dict(scheme='self_biased'), two_f=dict(scheme='ratio'),
                        cm_modes=[dict(name='core_cm_diff', nodes={'OUTP': .5, 'OUTN': .5, 'LP': -.5, 'LN': -.5}, ref=None)]),
    'plain': dict(bias=dict(scheme='self_biased'), two_f=dict(scheme='none'), cm_modes=[]),
}


def request(root, structure='current_source', separate_logic=True, **extra):
    """A Design-Studio-like request: VDD core rail, optional VDDB logic rail, VDC bias, main and aux registers."""
    lib = root / 'oa' / 'WORK'
    lib.mkdir(parents=True, exist_ok=True)
    rail = 'VDDB' if separate_logic else 'VDD'
    pins = [('VDD', 'supply'), ('VSS', 'ground'), ('OUTP', 'output_p'), ('OUTN', 'output_n'), ('VDC', 'bias')]
    pins += [('VDDB', 'supply')] if separate_logic else []
    pins += [('%s<%d>' % (reg, bit), 'register') for reg in ('MAIN', 'AUX') for bit in (3, 2, 1, 0)]
    supplies = [dict(name='VDD_SRC', positive='VDD', negative='0', value='VDD', domain='vdd')]
    variables = dict(VDD=1.0, VDC=0.54, MAIN_CODE=10, AUX_CODE=8)
    if separate_logic:
        supplies.append(dict(name='VDDB_SRC', positive='VDDB', negative='0', value='VDDB', domain='bank'))
        variables['VDDB'] = 1.0
    data = dict(schema='vco.tb-request.v1', workspace=str(root / 'runs'), cds_lib=str(root / 'cds.lib'), library_path=str(lib),
                dut=dict(lib='WORK', cell='VCO', view='schematic', symbol_view='symbol'),
                maestro=dict(lib='WORK', cell='VCO_TB', view='maestro', test='HB_OSCILLATOR'),
                ports=[dict(name=pin, net=pin, direction='inputOutput', role=role) for pin, role in pins],
                buses=['MAIN<3:0>', 'AUX<3:0>'], supplies=supplies,
                controls=[dict(name='VDC_SRC', positive='VDC', negative='0', value='VDC', kind='voltage')],
                registers=[dict(name='REG_' + reg.lower(), width=4, members_lsb_first=['%s<%d>' % (reg, b) for b in range(4)],
                                code_variable=reg + '_CODE', vdd=rail, vss='0', implementation='veriloga', invert=0)
                           for reg in ('MAIN', 'AUX')],
                variables=variables, temperature_c=27, models=[dict(path='/pdk/models.scs', section='tt')],
                analysis=dict(frequency_hz=9e9, harmonics=15, offsets_hz=[1e4, 1e5, 1e6, 1e7]),
                structure=copy.deepcopy(STRUCTURES[structure]), initial_conditions={'OUTP': 'VDD+0.0005', 'OUTN': 'VDD-0.0005'})
    data.update(extra)
    return data


PVT = dict(process={'ss': [dict(path='/pdk/models.scs', section='ss')], 'ff': [dict(path='/pdk/models.scs', section='ff')]},
           scaled_variables=['VDD', 'VDDB'],
           points={'H1': dict(corner='ss', temp_c=80, vdd_pct=-5, code='lowest'), 'H2': dict(corner='ss', temp_c=80, vdd_pct=-5, code='highest'),
                   'H3': dict(corner='ff', temp_c=-40, vdd_pct=5, code='lowest')},
           codes={'lowest': {'MAIN_CODE': 0}, 'highest': {'MAIN_CODE': 15}},
           grid=dict(corners=['ss', 'tt', 'ff'], temps_c=[-40, 25, 80], vdd_pct=[-5, 0, 5]),
           variables={'PVT_H1': {'VDC': '0.61'}, 'PVT_SS_80_M5': {'VDC': '0.6'}})


class CatalogueTests(unittest.TestCase):
    def spec(self, root, *args, **kwargs):
        return to_spec(request(Path(root), *args, **kwargs), completeness='suite')

    def test_tests_follow_the_structure(self):
        expected = {'current_source': ['OSC_HB', 'OSC_PN', 'OSC_START', 'CM2F_AC', 'BIAS_DC'],
                    'self_biased': ['OSC_HB', 'OSC_PN', 'OSC_START', 'CM2F_AC'],
                    'plain': ['OSC_HB', 'OSC_PN', 'OSC_START']}
        for name, tests in expected.items():
            with TemporaryDirectory() as tmp:
                spec = self.spec(tmp, name)
                self.assertEqual(suite.test_names(spec), tests, name)
                self.assertEqual(validate(spec), [])
                self.assertEqual(plan(spec)['status'], 'ready')
                self.assertEqual(spec['completeness'], 'suite')
                self.assertEqual(spec['maestro']['test'], 'OSC_PN')
                excluded = {row['test'] for row in spec['suite']['excluded']}
                # the default request describes no capacitor bank: BANK_AC is listed with its reason
                self.assertEqual(excluded, (set(suite.TEST_ORDER) | {'BANK_AC'}) - set(tests))
                self.assertTrue(all(row['reason'] for row in spec['suite']['excluded']))
        with TemporaryDirectory() as tmp:      # a request without the section: only what every oscillator has
            data = request(Path(tmp))
            del data['structure']
            self.assertEqual(suite.test_names(to_spec(data, completeness='suite')), ['OSC_HB', 'OSC_PN', 'OSC_START'])

    def test_every_output_has_expression_unit_description_and_definition(self):
        with TemporaryDirectory() as tmp:
            spec = self.spec(tmp)
            catalog = suite.catalog(spec)
            self.assertEqual([row['test'] for row in catalog['tests']], suite.test_names(spec))
            for row in catalog['tests']:
                self.assertTrue(row['outputs'] and row['analyses'] and row['why'])
                for output in row['outputs']:
                    self.assertTrue(output['unit'] and output['description'], output['name'])
                    validate_skill(output['expression'])
                    self.assertIsNone(check(output['extract']), output['name'])
            by_test = {row['test']: {o['name'] for o in row['outputs']} for row in catalog['tests']}
            self.assertEqual({row['test']: row['analyses'] for row in catalog['tests']},
                             {'OSC_HB': ['hb'], 'OSC_PN': ['hb', 'hbnoise'], 'OSC_START': ['tran'], 'CM2F_AC': ['ac'], 'BIAS_DC': ['dc']})
            self.assertFalse(any(name.startswith('VCO_HBNOISE') for name in by_test['OSC_HB']))
            self.assertEqual(by_test['OSC_PN'] - by_test['OSC_HB'],
                             {'VCO_HBNOISE_%s_%sHz_%s' % (kind, off, unit) for off in ('10000', '100000', '1000000', '10000000')
                              for kind, unit in (('PN', 'dBc_Hz'), ('FOM', 'dB'))})
            self.assertLessEqual({'VCO_HB_F0_Hz', 'VCO_HB_PDC_TOTAL_W', 'VCO_HB_Z2_MAG_OHM', 'VCO_HB_Z2_PHASE_DEG'}, by_test['OSC_HB'])
            self.assertEqual(by_test['OSC_START'], {'VCO_START_AMP_V', 'VCO_START_F0_Hz', 'VCO_START_OSC'})
            self.assertLessEqual({'VCO_CM2F_Z_OHM', 'VCO_CM2F_Z2F_MAG_OHM', 'VCO_CM2F_Z2F_PHASE_DEG', 'VCO_CM2F_FRES_Hz'}, by_test['CM2F_AC'])
            self.assertEqual(by_test['BIAS_DC'], {'VCO_BIAS_IV_A', 'VCO_BIAS_IREF_A'})

    def test_control_and_register_sources(self):
        with TemporaryDirectory() as tmp:
            spec = self.spec(tmp)
            outputs = {o['name']: o for row in suite.catalog(spec)['tests'] if row['test'] == 'OSC_PN' for o in row['outputs']}
            names = [c['name'] for c in spec['controls']] + [r['name'] for r in spec['registers']]
            self.assertTrue(spec['controls'] and spec['registers'])
            for name in names:
                for suffix, unit in (('_IDC_A', 'A'), ('_PDC_W', 'W')):
                    output = outputs['VCO_HB_' + name + suffix]
                    self.assertEqual(output['unit'], unit)
                    self.assertIn(output['name'], spec['suite']['optional_outputs'])
                    self.assertNotIn(output['name'], [r['name'] for r in spec['required']['outputs']])
            # the supplies' total (and with it the FoM) does not contain them
            total = outputs['VCO_HB_PDC_TOTAL_W']['extract']
            self.assertFalse(any(r['name'] + ':' in total for r in spec['registers']))
            register = spec['registers'][0]
            power = outputs['VCO_HB_' + register['name'] + '_PDC_W']
            width = register['width']
            for bit, net in enumerate(register['members_lsb_first']):
                # terminal index of the netlisted instance: the most significant bit first
                self.assertIn('hbv("/%s",0))*real(hbi("%s:%d",0))' % (net, register['name'], width - bit), power['extract'])
            stimulus = ' '.join(next(t for t in spec['suite']['tests'] if t['name'] == 'OSC_HB')['stimulus']['maestro'])
            self.assertIn('%s:1' % register['name'], stimulus)

    def test_profiles_are_design_variables(self):
        with TemporaryDirectory() as tmp:
            spec = self.spec(tmp)
            self.assertEqual({k: v['harmonics'] for k, v in spec['suite']['profiles'].items()}, {'design': 7, 'delivery': 21, 'converge': 31})
            hb = spec['analyses'][0]['parameters']
            self.assertEqual((hb['maxharms'], hb['tstab'], hb['fundfreqs'], hb['oscmethod']), (['VCO_HB_HARMS'], 'VCO_HB_TSTAB', ['VCO_F_GUESS'], 'onetier'))
            self.assertEqual(spec['analyses'][1]['parameters']['maxsideband'], 'VCO_HB_HARMS')
            self.assertEqual((spec['variables']['VCO_HB_HARMS'], spec['variables']['VCO_HB_TSTAB']), (7, '6e-08'))
            self.assertNotIn('pinnode', hb)
        with TemporaryDirectory() as tmp:
            data = request(Path(tmp))
            data['analysis'].update(profile='delivery', profiles={'delivery': {'harmonics': 25}})
            spec = to_spec(data, completeness='suite')
            self.assertEqual((spec['suite']['profile'], spec['variables']['VCO_HB_HARMS']), ('delivery', 25))
            self.assertNotIn('oversample', spec['analyses'][0]['parameters'])
            self.assertNotIn('VCO_HB_OVERSAMPLE', spec['variables'])
            data['analysis']['profile'] = 'unknown'
            with self.assertRaises(ValueError):
                to_spec(data, completeness='suite')

    def test_oversample_of_a_profile(self):
        with TemporaryDirectory() as tmp:
            data = request(Path(tmp))
            data['analysis'].update(profiles={'design': {'oversample': 2}})
            spec = to_spec(data, completeness='suite')
            self.assertEqual(validate(spec), [])
            hb = spec['analyses'][0]['parameters']
            self.assertEqual((hb['oversample'], hb['HBSample1']), (['VCO_HB_OVERSAMPLE'], 'VCO_HB_OVERSAMPLE'))
            self.assertEqual((spec['variables']['VCO_HB_OVERSAMPLE'], spec['variables']['VCO_HB_HARMS']), (2, 7))
            profiles = spec['suite']['profiles']
            self.assertEqual(profiles['delivery'], {'harmonics': 21, 'tstab_ns': 60})
            self.assertEqual(suite.profile_variables(profiles, 'delivery'),
                             {'VCO_HB_HARMS': 21, 'VCO_HB_TSTAB': '6e-08', 'VCO_HB_OVERSAMPLE': 1})
            for name in ('OSC_HB', 'OSC_PN'):       # what the Maestro set-up writes
                view = suite.test_view(spec, name)
                self.assertEqual(view['analyses'][0]['parameters']['oversample'], ['VCO_HB_OVERSAMPLE'])
            # the seal: the field and the profiles belong together
            changed = copy.deepcopy(spec)
            del changed['analyses'][0]['parameters']['oversample']
            self.assertTrue(any('oversample' in e for e in suite.suite_errors(changed)))
            for bad in (0, 1.5, True, '2'):
                data['analysis']['profiles'] = {'design': {'oversample': bad}}
                with self.assertRaisesRegex(ValueError, 'oversample must be a positive integer'):
                    to_spec(data, completeness='suite')

    def test_corner_groups_and_views(self):
        with TemporaryDirectory() as tmp:
            spec = self.spec(tmp, pvt=copy.deepcopy(PVT), delivery=dict(codes=[0, 8, 15], lut={'0': {'aux': 3}, '8': {'aux': 7}, '15': {'aux': 12}},
                                                                     frequency_hints_hz={'0': 8e9, '15': 11e9}))
            self.assertEqual(validate(spec), [])
            groups = {}
            for corner in spec['suite']['corners']:
                groups.setdefault(corner['group'], []).append(corner['name'])
            self.assertEqual(groups['CODE'], ['CODE_00', 'CODE_08', 'CODE_15'])
            self.assertEqual(groups['CM2F'], ['CM2F_00', 'CM2F_08', 'CM2F_15'])
            self.assertEqual(len(groups['PUSH']), 3)
            self.assertEqual(len(groups['TEMP']), 3)
            self.assertEqual(groups['PVT'][:3], ['PVT_H1', 'PVT_H2', 'PVT_H3'])
            self.assertEqual(len(groups['PVT']), 3 + 27)
            self.assertIn('PVT_SS_M40_M5', groups['PVT'])
            self.assertIn('PVT_TT_25_0', groups['PVT'])
            self.assertIn('PVT_FF_80_P5', groups['PVT'])
            by_name = {c['name']: c for c in spec['suite']['corners']}
            h1 = by_name['PVT_H1']
            self.assertEqual(h1['variables'], {'MAIN_CODE': 0, 'VDD': '0.95', 'VDDB': '0.95', 'temperature': '80', 'VDC': '0.61'})
            self.assertEqual(h1['models'], [dict(path='/pdk/models.scs', section='ss')])
            self.assertEqual(by_name['PVT_SS_80_M5']['variables']['VDC'], '0.6')
            self.assertNotIn('models', by_name['PVT_TT_25_0'])
            # the swept register is swept inside the CM2F corner; the reference frequency follows the hints
            self.assertEqual(by_name['CM2F_08']['variables'], {'MAIN_CODE': 8, 'AUX_CODE': ' '.join(map(str, range(16))), 'VCO_F0_REF': '9600000000'})
            corners = {name: [c['name'] for c in suite.test_view(spec, name)['corners']] for name in suite.test_names(spec)}
            self.assertEqual(len(corners['OSC_PN']), 3 + 3 + 3 + 30)
            self.assertEqual(len(corners['OSC_HB']), 3 + 30)
            self.assertEqual(corners['OSC_START'], ['CODE_00', 'CODE_08', 'CODE_15'])
            self.assertEqual(corners['CM2F_AC'], ['CM2F_00', 'CM2F_08', 'CM2F_15'])
            self.assertEqual(len(corners['BIAS_DC']), 30)
            # independent corners: the point count is a sum, a multi-valued corner variable expands inside its corner
            view = suite.test_view(spec, 'CM2F_AC')
            self.assertEqual(len(expected_conditions(view)), 3 * 16 * 3)
            self.assertEqual(len(expected_conditions(suite.test_view(spec, 'OSC_HB'))), 33)
            self.assertEqual(len(expected_conditions(suite.test_view(spec, 'OSC_PN', corners=['CODE_08', 'PUSH_08']))), 1 + 3)
            with self.assertRaises(ValueError):
                suite.test_view(spec, 'OSC_START', corners=['PUSH_08'])
            with self.assertRaises(ValueError):
                suite.test_view(spec, 'NOPE')

    def test_pvt_conditions_come_from_the_request(self):
        with TemporaryDirectory() as tmp:
            bad = copy.deepcopy(PVT)
            del bad['process']['ff']
            with self.assertRaisesRegex(ValueError, 'no model sections for corner ff'):
                self.spec(tmp, pvt=bad)
        with TemporaryDirectory() as tmp:
            bad = copy.deepcopy(PVT)
            bad['scaled_variables'] = ['NOPE']
            with self.assertRaisesRegex(ValueError, 'scaled_variables'):
                self.spec(tmp, pvt=bad)
        with TemporaryDirectory() as tmp:       # only what the request scales is scaled
            pvt = copy.deepcopy(PVT)
            pvt['scaled_variables'] = ['VDD']
            spec = self.spec(tmp, pvt=pvt)
            row = next(c for c in spec['suite']['corners'] if c['name'] == 'PVT_FF_M40_P5')
            self.assertEqual(row['variables'], {'VDD': '1.05', 'temperature': '-40'})

    def test_cm2f_excitations_and_stimulus(self):
        with TemporaryDirectory() as tmp:
            spec = self.spec(tmp)
            test = next(t for t in spec['suite']['tests'] if t['name'] == 'CM2F_AC')
            self.assertEqual([(p['index'], p['excitation'], p['mode']) for p in test['points']],
                             [(0, 'passive', 'cm'), (1, 'dm', 'dm'), (2, 'active', 'cm')])
            self.assertEqual(test['variables']['CM2F_EXC'], '0 1 2')
            # passive points: core supply and bias at 0 V, the logic rail untouched
            on = '(1-min(1,abs(CM2F_EXC-2)))'
            self.assertEqual(test['variables']['VDD'], '(1.0)*(%s)' % on)
            self.assertEqual(test['variables']['VDC'], '(0.54)*(%s)' % on)
            self.assertNotIn('VDDB', test['variables'])
            stimulus = test['stimulus']
            self.assertIn('CM2F_I0 (DUT.SN OUTP) isource dc=0 mag=0.5*(1-min(1,abs(CM2F_EXC-0)))+0.5*(1-min(1,abs(CM2F_EXC-2)))', stimulus)
            self.assertIn('CM2F_I3 (0 OUTN) isource dc=0 mag=-0.5*(1-min(1,abs(CM2F_EXC-1)))', stimulus)
            self.assertEqual(stimulus[-1], 'save DUT.SN OUTP OUTN')
            ac = test['analyses'][0]['parameters']
            self.assertEqual((ac['start'], ac['stop'], ac['dec']), ('0.3*VCO_F0_REF', '4*VCO_F0_REF', '200'))
            view = suite.test_view(spec, 'CM2F_AC')
            self.assertEqual(view['initial_conditions'], {})
            self.assertIn('getData("/DUT/SN" ?result "ac")', view['outputs'][0]['expression'])
        with TemporaryDirectory() as tmp:       # registers on the core rail: zeroing it would lose the codes
            spec = self.spec(tmp, separate_logic=False)
            test = next(t for t in spec['suite']['tests'] if t['name'] == 'CM2F_AC')
            self.assertEqual([(p['excitation'], p['mode']) for p in test['points']], [('active', 'cm')])
            self.assertEqual(test['variables'], {'CM2F_EXC': '0'})
            self.assertIn('separate logic rail', test['note'])
        with TemporaryDirectory() as tmp:       # no swept register: no differential-mode tracking point
            spec = self.spec(tmp, 'self_biased')
            test = next(t for t in spec['suite']['tests'] if t['name'] == 'CM2F_AC')
            self.assertEqual([(p['excitation'], p['mode']) for p in test['points']], [('passive', 'core_cm_diff'), ('active', 'core_cm_diff')])
            self.assertIn('CM2F_I2 (0 DUT.LP) isource dc=0 mag=-0.5*(1-min(1,abs(CM2F_EXC-0)))-0.5*(1-min(1,abs(CM2F_EXC-1)))', test['stimulus'])
            self.assertEqual([c['name'][:4] for c in suite.test_view(spec, 'CM2F_AC')['corners']], ['CM2F'] * 16)
            self.assertNotIn('AUX_CODE', suite.test_view(spec, 'CM2F_AC')['corners'][0]['variables'])
            plain = spec
        with TemporaryDirectory() as tmp:       # ... unless the request asks for it (analysis.cm2f_dm, 1.5.6)
            data = request(Path(tmp), 'self_biased')
            data['analysis'].update(cm2f_dm=True, cm2f_lo=0.5, cm2f_hi=2.0)
            spec = to_spec(data, completeness='suite')
            self.assertEqual(validate(spec), [])
            test = next(t for t in spec['suite']['tests'] if t['name'] == 'CM2F_AC')
            self.assertEqual([(p['index'], p['excitation'], p['mode']) for p in test['points']],
                             [(0, 'passive', 'core_cm_diff'), (1, 'dm', 'dm'), (2, 'active', 'core_cm_diff')])
            self.assertEqual(test['variables']['CM2F_EXC'], '0 1 2')
            self.assertEqual(test['sweep_register'], None)
            self.assertEqual(test['points'][1]['nodes'], {'OUTP': 0.5, 'OUTN': -0.5})
            self.assertTrue(any('abs(CM2F_EXC-1)' in line and line.startswith('CM2F_I') for line in test['stimulus']))
            ac = test['analyses'][0]['parameters']
            self.assertEqual((ac['start'], ac['stop'], ac['dec']), ('0.5*VCO_F0_REF', '2*VCO_F0_REF', '200'))
            # the passive points still zero the core supply only where the excitation is not the active one
            self.assertEqual(test['variables']['VDD'], '(1.0)*((1-min(1,abs(CM2F_EXC-2))))')
            # false is the same as leaving the field out
            data['analysis'].update(cm2f_dm=False, cm2f_lo=0.3, cm2f_hi=4.0)
            off = next(t for t in to_spec(data, completeness='suite')['suite']['tests'] if t['name'] == 'CM2F_AC')
            self.assertEqual(off, next(t for t in plain['suite']['tests'] if t['name'] == 'CM2F_AC'))
            data['analysis']['cm2f_dm'] = 'yes'
            with self.assertRaisesRegex(ValueError, 'analysis.cm2f_dm'):
                to_spec(data, completeness='suite')
        with TemporaryDirectory() as tmp:       # with a swept register the field changes nothing
            data = request(Path(tmp))
            first = next(t for t in to_spec(data, completeness='suite')['suite']['tests'] if t['name'] == 'CM2F_AC')
            data['analysis']['cm2f_dm'] = True
            self.assertEqual(next(t for t in to_spec(data, completeness='suite')['suite']['tests'] if t['name'] == 'CM2F_AC'), first)

    def test_bias_replica_stimulus(self):
        with TemporaryDirectory() as tmp:
            spec = self.spec(tmp)
            view = suite.test_view(spec, 'BIAS_DC')
            self.assertEqual(view['suite_test']['stimulus']['maestro'],
                             ['VCO_BIAS_VDDR_SRC (VCO_BIAS_VDDR 0) vsource dc=VDD type=dc',
                              'VCO_BIAS_VR_SRC (VCO_BIAS_VR 0) vsource dc=VCO_BIAS_VR type=dc',
                              'VCO_BIAS_REP (VCO_BIAS_VR VCO_BIAS_VR 0 0) demo_nmos lr=2.4e-07 wr=2e-06 nr=27',
                              'save VCO_BIAS_VR_SRC:p'])
            dc = view['analyses'][0]['parameters']
            self.assertEqual((dc['param'], dc['start'], dc['stop'], dc['step']), ('VCO_BIAS_VR', '0', '1.4', '0.002'))
            # IC618 netlists the sweep range only with the sweep type and the variable name in the dc form
            self.assertEqual((dc['sweep'], dc['designVar']), ('Design Variable', 'VCO_BIAS_VR'))
            self.assertEqual(stimulus_text(view).splitlines()[0], 'simulator lang=spectre')
        with TemporaryDirectory() as tmp:
            data = request(Path(tmp))
            data['structure']['bias']['replica']['terminals'] = ['drain', 'gate', 'rail', 'rail']
            data['structure']['bias']['replica']['role'] = 'pmos'
            view = suite.test_view(to_spec(data, completeness='suite'), 'BIAS_DC')
            self.assertIn('VCO_BIAS_REP (VCO_BIAS_VR VCO_BIAS_VR VCO_BIAS_VDDR VCO_BIAS_VDDR) demo_nmos lr=2.4e-07 wr=2e-06 nr=27',
                          view['suite_test']['stimulus']['spectre'])
        with TemporaryDirectory() as tmp:       # current source without a replica description: no BIAS_DC
            data = request(Path(tmp))
            del data['structure']['bias']['replica']
            spec = to_spec(data, completeness='suite')
            self.assertNotIn('BIAS_DC', suite.test_names(spec))
            self.assertIn('replica', next(r['reason'] for r in spec['suite']['excluded'] if r['test'] == 'BIAS_DC'))

    def test_cm2f_without_a_scheme_name(self):
        """Scheme stated (other than none), scheme none, no name with modes, no name without modes."""
        modes = STRUCTURES['current_source']['cm_modes']
        core = STRUCTURES['current_source']['core']
        cases = [(dict(two_f=dict(scheme='ratio'), cm_modes=modes, core=core), True, '2f scheme ratio'),
                 (dict(two_f=dict(scheme='none'), cm_modes=modes, core=core), False, None),
                 (dict(cm_modes=modes, core=core), True, 'the structure declares common-mode modes'),
                 (dict(cm_modes=[], core=core), False, None)]
        for structure, present, why in cases:
            with TemporaryDirectory() as tmp:
                data = request(Path(tmp))
                data['structure'] = copy.deepcopy(dict(structure))
                if 'two_f' not in structure:
                    data['structure']['two_f'] = {'sweep_register': None}
                spec = to_spec(data, completeness='suite')
                self.assertEqual('CM2F_AC' in suite.test_names(spec), present, structure)
                z2 = [o for o in spec['outputs'] if o['name'].startswith('VCO_HB_Z2_')]
                self.assertEqual(len(z2), 2 if present else 0, structure)
                self.assertEqual(any(c['group'] == 'CM2F' for c in spec['suite']['corners']), present)
                if present:
                    self.assertEqual(next(t for t in spec['suite']['tests'] if t['name'] == 'CM2F_AC')['why'], why)
                else:
                    self.assertEqual(spec['suite']['structure']['two_f']['scheme'], 'none')

    def test_swept_register_without_a_scheme_name(self):
        def bank(second):
            return dict(register='aux', spectre=dict(subckt='CT_aux', terminals=['n', 'p', 'bit3', 'bit2', 'bit1', 'bit0', 'vdd', 'vss']),
                        maestro=dict(cell='VCO_CT_AUX', terminals={'P': 'p', second: 'n', 'AUX<3:0>': 'bits', 'VDD': 'vdd', 'VSS': 'vss'}),
                        vcm='VDD*0.5', logic_supply='VDDB')

        def build(banks, two_f=None):
            with TemporaryDirectory() as tmp:
                data = request(Path(tmp))
                del data['structure']['two_f']
                if banks:
                    data['structure']['banks'] = banks
                if two_f is not None:
                    data['structure']['two_f'] = two_f
                spec = to_spec(data, completeness='suite')
                validate(spec)
                return next(t for t in spec['suite']['tests'] if t['name'] == 'CM2F_AC'), spec

        for second, swept in (('RTN', 'aux'), ('B0_RTN', 'aux'), ('N', None)):
            test, spec = build([bank(second)])
            self.assertEqual(test['sweep_register'], swept, second)
            codes = next(c for c in spec['suite']['corners'] if c['group'] == 'CM2F')['variables'].get('AUX_CODE')
            self.assertEqual(len(str(codes).split()) == 16, swept == 'aux', second)
        self.assertEqual(build(None, {'sweep_register': 'aux'})[0]['sweep_register'], 'aux')
        self.assertEqual(build([bank('RTN')], {'sweep_register': None})[0]['sweep_register'], None)
        for banks in (None, [bank('X')]):
            with self.assertRaisesRegex(ValueError, 'two_f.sweep_register: required'):
                build(banks)

    def test_structure_is_validated(self):
        cases = [(lambda s: s['bias'].update(scheme='magic'), 'bias.scheme'),
                 (lambda s: s['two_f'].update(scheme='magic'), 'two_f.scheme'),
                 (lambda s: s['cm_modes'][0].update(nodes={}), 'nodes'),
                 (lambda s: s['cm_modes'][0].update(ref='OUTP'), 'reference node'),
                 (lambda s: s['cm_modes'][0]['nodes'].update(OUTP=0), 'weight'),
                 (lambda s: s.update(cm_modes=[]), 'at least one mode'),
                 (lambda s: s['bias'].update(variable='NOPE'), 'bias.variable'),
                 (lambda s: s['bias']['replica'].update(terminals=['source']), 'terminals'),
                 (lambda s: s['bias']['replica'].update(parameters='w=1\nX (a b) bad'), 'parameters'),
                 (lambda s: s['bias']['replica']['sweep'].update(step=0), 'sweep'),
                 (lambda s: s['two_f'].update(sweep_register='nope'), 'sweep_register'),
                 (lambda s: s.update(surprise=1), 'unknown field')]
        for mutate, message in cases:
            with TemporaryDirectory() as tmp:
                data = request(Path(tmp))
                mutate(data['structure'])
                with self.assertRaisesRegex(ValueError, message):
                    to_spec(data, completeness='suite')

    def test_sealed_plan_rejects_edits(self):
        with TemporaryDirectory() as tmp:
            spec = self.spec(tmp)
            for mutate in (lambda s: s['suite']['tests'].pop(),
                           lambda s: s['suite']['corners'][0]['variables'].update(MAIN_CODE=3),
                           lambda s: s['suite']['extract'].pop('VCO_START_OSC'),
                           lambda s: s['suite']['extract'].update(VCO_HB_F0_Hz='__import__("os")'),
                           lambda s: s['maestro'].update(test='OTHER'),
                           lambda s: s['analyses'][0]['parameters'].update(maxharms=['15']),
                           lambda s: s['suite']['corners'][0].update(group='NOPE'),
                           lambda s: s.pop('suite')):
                changed = copy.deepcopy(spec)
                mutate(changed)
                self.assertTrue(validate(changed))
            lower = to_spec(request(Path(tmp) / 'b'), completeness='L-c')
            lower['suite'] = spec['suite']
            self.assertTrue(validate(lower))

    def test_lower_levels_ignore_the_suite_sections(self):
        with TemporaryDirectory() as tmp:
            data = request(Path(tmp), pvt=copy.deepcopy(PVT), netlist=dict(generated_dir='/gen', file='circuit.scs'))
            for level in ('L-b', 'L-c', 'L-e'):
                spec = to_spec(copy.deepcopy(data), completeness=level)
                self.assertEqual(validate(spec), [])
                self.assertNotIn('suite', spec)
                self.assertEqual(spec['source']['generated_dir'], '/gen')
            spec = to_spec(copy.deepcopy(data), completeness='L-c')
            self.assertEqual(spec['analyses'][0]['parameters']['oscmethod'], 'twotier')
            self.assertEqual(spec['initial_conditions'], {'OUTP': 1.0005, 'OUTN': 0.9995})


class MaestroSetupTests(unittest.TestCase):
    def test_setup_creates_every_test_and_scopes_the_corners(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = to_spec(request(root, pvt=copy.deepcopy(PVT), delivery=dict(codes=[0, 15])), completeness='suite')
            body = suite_setup(spec, root)
            validate_skill(body)
            for name in suite.test_names(spec):
                self.assertEqual(body.count('maeCreateTest("%s" ?lib "WORK" ?cell "VCO_TB" ?view "config"' % name), 1)
            # codes are global variables, set once; other variables belong to their test
            self.assertEqual(body.count('maeSetVar("MAIN_CODE" "10" ?session s)'), 1)
            self.assertIn('maeSetVar("VDD" "1.0" ?typeValue list("OSC_HB") ?session s)', body)
            self.assertIn('maeSetVar("VDD" "(1.0)*((1-min(1,abs(CM2F_EXC-2))))" ?typeValue list("CM2F_AC") ?session s)', body)
            self.assertIn('maeSetVar("CM2F_EXC" "0 1 2" ?typeValue list("CM2F_AC") ?session s)', body)
            self.assertIn('maeSetAnalysis("OSC_START" "tran" ?enable t', body)
            self.assertIn('maeSetAnalysis("CM2F_AC" "ac" ?enable t', body)
            self.assertIn('maeSetAnalysis("BIAS_DC" "dc" ?enable t', body)
            self.assertIn('maeSetCorner("CODE_00" ?enabled t ?disableTests list("CM2F_AC" "BIAS_DC") ?session s)', body)
            self.assertIn('maeSetCorner("CM2F_15" ?enabled t ?disableTests list("OSC_HB" "OSC_PN" "OSC_START" "BIAS_DC") ?session s)', body)
            self.assertIn('maeSetCorner("PVT_H1" ?enabled t ?disableTests list("OSC_START" "CM2F_AC") ?session s)', body)
            self.assertIn('tbgenCornerModels(s "PVT_H1" list(list("/pdk/models.scs" "ss")))', body)
            self.assertNotIn('tbgenCornerModels(s "PVT_TT_25_0"', body)
            self.assertIn('maeSetVar("temperature" "80" ?typeName "corner" ?typeValue list("PVT_H1") ?session s)', body)
            # each test has its own stimulus file: start-up kick, injection sources, replica
            self.assertIn('"stimulusFile" list("%s")' % (root / 'suite-CM2F_AC.scs'), body)
            self.assertIn('"stimulusFile" list("%s")' % (root / 'suite-OSC_PN.scs'), body)
            self.assertEqual(stimulus_text(suite.test_view(spec, 'OSC_START')), 'simulator lang=spectre\nic OUTP=VDD+0.0005 OUTN=VDD-0.0005\n')
            self.assertEqual(stimulus_text(suite.test_view(spec, 'OSC_PN')),
                             'simulator lang=spectre\nic OUTP=VDD+0.0005 OUTN=VDD-0.0005\nsave DUT.GM.MN1:1 DUT.GM.MN2:1\n'
                             + 'save VDC VDC_SRC:p REG_main:4 REG_main:3 REG_main:2 REG_main:1 '
                             'MAIN\\\\<0\\\\> MAIN\\\\<1\\\\> MAIN\\\\<2\\\\> MAIN\\\\<3\\\\> REG_aux:4 REG_aux:3 REG_aux:2 REG_aux:1 '
                             'AUX\\\\<0\\\\> AUX\\\\<1\\\\> AUX\\\\<2\\\\> AUX\\\\<3\\\\>\n')
            self.assertIn('getData("DUT.GM.MN1:1" ?result "hb_fd")', json.dumps(spec['outputs']).replace('\\"', '"'))
            self.assertIn('hbi("DUT.MN1:1",2)', spec['suite']['extract']['VCO_HB_Z2_MAG_OHM'])

    def test_mco_profile_and_delivery_stay_on_the_primary_test(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = to_spec(request(root, mco=True), completeness='suite')
            self.assertEqual(validate(spec), [])
            self.assertEqual(spec['mco']['level'], 'L-e')
            view = suite.delivery_view(spec)
            self.assertEqual((view['completeness'], validate(view)), ('L-e', []))
            self.assertIn('mco', suite.test_view(spec, 'OSC_PN'))
            self.assertIn('delivery', suite.test_view(spec, 'OSC_PN'))
            self.assertNotIn('mco', suite.test_view(spec, 'OSC_HB'))
            names = [c['name'] for c in suite.test_view(spec, 'OSC_PN')['corners']]
            for row in spec['mco']['corners'].values():
                self.assertIn(row['name'], names)
            validate_skill(suite_setup(spec, root))


class CommandLineTests(unittest.TestCase):
    def test_suite_level_and_catalog(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'request.json').write_text(json.dumps(request(root)))
            run = lambda *args: subprocess.run([sys.executable, '-B', '-m', 'vco_tbgen', *args], cwd=ROOT, capture_output=True, text=True)
            made = run('from-design-lab', str(root / 'request.json'), '--level', 'suite', '--output', str(root / 'spec.json'))
            self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
            shown = run('catalog', str(root / 'spec.json'))
            self.assertEqual(shown.returncode, 0, shown.stdout + shown.stderr)
            catalog = json.loads(shown.stdout)
            self.assertEqual([row['test'] for row in catalog['tests']], ['OSC_HB', 'OSC_PN', 'OSC_START', 'CM2F_AC', 'BIAS_DC'])
            planned = run('plan', str(root / 'spec.json'), '--level', 'suite')
            self.assertEqual(json.loads(planned.stdout)['status'], 'ready')


class SavedSetupTests(unittest.TestCase):
    """Coverage of a suite run reads the saved setup: corner scope per test and corner model sections."""

    def setup(self, root):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_result_qualification import saved_setup
        saved_setup(root)
        sdb = Path(root) / 'maestro.sdb'
        sdb.write_text(sdb.read_text().replace(
            '<corner enabled="1">TT</corner>',
            '<corner enabled="1">TT<disabledtests><test>OTHER</test></disabledtests></corner>'
            '<corner enabled="1">ONLY_OTHER<disabledtests><test>COPY</test></disabledtests></corner>'
            '<corner enabled="1">PVT_SS<vars><var>temperature<value>80</value></var></vars><models>'
            '<model>m0<modeltest>All</modeltest><modelblock>Global</modelblock><modelfile>/pdk/rf.scs</modelfile>'
            '<modelsection>ss_rf</modelsection></model>'
            '<model>m1<modeltest>All</modeltest><modelblock>Global</modelblock><modelfile>/pdk/sw.scs</modelfile>'
            '<modelsection></modelsection></model></models></corner>'))
        return dict(mode='create_new', maestro={'test': 'COPY'}, analyses=[], suite_test=dict(name='COPY'))

    def test_corner_scope_and_model_sections(self):
        from vco_tbgen.effective import effective_spec, verify_coverage
        with TemporaryDirectory() as tmp:
            spec = self.setup(tmp)
            effective = effective_spec(spec, tmp)
            self.assertEqual([c['name'] for c in effective['corners']], ['TT', 'PVT_SS', 'LOW'])
            pvt = effective['corners'][1]
            self.assertEqual(pvt['models'], [['/pdk/rf.scs', 'ss_rf'], ['/pdk/sw.scs', '']])
            expected = expected_conditions(effective)
            self.assertEqual(len(expected), 6)        # CODE = "10 11" in three corners
            points = []
            for i, condition in enumerate(expected):
                values = dict(condition['variables'])
                if condition['corner'] == 'PVT_SS':
                    values['corModelSpec'] = '(("/pdk/rf.scs" "ss_rf") ("/pdk/sw.scs" ""))'
                points.append(dict(condition, variables=values, point_id=i, test='COPY'))
            self.assertEqual(verify_coverage(points, expected, 'COPY')[0]['matched'], 6)
            wrong = [dict(p, variables=dict(p['variables'], corModelSpec='(("/pdk/rf.scs" "tt_rf") ("/pdk/sw.scs" ""))'))
                     if p['corner'] == 'PVT_SS' else p for p in points]
            self.assertEqual(verify_coverage(wrong, expected, 'COPY')[0]['matched'], 4)
            # a single-test spec keeps the qualified corner format: these settings stay unsupported there
            with self.assertRaisesRegex(ValueError, 'unsupported corner setting'):
                effective_spec({k: v for k, v in spec.items() if k != 'suite_test'}, tmp)

    def test_run_script_selects_corners_and_restores(self):
        from vco_tbgen.runner import run_script
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = to_spec(request(root, delivery=dict(codes=[0, 8, 15])), completeness='suite')
            view = suite.test_view(spec, 'OSC_HB', corners=['CODE_08'])
            plain = run_script(view, root)
            self.assertNotIn('tbgenCornersBefore', plain)
            view['suite_test']['run'] = dict(corners=['CODE_08'], variables={'VCO_HB_HARMS': '21'})
            script = run_script(view, root)
            validate_skill(script)
            self.assertIn('tbgenCornersBefore=maeGetSetup(?typeName "corners" ?enabled t ?session s)', script)
            self.assertIn('if(member(tbgenCorner list("CODE_08")) then t else nil)', script)
            self.assertIn('if(member(tbgenCorner tbgenCornersBefore) then t else nil)', script)
            self.assertIn('maeSetVar("VCO_HB_HARMS" "21" ?typeValue list("OSC_HB") ?session s)', script)
            self.assertIn('maeSetVar("VCO_HB_HARMS" tbgenVarBefore_VCO_HB_HARMS ?typeValue list("OSC_HB") ?session s)', script)
            self.assertLess(script.index('tbgenVarBefore_VCO_HB_HARMS=maeGetVar'), script.index('maeRunSimulation'))
            self.assertLess(script.index('maeRunSimulation'), script.index('maeSetVar("VCO_HB_HARMS" tbgenVarBefore_VCO_HB_HARMS'))


if __name__ == '__main__':
    unittest.main()
