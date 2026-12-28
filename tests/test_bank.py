"""Stand-alone capacitor bank tests (BANK_AC), the bias replica on a tail-resistor array, the start-up verdict."""
import copy
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_suite import PVT, request  # noqa: E402
from test_spectre import CIRCUIT, fake_solver, generated  # noqa: E402

from vco_tbgen import extract, spectre, suite
from vco_tbgen.effective import expected_conditions
from vco_tbgen.native import validate_skill
from vco_tbgen.request import to_spec
from vco_tbgen.schematic import create_design
from vco_tbgen.spec import plan, validate
from vco_tbgen.suite_maestro import stimulus_text, suite_setup

BANKS = [
    dict(register='main', spectre=dict(subckt='CT_R3_main', terminals=['n', 'p', 'bit3', 'bit2', 'bit1', 'bit0', 'vdd', 'vss']),
         maestro=dict(cell='VCO_CT_MAIN', terminals={'P': 'p', 'N': 'n', 'MAIN<3:0>': 'bits', 'VDD': 'vdd', 'VSS': 'vss'}),
         vcm='VDD*0.5', logic_supply='VDDB'),
    # a split export: one P / N pair per bit; a second bank at its own frequency
    dict(register='aux', spectre=dict(subckt='CT_R3_aux', terminals=['n', 'p', 'bit3', 'bit2', 'bit1', 'bit0', 'vdd', 'vss']),
         maestro=dict(cell='VCO_CT_AUX', terminals={'B3_P': 'p', 'B3_N': 'n', 'B2_P': 'p', 'B2_N': 'n', 'B1_P': 'p', 'B1_N': 'n',
                                                   'B0_P': 'p', 'B0_N': 'n', 'AUX<3:0>': 'bits', 'VDD': 'vdd', 'VSS': 'vss'}),
         vcm=0.5, logic_supply='VDDB', frequency_hz=18e9),
]
ARRAY = dict(cell='VCO_BIAS_TR_N', terminals=['source', 'ground', 'bit2', 'bit1', 'bit0', 'logic', 'ground'], bits=3,
             devices=2, code_variable='AUX_CODE', logic_supply='VDDB')


def bank_request(root, banks=BANKS, **extra):
    data = request(Path(root), **extra)
    data['structure']['banks'] = copy.deepcopy(banks)
    return data


class BankCatalogueTests(unittest.TestCase):
    def spec(self, root, **extra):
        return to_spec(bank_request(root, **extra), completeness='suite')

    def test_one_test_per_bank(self):
        with TemporaryDirectory() as tmp:
            spec = self.spec(tmp, pvt=copy.deepcopy(PVT))
            self.assertEqual(validate(spec), [])
            self.assertEqual(plan(spec)['status'], 'ready')
            self.assertEqual(suite.test_names(spec), ['OSC_HB', 'OSC_PN', 'OSC_START', 'CM2F_AC', 'BIAS_DC', 'BANK_AC', 'BANK_AC_AUX'])
            self.assertEqual(spec['suite']['excluded'], [])
            main, aux = (suite.test_view(spec, name) for name in ('BANK_AC', 'BANK_AC_AUX'))
            self.assertEqual([o['name'] for o in main['outputs']],
                             ['VCO_BANK_Y_S', 'VCO_BANK_C_F', 'VCO_BANK_Q', 'VCO_BANK_G_S', 'VCO_BANK_C_RATIO', 'VCO_BANK_DC_LSB_F',
                              'VCO_BANK_Q_MIN', 'VCO_BANK_Q_MAX', 'VCO_BANK_F_Hz'])
            self.assertEqual([main['suite_test']['kinds'][n] for n in ('VCO_BANK_C_F', 'VCO_BANK_Q', 'VCO_BANK_G_S', 'VCO_BANK_C_RATIO')],
                             ['waveform', 'waveform', 'waveform', 'scalar'])
            for output in main['outputs']:
                validate_skill(output['expression'])
                self.assertIsNone(extract.check(main['suite_test']['extract'][output['name']]))
                self.assertTrue(output['unit'] and output['description'])
            # the same output definitions for every bank: the top code and the frequency are test variables
            self.assertEqual(main['suite_test']['extract'], aux['suite_test']['extract'])
            self.assertEqual({k: main['variables'][k] for k in ('VCO_BANK_CODE', 'VCO_BANK_TOP', 'VCO_BANK_F', 'VCO_BANK_VCM', 'VCO_BANK_VLOG')},
                             {'VCO_BANK_CODE': '0', 'VCO_BANK_TOP': '15', 'VCO_BANK_F': '9000000000', 'VCO_BANK_VCM': 'VDD*0.5',
                              'VCO_BANK_VLOG': 'VDDB'})
            self.assertEqual((aux['variables']['VCO_BANK_F'], aux['variables']['VCO_BANK_VCM']), ('1.8e+10', '0.5'))
            # the code is swept inside the test: one AC analysis over the code at the frequency of the test
            ac = main['analyses'][0]
            self.assertEqual(ac['kind'], 'ac')
            self.assertEqual({k: ac['parameters'][k] for k in ('sweep', 'designVar', 'param', 'freq', 'start', 'stop', 'step')},
                             {'sweep': 'Design Variable', 'designVar': 'VCO_BANK_CODE', 'param': 'VCO_BANK_CODE', 'freq': 'VCO_BANK_F',
                              'start': '0', 'stop': 'VCO_BANK_TOP', 'step': '1'})
            self.assertEqual(main['initial_conditions'], {})
            self.assertEqual([s['name'] for s in main['saves']],
                             ['/VCO_BANK_VPA/PLUS', '/VCO_BANK_VNA/PLUS', '/VCO_BANK_VPB/PLUS', '/VCO_BANK_VNB/PLUS'])

    def test_corners(self):
        with TemporaryDirectory() as tmp:
            spec = self.spec(tmp, pvt=copy.deepcopy(PVT), delivery=dict(codes=[0, 15]))
            by_name = {c['name']: c for c in spec['suite']['corners']}
            self.assertEqual(by_name['BANK_NOM'], dict(name='BANK_NOM', enabled=True, variables={}, group='BANK',
                                                       tests=['BANK_AC', 'BANK_AC_AUX']))
            self.assertEqual(by_name['PVT_H1']['tests'], ['OSC_HB', 'OSC_PN', 'BIAS_DC', 'BANK_AC', 'BANK_AC_AUX'])
            self.assertNotIn('BANK_AC', by_name['CODE_00']['tests'])
            corners = [c['name'] for c in suite.test_view(spec, 'BANK_AC')['corners']]
            self.assertEqual((corners[-1], len(corners)), ('BANK_NOM', 31))
            # one point per corner: the code sweep is inside the analysis
            self.assertEqual(len(expected_conditions(suite.test_view(spec, 'BANK_AC', corners=['BANK_NOM', 'PVT_H1']))), 2)
        with TemporaryDirectory() as tmp:       # no bank description: no bank test and no bank corner
            spec = to_spec(request(Path(tmp)), completeness='suite')
            self.assertNotIn('BANK_NOM', [c['name'] for c in spec['suite']['corners']])
            self.assertIn(dict(test='BANK_AC', reason='the request describes no capacitor bank (structure.banks)'), spec['suite']['excluded'])

    def test_fixture_of_both_back_ends(self):
        with TemporaryDirectory() as tmp:
            spec = self.spec(tmp)
            main, aux = (next(t for t in spec['suite']['tests'] if t['name'] == name) for name in ('BANK_AC', 'BANK_AC_AUX'))
            lines = main['stimulus']['spectre']
            bit1 = 'VCO_BANK_VLOG*(floor((VCO_BANK_CODE+0.5)/2)-2*floor((VCO_BANK_CODE+0.5)/4))'
            self.assertEqual(lines[:5], ['VCO_BANK_VDD_SRC (VCO_BANK_VDD 0) vsource dc=VCO_BANK_VLOG type=dc',
                                         'VCO_BANK_VPA (VCO_BANK_PA 0) vsource dc=VCO_BANK_VCM mag=1 type=dc',
                                         'VCO_BANK_VNA (VCO_BANK_NA 0) vsource dc=VCO_BANK_VCM mag=0 type=dc',
                                         'VCO_BANK_VPB (VCO_BANK_PB 0) vsource dc=VCO_BANK_VCM mag=0 type=dc',
                                         'VCO_BANK_VNB (VCO_BANK_NB 0) vsource dc=VCO_BANK_VCM mag=1 type=dc'])
            self.assertIn('VCO_BANK_VB1 (VCO_BANK_B\\<1\\> 0) vsource dc=%s type=dc' % bit1, lines)
            self.assertEqual(lines[-2:], ['VCO_BANK_A (VCO_BANK_NA VCO_BANK_PA VCO_BANK_B\\<3\\> VCO_BANK_B\\<2\\> VCO_BANK_B\\<1\\> '
                                          'VCO_BANK_B\\<0\\> VCO_BANK_VDD 0) CT_R3_main',
                                          'VCO_BANK_B (VCO_BANK_NB VCO_BANK_PB VCO_BANK_B\\<3\\> VCO_BANK_B\\<2\\> VCO_BANK_B\\<1\\> '
                                          'VCO_BANK_B\\<0\\> VCO_BANK_VDD 0) CT_R3_main'])
            self.assertEqual(main['stimulus']['maestro'], [])
            # the Maestro fixture: its own design cell with the same instances, connected by terminal name
            design = main['design']
            self.assertEqual(design['cell'], 'VCO_TB_BANK_AC')
            by_name = {row['name']: row for row in design['instances']}
            self.assertEqual(by_name['VCO_BANK_VPA'], dict(name='VCO_BANK_VPA', master=['analogLib', 'vsource', 'symbol'],
                                                         terminals={'PLUS': 'VCO_BANK_PA', 'MINUS': '0'},
                                                         properties={'srcType': 'dc', 'vdc': 'VCO_BANK_VCM', 'acm': '1'}))
            self.assertEqual(by_name['VCO_BANK_VB1']['properties'], {'srcType': 'dc', 'vdc': bit1})
            self.assertEqual(by_name['VCO_BANK_A'], dict(name='VCO_BANK_A', master=['WORK', 'VCO_CT_MAIN', 'symbol'], properties={},
                                                       terminals={'P': 'VCO_BANK_PA', 'N': 'VCO_BANK_NA', 'VDD': 'VCO_BANK_VDD', 'VSS': '0',
                                                                  'MAIN<3:0>': 'VCO_BANK_B<3>,VCO_BANK_B<2>,VCO_BANK_B<1>,VCO_BANK_B<0>'}))
            # split export: every per-bit terminal pair on the two terminals of the bank
            split = {row['name']: row for row in aux['design']['instances']}['VCO_BANK_B']['terminals']
            self.assertEqual({split[k] for k in ('B3_P', 'B2_P', 'B1_P', 'B0_P')}, {'VCO_BANK_PB'})
            self.assertEqual({split[k] for k in ('B3_N', 'B0_N')}, {'VCO_BANK_NB'})
            self.assertEqual(aux['design']['cell'], 'VCO_TB_BANK_AC_AUX')
            body, expected = create_design(spec, design, Path(tmp))
            validate_skill(body)
            self.assertIn('when(ddGetObj("WORK" "VCO_TB_BANK_AC") error("Refusing existing fixture cell VCO_TB_BANK_AC"))', body)
            self.assertIn('vcoStub(cv i "MAIN<3:0>" "VCO_BANK_B<3>,VCO_BANK_B<2>,VCO_BANK_B<1>,VCO_BANK_B<0>")', body)
            self.assertIn('vcoStub(cv i "VSS" "gnd!")', body)
            self.assertIn('dbReplaceProp(i "acm" "string" "1")', body)
            self.assertIn('hdbSetTopCellViewName(h "WORK" "VCO_TB_BANK_AC" "schematic")', body)
            self.assertIn(['VCO_BANK_A', 'P', 'VCO_BANK_PA'], expected)
            self.assertEqual(len(expected), 2 * (5 + 4) + 2 * 5)

    def test_maestro_setup_uses_the_fixture_cell(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = self.spec(root, pvt=copy.deepcopy(PVT), delivery=dict(codes=[0, 15]))
            body = suite_setup(spec, root)
            validate_skill(body)
            self.assertEqual(body.count('maeCreateTest("BANK_AC" ?lib "WORK" ?cell "VCO_TB_BANK_AC" ?view "config"'), 1)
            self.assertEqual(body.count('maeCreateTest("BANK_AC_AUX" ?lib "WORK" ?cell "VCO_TB_BANK_AC_AUX" ?view "config"'), 1)
            self.assertEqual(body.count('maeCreateTest("OSC_HB" ?lib "WORK" ?cell "VCO_TB" ?view "config"'), 1)
            self.assertIn('maeSetVar("VCO_BANK_VCM" "VDD*0.5" ?typeValue list("BANK_AC") ?session s)', body)
            self.assertIn('maeSetAnalysis("BANK_AC" "ac" ?enable t', body)
            self.assertIn('maeSetCorner("BANK_NOM" ?enabled t ?disableTests list("OSC_HB" "OSC_PN" "OSC_START" "CM2F_AC" "BIAS_DC") ?session s)', body)
            self.assertIn('maeSetCorner("CODE_00" ?enabled t ?disableTests list("CM2F_AC" "BIAS_DC" "BANK_AC" "BANK_AC_AUX") ?session s)', body)
            self.assertIn('maeSetCorner("PVT_H1" ?enabled t ?disableTests list("OSC_START" "CM2F_AC") ?session s)', body)
            self.assertIn('maeAddOutput("SAVE_/VCO_BANK_VPA/PLUS" "BANK_AC" ?outputType "terminal"', body)
            self.assertIsNone(stimulus_text(suite.test_view(spec, 'BANK_AC')))
            self.assertNotIn('suite-BANK_AC.scs', body)

    def test_bank_descriptions_are_validated(self):
        cases = [(lambda b: b[0].pop('spectre'), 'both netlists'),
                 (lambda b: b[0]['spectre'].update(terminals=['n', 'p', 'bit3', 'bit2', 'bit1', 'vdd', 'vss']), 'every bit exactly once'),
                 (lambda b: b[0]['spectre'].update(terminals=['n', 'p', 'bit3', 'bit2', 'bit1', 'bit0', 'bit0', 'vdd']), 'every bit exactly once'),
                 (lambda b: b[0]['maestro'].update(terminals={'P': 'p', 'N': 'n', 'MAIN<2:0>': 'bits', 'VDD': 'vdd'}), 'every bit exactly once'),
                 (lambda b: b[0]['maestro'].update(terminals={'P': 'p', 'N': 'q', 'MAIN<3:0>': 'bits', 'VDD': 'vdd'}), 'maestro'),
                 (lambda b: b[0].update(vcm='NOPE*0.5'), 'vcm'),
                 (lambda b: b[0].update(vcm='VDD*0.5; quit'), 'vcm'),
                 (lambda b: b[0].update(logic_supply=None), 'logic_supply'),
                 (lambda b: b[0].update(frequency_hz=-1), 'frequency_hz'),
                 (lambda b: b[0].update(register='nope'), 'bits'),
                 (lambda b: b[1].update(register='main'), 'one description per register'),
                 (lambda b: b[0].update(surprise=1), 'unknown field')]
        for mutate, message in cases:
            with TemporaryDirectory() as tmp:
                banks = copy.deepcopy(BANKS)
                mutate(banks)
                with self.assertRaisesRegex(ValueError, message):
                    to_spec(bank_request(tmp, banks=banks), completeness='suite')
        with TemporaryDirectory() as tmp:       # the sealed plan: a bank test cannot be dropped or renamed
            spec = self.spec(tmp)
            for mutate in (lambda s: s['suite']['tests'].pop(), lambda s: s['suite']['tests'][-1].update(name='BANK_AC_X'),
                           lambda s: s['suite']['structure']['banks'].pop()):
                changed = copy.deepcopy(spec)
                mutate(changed)
                self.assertTrue(validate(changed))


class BankSpectreTests(unittest.TestCase):
    def spec(self, root):
        data = bank_request(root, netlist=dict(generated_dir=str(generated(root)), file='circuit.scs'))
        data['runtime'] = dict(environment_script='/nonexistent/env.sh', timeout_seconds=60)
        return to_spec(data, completeness='suite')

    def test_netlist_has_the_bank_alone(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = self.spec(root)
            made = spectre.netlist(spec, 'BANK_AC', output=root / 'out', overrides={'VCO_BANK_F': '1.2e10'})
            text = Path(made['netlists'][0]['netlist']).read_text()
            lines = text.splitlines()
            self.assertIn(CIRCUIT.rstrip('\n'), text)                    # the subcircuits of the DUT netlist
            self.assertFalse(any(line.startswith(('DUT (', 'REG_', 'VDD_SRC ', 'ic ', 'ahdl_include')) for line in lines))
            self.assertIn('// Stand-alone fixture: no DUT instance', lines)
            self.assertIn('ac ac param=VCO_BANK_CODE freq=VCO_BANK_F start=0 stop=VCO_BANK_TOP step=1 annotate=status', lines)
            self.assertIn('save VCO_BANK_VPA:p VCO_BANK_VNA:p VCO_BANK_VPB:p VCO_BANK_VNB:p', lines)
            parameters = next(line for line in lines if line.startswith('parameters '))
            self.assertIn('VCO_BANK_F=1.2e10', parameters)
            self.assertLess(parameters.index(' VDD='), parameters.index('VCO_BANK_VCM=VDD*0.5'))
            self.assertEqual(len(made['netlists'][0]['points']), 1)
            self.assertEqual(made['netlists'][0]['points'][0]['files'], {'ac': 'psf/ac.ac'})

    def test_run_extracts_the_floating_admittance(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = self.spec(root)
            with patch.dict('os.environ', {'TBGEN_SPECTRE': fake_solver(root)}):
                result = spectre.run(spec, 'BANK_AC', output=root / 'run', wrapper=[])
            self.assertEqual((result['status'], result['issues']), ('completed', []))
            point, = result['points']
            self.assertEqual(point['analyses'], ['ac'])
            omega = 2 * math.pi * 9e9
            # the fake two-port: C(code) = 1 pF - 50 fF * code between the terminals, 0.1 mS, 200 fF to ground on each side;
            # floating admittance = G + j w (C + CG / 2)
            caps = [1e-12 - 5e-14 * code + 1e-13 for code in range(16)]
            curve = point['output_waveforms']['VCO_BANK_C_F']['curves'][0]['samples']
            self.assertEqual([row[0] for row in curve], [float(code) for code in range(16)])
            for (_code, value, imag), cap in zip(curve, caps):
                self.assertAlmostEqual(value / cap, 1.0, places=9)
                self.assertEqual(imag, 0.0)
            quality = point['output_waveforms']['VCO_BANK_Q']['curves'][0]['samples']
            self.assertAlmostEqual(quality[0][1] / (omega * caps[0] / 1e-4), 1.0, places=9)
            conductance = point['output_waveforms']['VCO_BANK_G_S']['curves'][0]['samples']
            self.assertAlmostEqual(conductance[7][1] / 1e-4, 1.0, places=9)
            admittance = point['output_waveforms']['VCO_BANK_Y_S']['curves'][0]['samples']
            self.assertAlmostEqual(admittance[15][2] / (omega * caps[15]), 1.0, places=9)
            values = {name: row['value'] for name, row in point['outputs'].items()}
            self.assertAlmostEqual(values['VCO_BANK_C_RATIO'] / (caps[0] / caps[15]), 1.0, places=9)
            self.assertAlmostEqual(values['VCO_BANK_DC_LSB_F'] / 5e-14, 1.0, places=9)
            self.assertAlmostEqual(values['VCO_BANK_Q_MIN'] / (omega * caps[15] / 1e-4), 1.0, places=9)
            self.assertAlmostEqual(values['VCO_BANK_Q_MAX'] / (omega * caps[0] / 1e-4), 1.0, places=9)
            self.assertEqual(values['VCO_BANK_F_Hz'], 9e9)
            self.assertEqual(result['coverage']['matched'], 1)


class ReplicaArrayTests(unittest.TestCase):
    def data(self, root, **array):
        data = request(Path(root))
        replica = data['structure']['bias']['replica']
        replica.update(terminals=['drain', 'gate', 'source', 'ground'], subckts=['subckt VCO_BIAS_inv IN OUT VDD VSS\nends VCO_BIAS_inv',
                                                                               'subckt VCO_BIAS_TR_N S R B2 B1 B0 VDD VSS\nends VCO_BIAS_TR_N'],
                       array=dict(copy.deepcopy(ARRAY), **array))
        return data

    def test_replica_carries_the_array(self):
        with TemporaryDirectory() as tmp:
            view = suite.test_view(to_spec(self.data(tmp), completeness='suite'), 'BIAS_DC')
            device = '(VCO_BIAS_VR VCO_BIAS_VR VCO_BIAS_RS 0) demo_nmos lr=2.4e-07 wr=2e-06 nr=27'
            bit = lambda k: '(floor((AUX_CODE+0.5)/%d)-2*floor((AUX_CODE+0.5)/%d))' % (2 ** k, 2 ** (k + 1))
            self.assertEqual(view['suite_test']['stimulus']['spectre'], [
                'VCO_BIAS_VDDR_SRC (VCO_BIAS_VDDR 0) vsource dc=VDD type=dc',
                'VCO_BIAS_VR_SRC (VCO_BIAS_VR 0) vsource dc=VCO_BIAS_VR type=dc',
                'subckt VCO_BIAS_inv IN OUT VDD VSS\nends VCO_BIAS_inv',
                'subckt VCO_BIAS_TR_N S R B2 B1 B0 VDD VSS\nends VCO_BIAS_TR_N',
                'VCO_BIAS_VDDL_SRC (VCO_BIAS_VDDL 0) vsource dc=VDDB type=dc',
                'VCO_BIAS_TB0_SRC (VCO_BIAS_TB0 0) vsource dc=(VDDB)*%s type=dc' % bit(0),
                'VCO_BIAS_TB1_SRC (VCO_BIAS_TB1 0) vsource dc=(VDDB)*%s type=dc' % bit(1),
                'VCO_BIAS_TB2_SRC (VCO_BIAS_TB2 0) vsource dc=(VDDB)*%s type=dc' % bit(2),
                'VCO_BIAS_REP ' + device, 'VCO_BIAS_REP1 ' + device,
                'VCO_BIAS_XTR (VCO_BIAS_RS 0 VCO_BIAS_TB2 VCO_BIAS_TB1 VCO_BIAS_TB0 VCO_BIAS_VDDL 0) VCO_BIAS_TR_N',
                'save VCO_BIAS_VR_SRC:p'])
            self.assertEqual(view['suite_test']['stimulus']['maestro'], view['suite_test']['stimulus']['spectre'])
            self.assertEqual(stimulus_text(view).count('subckt '), 2)

    def test_bit_expression_is_the_binary_digit(self):
        for code in range(16):
            for k in range(4):
                value = eval(suite.bit_expression('C', k), {'floor': math.floor, 'C': float(code)})
                self.assertEqual(value, (code >> k) & 1)

    def test_array_is_validated(self):
        cases = [(dict(terminals=['source', 'ground', 'bit2', 'bit1', 'logic', 'ground']), 'every bit once'),
                 (dict(style='thermometer'), 'binary'), (dict(code_variable='NOPE'), 'code_variable'),
                 (dict(devices=0), 'devices'), (dict(logic_supply='NOPE'), 'logic_supply'), (dict(bits=0), 'bits')]
        for change, message in cases:
            with TemporaryDirectory() as tmp:
                with self.assertRaisesRegex(ValueError, message):
                    to_spec(self.data(tmp, **change), completeness='suite')
        with TemporaryDirectory() as tmp:       # the replica must have a terminal on the array
            data = self.data(tmp)
            data['structure']['bias']['replica']['terminals'] = ['drain', 'gate', 'ground', 'ground']
            with self.assertRaisesRegex(ValueError, 'role source'):
                to_spec(data, completeness='suite')
        with TemporaryDirectory() as tmp:       # and a source terminal needs the array
            data = request(Path(tmp))
            data['structure']['bias']['replica']['terminals'] = ['drain', 'gate', 'source', 'ground']
            with self.assertRaisesRegex(ValueError, 'terminals'):
                to_spec(data, completeness='suite')


class StartVerdictTests(unittest.TestCase):
    def test_maestro_expression_counts_the_crossings(self):
        with TemporaryDirectory() as tmp:
            spec = to_spec(request(Path(tmp)), completeness='suite')
            view = suite.test_view(spec, 'OSC_START')
            expression = next(o['expression'] for o in view['outputs'] if o['name'] == 'VCO_START_OSC')
            validate_skill(expression)
            late = 'clip((VT("/OUTP")-VT("/OUTN")) 0.6*VAR("VCO_START_STOP") VAR("VCO_START_STOP"))'
            self.assertEqual(expression, 'if((((ymax(%s)-ymin(%s))/2)>=0.02) && cross(%s average(%s) 3 "rising")) 1 0)'.replace(
                '((ymax', '(((ymax', 1) % (late, late, late, late))
            # the same verdict as the extraction definition: amplitude and three rising crossings of the mean
            self.assertEqual(view['suite_test']['extract']['VCO_START_OSC'],
                             'started(clip(tranv("/OUTP")-tranv("/OUTN"),0.6*var("VCO_START_STOP"),var("VCO_START_STOP")),0.02,3)')

    def test_extraction_verdict(self):
        wave = lambda cycles, amplitude: extract.Wave([i / 1000 for i in range(1001)],
                                                      [amplitude * math.sin(2 * math.pi * cycles * i / 1000 - 0.3) for i in range(1001)])
        started = extract._functions(None)['started']
        self.assertEqual(started(wave(5, 0.5), 0.02, 3), 1.0)
        self.assertEqual(started(wave(2, 0.5), 0.02, 3), 0.0)       # large but fewer than three rising crossings
        self.assertEqual(started(wave(5, 0.01), 0.02, 3), 0.0)      # three crossings of a wave below the amplitude


class SplitHierarchyTests(unittest.TestCase):
    """A split (Active_TOP / Passive_TOP) native export: other paths below the DUT than the reference netlist."""

    def spec(self, root):
        data = request(Path(root))
        data['structure'].update(hierarchy='split', internal_nodes={'SN': {'spectre': 'SN', 'maestro': 'SN__GM'}},
                                 core=[dict(instance={'spectre': 'MN%d' % k, 'maestro': 'Active_TOP.GM.MN%d' % k},
                                            drain=drain, terminal='1') for k, drain in ((1, 'OUTP'), (2, 'OUTN'))])
        return to_spec(data, completeness='suite')

    def test_each_netlist_gets_its_own_paths(self):
        with TemporaryDirectory() as tmp:
            spec = self.spec(tmp)
            self.assertEqual(validate(spec), [])
            self.assertEqual(suite.node_paths('SN', spec, spec['suite']['structure']),
                             ('/DUT/SN__GM', 'DUT.SN', 'DUT.SN__GM', '/DUT/SN'))
            self.assertEqual(suite.node_paths('OUTP', spec, spec['suite']['structure']), ('/OUTP', 'OUTP', 'OUTP', '/OUTP'))
            # CM2F_AC: the injection reaches the reference node through the path of each netlist
            view = suite.test_view(spec, 'CM2F_AC')
            stimulus = view['suite_test']['stimulus']
            self.assertTrue(stimulus['spectre'][0].startswith('CM2F_I0 (DUT.SN OUTP) isource'))
            self.assertTrue(stimulus['maestro'][0].startswith('CM2F_I0 (DUT.SN__GM OUTP) isource'))
            self.assertEqual(stimulus['spectre'][-1], 'save DUT.SN OUTP OUTN')
            self.assertEqual(stimulus['maestro'][-1], 'save DUT.SN__GM OUTP OUTN')
            self.assertEqual([line.replace('DUT.SN__GM', 'DUT.SN') for line in stimulus['maestro']], stimulus['spectre'])
            self.assertIn('getData("/DUT/SN__GM" ?result "ac")', view['outputs'][0]['expression'])
            self.assertIn('acv("/DUT/SN")', view['suite_test']['extract']['VCO_CM2F_Z_OHM'])
            self.assertNotIn('SN__GM', view['suite_test']['extract']['VCO_CM2F_Z_OHM'])
            # Z2 of OSC_HB / OSC_PN: mode voltage against the reference node, core currents by the device paths
            view = suite.test_view(spec, 'OSC_HB')
            z2 = next(o['expression'] for o in view['outputs'] if o['name'] == 'VCO_HB_Z2_MAG_OHM')
            self.assertIn('getData("/DUT/SN__GM" ?result "hb_fd")', z2)
            self.assertIn('getData("DUT.Active_TOP.GM.MN1:1" ?result "hb_fd")', z2)
            definition = view['suite_test']['extract']['VCO_HB_Z2_MAG_OHM']
            self.assertIn('hbv("/DUT/SN",2)', definition)
            self.assertIn('hbi("DUT.MN1:1",2)', definition)
            self.assertEqual(view['suite_test']['stimulus'], {'maestro': ['save DUT.Active_TOP.GM.MN1:1 DUT.Active_TOP.GM.MN2:1',
                                                           'save VDC VDC_SRC:p REG_main:4 REG_main:3 REG_main:2 REG_main:1 '
                                                           'MAIN\\\\<0\\\\> MAIN\\\\<1\\\\> MAIN\\\\<2\\\\> MAIN\\\\<3\\\\> REG_aux:4 REG_aux:3 REG_aux:2 REG_aux:1 '
                                                           'AUX\\\\<0\\\\> AUX\\\\<1\\\\> AUX\\\\<2\\\\> AUX\\\\<3\\\\>'],
                                                              'spectre': ['save DUT.MN1:1 DUT.MN2:1']})
        with TemporaryDirectory() as tmp:       # a flat export: one stimulus for both netlists, as before
            spec = to_spec(request(Path(tmp)), completeness='suite')
            test = next(t for t in spec['suite']['tests'] if t['name'] == 'CM2F_AC')
            self.assertIsInstance(test['stimulus'], list)

    def test_start_up_kick_on_an_internal_node_follows_the_maestro_netlist(self):
        from vco_tbgen.suite_maestro import stimulus_text
        with TemporaryDirectory() as tmp:
            data = request(Path(tmp))
            data['structure'].update(hierarchy='split', internal_nodes={'SN': {'spectre': 'SN', 'maestro': 'SN__GM'}},
                                     core=[dict(instance={'spectre': 'MN%d' % k, 'maestro': 'Active_TOP.GM.MN%d' % k},
                                                drain=drain, terminal='1') for k, drain in ((1, 'OUTP'), (2, 'OUTN'))])
            data['initial_conditions'] = {'OUTP': 'VDD+0.0005', 'OUTN': 'VDD-0.0005', 'DUT.SN': 'VDD*0.5'}
            spec = to_spec(data, completeness='suite')
            self.assertEqual(validate(spec), [])
            view = suite.test_view(spec, 'OSC_START')
            # the reference netlist keeps the name of the request; the Maestro stimulus has the name of its netlist
            self.assertEqual(list(view['initial_conditions']), ['OUTP', 'OUTN', 'DUT.SN'])
            self.assertEqual(stimulus_text(view).splitlines()[1], 'ic OUTP=VDD+0.0005 OUTN=VDD-0.0005 DUT.SN__GM=VDD*0.5')
        with TemporaryDirectory() as tmp:       # a flat export, or a kick on ports only: nothing is added to the view
            data = request(Path(tmp))
            data['initial_conditions'] = {'OUTP': 'VDD+0.0005', 'OUTN': 'VDD-0.0005', 'DUT.SN': 'VDD*0.5'}
            view = suite.test_view(to_spec(data, completeness='suite'), 'OSC_START')
            self.assertNotIn('initial_conditions_maestro', view['suite_test'])
            self.assertEqual(stimulus_text(view).splitlines()[1], 'ic OUTP=VDD+0.0005 OUTN=VDD-0.0005 DUT.SN=VDD*0.5')


class SweptAcTests(unittest.TestCase):

    def test_ac_wave_over_a_swept_variable(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'ac.ac'
            path.write_text('HEADER\nTYPE\nSWEEP\n"VCO_BANK_CODE" "sweep"\nTRACE\nVALUE\n'
                            '"VCO_BANK_CODE" 0\n"V1:p" (1.0 2.0)\n"VCO_BANK_CODE" 1\n"V1:p" (3.0 4.0)\nEND\n')
            data = extract.PointData({'ac': path}, {})
            wave = extract.evaluate('aci("/V1/PLUS")', data)
            self.assertEqual((wave.x, wave.y), ([0.0, 1.0], [complex(1, 2), complex(3, 4)]))
            self.assertEqual(extract.scalar('imag(at(aci("V1:p"),1))', data), 4.0)


if __name__ == '__main__':
    unittest.main()
