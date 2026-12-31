"""Command-line Spectre back end: netlist text, backend-independent extraction, run and qualification.

The solver is replaced by a small script that writes ASCII PSF files of a known oscillator, so the whole
path (netlist -> process -> PSF -> outputs -> point results -> coverage) runs without a simulator.
"""
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_suite import PVT, request  # noqa: E402

from vco_tbgen import extract, psf, spectre, suite
from vco_tbgen.request import to_spec

ROOT = Path(__file__).resolve().parents[1]
CIRCUIT = '''subckt inv IN OUT VDD VSS
M0 (OUT IN VDD VDD) pch w=1u
ends inv

subckt VCO_TOP OUTN OUTP MAIN_B3 MAIN_B2 MAIN_B1 MAIN_B0 AUX_B3 AUX_B2 AUX_B1 AUX_B0 VDC VDD VSS \\
    VDDB
L1 (OUTP VDD) inductor l=1n
L2 (OUTN VDD) inductor l=1n
ends VCO_TOP
'''
FAKE_SOLVER = r'''#!%(python)s
"""Stand-in for spectre: writes the PSF files the netlist's analyses would produce."""
import math, os, re, sys
text = open('input.scs').read()
params = dict(re.findall(r'(\w+)=([^\s=]+)', next(l for l in text.splitlines() if l.startswith('parameters '))))
os.makedirs('psf', exist_ok=True)
def psf(name, axis, rows):
    with open('psf/' + name, 'w') as out:
        out.write('HEADER\n"PSFversion" "1.00"\nTYPE\nSWEEP\n"%%s" "sweep"\nTRACE\nVALUE\n' %% axis)
        for x, values in rows:
            out.write('"%%s" %%r\n' %% (axis, x))
            for key, value in values.items():
                out.write('"%%s" %%s\n' %% (key, '(%%r %%r)' %% (value.real, value.imag) if isinstance(value, complex) else repr(value)))
        out.write('END\n')
open('psf/started', 'w').write(str(os.getpid()))
if 'SLEEP_S' in params:
    import time
    time.sleep(float(params['SLEEP_S']))
f0 = 1.0e10 + 1.0e8 * float(params.get('MAIN_CODE', 0))
vdd = float(params['VDD']) if re.fullmatch(r'[0-9.e+-]+', params['VDD']) else 1.0
log = ['spectre (fake)']
if 'WARN_ME' in params:
    log += ['Warning from spectre during initial setup.', '    WARNING (CMI-2375): `DUT.MN1\': the bias is out of range.',
            '    WARNING (CMI-2375): `DUT.MN2\': the bias is out of range.',
            'Notice from spectre during HB analysis `hb\'.', '    Steady-state has not been detected (SPCRTRF-15310).']
if re.search(r'^hb ', text, re.M):
    harmonics = {0: (vdd, vdd, -2.5e-3, 0.0), 1: (0.5 + 0j, -0.5 + 0j, 0j, 1e-4 + 0j), 2: (0.01j, 0.01j, 0j, 2e-4j), 3: (0.02 + 0j, -0.02 + 0j, 0j, 0j)}
    psf('hb.fd.pss_hb', 'freq', [(k * f0, {'OUTP': complex(p), 'OUTN': complex(n), 'VDD': complex(vdd if k == 0 else 0), 'VDDB': complex(1.0 if k == 0 else 0),
                                           'VDD_SRC:p': complex(i), 'VDDB_SRC:p': complex(-1e-6 if k == 0 else 0), 'DUT.SN': complex(0.1 if k == 2 else 0),
                                           'DUT.MN1:1': complex(m), 'DUT.MN2:1': complex(m)})
                                 for k, (p, n, i, m) in harmonics.items()])
    log += ['Harmonic Balance Steady State Analysis `hb\'', '100%% of the nodes have reached steady-state after 20 ns', 'Fundamental frequency is %%g GHz.' %% (f0 / 1e9)]
if re.search(r'^hbnoise ', text, re.M):
    psf('hbnoise.pm.pnoise_hbnoise', 'relative frequency', [(o, {'out': 1e-3 / o}) for o in (1e4, 1e5, 1e6, 1e7)])
if re.search(r'^tran ', text, re.M):
    rows = [(i * 1e-12, {'OUTP': vdd + 0.4 * math.sin(2 * math.pi * f0 * i * 1e-12), 'OUTN': vdd - 0.4 * math.sin(2 * math.pi * f0 * i * 1e-12)}) for i in range(30001)]
    psf('tran.tran.tran', 'time', rows)
bank = re.search(r'^ac ac param=(\w+) freq=(\w+) start=0 stop=(\w+) step=1', text, re.M)
if bank:
    # a capacitor bank alone, two copies: C(code) between P and N with a conductance, CG from each terminal to ground
    omega = 2 * math.pi * float(params[bank.group(2)])
    rows = []
    for code in range(int(params[bank.group(3)]) + 1):
        b = complex(1e-4, omega * (1e-12 - 5e-14 * code))
        a = complex(0, omega * 2e-13)
        rows.append((float(code), {'VCO_BANK_VPA:p': -(a + b), 'VCO_BANK_VNA:p': b, 'VCO_BANK_VPB:p': b, 'VCO_BANK_VNB:p': -(a + b)}))
    psf('ac.ac', bank.group(1), rows)
elif re.search(r'^\s*ac ac ', text, re.M):
    import itertools
    sweeps = re.findall(r'(swp\d+) sweep param=(\w+) values=\[([^\]]*)\]', text)       # outermost first
    for combo in itertools.product(*(range(len(values.split())) for _n, _p, values in sweeps)):
        point = {param: values.split()[i] for (_n, param, values), i in zip(sweeps, combo)}
        prefix = ''.join('%%s-%%03d_' %% (name, i) for (name, _p, _v), i in zip(sweeps, combo))
        gain = 100.0 * (1 + int(point.get('CM2F_EXC', 0))) + float(point.get('AUX_CODE', 0))
        psf(prefix + 'ac.ac', 'freq', [(f, {'OUTP': complex(gain, f / 1e9), 'OUTN': complex(gain, f / 1e9), 'DUT.SN': 0j}) for f in (1e9, 1e10, 2e10, 4e10)])
if re.search(r'^dc dc ', text, re.M):
    psf('dc.dc', 'dc', [(v / 100.0, {'VCO_BIAS_VR_SRC:p': -1e-3 * (v / 100.0) ** 2}) for v in range(141)])
if 'FAIL_ME=1' in text:
    open('psf/spectre.out', 'w').write('\n'.join(log + ['spectre completes with 1 error, 0 warnings, and 0 notices.']) + '\n')
    sys.exit(1)
open('psf/spectre.out', 'w').write('\n'.join(log + ['spectre completes with 0 errors, 1 warning, and 0 notices.']) + '\n')
'''


def generated(root):
    gen = root / 'generated'
    gen.mkdir()
    (gen / 'circuit.scs').write_text(CIRCUIT)
    (gen / 'graph.json').write_text(json.dumps(dict(name='VCO_TOP')))
    (gen / 'registers.json').write_text(json.dumps([dict(name=reg, bits=4, pins_msb_first=['%s_B%d' % (reg.upper(), b) for b in (3, 2, 1, 0)])
                                                    for reg in ('main', 'aux')]))
    return gen


def suite_spec(root, **extra):
    data = request(root, netlist=dict(generated_dir=str(generated(root)), file='circuit.scs'), **extra)
    data['runtime'] = dict(environment_script='/nonexistent/env.sh', timeout_seconds=60)
    return to_spec(data, completeness='suite')


def fake_solver(root):
    path = root / 'fake-spectre'
    path.write_text(FAKE_SOLVER % dict(python=sys.executable))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


class NetlistTests(unittest.TestCase):
    def test_top_level_follows_the_maestro_netlist(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = suite_spec(root)
            made = spectre.netlist(spec, 'OSC_PN', output=root / 'out')
            text = Path(made['netlists'][0]['netlist']).read_text()
            lines = text.splitlines()
            self.assertIn('simulator lang=spectre', lines)
            self.assertIn('parameters VDD=1 VDC=0.54 MAIN_CODE=10 AUX_CODE=8 VDDB=1 VCO_F_GUESS=9000000000 VCO_HB_HARMS=7 '
                          'VCO_HB_TSTAB=6e-08 VCO_F0_REF=9000000000', lines)
            self.assertIn('include "/pdk/models.scs" section=tt', lines)
            self.assertIn(CIRCUIT.rstrip('\n'), text)
            # DUT ports in the subcircuit's order; register pins mapped through registers.json; ground is 0
            self.assertIn('DUT (OUTN OUTP MAIN\\<3\\> MAIN\\<2\\> MAIN\\<1\\> MAIN\\<0\\> AUX\\<3\\> AUX\\<2\\> AUX\\<1\\> AUX\\<0\\> VDC VDD 0 VDDB) VCO_TOP', lines)
            self.assertIn('REG_main (MAIN\\<3\\> MAIN\\<2\\> MAIN\\<1\\> MAIN\\<0\\> VDDB 0) vco_decimal_register_w4 WIDTH=4 DEC_CODE=MAIN_CODE INVERT=0', lines)
            self.assertIn('VDD_SRC (VDD 0) vsource dc=VDD type=dc', lines)
            self.assertIn('ic OUTP=VDD+0.0005 OUTN=VDD-0.0005', lines)
            self.assertIn('hb (OUTP OUTN) hb tstab=VCO_HB_TSTAB autosteady=yes oscic=lin fundfreqs=[VCO_F_GUESS] maxharms=[VCO_HB_HARMS] '
                          'errpreset=conservative tstabmethod=gear2only oscmethod=onetier saveinit=no annotate=status', lines)
            self.assertIn('hbnoise (OUTP OUTN) hbnoise sweeptype=relative relharmvec=[1] values=[10000.0 100000.0 1000000.0 10000000.0] '
                          'maxsideband=VCO_HB_HARMS noiseout=[pm] annotate=status', lines)
            self.assertIn('save OUTP OUTN VDD VDD_SRC:p VDDB VDDB_SRC:p DUT.SN DUT.MN1:1 DUT.MN2:1 '
                      'VDC_SRC:p VDC REG_main:4 REG_main:3 REG_main:2 REG_main:1 MAIN\\<0\\> MAIN\\<1\\> MAIN\\<2\\> MAIN\\<3\\> '
                      'REG_aux:4 REG_aux:3 REG_aux:2 REG_aux:1 AUX\\<0\\> AUX\\<1\\> AUX\\<2\\> AUX\\<3\\>', lines)
            self.assertTrue(lines[-1].startswith('ahdl_include "') and lines[-1].endswith('vco_decimal_register_w4.va"'))
            self.assertIn('V(bits[i],vss) <+', (root / 'out' / 'veriloga' / 'vco_decimal_register_w4.va').read_text())
            self.assertEqual(made['netlists'][0]['points'][0]['files'], {'hb': 'psf/hb.fd.pss_hb', 'hbnoise': 'psf/hbnoise.pm.pnoise_hbnoise'})
            # the instance names and the code parameters a Maestro input.scs has, for tools that read either
            for needle in ('DUT (', 'REG_main (', 'REG_aux (', 'DEC_CODE=MAIN_CODE', 'fundfreqs=['):
                self.assertIn(needle, text)

    def test_written_netlist_orders_dc_first_and_warns_about_a_model_group_file(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = to_spec(request(root, netlist=dict(generated_dir=str(generated(root)), file='circuit.scs')))
            spec['analyses'].append(dict(kind='dc', parameters={'saveOppoint': True}))
            spec['model_group_file'] = '/x/groups.sdb'
            made = spectre.netlist(spec, output=root / 'with')
            self.assertNotIn('warnings', made)
            lines = Path(made['netlists'][0]['netlist']).read_text().splitlines()
            first = {kind: next(i for i, line in enumerate(lines) if line.startswith(kind)) for kind in ('dc ', 'hb ', 'hbnoise ')}
            self.assertLess(first['dc '], first['hb '])
            self.assertLess(first['hb '], first['hbnoise '])
            spec['models'] = []
            warning, = spectre.netlist(spec, output=root / 'without')['warnings']
            self.assertIn('/x/groups.sdb', warning)

    def test_corners_overrides_and_sweeps(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = suite_spec(root, pvt=PVT, delivery=dict(codes=[0, 8, 15], lut={'8': {'aux': 5}}))
            view = suite.test_view(spec, 'OSC_HB')
            runs = spectre.build(view, corner=spectre.corner_of(view, 'PVT_H1'), overrides={'VCO_HB_HARMS': 21})
            self.assertEqual(len(runs), 1)
            text = runs[0]['text']
            self.assertIn('include "/pdk/models.scs" section=ss', text)
            self.assertNotIn('section=tt', text)
            self.assertIn(' temp=80 ', text)
            self.assertRegex(text, r'parameters .*VDD=0\.95 .*VCO_HB_HARMS=21')
            self.assertRegex(text, r'parameters .*MAIN_CODE=0 ')
            self.assertRegex(text, r'parameters .*VDC=0\.61')
            self.assertEqual(runs[0]['points'][0]['variables']['temperature'], 80.0)
            # a supply or temperature list of a large-signal test: one netlist per value (each its own HB)
            view = suite.test_view(spec, 'OSC_PN')
            runs = spectre.build(view, corner=spectre.corner_of(view, 'TEMP_08'))
            self.assertEqual([r['points'][0]['corner'] for r in runs], ['TEMP_08_0', 'TEMP_08_1', 'TEMP_08_2'])
            self.assertEqual([r['points'][0]['variables']['temperature'] for r in runs], [-40.0, 27.0, 125.0])
            self.assertIn('AUX_CODE=5', runs[0]['text'])
            # the small-signal test sweeps inside one run: excitation outside, the swept register inside
            view = suite.test_view(spec, 'CM2F_AC')
            runs = spectre.build(view, corner=spectre.corner_of(view, 'CM2F_08'))
            self.assertEqual(len(runs), 1)
            text = runs[0]['text']
            self.assertIn('swp0 sweep param=AUX_CODE values=[%s] {' % ' '.join(map(str, range(16))), text)
            self.assertIn('    swp1 sweep param=CM2F_EXC values=[0 1 2] {', text)
            self.assertIn('        ac ac start=0.3*VCO_F0_REF stop=4*VCO_F0_REF dec=200 annotate=status', text)
            self.assertIn('CM2F_I0 (DUT.SN OUTP) isource dc=0 mag=', text)
            self.assertNotIn('\nic ', text)
            # an expression parameter is written after the parameters it refers to
            parameters = next(l for l in text.splitlines() if l.startswith('parameters '))
            self.assertLess(parameters.index(' CM2F_EXC='), parameters.index(' VDD=(1.0)*'))
            self.assertEqual(len(runs[0]['points']), 48)
            # point 17 = register code 5 (outer sweep), excitation 2 (inner sweep); the corner's own list names it
            self.assertEqual(runs[0]['points'][17]['files'], {'ac': 'psf/swp0-005_swp1-002_ac.ac'})
            self.assertEqual((runs[0]['points'][17]['corner'], runs[0]['points'][17]['variables']['AUX_CODE'],
                              runs[0]['points'][17]['variables']['CM2F_EXC']), ('CM2F_08_5', 5.0, 2.0))
            view = suite.test_view(spec, 'BIAS_DC')
            text = spectre.build(view, corner=None)[0]['text']
            self.assertIn('dc dc param=VCO_BIAS_VR start=0 stop=1.4 step=0.002 annotate=status', text)
            self.assertIn('VCO_BIAS_REP (VCO_BIAS_VR VCO_BIAS_VR 0 0) demo_nmos lr=2.4e-07 wr=2e-06 nr=27', text)

    def test_missing_netlist_and_unmapped_port(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = suite_spec(root)
            spec['source'].pop('netlist'); spec['source'].pop('generated_dir')
            with self.assertRaisesRegex(ValueError, 'needs the DUT netlist'):
                spectre.netlist(spec, 'OSC_HB', output=root / 'a')
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = suite_spec(root)
            (root / 'generated' / 'registers.json').unlink()
            with self.assertRaisesRegex(ValueError, 'MAIN_B3 has no testbench port'):
                spectre.netlist(spec, 'OSC_HB', output=root / 'a')
            spec['source']['netlist']['port_map'] = {'%s_B%d' % (r, b): '%s<%d>' % (r, b) for r in ('MAIN', 'AUX') for b in range(4)}
            spectre.netlist(spec, 'OSC_HB', output=root / 'b')

    def test_relative_files_of_the_dut_netlist(self):
        """A netlist beside its S-parameter file (a post-layout netlist): the copy in input.scs names the file in full."""
        import tempfile
        from vco_tbgen.spectre import absolute_files, dut_source
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary).resolve()
            plain = 'subckt D A B\\\n C\nR0 (A B) resistor r=1k file=name\n// file="x.s2p"\nV (A 0) vsource file="/abs/w.txt"\nends D\n'
            self.assertEqual(absolute_files(plain, folder), plain)
            text = plain + ('subckt P A B\n    I0 (A 0 \\\n        B 0) nport \\\n        interp=bbspice file="r.s2p"\nI1 (A 0) nport '
                            'file=sub/r.s1p thermalnoise=yes\nends P\ninclude "m.scs" section=tt\nahdl_include "v.va"\n')
            (folder / 'dut.scs').write_text(text)
            got, name, ports, path = dut_source({'source': {'netlist': {'file': str(folder / 'dut.scs'), 'subckt': 'P'}}})
            self.assertEqual((name, ports, path), ('P', ['A', 'B'], folder / 'dut.scs'))
            want = text.replace('"r.s2p"', '"%s/r.s2p"' % folder).replace('sub/r.s1p', '"%s/sub/r.s1p"' % folder)
            want = want.replace('"m.scs"', '"%s/m.scs"' % folder).replace('"v.va"', '"%s/v.va"' % folder)
            self.assertEqual(got, want)

    def test_single_test_spec_is_written_too(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = request(root, netlist=dict(generated_dir=str(generated(root))))
            spec = to_spec(data, completeness='L-c')
            text = Path(spectre.netlist(spec, output=root / 'out')['netlists'][0]['netlist']).read_text()
            self.assertIn('oscmethod=twotier pinnoderank=1 pinnode=OUTP pinnodeminus=OUTN annotate=status', text)
            self.assertIn('ic OUTP=1.0005 OUTN=0.9995', text)
            view = spectre.view_of(spec)
            self.assertIn('VCO_HB_F0_Hz', view['suite_test']['extract'])


class ExtractionTests(unittest.TestCase):
    def data(self, root):
        (root / 'hb').write_text('HEADER\nVALUE\n"freq" 0\n"OUTP" (1.0 0)\n"OUTN" (1.0 0)\n"I:p" (-0.002 0)\n'
                                 '"freq" 1e10\n"OUTP" (0.3 0.4)\n"OUTN" (-0.3 -0.4)\n"I:p" (0 0)\n"freq" 2e10\n"OUTP" (0 0.02)\n"OUTN" (0 0.02)\n"I:p" (0 0)\nEND\n')
        (root / 'pm').write_text('HEADER\nVALUE\n"relative frequency" 1e6\n"out" 1e-7\n"M1" (\n1e-15\n3e-15\n)\nEND\n')
        (root / 'ac').write_text('HEADER\nVALUE\n"freq" 1e9\n"A" (1 0)\n"freq" 2e9\n"A" (3 2)\n"freq" 4e9\n"A" (1 0)\nEND\n')
        (root / 'dc').write_text('HEADER\nTYPE\nSWEEP\n"dc" "sweep"\nTRACE\nVALUE\n"dc" 0\n"V:p" -0\n"dc" 0.5\n"V:p" -1e-3\n"dc" 1\n"V:p" -4e-3\nEND\n')
        with (root / 'tran').open('w') as out:
            out.write('HEADER\nVALUE\n')
            for i in range(2001):
                out.write('"time" %r\n"P" %r\n"N" %r\n' % (i * 1e-12, 1 + 0.25 * math.sin(2 * math.pi * 1e10 * i * 1e-12), 1.0))
            out.write('END\n')
        return extract.PointData({k: root / k for k in ('hb', 'pm', 'ac', 'dc', 'tran')}, {'CODE': 3, 'STOP': 2e-9, 'VB': 0.75})

    def test_definitions_evaluate_on_psf(self):
        with TemporaryDirectory() as tmp:
            data = self.data(Path(tmp))
            value = lambda text: extract.scalar(text, data)
            self.assertEqual(value('f0()'), 1e10)
            self.assertAlmostEqual(value('mag(hbv("/OUTP",1)-hbv("/OUTN",1))'), 1.0)
            self.assertAlmostEqual(value('real(hbv("/OUTP",0))'), 1.0)
            self.assertAlmostEqual(value('0-real(hbi("/I/PLUS",0))'), 0.002)
            self.assertAlmostEqual(value('mag((hbv("/OUTP",2)+hbv("/OUTN",2))/2)'), 0.02)
            self.assertAlmostEqual(value('(10*log10(2)+20*log10(pm(1000000.0)/mag(hbv("/OUTP",1)-hbv("/OUTN",1))))'), 10 * math.log10(2) - 140)
            self.assertEqual(value('var("CODE")'), 3.0)
            self.assertEqual(value('real(hbv("/gnd!",1))'), 0.0)
            self.assertAlmostEqual(value('mag(at(acv("/A"),1.5e9))'), abs(complex(2, 1)))
            self.assertAlmostEqual(value('phase_deg(at(acv("/A"),2e9))'), math.degrees(math.atan2(2, 3)))
            self.assertEqual(value('xmax(mag(acv("/A")))'), 2e9)
            self.assertAlmostEqual(value('ymax(mag(acv("/A")))'), abs(complex(3, 2)))
            self.assertAlmostEqual(value('ind(var("CODE"),3)*2+ind(var("CODE"),4)*5'), 2.0)
            self.assertAlmostEqual(value('real(at(mag(dci("V:p")),var("VB")))'), 2.5e-3)
            late = 'clip(tranv("/P")-tranv("/N"),0.6*var("STOP"),var("STOP"))'
            self.assertAlmostEqual(value('crossfreq(%s)' % late), 1e10, delta=2e6)
            self.assertAlmostEqual(value('(ymax(%s)-ymin(%s))/2' % (late, late)), 0.25, places=3)
            self.assertEqual(value('started(%s,0.02,3)' % late), 1.0)
            self.assertEqual(value('started(%s,0.5,3)' % late), 0.0)
            self.assertEqual(len(extract.waveform('mag(dci("V:p"))', data)), 3)
            self.assertEqual(extract.waveform('acv("/A")', data)[1], [2e9, 3.0, 2.0])
            for bad in ('hbv("/MISSING",1)', 'pm(12345.0)', 'var("NOPE")', 'acv("/A")', '1/0', 'hbv("/OUTP",1)'):
                with self.assertRaises(extract.ExtractionError, msg=bad):
                    extract.scalar(bad, data)
            with self.assertRaises(ValueError):       # no device STRUCT declared: nothing is misread as a device
                psf.noise_contributions(Path(tmp) / 'pm', 1e6)

    def test_language_is_closed(self):
        for bad in ('__import__("os")', 'open("/etc/passwd")', 'f0.__class__', '[1,2]', 'lambda: 1', 'f0() if 1 else 2', 'var(name="x")', 'x'):
            self.assertIsNotNone(extract.check(bad), bad)
        self.assertIsNone(extract.check('mag(hbv("/OUTP",1))+2*f0()'))


class RunTests(unittest.TestCase):
    def run_test(self, root, spec, test, **kw):
        with patch.dict(os.environ, {'TBGEN_SPECTRE': fake_solver(root) if not (root / 'fake-spectre').exists() else str(root / 'fake-spectre')}):
            return spectre.run(spec, test, wrapper=[], **kw)

    def test_oscillator_points_have_the_maestro_structure_and_names(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = suite_spec(root, delivery=dict(codes=[0, 8, 15]))
            result = self.run_test(root, spec, 'OSC_PN', corners=['nominal', 'CODE_15', 'PUSH_08'], parallel=3, output=root / 'run')
            self.assertEqual((result['schema'], result['backend'], result['status'], result['issues']), ('vco-tbgen.run.v1', 'spectre', 'completed', []))
            self.assertEqual(result['coverage']['matched'], 5)
            self.assertEqual(sorted(p['corner'] for p in result['points']), ['CODE_15', 'PUSH_08_0', 'PUSH_08_1', 'PUSH_08_2', 'nominal'])
            point = next(p for p in result['points'] if p['corner'] == 'CODE_15')
            self.assertEqual(point['schema'], 'vco-tbgen.point-result.v1')
            self.assertEqual((point['test'], point['native_status'], point['completion']['state']), ('OSC_PN', 'done', 'completed'))
            self.assertEqual(point['variables']['MAIN_CODE'], 15)
            names = {o['name'] for o in spec['outputs']}
            self.assertEqual(set(point['outputs']), names)
            value = lambda name: point['outputs'][name]['value']
            self.assertEqual(value('VCO_HB_F0_Hz'), 1.15e10)
            self.assertAlmostEqual(value('VCO_HB_DIFF_PEAK_V'), 1.0)
            self.assertAlmostEqual(value('VCO_HB_VDD_SRC_PDC_W'), 2.5e-3)
            self.assertAlmostEqual(value('VCO_HB_PDC_TOTAL_W'), 2.5e-3 + 1e-6)
            self.assertAlmostEqual(value('VCO_HBNOISE_PN_1000000Hz_dBc_Hz'), 10 * math.log10(2) - 180)
            self.assertAlmostEqual(value('VCO_HBNOISE_FOM_1000000Hz_dB'), 20 * math.log10(1.15e10 / 1e6) - (10 * math.log10(2) - 180) - 10 * math.log10(2.501))
            self.assertAlmostEqual(value('VCO_HB_H3_RATIO'), 0.04)
            # Z2 = -(w.(V2 - V2(SN))) / ((w.I2)/(w.w)), w = (0.5, 0.5): -(0.01j - 0.1) / (2 * 2e-4j)
            self.assertAlmostEqual(value('VCO_HB_Z2_MAG_OHM'), abs(complex(0.1, -0.01)) / 4e-4)
            self.assertEqual(value('VCO_CODE_MAIN_CODE'), 15.0)
            self.assertEqual(point['steady_state']['status'], 'detected')
            self.assertAlmostEqual(point['carrier']['magnitude_v'], 1.0)
            push = sorted((p['variables']['VDD'], p['outputs']['VCO_HB_P_DC_V']['value']) for p in result['points'] if p['corner'].startswith('PUSH'))
            self.assertEqual(push, [(0.95, 0.95), (1.0, 1.0), (1.05, 1.05)])
            self.assertTrue((root / 'run' / 'run.json').is_file())
            self.assertFalse(list((root / 'run').rglob('*.ahdlSimDB')))
            # the delivery summary reads these points as it reads Maestro points
            from vco_tbgen.delivery import summarize
            codes = self.run_test(root, spec, 'OSC_PN', corners=['CODE_00', 'CODE_08', 'CODE_15'], output=root / 'codes')
            summary = summarize(codes, spec)
            self.assertEqual([row['main'] for row in summary['codes']], [0, 8, 15])
            self.assertEqual((summary['summary']['monotonic'], summary['summary']['f_hi_hz']), (True, 1.15e10))

    def test_profile_oversample(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = suite_spec(root, analysis={'frequency_hz': 9e9, 'offsets_hz': [1e4, 1e5, 1e6, 1e7],
                                              'profiles': {'design': {'oversample': 2}}})
            for profile, value in (('design', 2), ('delivery', 1)):     # a profile that states none runs at Spectre's default
                self.run_test(root, spec, 'OSC_HB', profile=profile, output=root / profile)
                text = (root / profile / 'nominal' / 'run00' / 'input.scs').read_text()
                self.assertIn(' maxharms=[VCO_HB_HARMS] oversample=[VCO_HB_OVERSAMPLE] errpreset=', text)
                self.assertRegex(text, r'parameters .*VCO_HB_OVERSAMPLE=%d' % value)

    def test_profile_override_and_set(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = suite_spec(root)
            result = self.run_test(root, spec, 'OSC_HB', profile='delivery', overrides={'MAIN_CODE': '3'}, output=root / 'run')
            self.assertEqual((result['status'], result['profile']), ('completed', 'delivery'))
            point = result['points'][0]
            self.assertEqual((point['variables']['VCO_HB_HARMS'], point['variables']['MAIN_CODE']), (21, 3))
            self.assertEqual(point['outputs']['VCO_HB_F0_Hz']['value'], 1.03e10)
            self.assertIn('VCO_HB_HARMS=21', (root / 'run' / 'nominal' / 'run00' / 'input.scs').read_text())
            with self.assertRaisesRegex(ValueError, 'unknown profile'):
                self.run_test(root, spec, 'OSC_HB', profile='nope', output=root / 'bad')

    def test_start_cm2f_and_bias_tests(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = suite_spec(root, delivery=dict(codes=[8]))
            start = self.run_test(root, spec, 'OSC_START', output=root / 'start')
            self.assertEqual(start['status'], 'completed', start['issues'])
            out = start['points'][0]['outputs']
            self.assertEqual(out['VCO_START_OSC']['value'], 1.0)
            self.assertAlmostEqual(out['VCO_START_AMP_V']['value'], 0.8, places=2)
            self.assertAlmostEqual(out['VCO_START_F0_Hz']['value'], 1.1e10, delta=1e7)
            self.assertFalse((root / 'start' / 'nominal' / 'run00' / 'psf' / 'tran.tran.tran').exists())    # large waveform dropped
            cm = self.run_test(root, spec, 'CM2F_AC', corners=['CM2F_08'], overrides={'VCO_F0_REF': '1e10'}, output=root / 'cm')
            self.assertEqual((cm['status'], len(cm['points']), cm['coverage']['matched']), ('completed', 48, 48), cm['issues'][:2])
            point = next(p for p in cm['points'] if p['variables']['AUX_CODE'] == 5 and p['variables']['CM2F_EXC'] == 2)
            # active point of mode cm (ref SN = 0 here): 0.5*V(OUTP)+0.5*V(OUTN) = 300+5 + j f/1e9
            self.assertAlmostEqual(point['outputs']['VCO_CM2F_Z2F_MAG_OHM']['value'], abs(complex(305, 20)))
            self.assertEqual(point['outputs']['VCO_CM2F_EXC']['value'], 2.0)
            self.assertEqual(len(point['output_waveforms']['VCO_CM2F_Z_OHM']['curves'][0]['samples']), 4)
            self.assertEqual(point['outputs']['VCO_CM2F_FRES_Hz']['value'], 4e10)
            dm = next(p for p in cm['points'] if p['variables']['AUX_CODE'] == 5 and p['variables']['CM2F_EXC'] == 1)
            self.assertAlmostEqual(dm['outputs']['VCO_CM2F_Z2F_MAG_OHM']['value'], 0.0)      # 0.5*V(OUTP)-0.5*V(OUTN)
            bias = self.run_test(root, spec, 'BIAS_DC', output=root / 'bias')
            self.assertEqual(bias['status'], 'completed', bias['issues'])
            self.assertAlmostEqual(bias['points'][0]['outputs']['VCO_BIAS_IREF_A']['value'], 1e-3 * 0.54 ** 2, places=7)
            self.assertEqual(len(bias['points'][0]['output_waveforms']['VCO_BIAS_IV_A']['curves'][0]['samples']), 141)

    def test_failed_solver_is_a_failed_point(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = suite_spec(root)
            result = self.run_test(root, spec, 'OSC_HB', overrides={'FAIL_ME': '1'}, output=root / 'run')
            self.assertEqual(result['status'], 'failed')
            self.assertIn('zero-error Spectre terminal summary', result['issues'][0])
            self.assertEqual(result['points'][0]['completion']['state'], 'failed')

    def test_cancel_stops_the_running_solver(self):
        import threading
        import time
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = suite_spec(root)
            cancel, box = threading.Event(), {}
            thread = threading.Thread(target=lambda: box.update(result=self.run_test(
                root, spec, 'OSC_HB', overrides={'SLEEP_S': '60'}, output=root / 'run', cancel_event=cancel)))
            t0 = time.time()
            thread.start()
            marker = root / 'run' / 'nominal' / 'run00' / 'psf' / 'started'
            while not marker.exists() and time.time() - t0 < 20:
                time.sleep(0.05)
            self.assertTrue(marker.exists())
            pid = int(marker.read_text())
            cancel.set()
            thread.join(20)
            self.assertFalse(thread.is_alive())
            self.assertLess(time.time() - t0, 30)
            result = box['result']
            self.assertEqual((result['status'], result.get('cancelled')), ('failed', True))
            self.assertIn('Spectre cancelled', result['points'][0]['issues'])
            self.assertEqual(result['points'][0]['completion']['state'], 'failed')
            record = json.loads((root / 'run' / 'nominal' / 'run00' / 'command.json').read_text())
            self.assertEqual((record['cancelled'], record['returncode']), (True, None))
            with self.assertRaises(ProcessLookupError):        # the solver process is gone
                os.kill(pid, 0)
            # an event that is already set: no process starts
            early = self.run_test(root, spec, 'OSC_HB', output=root / 'early', cancel_event=cancel)
            self.assertEqual((early['status'], early.get('cancelled')), ('failed', True))
            self.assertFalse((root / 'early' / 'nominal' / 'run00' / 'psf' / 'started').exists())
            self.assertFalse((root / 'early' / 'nominal' / 'run00' / 'stdout.log').exists())
            # an event that is never set changes nothing
            done = self.run_test(root, spec, 'OSC_HB', output=root / 'done', cancel_event=threading.Event())
            plain = self.run_test(root, spec, 'OSC_HB', output=root / 'plain')
            self.assertEqual((done['status'], 'cancelled' in done), ('completed', False))
            self.assertEqual(done['points'][0]['outputs'], plain['points'][0]['outputs'])

    def test_before_run_admits_or_refuses_every_process(self):
        class Refused(RuntimeError):
            pass
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = suite_spec(root, delivery=dict(codes=[0, 8, 15]))
            seen = []
            result = self.run_test(root, spec, 'OSC_HB', corners=['CODE_00', 'CODE_08', 'CODE_15'], output=root / 'run',
                                   before_run=seen.append)
            self.assertEqual(result['status'], 'completed', result['issues'])
            self.assertEqual(sorted(seen), [str(root / 'run' / name / 'run00') for name in ('CODE_00', 'CODE_08', 'CODE_15')])
            self.assertTrue(all((Path(folder) / 'input.scs').is_file() for folder in seen))    # called after the input is written
            # every process leaves its record: exit status, elapsed time and (1.5.6) the pid of the process the run started
            for folder in seen:
                record = json.loads((Path(folder) / 'command.json').read_text())
                self.assertEqual(record['returncode'], 0)
                self.assertIsInstance(record['pid'], int)
                self.assertGreater(record['pid'], 0)
                self.assertGreaterEqual(record['elapsed_seconds'], 0)
            calls = []

            def second_refused(folder):
                calls.append(folder)
                if len(calls) == 2:
                    raise Refused('budget')
            with self.assertRaises(Refused):
                self.run_test(root, spec, 'OSC_HB', corners=['CODE_00', 'CODE_08', 'CODE_15'], output=root / 'deny',
                              before_run=second_refused)
            self.assertEqual(len(calls), 2)                                  # the third process was not even asked
            started = sorted(p.parent.parent.parent.name for p in (root / 'deny').rglob('psf/started'))
            self.assertEqual(started, ['CODE_00'])
            self.assertFalse((root / 'deny' / 'run.json').exists())

    def test_time_limit_of_the_request(self):
        import threading
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = request(root, netlist=dict(generated_dir=str(generated(root)), file='circuit.scs'))
            data['runtime'] = dict(environment_script='/nonexistent/env.sh', timeout_seconds=1)
            spec = to_spec(data, completeness='suite')
            self.assertEqual(spec['runtime']['timeout_seconds'], 1)
            for name, extra in (('plain', {}), ('event', {'cancel_event': threading.Event()})):
                result = self.run_test(root, spec, 'OSC_HB', overrides={'SLEEP_S': '30'}, output=root / name, **extra)
                self.assertEqual(result['status'], 'failed')
                self.assertIn('Spectre timed out', result['points'][0]['issues'], name)
                self.assertNotIn('cancelled', result)
                self.assertLess(result['receipt']['elapsed_seconds'], 15)

    def test_log_codes_and_noise_rows(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = suite_spec(root)
            result = self.run_test(root, spec, 'OSC_HB', overrides={'WARN_ME': '1'}, output=root / 'run')
            self.assertEqual(result['status'], 'completed', result['issues'])
            self.assertEqual(result['points'][0]['log_codes'], {'CMI-2375': 2, 'SPCRTRF-15310': 1})
            quiet = self.run_test(root, spec, 'OSC_HB', output=root / 'quiet')
            self.assertEqual(quiet['points'][0]['log_codes'], {})
            pm = root / 'pm'
            pm.write_text('HEADER\nTYPE\n"mos" STRUCT(\n"fn" FLOAT DOUBLE\n"total" FLOAT DOUBLE\n)\nSWEEP\n"relative frequency" "sweep"\n'
                          'TRACE\n"DUT.MN1" "mos"\n"DUT.MN2" "mos"\n"DUT.R1" "mos"\n"out" "V"\nVALUE\n"relative frequency" 1e6\n'
                          '"DUT.MN1" (\n1e-18\n3e-18\n)\n"DUT.MN2" (\n2e-18\n6e-18\n)\n"DUT.R1" (\n0\n1e-18\n)\n"out" 1e-9\nEND\n')
            table = psf.noise_contributions(pm, 1e6, top=2)
            self.assertEqual([row['instance'] for row in table['instances']], ['DUT.MN2', 'DUT.MN1'])
            self.assertEqual(table['rows'], [['DUT.MN2', 6e-18, 2e-18], ['DUT.MN1', 3e-18, 1e-18], ['DUT.R1', 1e-18, 0.0]])
            self.assertAlmostEqual(table['total_v2_hz'], 1e-17)

    def test_command_line(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'spec.json').write_text(json.dumps(suite_spec(root)))
            env = dict(os.environ, TBGEN_SPECTRE=fake_solver(root))
            call = lambda *args: subprocess.run([sys.executable, '-B', '-m', 'vco_tbgen', *args], cwd=ROOT, capture_output=True, text=True, env=env)
            made = call('netlist', str(root / 'spec.json'), '--test', 'OSC_HB', '--set', 'MAIN_CODE=4', '--output', str(root / 'nl'))
            self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
            self.assertIn('MAIN_CODE=4', (root / 'nl' / 'input.scs').read_text())
            many = call('netlist', str(root / 'spec.json'), '--test', 'OSC_PN', '--corner', 'CODE_00', '--corner', 'CODE_15', '--output', str(root / 'nl2'))
            self.assertEqual(many.returncode, 0, many.stdout + many.stderr)
            self.assertEqual(json.loads(many.stdout)['corners'], ['CODE_00', 'CODE_15'])
            self.assertRegex((root / 'nl2' / 'CODE_15' / 'input.scs').read_text(), r'parameters .*MAIN_CODE=15 ')
            ran = call('run', str(root / 'spec.json'), '--backend', 'spectre', '--test', 'OSC_HB', '--profile', 'converge',
                       '--command-wrapper', '["env", "TBGEN_WRAPPED=1"]', '--output', str(root / 'run'))
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
            result = json.loads(ran.stdout)
            self.assertEqual((result['status'], result['receipt']['wrapper']), ('completed', ['env', 'TBGEN_WRAPPED=1']))
            self.assertEqual(result['points'][0]['variables']['VCO_HB_HARMS'], 31)
            self.assertEqual(json.loads((root / 'run' / 'nominal' / 'run00' / 'command.json').read_text())['command'][:2], ['env', 'TBGEN_WRAPPED=1'])


if __name__ == '__main__':
    unittest.main()
