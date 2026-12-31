"""Command-line Spectre back end: the same suite spec as a Spectre netlist, run without Virtuoso.

``netlist`` writes fixture + one test (+ corners) as ``input.scs``; the top level follows the netlist
Maestro generates for the same testbench (instance names ``DUT`` / ``REG_<name>`` / ``<name>_SRC``, one
``parameters`` statement with the design variables, the analyses named ``hb`` / ``hbnoise`` / ``tran`` /
``ac`` / ``dc``, the registers as the same Verilog-A cells), so tools that read a Maestro ``input.scs``
(Tank Scan Lab ``--ds-import``) read this file the same way.  The DUT netlist is the circuit netlist of the
Design Studio generated directory (``spec.source.generated_dir``).

``run`` executes the points and extracts every output from the ASCII PSF with the backend-independent
definitions (``extract.py``); results have the structure of the Maestro runner (``vco-tbgen.run.v1`` with
``vco-tbgen.point-result.v1`` points, the same output names) and use its qualification rules.
"""
import concurrent.futures
import itertools
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import threading
import time

from . import extract, psf
from .effective import choices, expected_conditions, numeric, verify_coverage
from . import site
from .native import default_runtime, lock_environment
from .spec import digest

SMALL_SIGNAL = {'ac', 'dc'}
PSF_FILES = {'hb': 'hb.fd.pss_hb', 'hbnoise': 'hbnoise.pm.pnoise_hbnoise', 'tran': 'tran.tran.tran', 'ac': 'ac.ac', 'dc': 'dc.dc'}
DATA_KIND = {'hb': 'hb', 'hbnoise': 'pm', 'tran': 'tran', 'ac': 'ac', 'dc': 'dc'}
_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
_MESSAGE_CODE = re.compile(r'\(([A-Z][A-Z0-9]*-\d+)\)')      # "WARNING (CMI-2375): ...", "Notice ... (SPCRTRF-15310)"
_FUNCTIONS = {'min', 'max', 'abs', 'floor', 'ceil', 'sqrt', 'exp', 'log', 'log10', 'ln', 'pow', 'int', 'sin', 'cos', 'tan',
              'atan', 'hypot', 'round', 'sgn', 'M_PI'}


def esc(name):
    """Spectre node name: bus brackets are escaped."""
    return re.sub(r'(?<!\\)([<>])', r'\\\1', name)


def node(name):
    """OA net name ('/OUTP', '/DUT/S', 'OUTP', 'DUT.S') -> escaped Spectre node."""
    text = name.strip('/').replace('/', '.') if name.startswith('/') else name
    return '0' if text in ('gnd!', '0') else esc(text)


# ------------------------------------------------------------------------------------------ DUT netlist

# file names in a DUT netlist: a data file of an instance (an S-parameter file, on any line of the statement), an include
_NETLIST_FILES = tuple(re.compile(head + r'("[^"\n]*"|[^\s"\\()]+)') for head in (
    r'((?<![\w.\\])file[ \t]*=[ \t]*)', r'(?m)(^[ \t]*(?:ahdl_)?include[ \t]+)'))


def absolute_files(text, folder):
    """Netlist text for use outside its folder: the relative names of its data files (``file=`` of an instance, for
    example of an nport) and includes (``include``, ``ahdl_include``) completed with ``folder``.  A bare word without
    quotes, dot and slash may be a parameter and stays, comments stay, and a text without a relative name comes back as
    it is."""
    def full(match):
        name = match[2].strip('"')
        if not name or Path(name).is_absolute() or name[0] in '$~' or (match[2][0] != '"' and re.fullmatch(r'\w+', name)):
            return match[0]
        line = text[text.rfind('\n', 0, match.start()) + 1:match.start()]
        if '//' in line or line.lstrip().startswith('*'):
            return match[0]
        return '%s"%s"' % (match[1], Path(folder).resolve() / name)
    for pattern in _NETLIST_FILES:
        text = pattern.sub(full, text)
    return text


def dut_source(spec):
    """(netlist text, subcircuit name, its ports, path) of the DUT for the command-line back end.  The text is copied into
    ``input.scs`` of another folder, so the relative file names in it are completed (``absolute_files``)."""
    source = spec.get('source', {})
    described = source.get('netlist') or {}
    generated = described.get('generated_dir') or source.get('generated_dir')
    path = described.get('file')
    if path is None:
        if not generated:
            raise ValueError('the Spectre back end needs the DUT netlist: source.generated_dir (Design Studio '
                             'generated directory) or source.netlist.file')
        path = Path(generated) / 'circuit.scs'
    path = Path(path)
    if not path.is_absolute() and generated:
        path = Path(generated) / path
    if not path.is_file():
        raise FileNotFoundError('DUT netlist not found: ' + str(path))
    text = path.read_text()
    name = described.get('subckt')
    if name is None and generated and (Path(generated) / 'graph.json').is_file():
        name = json.loads((Path(generated) / 'graph.json').read_text()).get('name')
    joined = re.sub(r'\\\n', ' ', text)          # continuation lines
    headers = re.findall(r'(?m)^subckt[ \t]+(\S+)([^\n]*)$', joined)
    if name is None:
        if not headers:
            raise ValueError('no subcircuit in ' + str(path))
        name = headers[-1][0]
    match = next((h for h in headers if h[0] == name), None)
    if match is None:
        raise ValueError('subcircuit %s not found in %s' % (name, path))
    ports = match[1].split()
    return absolute_files(text, path.parent), name, ports, path


def port_nets(spec, ports):
    """Fixture net of every DUT netlist port.  Names follow the spec ports; the register pins of a Design
    Studio netlist (``MAIN_B3``) map to the register members of the OA testbench (``MAIN<3>``) through the
    generated ``registers.json``; ``source.netlist.port_map`` states any other difference."""
    source = spec.get('source', {})
    described = source.get('netlist') or {}
    by_name = {p['name']: p['net'] for p in spec['ports']}
    mapping = dict(described.get('port_map') or {})
    generated = described.get('generated_dir') or source.get('generated_dir')
    registers = Path(generated) / 'registers.json' if generated else None
    if registers is not None and registers.is_file():
        rows = {('REG_' + r['name']): r for r in json.loads(registers.read_text())}
        for register in spec.get('registers', []):
            row = rows.get(register['name']) or rows.get('REG_' + register['name'])
            if row and len(row.get('pins_msb_first', [])) == register['width']:
                for pin, member in zip(row['pins_msb_first'], reversed(register['members_lsb_first'])):
                    mapping.setdefault(pin, member)
    nets = []
    for port in ports:
        name = mapping.get(port, port)
        if name in by_name:
            nets.append(by_name[name])
        elif name in {m for r in spec.get('registers', []) for m in r['members_lsb_first']}:
            nets.append(name)
        else:
            raise ValueError('DUT netlist port %s has no testbench port (state it in source.netlist.port_map)' % port)
    return nets


# ------------------------------------------------------------------------------------------ parameters

def _references(value, names):
    if isinstance(value, (int, float)):
        return set()
    return {token for token in _NAME.findall(str(value)) if token in names}


def ordered_parameters(values):
    """Parameters in dependency order (an expression after the parameters it refers to)."""
    names, done, order = set(values), set(), []
    pending = list(values)
    while pending:
        progressed = False
        for name in list(pending):
            if _references(values[name], names) - {name} <= done:
                order.append(name)
                done.add(name)
                pending.remove(name)
                progressed = True
        if not progressed:
            raise ValueError('circular design-variable expressions: ' + ', '.join(pending))
    return order


def _value_text(value):
    if isinstance(value, bool):
        raise ValueError('boolean design variable')
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return format(value, '.15g')
    return str(value)


def _dimensions(values):
    """{variable: [choices]} of the multi-valued variables (space-separated numeric lists)."""
    out = {}
    for name, value in values.items():
        if isinstance(value, str) and re.search(r'\s', value.strip()):
            out[name] = choices(value)
    return out


# ------------------------------------------------------------------------------------------ statements

def _list(values):
    return '[' + ' '.join(str(v) for v in values) + ']'


def analysis_statement(analysis):
    kind, p = analysis['kind'], analysis['parameters']
    pair = ''
    if p.get('oscana') or kind == 'hbnoise':
        pair = '(' + node(p['p']) + ' ' + node(p['n']) + ') '
    if kind == 'hb':
        words = []
        for key in ('tstab', 'autosteady', 'oscic'):
            if p.get(key) not in (None, '', 'auto'):
                words.append('%s=%s' % (key, p[key]))
        words += ['fundfreqs=' + _list(p['fundfreqs']), 'maxharms=' + _list(p['maxharms'])]
        if p.get('oversample'):
            words.append('oversample=' + _list(p['oversample']))
        for key in ('errpreset', 'tstabmethod', 'oscmethod', 'saveinit', 'pinnoderank'):
            if p.get(key) not in (None, ''):
                words.append('%s=%s' % (key, p[key]))
        for key in ('pinnode', 'pinnodeminus'):
            if p.get(key):
                words.append('%s=%s' % (key, node(p[key])))
        return 'hb ' + pair + 'hb ' + ' '.join(words) + ' annotate=status'
    if kind == 'hbnoise':
        words = ['sweeptype=' + p.get('sweeptype', 'relative'), 'relharmvec=' + _list(p.get('relharmvec', ['1']))]
        if p.get('start') and p.get('stop'):
            words += ['start=' + str(p['start']), 'stop=' + str(p['stop']),
                      'dec=' + str(p['dec']) if p.get('incrType') == 'Logarithmic' else 'lin=' + str(p['lin'])]
        elif not p.get('useDiscrete') or not p.get('values'):
            raise ValueError('hbnoise needs discrete offsets or a start-stop sweep')
        if p.get('useDiscrete') and p.get('values'):
            words.append('values=' + _list(p['values']))
        words += ['maxsideband=' + str(p['maxsideband']), 'noiseout=' + _list(p['noiseout'])]
        return 'hbnoise ' + pair + 'hbnoise ' + ' '.join(words) + ' annotate=status'
    if kind == 'tran':
        words = ['stop=' + str(p['stop'])] + ['%s=%s' % (k, p[k]) for k in ('errpreset', 'maxstep') if p.get(k)]
        return 'tran tran ' + ' '.join(words) + ' annotate=status'
    if kind == 'ac':
        if p.get('sweep') == 'Design Variable':
            # a design variable swept at one frequency: one AC solution (and operating point) per value
            if p.get('incrType') != 'Linear' or p.get('stepTypeLin') != 'Step Size':
                raise ValueError('the ac design-variable sweep is linear with a step size')
            return 'ac ac param=%s freq=%s start=%s stop=%s step=%s annotate=status' % (
                p['designVar'], p['freq'], p['start'], p['stop'], p['step'])
        if p.get('incrType') != 'Logarithmic' or p.get('stepTypeLog') != 'Points Per Decade':
            raise ValueError('the ac analysis is a logarithmic sweep in points per decade')
        return 'ac ac start=%s stop=%s dec=%s annotate=status' % (p['start'], p['stop'], p['dec'])
    if kind == 'dc':
        if not p.get('param'):
            return 'dc dc ' + ('oppoint=rawfile ' if p.get('saveOppoint') else '') + 'annotate=status'
        return 'dc dc param=%s start=%s stop=%s step=%s annotate=status' % (p['param'], p['start'], p['stop'], p['step'])
    raise ValueError('the Spectre back end does not write a %s analysis' % kind)


def _save_names(view):
    names = []
    def add(name):
        if name not in names and name not in ('0', 'gnd!'):
            names.append(name)
    for save in view.get('saves', []):
        add(extract.spectre_name(save['name'], save['kind'] == 'terminal'))
    for analysis in view['analyses']:
        for key in ('p', 'n'):
            if analysis['parameters'].get(key):
                add(extract.spectre_name(analysis['parameters'][key]))
    for definition in view.get('suite_test', {}).get('extract', {}).values():
        for function, name in re.findall(r'\b(hbv|hbi|acv|aci|dci|tranv)\("([^"]+)"', definition):
            add(extract.spectre_name(name, function in ('hbi', 'aci', 'dci')))
    return names


def register_files(spec, folder):
    from .schematic import register_cell, register_source
    paths = []
    for width in sorted({r['width'] for r in spec.get('registers', [])}):
        path = Path(folder) / 'veriloga' / (register_cell(width) + '.va')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(register_source(width))
        paths.append(path)
    return paths


def _run_order(analyses):
    """The enabled analyses as the netlist lists them: DC before HB (docs/TB_REQUEST.md), the rest as given."""
    rows = [a for a in analyses if a.get('enabled', True)]
    hb = next((i for i, a in enumerate(rows) if a['kind'] == 'hb'), len(rows))
    late = [a for a in rows[hb:] if a['kind'] == 'dc']
    return rows[:hb] + late + [a for a in rows[hb:] if a['kind'] != 'dc']


def _model_warnings(view, corners):
    """The model groups of a ``.sdb`` file are loaded by Maestro only: say so for corners that have no other models."""
    if not view.get('model_group_file'):
        return []
    bare = [c['name'] for c in corners if not (c.get('models') or view.get('models'))]
    if not bare:
        return []
    return ['No model file in the netlist of corner %s: the command-line Spectre back end does not read model_group_file '
            '(%s). Name the models in the request (models).' % (', '.join(bare), view['model_group_file'])]


def build(view, *, corner=None, overrides=None, folder=None):
    """Netlist text of one test at one corner.  Returns (text, plan): the plan lists the simulated points
    (corner name, variables, PSF files) of this netlist."""
    from .schematic import register_cell
    test = view['maestro']['test']
    corner = corner or {'name': 'nominal', 'variables': {}}
    values = dict(view.get('variables', {}))
    corner_values = dict(corner.get('variables', {}))
    temperature = corner_values.pop('temperature', None)
    values.update(corner_values)
    values.update(overrides or {})
    if overrides and 'temperature' in overrides:
        temperature = values.pop('temperature')
    kinds = [a['kind'] for a in view['analyses'] if a.get('enabled', True)]
    dims = _dimensions(values)
    temps = choices(temperature) if temperature is not None else None
    in_run = set(kinds) <= SMALL_SIGNAL
    if temps and len(temps) > 1:
        dims['temperature'] = temps
    elif temps:
        temperature = temps[0]
    own = [k for k in corner.get('variables', {}) if k in dims]
    names = list(dims)
    scalar = {k: v for k, v in values.items() if k not in dims}
    text, name, ports, source_path = dut_source(view)
    # a stand-alone fixture (a capacitor bank alone) has no DUT instance: only the subcircuits of the DUT netlist
    standalone = view.get('suite_test', {}).get('fixture') == 'bank'
    nets = [] if standalone else port_nets(view, ports)
    models = corner.get('models') or view.get('models', [])
    options = dict(view.get('simulator_options', {}))
    base_temp = options.pop('temp', '27')
    reltol = options.pop('reltol', '1e-4')

    def netlist_for(point):
        """point: {variable: value} of the multi-valued variables fixed for this netlist (separate runs)."""
        params = dict(scalar)
        temp = base_temp if temperature is None else _value_text(temperature)
        sweeps = []
        for key in names:
            if key in point:
                if key == 'temperature':
                    temp = _value_text(point[key])
                else:
                    params[key] = point[key]
            else:
                sweeps.append(key)
                if key != 'temperature':
                    params[key] = dims[key][0]
        lines = ['// VCO TB Generator, command-line Spectre back end',
                 '// test %s, corner %s, spec %s' % (test, corner['name'], digest(view)[:16]),
                 'simulator lang=spectre', 'global 0']
        order = ordered_parameters(params)
        if order:
            lines.append('parameters ' + ' '.join('%s=%s' % (key, _value_text(params[key])) for key in order))
        for model in models:
            path, section = (model['path'], model.get('section')) if isinstance(model, dict) else (model[0], model[1])
            lines.append('include "%s"%s' % (path, (' section=' + section) if section else ''))
        lines += ['', '// DUT netlist: ' + str(source_path), text.rstrip('\n'), '']
        lines += ['// Stand-alone fixture: no DUT instance'] if standalone else [
            '// Testbench', 'DUT (' + ' '.join(node(n) for n in nets) + ') ' + name]
        rows = []
        for reg in ([] if standalone else view.get('registers', [])):
            bits = ' '.join(node(m) for m in reversed(reg['members_lsb_first']))
            rows.append((reg['name'], '%s (%s %s %s) %s WIDTH=%d DEC_CODE=%s INVERT=%d' % (
                reg['name'], bits, node(reg['vdd']), node(reg['vss']), register_cell(reg['width']), reg['width'],
                reg['code_variable'], int(reg.get('invert', 0)))))
        for src in ([] if standalone else view.get('supplies', []) + view.get('controls', [])):
            current = src.get('kind') == 'current'
            rows.append((src['name'], '%s (%s %s) %s dc=%s type=dc' % (
                src['name'], node(src['positive']), node(src['negative']), 'isource' if current else 'vsource', src['value'])))
        for probe in ([] if standalone else view.get('probes', [])):
            rows.append((probe['name'], '%s (%s %s) %s' % (probe['name'], node(probe['net']), node(probe['internal_net']),
                                                             'iprobe' if probe['kind'] == 'iprobe' else 'vsource dc=0 type=dc')))
        lines += [row for _name, row in sorted(rows)]
        stimulus = view.get('suite_test', {}).get('stimulus', {}).get('spectre', [])
        if stimulus:
            lines += ['// Test stimulus'] + list(stimulus)
        initial = view.get('initial_conditions') or {}
        if initial and not in_run:
            lines.append('ic ' + ' '.join('%s=%s' % (esc(k), _value_text(v)) for k, v in initial.items()))
        lines.append('simulatorOptions options reltol=%s vabstol=1e-6 iabstol=1e-12 temp=%s tnom=27 gmin=1e-12 rforce=1 '
                     'pivrel=1e-3%s' % (reltol, temp, ''.join(' %s=%s' % kv for kv in sorted(options.items()))))
        statements = [analysis_statement(a) for a in _run_order(view['analyses'])]
        depth = 0
        for index, key in enumerate(sweeps):
            lines.append('%sswp%d sweep param=%s values=%s {' % ('    ' * depth, index, 'temp' if key == 'temperature' else key,
                                                                  _list(_value_text(v) for v in dims[key])))
            depth += 1
        lines += ['    ' * depth + s for s in statements]
        for _ in sweeps:
            depth -= 1
            lines.append('    ' * depth + '}')
        lines.append('designParamVals info what=parameters where=rawfile')
        lines.append('save ' + ' '.join(esc(n) for n in _save_names(view)))
        lines.append('saveOptions options save=selected')
        for path in (register_files(view, folder) if folder and not standalone else []):
            lines.append('ahdl_include "%s"' % path)
        return '\n'.join(lines) + '\n', sweeps, temp, params

    def sub_name(coordinates):
        if not own:
            return corner['name']
        index = 0
        for key in own:
            index = index * len(dims[key]) + dims[key].index(coordinates[key])
        return '%s_%d' % (corner['name'], index)

    runs = []
    separate = [] if in_run else names
    for combo in itertools.product(*(dims[k] for k in separate)):
        fixed = dict(zip(separate, combo))
        body, sweeps, temp, params = netlist_for(fixed)
        points = []
        for inner in itertools.product(*(range(len(dims[k])) for k in sweeps)):
            coordinates = dict(fixed, **{k: dims[k][i] for k, i in zip(sweeps, inner)})
            prefix = ''.join('swp%d-%03d_' % (n, i) for n, i in enumerate(inner))
            variables = {}
            for key, value in params.items():
                try:
                    variables[key] = numeric(value)
                except ValueError:
                    variables[key] = value          # an expression: reported as text
            variables.update({k: v for k, v in coordinates.items() if k != 'temperature'})
            variables['temperature'] = coordinates['temperature'] if 'temperature' in coordinates else numeric(temp)
            points.append(dict(corner=sub_name(coordinates), variables=variables,
                               files={kind: 'psf/' + prefix + PSF_FILES[kind] for kind in kinds}))
        runs.append(dict(text=body, points=points, fixed=fixed))
    return runs


def netlist(spec, test=None, *, corner=None, overrides=None, output=None):
    """Write the netlist(s) of one test at one corner under ``output``; returns their description."""
    view = view_of(spec, test)
    row = corner_of(view, corner)
    out = Path(output).resolve()
    out.mkdir(parents=True, exist_ok=True)
    runs = build(view, corner=row, overrides=overrides, folder=out)
    written = []
    for index, run_row in enumerate(runs):
        folder = out if len(runs) == 1 else out / ('run%02d' % index)
        folder.mkdir(parents=True, exist_ok=True)
        text = run_row['text']
        (folder / 'input.scs').write_text(text)
        written.append(dict(netlist=str(folder / 'input.scs'), points=run_row['points'], fixed=run_row['fixed']))
    result = dict(schema='vco-tbgen.netlist.v1', backend='spectre', test=view['maestro']['test'], corner=row['name'],
                  spec_hash=digest(spec), netlists=written)
    warnings = _model_warnings(view, [row])
    if warnings:
        result['warnings'] = warnings
    return result


def view_of(spec, test=None, corners=None):
    if spec.get('block'):
        # its Verilog-A cells are written in Maestro only: a netlist from here would lack the stimulus
        raise ValueError('the Spectre back end does not build %s testbenches; run them in Maestro' % spec['block'])
    if spec.get('completeness') == 'suite':
        from .suite import test_view
        return test_view(spec, test or spec['suite']['primary'], corners=corners)
    if test not in (None, spec['maestro']['test']):
        raise ValueError('this single-test spec has the test ' + spec['maestro']['test'])
    if corners is not None and set(corners) - {'nominal'} - {c['name'] for c in spec.get('corners', [])}:
        raise ValueError('unknown corner for test ' + spec['maestro']['test'])
    view = dict(spec)
    if corners is not None:
        view['corners'] = [c for c in spec.get('corners', []) if c['name'] in corners]
    hb = next((a['parameters'] for a in spec['analyses'] if a['kind'] == 'hb'), None)
    if hb is not None and hb.get('p') and hb.get('n'):
        # a single-test oscillator spec (L-c / L-e): the same definitions, by output name
        from .suite import hb_extracts, noise_extracts
        from .oscillator import computed_offsets
        noise = next((a['parameters'] for a in spec['analyses'] if a['kind'] == 'hbnoise'), {})
        rows, powers = hb_extracts(hb['p'], hb['n'], spec.get('supplies', []), spec.get('registers', []))
        rows.update(noise_extracts(hb['p'], hb['n'], sorted(computed_offsets(noise)), powers))
        names = {o['name'] for o in spec.get('outputs', [])}
        view['suite_test'] = dict(name=spec['maestro']['test'], stimulus={'spectre': [], 'maestro': []}, kinds={},
                                  extract={k: v for k, v in rows.items() if k in names}, profiles={})
    return view


def corner_of(view, name):
    if name in (None, 'nominal'):
        return {'name': 'nominal', 'variables': {}}
    for corner in view.get('corners', []):
        if corner['name'] == name:
            return corner
    raise ValueError('test %s has no corner %s' % (view['maestro']['test'], name))


# ------------------------------------------------------------------------------------------ execution

def _command(runtime, wrapper):
    solver = os.environ.get('TBGEN_SPECTRE') or runtime.get('spectre') or 'spectre'
    argv = [solver, '-64', 'input.scs', '+mt=1', '-format', 'psfascii', '-raw', 'psf', '+log', 'psf/spectre.out']
    script = runtime.get('environment_script')
    if script and Path(script).is_file():
        argv = ['/bin/bash', '-c', 'source "$1" >/dev/null; shift; exec "$@"', 'tbgen-spectre', str(script)] + argv
    return list(wrapper or []) + argv


def default_wrapper(spec):
    source = spec.get('source', {})
    prefix = source.get('spectre_lock_command') or source.get('lock_command')
    if prefix:
        if not isinstance(prefix, list) or not all(isinstance(arg, str) and arg for arg in prefix):
            raise ValueError('Lock command must be a list of arguments')
        return list(prefix)
    env = os.environ.get('TBGEN_SPECTRE_WRAPPER')
    if env is not None:
        return shlex.split(env)
    prefix = site.settings().get('spectre_command_prefix')     # used where its executable exists
    return list(prefix) if prefix and shutil.which(prefix[0]) else []


def _stop_group(proc, grace=3.0):
    """End a solver process and everything it started: SIGTERM to its process group (the wrapper, the shell and
    Spectre share it), SIGKILL after ``grace`` seconds."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except (OSError, ProcessLookupError):
            pass
        try:
            proc.wait(timeout=grace)
            return
        except subprocess.TimeoutExpired:
            continue
    proc.wait()


def _run_one(folder, text, runtime, wrapper, cancel_event=None, before_run=None, poll_seconds=0.2):
    folder = Path(folder)
    if (folder / 'input.scs').exists():
        raise FileExistsError('run directory already used: ' + str(folder))
    (folder / 'psf').mkdir(parents=True)
    (folder / 'input.scs').write_text(text)
    if shutil.disk_usage(folder).free < runtime['min_free_bytes']:
        raise RuntimeError('DISK_LOW: below %d bytes' % runtime['min_free_bytes'])
    command = _command(runtime, wrapper)
    record = dict(cwd=str(folder), command=command, start=time.time())
    if cancel_event is not None and cancel_event.is_set():
        # cancelled before the process starts: nothing runs, nothing is charged
        record.update(returncode=None, cancelled=True, started=False, elapsed_seconds=0.0)
        (folder / 'command.json').write_text(json.dumps(record, indent=2) + '\n')
        return record
    if before_run is not None:
        before_run(str(folder))            # the caller's admission (a budget ledger); an exception means: do not run
    with (folder / 'stdout.log').open('w') as log:
        if cancel_event is None:
            # what subprocess.run(timeout=) does, with the pid of the process on record
            proc = subprocess.Popen(command, cwd=folder, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                    env=lock_environment(), start_new_session=True)
            record['pid'] = proc.pid
            try:
                record.update(returncode=proc.wait(timeout=runtime['timeout_seconds']))
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                record.update(returncode=None, timeout=True)
            except BaseException:
                proc.kill()
                raise
        else:
            proc = subprocess.Popen(command, cwd=folder, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                    env=lock_environment(), start_new_session=True)
            record['pid'] = proc.pid       # of the process this run started (the wrapper when there is one)
            deadline = time.monotonic() + float(runtime['timeout_seconds'])
            try:
                while True:
                    try:
                        record.update(returncode=proc.wait(timeout=poll_seconds))
                        break
                    except subprocess.TimeoutExpired:
                        pass
                    if cancel_event.is_set():
                        _stop_group(proc)
                        record.update(returncode=None, cancelled=True)
                        break
                    if time.monotonic() > deadline:
                        _stop_group(proc)
                        record.update(returncode=None, timeout=True)
                        break
            except BaseException:
                _stop_group(proc)          # the caller was interrupted: no solver is left behind
                raise
    record['elapsed_seconds'] = time.time() - record['start']
    (folder / 'command.json').write_text(json.dumps(record, indent=2) + '\n')
    shutil.rmtree(folder / 'input.ahdlSimDB', ignore_errors=True)       # AHDL compile cache, regenerable
    return record


def _point(view, folder, row, record, index, keep_raw):
    from .runner import carrier_reading, steady_state_reading
    test = view['maestro']['test']
    folder = Path(folder)
    suite_test = view.get('suite_test', {})
    kinds = [a['kind'] for a in view['analyses'] if a.get('enabled', True)]
    point = dict(schema='vco-tbgen.point-result.v1', backend='spectre', point_id=index, corner=row['corner'], test=test,
                 native_status='done' if record.get('returncode') == 0 else 'failed', resultsDir=str(folder),
                 psf_dir=str(folder / 'psf'), variables=dict(row['variables']), outputs={}, analyses=[], raw_samples=[],
                 output_waveforms={}, output_scalars={}, netlist=str(folder / 'input.scs'))
    issues = []
    log = folder / 'psf' / 'spectre.out'
    text = log.read_text(errors='replace') if log.is_file() else ''
    terminal = re.search(r'spectre completes with\s+(\d+) errors?[, .]', text, re.I)
    codes = {}
    for code in _MESSAGE_CODE.findall(text):
        codes[code] = codes.get(code, 0) + 1
    point['log_codes'] = dict(sorted(codes.items()))       # message codes of the Spectre log and how often each occurs
    if record.get('timeout'):
        issues.append('Spectre timed out')
    if record.get('cancelled'):
        issues.append('Spectre cancelled')
    if record.get('returncode') != 0 or terminal is None or terminal.group(1) != '0':
        issues.append('missing zero-error Spectre terminal summary or Spectre exit status is not zero')
    files = {}
    for kind in kinds:
        path = folder / row['files'][kind]
        if path.is_file():
            files[DATA_KIND[kind]] = path
            point['analyses'].append(kind)
    required = view.get('required', {})
    for kind in required.get('analyses', kinds):
        if kind not in point['analyses']:
            issues.append('required analysis missing: ' + kind)
    data = extract.PointData(files, {k: v for k, v in row['variables'].items() if isinstance(v, (int, float))})
    definitions = suite_test.get('extract') or {}
    kinds_of = suite_test.get('kinds') or {}
    needed = {r['name']: r['kind'] for r in required.get('outputs', [])}
    point['output_qualification'] = {}
    for output in view.get('outputs', []):
        name = output['name']
        definition = definitions.get(name)
        if definition is None:
            point['output_qualification'][name] = dict(status='unverified', reason='no backend-independent definition')
            continue
        try:
            if kinds_of.get(name, 'scalar') == 'waveform':
                samples = extract.waveform(definition, data)
                point['output_waveforms'][name] = dict(curves=[dict(coordinates_native='nil', family=None, x_unit=None,
                                                                    y_unit=output.get('unit'), sample_columns=['x', 'real', 'imag'],
                                                                    samples=samples)])
                point['outputs'][name] = dict(type='expr', value='wave')
            else:
                point['outputs'][name] = dict(type='expr', value=extract.scalar(definition, data))
            point['output_qualification'][name] = dict(status='verified', kind=kinds_of.get(name, 'scalar'))
        except (extract.ExtractionError, OSError, ValueError) as error:
            point['outputs'][name] = dict(type='expr', value=None, error=str(error))
            point['output_qualification'][name] = dict(status='failed', kind=kinds_of.get(name, 'scalar'), reason=str(error))
            if name in needed:
                issues.append('required evaluated expression missing or unreadable: %s (%s)' % (name, error))
    hb = next((a for a in view['analyses'] if a['kind'] == 'hb' and a.get('enabled', True) and a['parameters'].get('oscana')), None)
    if hb is not None and 'hb' in point['analyses']:
        # the qualification rules of the Maestro runner: steady state from the Spectre log, a usable carrier
        point['steady_state'] = steady_state_reading(log)
        try:
            harmonic, f0 = data.harmonic(1)
            for key in ('p', 'n'):
                value = complex(data.signal(harmonic, hb['parameters'][key]))
                point['raw_samples'].append(dict(analysis='hb_fd', signal=hb['parameters'][key], x=f0, real=value.real, imag=value.imag))
        except extract.ExtractionError:
            pass
        point['carrier'] = carrier_reading(point, hb['parameters'])
        if not point['steady_state']['detected']:
            if point['steady_state'].get('acceptable'):
                point.setdefault('warnings', []).append(point['steady_state']['warning'])
            else:
                issues.append(point['steady_state']['warning'] or 'HB_STEADY_STATE_UNVERIFIED')
        if point['carrier'] is None or point['carrier']['magnitude_v'] < 1e-5:
            issues.append('HB oscillator has no usable carrier (missing, non-finite, DC or numerical solution)')
    if 'hbnoise' in point['analyses'] and 'pm' in files:
        try:
            point['tables'] = {'VCO_HBNOISE_CONTRIB_1MHz': psf.noise_contributions(files['pm'], 1e6)}
        except (ValueError, OSError) as error:
            point['tables'] = {'VCO_HBNOISE_CONTRIB_1MHz': dict(error=str(error))}
    if not keep_raw and 'tran' in files:
        files['tran'].unlink()            # the start-up waveform is large; the outputs above are its summary
    point['completion'] = dict(state='completed' if not issues else 'failed', evidence=[str(log)])
    point['issues'] = issues
    return point


def run(spec, test=None, *, corners=None, overrides=None, profile=None, output=None, parallel=1, wrapper=None, keep_raw=False,
        cancel_event=None, before_run=None):
    """Run one test at the given corners (default: the nominal point) and extract its outputs.

    cancel_event: a ``threading.Event``; once it is set, the solver processes of this run are stopped (their process
        groups: wrapper, shell and Spectre), processes that have not started do not start, and the result is a failed
        run with ``cancelled: true`` whose points carry the issue ``Spectre cancelled``.
    before_run: ``before_run(folder)`` is called right before every solver process starts (after its input is
        written).  An exception it raises keeps that process and every process not yet started from running and is
        raised again by ``run`` once the processes already running have ended; no ``run.json`` is written then.
    The time limit of a solver process is ``spec.runtime.timeout_seconds`` (a request states it as
    ``runtime.timeout_seconds``), else the site file's, else 1800 s."""
    names = list(corners) if corners else ['nominal']
    if names == ['all']:
        names = None
    view = view_of(spec, test, corners=names)
    test = view['maestro']['test']
    overrides = dict(overrides or {})
    if profile is not None:
        profiles = view.get('suite_test', {}).get('profiles') or {}
        if profile not in profiles:
            raise ValueError('unknown profile %s (known: %s)' % (profile, ', '.join(profiles) or 'none'))
        from .suite import profile_variables
        for key, value in profile_variables(profiles, profile).items():
            overrides.setdefault(key, value)
    runtime = dict(default_runtime(), **(spec.get('runtime') or {}))
    out = Path(output or Path(spec['workspace']) / ('spectre_' + test + '_' + format(int(time.time() * 1000), 'x'))).resolve()
    if out.exists() and any(out.iterdir()):
        raise FileExistsError('run output already exists: ' + str(out))
    out.mkdir(parents=True, exist_ok=True)
    wrapper = default_wrapper(spec) if wrapper is None else list(wrapper)
    selected = []
    if names is None:
        selected = list(view['corners']) or [{'name': 'nominal', 'variables': {}}]
    else:
        selected = [corner_of(view, name) for name in names]
    jobs = []
    for corner in selected:
        for index, row in enumerate(build(view, corner=corner, overrides=overrides, folder=out)):
            jobs.append((out / corner['name'] / ('run%02d' % index), row))
    for folder, _row in jobs:
        folder.parent.mkdir(parents=True, exist_ok=True)
    workers = max(1, min(int(parallel or 1), int(runtime.get('parallel', 64)), len(jobs) or 1))
    if cancel_event is None and before_run is None:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            records = list(pool.map(lambda job: _run_one(job[0], job[1]['text'], runtime, wrapper), jobs))
    else:
        refused = []                       # the first exception of before_run; later processes do not start
        gate = threading.Lock()

        def one(job):
            def admit(folder):
                with gate:
                    if refused:
                        raise refused[0]
                    if before_run is not None:
                        try:
                            before_run(folder)
                        except BaseException as error:
                            refused.append(error)
                            raise
            try:
                return _run_one(job[0], job[1]['text'], runtime, wrapper, cancel_event=cancel_event, before_run=admit)
            except BaseException as error:
                if refused and error is refused[0]:
                    return None
                raise
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            records = list(pool.map(one, jobs))
        if refused:
            raise refused[0]
    points, issues, warnings = [], [], _model_warnings(view, selected)
    for (folder, row), record in zip(jobs, records):
        for item in row['points']:
            point = _point(view, folder, item, record, len(points), keep_raw)
            points.append(point)
            issues += ['%s: %s' % (point['corner'], issue) for issue in point['issues']]
            warnings += ['%s: %s' % (point['corner'], w) for w in point.get('warnings', [])]
    if not points:
        issues.append('no result points')
    # the expected point list: the selected corners with the overrides applied to the test defaults
    contract = dict(view, corners=[c for c in selected if c['name'] != 'nominal'])
    contract['variables'] = dict(view.get('variables', {}), **{k: v for k, v in overrides.items() if k != 'temperature'})
    expected = _expected(contract, any(c['name'] == 'nominal' for c in selected))
    coverage, coverage_issues = verify_coverage(points, expected, test)
    issues += coverage_issues
    result = dict(schema='vco-tbgen.run.v1', backend='spectre', status='completed' if not issues else 'failed', test=test,
                  profile=profile or view.get('suite_test', {}).get('profile'), history=None, rdb=None, points=points, issues=issues,
                  warnings=warnings, coverage=coverage, manifest_path=str(out / 'run.json'), spec_hash=digest(spec),
                  receipt=dict(cwd=str(out), wrapper=wrapper, parallel=workers,
                               elapsed_seconds=sum(r.get('elapsed_seconds', 0) for r in records), runs=len(records)))
    if any(r.get('cancelled') for r in records):
        result['cancelled'] = True
    (out / 'run.json').write_text(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + '\n')
    return result


def _expected(contract, nominal):
    rows = []
    if contract['corners']:
        rows += expected_conditions(dict(contract, mco=None))
    if nominal or not contract['corners']:
        rows += expected_conditions(dict(contract, corners=[], mco=None))
    for row in rows:
        row.pop('models', None)       # the model sections of a corner are written into its netlist
    return rows
