"""Multi-test VCO testbench suite: one fixture, a catalogue of named tests, independent corner groups.

A suite spec is an L-e shaped spec (the primary test ``OSC_PN`` with its delivery plan, so the delivery
summary and the MCO profile work on it unchanged) plus ``spec['suite']`` (``vco-tbgen.suite.v1``):

* ``tests``      every test of the testbench: analyses (native Maestro option form), outputs (OCEAN
                 expression, unit, description, kind), saves, test variables, stimulus lines;
* ``extract``    for every output a backend-independent extraction definition (``extract.py``);
* ``corners``    every corner with its group (CODE / PUSH / TEMP / PVT / CM2F / MCO), the tests it applies
                 to and, for process corners, its model sections;
* ``profiles``   named analysis settings (``design`` / ``delivery`` / ``converge``), realised as the
                 design variables ``VCO_HB_HARMS`` and ``VCO_HB_TSTAB`` so one testbench serves all;
* ``structure``  what the design declared (bias scheme, 2f scheme and its modes, tail-resistor array,
                 capacitor banks); it decides which tests exist.  No VCO design rule lives here:
                 conditions, modes, replica, banks and sweeps all come from the request.

Tests are the oscillator tests on the DUT fixture (``OSC_HB``, ``OSC_PN``, ``OSC_START``, ``CM2F_AC``), the bias
replica (``BIAS_DC``, elements of a stimulus file) and one stand-alone test per capacitor bank (``BANK_AC`` for
the main bank, ``BANK_AC_<REGISTER>`` for another one): its fixture holds the bank cell alone, twice, one
copy per excitation of the two-port, so a single AC analysis gives the whole Y matrix.

Both back ends (``maestro`` and ``spectre``) read the same suite through ``test_view``.
"""
import copy
import math
import re

from .effective import numeric

SCHEMA = 'vco-tbgen.suite.v1'
LEVEL = 'suite'
PRIMARY = 'OSC_PN'
TEST_ORDER = ('OSC_HB', 'OSC_PN', 'OSC_START', 'CM2F_AC', 'BIAS_DC')
BANK_TEST = 'BANK_AC'
PROFILES = {
    'design': {'harmonics': 7, 'tstab_ns': 60},
    'delivery': {'harmonics': 21, 'tstab_ns': 60},
    # the independent convergence re-measurement of Design Studio (flow-converge) also doubles the tstab
    'converge': {'harmonics': 31, 'tstab_ns': 120},
}
HARMS = 'VCO_HB_HARMS'
TSTAB = 'VCO_HB_TSTAB'
OVERSAMPLE = 'VCO_HB_OVERSAMPLE'
F_GUESS = 'VCO_F_GUESS'
F0_REF = 'VCO_F0_REF'
START_STOP = 'VCO_START_STOP'
EXCITATION = 'CM2F_EXC'
BIAS_SWEEP = 'VCO_BIAS_VR'
BANK_CODE = 'VCO_BANK_CODE'
BANK_TOP = 'VCO_BANK_TOP'
BANK_F = 'VCO_BANK_F'
BANK_VCM = 'VCO_BANK_VCM'
BANK_VLOG = 'VCO_BANK_VLOG'
BANK_CORNER = 'BANK_NOM'
BIAS_SCHEMES = ('current_source', 'self_biased')
TWO_F_SCHEMES = ('none', 'aux_per_code', 'ratio', 'cmr_z11')
GROUP_TESTS = {
    'CODE': ('OSC_HB', 'OSC_PN', 'OSC_START'),
    'PUSH': ('OSC_PN',),
    'TEMP': ('OSC_PN',),
    'PVT': ('OSC_HB', 'OSC_PN', 'BIAS_DC'),      # and every bank test
    'CM2F': ('CM2F_AC',),
    'BANK': (),                                  # the bank tests of the structure
    'MCO': ('OSC_PN',),
}
IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
NODE = re.compile(r'[A-Za-z_][A-Za-z0-9_<>]*(?:\.[A-Za-z_][A-Za-z0-9_<>]*)*')
EXPRESSION = re.compile(r'[A-Za-z0-9_+\-*/().]+')


def fmt(value):
    return format(float(value), '.10g')


def offset_token(offset):
    return format(offset, '.15g').replace('.', 'p').replace('+', '')


def indicator(variable, index):
    """1 at the integer ``index`` of ``variable`` and 0 at every other integer; arithmetic only, so the
    same text is a Spectre expression and a Maestro design-variable expression."""
    return '(1-min(1,abs(%s-%d)))' % (variable, index)


# ------------------------------------------------------------------------------------------ structure

def normalize_structure(structure, spec):
    """Validate the request's ``structure`` section against the fixture; returns the normalized copy.

    ``None`` (a request without the section) is a structure without common-mode modes and with a self-biased
    core: only the tests every oscillator has.

    ``two_f.scheme`` is optional.  A request that states it keeps its meaning (``none``: no ``CM2F_AC``).
    Without it the circuit decides: a non-empty ``cm_modes`` adds ``CM2F_AC`` and the Z2 outputs, and the
    swept register is ``two_f.sweep_register`` or follows from the bank of register ``aux``.
    """
    data = copy.deepcopy(structure or {})
    known = {'family', 'variant', 'bias', 'two_f', 'cm_modes', 'dm_mode', 'tail_r', 'internal_nodes', 'core', 'note',
             'banks', 'hierarchy'}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ValueError('structure: unknown field ' + ', '.join(unknown))
    ports = {p['name']: p['net'] for p in spec['ports']}
    bias = data.setdefault('bias', {})
    if isinstance(bias, str):
        bias = data['bias'] = {'scheme': bias}
    bias.setdefault('scheme', 'self_biased')
    if bias['scheme'] not in BIAS_SCHEMES:
        raise ValueError('structure.bias.scheme must be one of ' + ' | '.join(BIAS_SCHEMES))
    if bias['scheme'] == 'current_source':
        variable = bias.setdefault('variable', 'VDC')
        if variable not in spec.get('variables', {}):
            raise ValueError('structure.bias.variable %s is not a testbench variable' % variable)
        replica = bias.get('replica')
        if replica is not None:
            _check_replica(replica, spec)
    two_f = data.get('two_f')
    if two_f is None:
        two_f = {}
    elif isinstance(two_f, str):
        two_f = {'scheme': two_f}
    data['two_f'] = two_f
    named = 'scheme' in two_f
    if not named and not data.get('cm_modes'):
        two_f['scheme'] = 'none'
    if 'scheme' in two_f and two_f['scheme'] not in TWO_F_SCHEMES:
        raise ValueError('structure.two_f.scheme must be one of ' + ' | '.join(TWO_F_SCHEMES))
    registers = {r['name'].replace('REG_', '', 1): r for r in spec.get('registers', [])}
    swept = two_f.get('sweep_register')
    if two_f.get('scheme') == 'aux_per_code' and swept is None and 'aux' in registers:
        swept = two_f['sweep_register'] = 'aux'
    if swept is not None and swept not in registers:
        raise ValueError('structure.two_f.sweep_register %s is not a register of the testbench' % swept)
    internal = data.setdefault('internal_nodes', {})
    modes = data.get('cm_modes') or []
    if two_f.get('scheme', 'none') != 'none' and not modes:
        raise ValueError('structure.cm_modes: a 2f scheme needs at least one mode')
    names = set()
    for mode in modes + ([data['dm_mode']] if data.get('dm_mode') else []):
        if not IDENTIFIER.fullmatch(str(mode.get('name', ''))) or mode['name'] in names:
            raise ValueError('structure.cm_modes: mode names must be distinct identifiers')
        names.add(mode['name'])
        nodes = mode.get('nodes')
        if not isinstance(nodes, dict) or not nodes:
            raise ValueError('structure.cm_modes/%s: nodes {name: weight} required' % mode['name'])
        for node, weight in nodes.items():
            _check_node(node, ports, internal)
            if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not math.isfinite(weight) or weight == 0:
                raise ValueError('structure.cm_modes/%s: weight of %s must be a non-zero number' % (mode['name'], node))
        mode.setdefault('ref', None)
        if mode['ref'] is not None:
            _check_node(mode['ref'], ports, internal)
            if mode['ref'] in nodes:
                raise ValueError('structure.cm_modes/%s: the reference node is also a mode node' % mode['name'])
        mode.setdefault('role', 'design' if mode is modes[0] else 'reported')
    data['cm_modes'] = modes
    data['tail_r'] = bool(data.get('tail_r'))
    for row in data.get('core') or []:
        paths = list(row['instance'].values()) if isinstance(row.get('instance'), dict) else [row.get('instance')]
        if (not paths or any(not isinstance(v, str) or not NODE.fullmatch(v) for v in paths) or row.get('drain') is None
                or (isinstance(row.get('instance'), dict) and set(row['instance']) != {'maestro', 'spectre'})
                or not re.fullmatch(r'[A-Za-z0-9_]+', str(row.get('terminal', 'd')))):
            raise ValueError('structure.core: rows need instance (a path below the DUT, or {maestro, spectre}), '
                             'drain (a mode node) and optionally the Spectre drain terminal')
        _check_node(row['drain'], ports, internal)
    banks = data.get('banks')
    if banks is not None:
        if not isinstance(banks, list) or any(not isinstance(row, dict) for row in banks):
            raise ValueError('structure.banks: a list of bank descriptions')
        for row in banks:
            _check_bank(row, spec)
        names = [bank_test_name(row['register']) for row in banks]
        if len(names) != len(set(names)):
            raise ValueError('structure.banks: one description per register')
    if 'scheme' not in two_f and 'sweep_register' not in two_f and 'aux' in registers:
        if _aux_returns_to_common_mode(banks or []):
            two_f['sweep_register'] = 'aux'
    return data


def _aux_returns_to_common_mode(banks):
    """Is the bank of register ``aux`` swept in ``CM2F_AC``, from the terminals of its native cell: a
    single-ended bank (second terminal ``RTN``, a return only) tunes the common-mode path and is; a
    differential bank (``N``) is part of the tank and is not.  Anything else is an error."""
    bank = next((row for row in banks if row['register'] == 'aux'), None)
    seconds = {re.sub(r'^B\d+_', '', name) for name, role in bank['maestro']['terminals'].items()
               if role == 'n'} if bank else set()
    if seconds == {'RTN'}:
        return True
    if seconds == {'N'}:
        return False
    raise ValueError('structure.two_f.sweep_register: required without two_f.scheme when the testbench has a register '
                     'aux (%s); give "aux" if CM2F_AC sweeps it, null if not'
                     % ('its bank cell has neither an RTN nor an N terminal' if bank else
                        'structure.banks does not describe its bank'))


def bank_test_name(register):
    """Test of a capacitor bank: ``BANK_AC`` for the main bank, ``BANK_AC_<REGISTER>`` for any other."""
    return BANK_TEST if register == 'main' else BANK_TEST + '_' + register.upper()


def bank_tests(structure):
    return [bank_test_name(str(row.get('register', ''))) for row in (structure or {}).get('banks') or [] if isinstance(row, dict)]


def _bus_bits(name):
    """Bit index of every member of an OA bus terminal, in the order of the bus (``MAIN<3:0>`` -> [3, 2, 1, 0])."""
    from .catalog import expand_bus
    bits = []
    for member in expand_bus(name):
        match = re.fullmatch(r'.*<(\d+)>', member)
        if not match:
            raise ValueError('structure.banks: %s is not a bus terminal' % name)
        bits.append(int(match.group(1)))
    return bits


def _check_bank(bank, spec):
    unknown = sorted(set(bank) - {'register', 'bits', 'spectre', 'maestro', 'vcm', 'logic_supply', 'frequency_hz', 'note'})
    if unknown:
        raise ValueError('structure.banks: unknown field ' + ', '.join(unknown))
    register = bank.get('register')
    if not isinstance(register, str) or not IDENTIFIER.fullmatch(register):
        raise ValueError('structure.banks: register (the register name of the bank) required')
    where = 'structure.banks/%s' % register
    registers = {r['name'].replace('REG_', '', 1): r for r in spec.get('registers', [])}
    bits = bank.setdefault('bits', registers[register]['width'] if register in registers else None)
    if type(bits) is not int or not 1 <= bits <= 12:
        raise ValueError(where + ': bits (1..12) required for a bank without a testbench register')
    roles = ['p', 'n', 'vdd', 'vss'] + ['bit%d' % k for k in range(bits)]
    spectre, maestro = bank.get('spectre'), bank.get('maestro')
    if not isinstance(spectre, dict) or not isinstance(maestro, dict):
        raise ValueError(where + ': the bank cell of both netlists is required (spectre: subckt and terminals, '
                                 'maestro: cell and terminals)')
    # reference netlist: the subcircuit and the role of every terminal, in netlist order
    terminals = spectre.get('terminals')
    if (set(spectre) - {'subckt', 'terminals'} or not isinstance(spectre.get('subckt'), str)
            or not IDENTIFIER.fullmatch(spectre['subckt']) or not isinstance(terminals, list)
            or any(t not in roles for t in terminals)):
        raise ValueError(where + '.spectre: subckt and terminals (roles in netlist order: p, n, vdd, vss, bit<k>)')
    # native export: the OA cell and the role of every symbol terminal (a bus terminal carries the role bits)
    names = maestro.get('terminals')
    maestro.setdefault('lib', spec['dut']['lib'])
    maestro.setdefault('view', 'symbol')
    if (set(maestro) - {'lib', 'cell', 'view', 'terminals'} or not isinstance(names, dict) or not names
            or any(not isinstance(maestro.get(k), str) or not IDENTIFIER.fullmatch(maestro[k]) for k in ('lib', 'cell', 'view'))
            or any(not isinstance(k, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*(?:<\d+(?::\d+)?>)?', k)
                   or v not in roles + ['bits'] for k, v in names.items())):
        raise ValueError(where + '.maestro: cell and terminals {symbol terminal: p | n | vdd | vss | bit<k> | bits}')
    covered = []
    for name, role in names.items():
        covered += ['bit%d' % k for k in _bus_bits(name)] if role == 'bits' else [role]
    for label, used in (('spectre', terminals), ('maestro', covered)):
        missing = [r for r in roles if r != 'vss' and r not in used]
        repeated = sorted({r for r in used if r.startswith('bit') and used.count(r) > 1})
        if missing or repeated or any(r not in roles for r in used):
            raise ValueError('%s.%s: terminals must give p, n, vdd and every bit exactly once (%s)'
                             % (where, label, ', '.join(missing + repeated) or 'unknown bit'))
    variables = spec.get('variables', {})
    for key in ('vcm', 'logic_supply'):
        value = bank.get(key)
        if isinstance(value, bool) or (isinstance(value, (int, float)) and not math.isfinite(value)):
            value = None
        if isinstance(value, str) and (not EXPRESSION.fullmatch(value)
                                       or any(t not in variables for t in IDENTIFIER.findall(re.sub(r'\d[\d.]*[eE][-+]?\d+', '0', value)))):
            value = None
        if value is None:
            raise ValueError('%s.%s: a voltage or an expression of the testbench variables required' % (where, key))
    frequency = bank.get('frequency_hz')
    if frequency is not None and (isinstance(frequency, bool) or not isinstance(frequency, (int, float))
                                  or not math.isfinite(frequency) or frequency <= 0):
        raise ValueError(where + '.frequency_hz: a positive frequency')


def _check_node(node, ports, internal):
    if not isinstance(node, str) or not NODE.fullmatch(node):
        raise ValueError('structure: invalid node name %r' % (node,))
    alias = internal.get(node)
    if alias is not None and not (isinstance(alias, dict) and set(alias) <= {'maestro', 'spectre'}
                                 and all(isinstance(v, str) and NODE.fullmatch(v) for v in alias.values())):
        raise ValueError('structure.internal_nodes/%s: {"maestro": path, "spectre": path} below the DUT' % node)


def _check_replica(replica, spec):
    if replica.get('role') not in ('nmos', 'pmos'):
        raise ValueError('structure.bias.replica.role must be nmos or pmos')
    terminals = replica.get('terminals')
    array = replica.get('array')
    allowed = ('gate', 'drain', 'rail', 'ground') + (('source',) if array is not None else ())
    if (not isinstance(terminals, list) or not terminals or any(t not in allowed for t in terminals)
            or 'gate' not in terminals or 'drain' not in terminals):
        raise ValueError('structure.bias.replica.terminals: the device terminals in netlist order, each one of '
                         'gate | drain | rail | ground (source with a tail-resistor array)')
    subckts = replica.get('subckts')
    if subckts is not None and (not isinstance(subckts, list) or any(not isinstance(t, str) or not t.strip() for t in subckts)):
        raise ValueError('structure.bias.replica.subckts: a list of subcircuit definitions (netlist text)')
    if array is not None:
        _check_replica_array(array, terminals, spec)
    if not isinstance(replica.get('model'), str) or not IDENTIFIER.fullmatch(replica['model']):
        raise ValueError('structure.bias.replica.model: the device model or subcircuit name')
    parameters = replica.get('parameters', '')
    if not isinstance(parameters, str) or re.search(r'[\n\\;]', parameters):
        raise ValueError('structure.bias.replica.parameters: one line of name=value pairs')
    sweep = replica.get('sweep') or {}
    try:
        start, stop, step = (float(sweep[k]) for k in ('start', 'stop', 'step'))
    except (KeyError, TypeError, ValueError):
        raise ValueError('structure.bias.replica.sweep: start, stop and step (V) required') from None
    if not (math.isfinite(start) and math.isfinite(stop) and step > 0 and stop > start and (stop - start) / step <= 20000):
        raise ValueError('structure.bias.replica.sweep: invalid range')
    supply = replica.setdefault('supply_variable', _core_supply(spec)['value'] if spec.get('supplies') else None)
    if replica['role'] == 'pmos' and supply not in spec.get('variables', {}):
        raise ValueError('structure.bias.replica.supply_variable: a PMOS replica needs the supply variable')


def _check_replica_array(array, terminals, spec):
    """Tail-resistor array under the replica's source: the array cell (defined by replica.subckts), the role of its
    terminals in netlist order, the number of replica devices sharing it and the variables of its code and of the
    logic level of its bits."""
    where = 'structure.bias.replica.array'
    if not isinstance(array, dict) or set(array) - {'cell', 'terminals', 'bits', 'style', 'devices', 'code_variable', 'logic_supply'}:
        raise ValueError(where + ': cell, terminals, bits, devices, code_variable and logic_supply')
    bits = array.get('bits')
    if type(bits) is not int or not 1 <= bits <= 12:
        raise ValueError(where + '.bits: the number of code bits')
    if array.setdefault('style', 'binary') != 'binary':
        raise ValueError(where + '.style: only a binary coded array is supported')
    roles = ['source', 'ground', 'logic'] + ['bit%d' % k for k in range(bits)]
    rows = array.get('terminals')
    if (not isinstance(array.get('cell'), str) or not IDENTIFIER.fullmatch(array['cell']) or not isinstance(rows, list)
            or any(r not in roles for r in rows) or any(rows.count(r) != 1 for r in roles if r not in ('ground', 'logic'))):
        raise ValueError(where + ': cell and terminals (roles in netlist order: source, ground, logic, bit<k>; the '
                                 'source and every bit once)')
    if 'source' not in terminals:
        raise ValueError(where + ': a replica terminal with the role source connects to the array')
    devices = array.setdefault('devices', 1)
    if type(devices) is not int or not 1 <= devices <= 64:
        raise ValueError(where + '.devices: the number of replica devices on the array')
    variables = spec.get('variables', {})
    if array.get('code_variable') not in variables:
        raise ValueError(where + '.code_variable: the testbench variable of the array code')
    logic = array.get('logic_supply')
    if not (isinstance(logic, str) and logic in variables) and not (
            isinstance(logic, (int, float)) and not isinstance(logic, bool) and math.isfinite(logic)):
        raise ValueError(where + '.logic_supply: the testbench variable (or the voltage) of the bit logic level')


def bit_expression(variable, k):
    """Bit k (0 or 1) of the non-negative integer value of a variable; arithmetic only, so the same text is a
    Spectre expression and a Maestro design-variable expression."""
    return '(floor((%s+0.5)/%d)-2*floor((%s+0.5)/%d))' % (variable, 2 ** k, variable, 2 ** (k + 1))


def _core_supply(spec):
    return spec['supplies'][0]


def logic_supplies(spec):
    """Supplies that only feed the register rails (a bank logic supply separate from the core rail)."""
    rails = {r['vdd'] for r in spec.get('registers', [])}
    return [s for s in spec.get('supplies', [])[1:] if s['positive'] in rails]


def passive_ready(spec):
    """The passive excitations zero the core supplies and the bias while the register codes keep their
    state, which needs a logic rail separate from the core rail (Design Studio: VDDB)."""
    registers = spec.get('registers', [])
    if not registers:
        return True
    logic = {s['positive'] for s in logic_supplies(spec)}
    return all(r['vdd'] in logic for r in registers)


def applicable_tests(structure, spec):
    """[(test, applies, reason)] for the whole catalogue, in catalogue order."""
    rows = []
    for name in TEST_ORDER:
        applies, reason = True, 'every oscillator'
        if name == 'CM2F_AC':
            scheme = structure['two_f'].get('scheme')
            applies = scheme != 'none'
            reason = ('the structure declares no 2f scheme' if not applies else
                      'the structure declares common-mode modes' if scheme is None else '2f scheme ' + scheme)
        elif name == 'BIAS_DC':
            if structure['bias']['scheme'] != 'current_source':
                applies, reason = False, 'the core is self-biased (no bias mirror)'
            elif not structure['bias'].get('replica'):
                applies, reason = False, 'current-source bias without a replica description in the request'
            else:
                reason = 'current-source bias ' + structure['bias']['variable']
        rows.append((name, applies, reason))
    banks = structure.get('banks') or []
    for bank in banks:
        rows.append((bank_test_name(bank['register']), True, 'capacitor bank of register ' + bank['register']))
    if not banks:
        rows.append((BANK_TEST, False, 'the request describes no capacitor bank (structure.banks)'))
    return rows


# ------------------------------------------------------------------------------------------ node names

def node_names(node, spec, structure):
    """(OA result name, Spectre node) of a DUT-level node: a DUT port resolves to its fixture net, any
    other name to a node below the DUT instance."""
    return node_paths(node, spec, structure)[:2]


def node_paths(node, spec, structure):
    """Names of a DUT-level node in both netlists: (OA result name of the Maestro netlist, node of the
    reference netlist, node of the Maestro netlist, result name of the reference netlist).  A DUT port is its
    fixture net in both; any other node sits below the DUT instance, where the native export may have another
    hierarchy than the reference netlist (``structure.internal_nodes``: in a split export a tank node is one of
    its contact nets between Active_TOP and Passive_TOP)."""
    ports = {p['name']: p['net'] for p in spec['ports']}
    if node in ports:
        net = ports[node]
        oa, plain = '/' + ('gnd!' if net in ('0', 'gnd!') else net), '0' if net in ('0', 'gnd!') else net
        return oa, plain, plain, oa
    alias = (structure.get('internal_nodes') or {}).get(node, {})
    oa = alias.get('maestro', node)
    spectre = alias.get('spectre', node)
    return '/DUT/' + oa.replace('.', '/'), 'DUT.' + spectre, 'DUT.' + oa, '/DUT/' + spectre.replace('.', '/')


# ------------------------------------------------------------------------------------------ outputs

def _q(value):
    import json
    return json.dumps(str(value))


def hb_extracts(positive, negative, supplies, registers):
    """Backend-independent definitions of the HB outputs (names of oscillator_outputs / delivery_outputs)."""
    p, n = _q(positive), _q(negative)
    diff = '(hbv(%s,1)-hbv(%s,1))' % (p, n)
    rows = {'VCO_HB_F0_Hz': 'f0()', 'VCO_HB_DIFF_PEAK_V': 'mag(%s)' % diff, 'VCO_HB_DIFF_VPP_V': '2*mag(%s)' % diff,
            'VCO_HB_P_PEAK_V': 'mag(hbv(%s,1))' % p, 'VCO_HB_N_PEAK_V': 'mag(hbv(%s,1))' % n,
            'VCO_HB_P_DC_V': 'real(hbv(%s,0))' % p, 'VCO_HB_N_DC_V': 'real(hbv(%s,0))' % n,
            'VCO_HB_H2_RATIO': 'mag(hbv(%s,2)-hbv(%s,2))/mag(%s)' % (p, n, diff),
            'VCO_HB_H3_RATIO': 'mag(hbv(%s,3)-hbv(%s,3))/mag(%s)' % (p, n, diff),
            'VCO_HB_SE_H2_RATIO': 'mag(hbv(%s,2))/mag(hbv(%s,1))' % (p, p),
            'VCO_HB_CM_H2_V': 'mag((hbv(%s,2)+hbv(%s,2))/2)' % (p, n)}
    powers = []
    for src in supplies:
        current = 'real(hbi(%s,0))' % _q('/' + src['name'].lstrip('/') + '/PLUS')
        voltage = 'real(hbv(%s,0))' % _q('/' + src['positive'].lstrip('/'))
        if src['negative'] not in ('0', 'gnd!', '/0', '/gnd!'):
            voltage = '(%s-real(hbv(%s,0)))' % (voltage, _q('/' + src['negative'].lstrip('/')))
        power = '(0-%s*%s)' % (voltage, current)
        powers.append(power)
        rows['VCO_HB_%s_IDC_A' % src['name']] = '0-' + current
        rows['VCO_HB_%s_PDC_W' % src['name']] = power
    if powers:
        rows['VCO_HB_PDC_TOTAL_W'] = '(0+' + '+'.join(powers) + ')'
    for reg in registers:
        rows['VCO_CODE_' + reg['code_variable']] = 'var(%s)' % _q(reg['code_variable'])
    return rows, powers


def source_outputs(spec, structure):
    """DC current and power of the sources that are not supplies: every control source (bias, tuning voltage) and
    every register, whose ideal Verilog-A outputs drive the control pins (the gate leakage of the switches they turn
    on is supplied there, not by a supply source).  Same names in both back ends, ``VCO_HB_<name>_IDC_A`` /
    ``_PDC_W`` with the instance name (``VBIAS_SRC``, ``REG_main``); a register is the sum over its bits.  They are
    not part of ``VCO_HB_PDC_TOTAL_W`` (the supplies).  Returns (output rows, extraction definitions, Spectre
    save names for the Maestro netlist)."""
    rows, extract, saves = [], {}, []
    negative_ground = ('0', 'gnd!', '/0', '/gnd!')

    def terms(net, negative):
        """(OCEAN, extraction) of the DC voltage of ``net`` against ``negative``."""
        oc = 'real(value(getData(%s ?result "hb_fd") 0))' % _q('/' + net.lstrip('/'))
        py = 'real(hbv(%s,0))' % _q('/' + net.lstrip('/'))
        if negative not in negative_ground:
            oc = '(%s-real(value(getData(%s ?result "hb_fd") 0)))' % (oc, _q('/' + negative.lstrip('/')))
            py = '(%s-real(hbv(%s,0)))' % (py, _q('/' + negative.lstrip('/')))
        return oc, py

    def save(name):
        word = name.replace('<', '\\<').replace('>', '\\>')
        if word not in saves and name not in negative_ground:
            saves.append(word)

    def add(name, branches, text):
        """branches: [(net, negative, OCEAN current, extraction current)], currents positive into the source."""
        currents_oc, currents_py, powers_oc, powers_py = [], [], [], []
        for net, negative, current_oc, current_py in branches:
            voltage_oc, voltage_py = terms(net, negative)
            currents_oc.append(current_oc)
            currents_py.append(current_py)
            powers_oc.append('%s*%s' % (voltage_oc, current_oc))
            powers_py.append('%s*%s' % (voltage_py, current_py))
            save(net.lstrip('/'))
            save(negative.lstrip('/'))
        for suffix, unit, oc, py, what in (
                ('_IDC_A', 'A', currents_oc, currents_py, 'DC current delivered by %s, positive into DUT'),
                ('_PDC_W', 'W', powers_oc, powers_py, 'DC power delivered by %s; excludes RF exchange')):
            output = 'VCO_HB_' + name + suffix
            # OCEAN: a lone current term goes without the inner brackets (SKILL returns nil for "(0-(f(x)))")
            lone = len(oc) == 1 and suffix == '_IDC_A'
            rows.append(_output(output, '0-%s' % oc[0] if lone else '(0-(%s))' % '+'.join(oc), unit, what % text))
            extract[output] = '(0-(%s))' % '+'.join(py)

    for src in spec.get('controls', []):
        terminal = '/' + src['name'].lstrip('/') + '/PLUS'
        add(src['name'], [(src['positive'], src['negative'],
                           'real(value(getData(%s ?result "hb_fd") 0))' % _q(terminal), 'real(hbi(%s,0))' % _q(terminal))],
            'control source ' + src['name'])
        save(src['name'].lstrip('/') + ':p')
    for reg in spec.get('registers', []):
        width, branches = reg['width'], []
        for bit, net in enumerate(reg['members_lsb_first']):
            # terminal index of the register instance in the netlist: bits<width-1> .. bits<0>, vdd, vss
            terminal = '%s:%d' % (reg['name'], width - bit)
            branches.append((net, reg['vss'], 'real(value(getData(%s ?result "hb_fd") 0))' % _q(terminal),
                             'real(hbi(%s,0))' % _q(terminal)))
            save(terminal)
        add(reg['name'], branches, 'the bit outputs of register ' + reg['name'])
    return rows, extract, saves


def noise_extracts(positive, negative, offsets, powers):
    p, n = _q(positive), _q(negative)
    amplitude = 'mag(hbv(%s,1)-hbv(%s,1))' % (p, n)
    rows = {}
    for offset in offsets:
        token = offset_token(offset)
        pn = '(10*log10(2)+20*log10(pm(%r)/%s))' % (float(offset), amplitude)
        rows['VCO_HBNOISE_PN_%sHz_dBc_Hz' % token] = pn
        if powers:
            rows['VCO_HBNOISE_FOM_%sHz_dB' % token] = '20*log10(f0()/%r)-%s-10*log10(1000*(0+%s))' % (
                float(offset), pn, '+'.join(powers))
    return rows


def _output(name, expression, unit, description, kind='scalar'):
    return dict(name=name, expression=expression, unit=unit, description=description, plot=True, kind=kind)


def z2_outputs(spec, structure):
    """Large-signal 2f return impedance of the design mode: Z2 = -V2(mode) / I2(core), the core drain
    currents projected on the mode vector (definition of Design Studio cmtest.z2_return)."""
    rows, extract, saves = [], {}, []
    core = structure.get('core') or []
    modes = structure.get('cm_modes') or []
    if structure['two_f'].get('scheme') == 'none' or not core or not modes:
        return rows, extract, saves
    mode = modes[0]
    ww = sum(w * w for w in mode['nodes'].values())
    v_oc, v_py = [], []
    ref = node_paths(mode['ref'], spec, structure) if mode['ref'] else None
    for node, weight in mode['nodes'].items():
        names = node_paths(node, spec, structure)
        oc = 'value(getData(%s ?result "hb_fd") 2*@F0@)' % _q(names[0])
        py = 'hbv(%s,2)' % _q(names[3])
        if ref:
            oc = '(%s-value(getData(%s ?result "hb_fd") 2*@F0@))' % (oc, _q(ref[0]))
            py = '(%s-hbv(%s,2))' % (py, _q(ref[3]))
        v_oc.append('%s*%s' % (fmt(weight), oc))
        v_py.append('%s*%s' % (fmt(weight), py))
    i_oc, i_py = [], []
    for row in core:
        if row['drain'] not in mode['nodes']:
            continue
        weight = mode['nodes'][row['drain']] / ww
        # the drain current is read by its Spectre terminal name (a PDK MOS wrapped in a subcircuit has a
        # numbered formal); the instance path below the DUT may differ between the two netlists
        path = row['instance'] if isinstance(row['instance'], dict) else {'maestro': row['instance'], 'spectre': row['instance']}
        names = ['DUT.%s:%s' % (path[k], row.get('terminal', 'd')) for k in ('maestro', 'spectre')]
        saves.append(names)
        i_oc.append('%s*value(getData(%s ?result "hb_fd") 2*@F0@)' % (fmt(weight), _q(names[0])))
        i_py.append('%s*hbi(%s,2)' % (fmt(weight), _q(names[1])))
    if not i_oc:
        return [], {}, []
    f0 = 'drGetElem(drGetWaveformXVec(getData(%s ?result "hb_fd")) 1)' % _q(_hb(spec)['p'])
    z_oc = ('(0-(' + '+'.join(v_oc) + '))/(' + '+'.join(i_oc) + ')').replace('@F0@', f0)
    z_py = '(0-(' + '+'.join(v_py) + '))/(' + '+'.join(i_py) + ')'
    rows.append(_output('VCO_HB_Z2_MAG_OHM', 'mag(%s)' % z_oc, 'Ohm',
                        'Large-signal 2f return impedance of mode %s: |-V2(mode)/I2(core)| at 2 f0' % mode['name']))
    rows.append(_output('VCO_HB_Z2_PHASE_DEG', 'phase(%s)' % z_oc, 'deg', 'Phase of the 2f return impedance at 2 f0'))
    extract['VCO_HB_Z2_MAG_OHM'] = 'mag(%s)' % z_py
    extract['VCO_HB_Z2_PHASE_DEG'] = 'phase_deg(%s)' % z_py
    return rows, extract, saves


def _hb(spec):
    return next(a['parameters'] for a in spec['analyses'] if a['kind'] == 'hb')


# ------------------------------------------------------------------------------------------ tests

def _start_test(spec, positive, negative, stop_ns):
    """Start-up transient (definition of Design Studio simulator.probe_frequency): frequency from the
    rising zero crossings of the differential output in the last 40 % of the window."""
    p, n = _q(positive), _q(negative)
    wave = '(VT(%s)-VT(%s))' % (p, n)
    late = 'clip(%s 0.6*VAR("%s") VAR("%s"))' % (wave, START_STOP, START_STOP)
    amplitude = '((ymax(%s)-ymin(%s))/2)' % (late, late)
    outputs = [
        _output('VCO_START_AMP_V', amplitude, 'V', 'Differential peak amplitude in the last 40 % of the start-up window'),
        _output('VCO_START_F0_Hz', 'frequency(%s)' % late, 'Hz',
                'Average frequency of the differential output in the last 40 % of the window'),
        # the third rising crossing of the late wave's mean exists (cross returns nil without it); the amplitude
        # is tested first, so a flat wave never reaches cross()
        _output('VCO_START_OSC', 'if(((%s>=0.02) && cross(%s average(%s) 3 "rising")) 1 0)' % (amplitude, late, late), '1',
                'Start-up verdict: 1 when the late differential amplitude is at least 20 mV with at least 3 rising '
                'crossings of its mean'),
    ]
    late_py = 'clip(tranv(%s)-tranv(%s),0.6*var(%s),var(%s))' % (p, n, _q(START_STOP), _q(START_STOP))
    extract = {'VCO_START_AMP_V': '(ymax(%s)-ymin(%s))/2' % (late_py, late_py),
               'VCO_START_F0_Hz': 'crossfreq(%s)' % late_py,
               'VCO_START_OSC': 'started(%s,0.02,3)' % late_py}
    analyses = [dict(kind='tran', parameters={'stop': START_STOP, 'errpreset': 'liberal',
                                              'maxstep': '1/(25*%s)' % F_GUESS})]
    saves = [dict(name=positive, kind='net'), dict(name=negative, kind='net')]
    return dict(name='OSC_START', title='Start-up transient', analyses=analyses, outputs=outputs, saves=saves,
                variables={START_STOP: fmt(stop_ns * 1e-9)}, sweeps=[], stimulus=[], corner_groups=['CODE'],
                required=_required(['tran'], outputs, saves)), extract


def _required(analyses, outputs, saves, optional=()):
    return dict(schema='vco-tbgen.required.v1', analyses=list(analyses),
                outputs=[dict(name=o['name'], kind=o.get('kind', 'scalar')) for o in outputs if o['name'] not in optional],
                saves=[s['name'] for s in saves])


def cm2f_points(spec, structure, dm=False):
    """[(index, excitation, mode)] of the CM2F_AC test, the order of Design Studio cmtest.code_table:
    passive for every mode (plus the differential mode when a register is swept, or when the request asks
    for it: ``analysis.cm2f_dm``), active for the design mode.  Without a separate logic rail only the
    active point exists."""
    modes = structure['cm_modes']
    points = []
    if passive_ready(spec):
        points += [('passive', m) for m in modes]
        if structure['two_f'].get('sweep_register') or dm:
            points.append(('dm', _dm_mode(spec, structure)))
    points.append(('active', modes[0]))
    return [(i, kind, mode) for i, (kind, mode) in enumerate(points)]


def _dm_mode(spec, structure):
    if structure.get('dm_mode'):
        return structure['dm_mode']
    hb = _hb(spec)
    by_net = {'/' + p['net']: p['name'] for p in spec['ports']}
    return dict(name='dm', nodes={by_net[hb['p']]: 0.5, by_net[hb['n']]: -0.5}, ref=None, role='tracking')


def _cm2f_test(spec, structure, analysis):
    dm = analysis.get('cm2f_dm', False)
    if type(dm) is not bool:
        raise ValueError('analysis.cm2f_dm: true or false')
    points = cm2f_points(spec, structure, dm)
    lo, hi, dec = (analysis.get('cm2f_' + k, d) for k, d in (('lo', 0.3), ('hi', 4.0), ('points_per_decade', 200)))
    if not (0 < lo < hi) or type(dec) is not int or dec < 1:
        raise ValueError('analysis.cm2f_lo/cm2f_hi/cm2f_points_per_decade: invalid sweep')
    # one unit-current source per (reference, node) pair; its AC magnitude is the weight of that node in
    # the mode of the selected excitation point
    def injection(which):
        """Stimulus lines with the node names of one netlist (1: reference netlist, 2: Maestro netlist)."""
        pairs = {}
        for index, _kind, mode in points:
            ref = node_paths(mode['ref'], spec, structure)[which] if mode['ref'] else '0'
            for node, weight in mode['nodes'].items():
                pairs.setdefault((ref, node_paths(node, spec, structure)[which]), []).append((index, weight))
        lines, saved = [], []
        for k, ((ref, node), terms) in enumerate(pairs.items()):
            mag = '+'.join('%s*%s' % (fmt(w), indicator(EXCITATION, i)) for i, w in terms).replace('+-', '-')
            lines.append('CM2F_I%d (%s %s) isource dc=0 mag=%s' % (k, _esc(ref), _esc(node), mag))
            for name in (ref, node):
                if name != '0' and name not in saved:
                    saved.append(name)
        lines.append('save ' + ' '.join(_esc(name) for name in saved))
        return lines
    stimulus = injection(1)
    if injection(2) != stimulus:
        # the native export has another hierarchy below the DUT (a split export): each netlist gets its own node paths
        stimulus = {'spectre': stimulus, 'maestro': injection(2)}
    z_oc, z_py = [], []
    for index, _kind, mode in points:
        ref = node_paths(mode['ref'], spec, structure) if mode['ref'] else None
        t_oc, t_py = [], []
        for node, weight in mode['nodes'].items():
            names = node_paths(node, spec, structure)
            oc, py = 'getData(%s ?result "ac")' % _q(names[0]), 'acv(%s)' % _q(names[3])
            if ref:
                oc, py = '(%s-getData(%s ?result "ac"))' % (oc, _q(ref[0])), '(%s-acv(%s))' % (py, _q(ref[3]))
            t_oc.append('%s*%s' % (fmt(weight), oc))
            t_py.append('%s*%s' % (fmt(weight), py))
        z_oc.append('(1-min(1 abs(VAR("%s")-%d)))*(%s)' % (EXCITATION, index, '+'.join(t_oc).replace('+-', '-')))
        z_py.append('ind(var(%s),%d)*(%s)' % (_q(EXCITATION), index, '+'.join(t_py).replace('+-', '-')))
    z_oc, z_py = '(' + '+'.join(z_oc) + ')', '(' + '+'.join(z_py) + ')'
    f2 = '2*VAR("%s")' % F0_REF
    outputs = [
        _output('VCO_CM2F_Z_OHM', z_oc, 'Ohm',
                'Mode impedance of the selected excitation point (complex, vs frequency): sum of w*(V(node)-V(ref)) '
                'for a unit AC current injected with the same weights', kind='waveform'),
        _output('VCO_CM2F_Z2F_MAG_OHM', 'mag(value(%s %s))' % (z_oc, f2), 'Ohm', 'Mode impedance magnitude at 2*%s' % F0_REF),
        _output('VCO_CM2F_Z2F_PHASE_DEG', 'phase(value(%s %s))' % (z_oc, f2), 'deg', 'Mode impedance phase at 2*%s' % F0_REF),
        _output('VCO_CM2F_FRES_Hz', 'xmax(mag(%s) 1)' % z_oc, 'Hz', 'Frequency of the largest |Z| in the sweep (mode resonance)'),
        _output('VCO_CM2F_ZRES_OHM', 'ymax(mag(%s))' % z_oc, 'Ohm', 'Largest |Z| in the sweep'),
        _output('VCO_CM2F_EXC', 'VAR("%s")' % EXCITATION, '1',
                'Excitation point: ' + '; '.join('%d = %s/%s' % (i, kind, mode['name']) for i, kind, mode in points)),
    ]
    extract = {'VCO_CM2F_Z_OHM': z_py,
               'VCO_CM2F_Z2F_MAG_OHM': 'mag(at(%s,2*var(%s)))' % (z_py, _q(F0_REF)),
               'VCO_CM2F_Z2F_PHASE_DEG': 'phase_deg(at(%s,2*var(%s)))' % (z_py, _q(F0_REF)),
               'VCO_CM2F_FRES_Hz': 'xmax(mag(%s))' % z_py, 'VCO_CM2F_ZRES_OHM': 'ymax(mag(%s))' % z_py,
               'VCO_CM2F_EXC': 'var(%s)' % _q(EXCITATION)}
    for reg in spec.get('registers', []):
        outputs.append(_output('VCO_CODE_' + reg['code_variable'], 'VAR(%s)' % _q(reg['code_variable']), '1',
                               'Register code of this point, echoed from the design variable'))
        extract['VCO_CODE_' + reg['code_variable']] = 'var(%s)' % _q(reg['code_variable'])
    # passive points: core supplies and bias sources at 0 V, logic rails unchanged
    active = [i for i, kind, _mode in points if kind == 'active']
    on = '+'.join(indicator(EXCITATION, i) for i in active)
    variables = {EXCITATION: ' '.join(str(i) for i, _k, _m in points)} if len(points) > 1 else {EXCITATION: '0'}
    if len(active) != len(points):
        logic = {s['name'] for s in logic_supplies(spec)}
        zeroed = [s['value'] for s in spec.get('supplies', []) if s['name'] not in logic] + \
                 [c['value'] for c in spec.get('controls', [])]
        for name in dict.fromkeys(zeroed):
            if name in spec.get('variables', {}):
                variables[name] = '(%s)*(%s)' % (spec['variables'][name], on)
    analyses = [dict(kind='ac', parameters={'start': '%s*%s' % (fmt(lo), F0_REF), 'stop': '%s*%s' % (fmt(hi), F0_REF),
                                            'incrType': 'Logarithmic', 'stepTypeLog': 'Points Per Decade', 'dec': str(dec)})]
    saves = []
    test = dict(name='CM2F_AC', title='2f return impedance (AC)', analyses=analyses, outputs=outputs, saves=saves,
                variables=variables, sweeps=[], stimulus=stimulus, corner_groups=['CM2F'], initial_conditions={},
                points=[dict(index=i, excitation=kind, mode=mode['name'], nodes=mode['nodes'], ref=mode['ref'])
                        for i, kind, mode in points],
                sweep_register=structure['two_f'].get('sweep_register'),
                required=_required(['ac'], outputs, saves))
    if not passive_ready(spec):
        test['note'] = ('passive and differential excitations left out: the registers share the core supply, so '
                        'zeroing it would lose the bank codes (a separate logic rail is needed)')
    return test, extract


def _esc(name):
    """Spectre node name: bus brackets are escaped."""
    return re.sub(r'([<>])', r'\\\1', name)


def _bias_test(spec, structure):
    """Bias replica DC sweep (definition of Design Studio pvtdesign.Mirror): a diode-connected copy of the
    device the bias voltage drives, its gate/drain swept; the curve |I|(V) per corner maps the designed
    bias voltage to another process / temperature / supply at the same reference current."""
    bias = structure['bias']
    replica = bias['replica']
    net = {'gate': 'VCO_BIAS_VR', 'drain': 'VCO_BIAS_VR', 'rail': 'VCO_BIAS_VDDR', 'ground': '0', 'source': 'VCO_BIAS_RS'}
    stimulus = ['VCO_BIAS_VDDR_SRC (VCO_BIAS_VDDR 0) vsource dc=%s type=dc' % (replica['supply_variable'] or '0'),
                'VCO_BIAS_VR_SRC (VCO_BIAS_VR 0) vsource dc=%s type=dc' % BIAS_SWEEP]
    for line in replica.get('subckts') or []:
        stimulus.append(line)
    array = replica.get('array')
    device = '(%s) %s %s' % (' '.join(net[t] for t in replica['terminals']), replica['model'], replica.get('parameters', ''))
    if array:
        # the tail-resistor array under the replica's source (pvtdesign.Mirror with an array): as many replica
        # devices as core devices share the array, the array at the tail code of the point, its bits at the
        # logic level of the point
        logic = fmt(array['logic_supply']) if isinstance(array['logic_supply'], (int, float)) else array['logic_supply']
        stimulus.append('VCO_BIAS_VDDL_SRC (VCO_BIAS_VDDL 0) vsource dc=%s type=dc' % logic)
        for k in range(array['bits']):
            stimulus.append('VCO_BIAS_TB%d_SRC (VCO_BIAS_TB%d 0) vsource dc=(%s)*%s type=dc' % (
                k, k, logic, bit_expression(array['code_variable'], k)))
        for j in range(array['devices']):
            stimulus.append('VCO_BIAS_REP%s %s' % ('' if j == 0 else j, device))
        nets = dict({'source': 'VCO_BIAS_RS', 'ground': '0', 'logic': 'VCO_BIAS_VDDL'},
                    **{'bit%d' % k: 'VCO_BIAS_TB%d' % k for k in range(array['bits'])})
        stimulus.append('VCO_BIAS_XTR (%s) %s' % (' '.join(nets[t] for t in array['terminals']), array['cell']))
    else:
        stimulus.append('VCO_BIAS_REP ' + device)
    stimulus.append('save VCO_BIAS_VR_SRC:p')
    sweep = replica['sweep']
    current = 'getData("VCO_BIAS_VR_SRC:p" ?result "dc")'
    outputs = [
        _output('VCO_BIAS_IV_A', 'abs(%s)' % current, 'A',
                'Replica current |I| versus the swept gate/drain voltage %s (device %s)' % (BIAS_SWEEP, replica.get('device', '?')),
                kind='waveform'),
        _output('VCO_BIAS_IREF_A', 'value(abs(%s) VAR("%s"))' % (current, bias['variable']), 'A',
                'Replica current at the bias voltage %s of this point' % bias['variable']),
    ]
    extract = {'VCO_BIAS_IV_A': 'mag(dci("VCO_BIAS_VR_SRC:p"))',
               'VCO_BIAS_IREF_A': 'real(at(mag(dci("VCO_BIAS_VR_SRC:p")),var(%s)))' % _q(bias['variable'])}
    # IC618 dc form: the design-variable sweep is the string flag designVar = "t" with 'param' naming the variable;
    # without the flag the form keeps the range but the netlist has a single DC point (found natively)
    analyses = [dict(kind='dc', parameters={'sweep': 'Design Variable', 'designVar': BIAS_SWEEP, 'param': BIAS_SWEEP,
                                            'rangeType': 'Start-Stop', 'start': fmt(sweep['start']),
                                            'stop': fmt(sweep['stop']), 'incrType': 'Linear', 'stepTypeLin': 'Step Size',
                                            'step': fmt(sweep['step'])})]
    return dict(name='BIAS_DC', title='Bias replica DC sweep', analyses=analyses, outputs=outputs, saves=[],
                variables={BIAS_SWEEP: fmt(sweep['start'])}, sweeps=[], stimulus=stimulus, corner_groups=['PVT'],
                initial_conditions={}, fixture='replica',
                required=_required(['dc'], outputs, [])), extract


def _bank_test(spec, bank):
    """Stand-alone capacitor bank (definition of Design Studio characterize.bank_ac): the bank cell alone, both
    terminals at the common-mode level, its bits driven at the logic level, the two-port Y matrix from two
    excitations (1 V on P, then on N) and its floating differential admittance
    Y = Ydd - Ydc*Ycd/Ycc (the modal Schur complement Cap Array Lab uses; equal to det(Y)/sum(Y)).

    The fixture holds two copies of the bank, A excited on P and B on N, so one AC analysis gives all four
    entries; the copies share only ideal sources.  The AC analysis sweeps the code at the frequency
    ``VCO_BANK_F``, so every output of a point is a curve over the code or a figure of the whole bank."""
    name = bank_test_name(bank['register'])
    bits = bank['bits']
    top = 2 ** bits - 1
    text = lambda v: fmt(v) if isinstance(v, (int, float)) else str(v)
    frequency = bank.get('frequency_hz') or numeric(spec['variables'][F0_REF])
    variables = {BANK_CODE: '0', BANK_TOP: str(top), BANK_F: fmt(frequency), BANK_VCM: text(bank['vcm']),
                 BANK_VLOG: text(bank['logic_supply'])}
    # sources: (instance, net, dc, AC magnitude)
    sources = [('VCO_BANK_VDD_SRC', 'VCO_BANK_VDD', BANK_VLOG, None)]
    for copy_name, (mag_p, mag_n) in (('A', (1, 0)), ('B', (0, 1))):
        sources.append(('VCO_BANK_VP' + copy_name, 'VCO_BANK_P' + copy_name, BANK_VCM, mag_p))
        sources.append(('VCO_BANK_VN' + copy_name, 'VCO_BANK_N' + copy_name, BANK_VCM, mag_n))
    for k in range(bits):
        sources.append(('VCO_BANK_VB%d' % k, 'VCO_BANK_B<%d>' % k, '%s*%s' % (BANK_VLOG, bit_expression(BANK_CODE, k)), None))

    def nets(copy_name):
        return dict({'p': 'VCO_BANK_P' + copy_name, 'n': 'VCO_BANK_N' + copy_name, 'vdd': 'VCO_BANK_VDD', 'vss': '0'},
                    **{'bit%d' % k: 'VCO_BANK_B<%d>' % k for k in range(bits)})

    stimulus, instances = [], []
    for inst, net, dc, mag in sources:
        stimulus.append('%s (%s 0) vsource dc=%s%s type=dc' % (inst, _esc(net), dc, '' if mag is None else ' mag=%d' % mag))
        properties = {'srcType': 'dc', 'vdc': dc}
        if mag is not None:
            properties['acm'] = str(mag)
        instances.append(dict(name=inst, master=['analogLib', 'vsource', 'symbol'], terminals={'PLUS': net, 'MINUS': '0'},
                              properties=properties))
    oa = bank['maestro']
    for copy_name in ('A', 'B'):
        table = nets(copy_name)
        stimulus.append('VCO_BANK_%s (%s) %s' % (copy_name, ' '.join(_esc(table[t]) for t in bank['spectre']['terminals']),
                                                 bank['spectre']['subckt']))
        terminals = {}
        for terminal, role in oa['terminals'].items():
            terminals[terminal] = (','.join(table['bit%d' % k] for k in _bus_bits(terminal)) if role == 'bits' else table[role])
        instances.append(dict(name='VCO_BANK_' + copy_name, master=[oa['lib'], oa['cell'], oa['view']], terminals=terminals,
                              properties={}))
    saves = [dict(name='/VCO_BANK_V%s%s/PLUS' % (side, copy_name), kind='terminal') for copy_name in 'AB' for side in 'PN']
    # y11 = -I(VPA), y21 = -I(VNA) (copy A, P excited); y12 = -I(VPB), y22 = -I(VNB) (copy B, N excited)
    def floating(current):
        i11, i21, i12, i22 = (current('VP', 'A'), current('VN', 'A'), current('VP', 'B'), current('VN', 'B'))
        total = '(%s+%s+%s+%s)' % (i11, i12, i21, i22)
        rows = '(%s+%s-%s-%s)' % (i11, i12, i21, i22)
        columns = '(%s+%s-%s-%s)' % (i11, i21, i12, i22)
        difference = '(%s-%s-%s+%s)' % (i11, i12, i21, i22)
        return '((%s*%s/%s-%s)/4)' % (rows, columns, total, difference)
    y_oc = floating(lambda side, copy_name: 'getData("/VCO_BANK_%s%s/PLUS" ?result "ac")' % (side, copy_name))
    y_py = floating(lambda side, copy_name: 'aci("/VCO_BANK_%s%s/PLUS")' % (side, copy_name))
    two_pi = '6.283185307179586'
    c_oc, c_py = '(imag(%s)/(%s*VAR("%s")))' % (y_oc, two_pi, BANK_F), '(imag(%s)/(%s*var("%s")))' % (y_py, two_pi, BANK_F)
    q_oc, q_py = '(imag(%s)/real(%s))' % (y_oc, y_oc), '(imag(%s)/real(%s))' % (y_py, y_py)
    first, last = 'code 0', 'the highest code'
    outputs = [
        _output('VCO_BANK_Y_S', y_oc, 'S', 'Floating differential admittance of the bank alone versus the code at %s '
                '(complex): Ydd - Ydc*Ycd/Ycc of the two-port Y matrix of the terminals P and N' % BANK_F, kind='waveform'),
        _output('VCO_BANK_C_F', c_oc, 'F', 'Capacitance versus the code: imag(Y) / (2 pi %s)' % BANK_F, kind='waveform'),
        _output('VCO_BANK_Q', q_oc, '1', 'Quality factor versus the code: imag(Y) / real(Y)', kind='waveform'),
        _output('VCO_BANK_G_S', 'real(%s)' % y_oc, 'S', 'Conductance versus the code: real(Y)', kind='waveform'),
        _output('VCO_BANK_C_RATIO', '(value(%s 0)/value(%s VAR("%s")))' % (c_oc, c_oc, BANK_TOP), '1',
                'Capacitance ratio: C at %s over C at %s' % (first, last)),
        _output('VCO_BANK_DC_LSB_F', '((value(%s 0)-value(%s VAR("%s")))/VAR("%s"))' % (c_oc, c_oc, BANK_TOP, BANK_TOP), 'F',
                'Capacitance step per LSB: (C at %s - C at %s) / %s' % (first, last, last)),
        _output('VCO_BANK_Q_MIN', 'ymin(%s)' % q_oc, '1', 'Lowest quality factor over the codes'),
        _output('VCO_BANK_Q_MAX', 'ymax(%s)' % q_oc, '1', 'Highest quality factor over the codes'),
        _output('VCO_BANK_F_Hz', 'VAR("%s")' % BANK_F, 'Hz', 'Frequency of the bank measurement, echoed from the variable'),
    ]
    extract = {'VCO_BANK_Y_S': y_py, 'VCO_BANK_C_F': c_py, 'VCO_BANK_Q': q_py, 'VCO_BANK_G_S': 'real(%s)' % y_py,
               'VCO_BANK_C_RATIO': 'at(%s,0)/at(%s,var("%s"))' % (c_py, c_py, BANK_TOP),
               'VCO_BANK_DC_LSB_F': '(at(%s,0)-at(%s,var("%s")))/var("%s")' % (c_py, c_py, BANK_TOP, BANK_TOP),
               'VCO_BANK_Q_MIN': 'ymin(%s)' % q_py, 'VCO_BANK_Q_MAX': 'ymax(%s)' % q_py,
               'VCO_BANK_F_Hz': 'var("%s")' % BANK_F}
    # IC618 ac form with a design-variable sweep at a fixed frequency: sweep, designVar and param as in the dc form
    # (the form reads all three back; probed natively)
    analyses = [dict(kind='ac', parameters={'sweep': 'Design Variable', 'designVar': BANK_CODE, 'param': BANK_CODE, 'freq': BANK_F,
                                            'rangeType': 'Start-Stop', 'start': '0', 'stop': BANK_TOP,
                                            'incrType': 'Linear', 'stepTypeLin': 'Step Size', 'step': '1'})]
    design = dict(cell=spec['maestro']['cell'] + '_' + name, instances=instances)
    return dict(name=name, title='Capacitor bank alone (AC), register ' + bank['register'], analyses=analyses,
                outputs=outputs, saves=saves, variables=variables, sweeps=[], stimulus={'spectre': stimulus, 'maestro': []},
                corner_groups=['BANK', 'PVT'], initial_conditions={}, fixture='bank', design=design,
                bank=dict(register=bank['register'], bits=bits, subckt=bank['spectre']['subckt'],
                          cell=[oa['lib'], oa['cell']]),
                required=_required(['ac'], outputs, saves)), extract


# ------------------------------------------------------------------------------------------ corners

def _condition_name(corner, temp_c, vdd_pct):
    def text(value):
        value = abs(float(value))
        return ('%d' % value) if value.is_integer() else format(value, 'g').replace('.', 'p')
    temp, pct = float(temp_c), float(vdd_pct)
    return 'PVT_%s_%s_%s' % (str(corner).upper(), ('M' if temp < 0 else '') + text(temp),
                             ('M' if pct < 0 else 'P' if pct > 0 else '') + text(pct))


def pvt_corners(spec, pvt, extra_tests=()):
    """Corners of the request's ``pvt`` section.  The condition transform is the request's: which
    variables scale with the supply percentage (``scaled_variables``), the model sections of each process
    corner (``process``) and any per-condition variable (``variables``: the bias voltage through the
    mirror, ...).  Design points ``PVT_<name>`` and the grid ``PVT_<corner>_<temp>_<vdd>``."""
    if not pvt:
        return []
    unknown = sorted(set(pvt) - {'process', 'scaled_variables', 'points', 'grid', 'codes', 'variables', 'nominal'})
    if unknown:
        raise ValueError('pvt: unknown field ' + ', '.join(unknown))
    process = pvt.get('process') or {}
    scaled = list(pvt.get('scaled_variables') or [])
    variables = spec.get('variables', {})
    for name in scaled:
        try:
            numeric(variables[name])
        except (KeyError, ValueError):
            raise ValueError('pvt.scaled_variables: %s is not a numeric testbench variable' % name) from None
    nominal = str((pvt.get('nominal') or {}).get('corner', 'tt')).lower()
    codes = pvt.get('codes') or {}
    overrides = pvt.get('variables') or {}
    corners, seen = [], set()

    def condition(name, corner, temp_c, vdd_pct, code=None):
        corner = str(corner).lower()
        if name in seen:
            raise ValueError('pvt: duplicate corner ' + name)
        seen.add(name)
        values = {}
        if code is not None:
            if code not in codes:
                raise ValueError('pvt.codes: no code variables for %r' % code)
            values.update(codes[code])
        k = 1 + float(vdd_pct) / 100.0
        for var in scaled:
            values[var] = fmt(round(numeric(variables[var]) * k, 6))
        values['temperature'] = fmt(temp_c)
        values.update(overrides.get(name) or overrides.get(_condition_name(corner, temp_c, vdd_pct)) or {})
        row = dict(name=name, enabled=True, variables=values, group='PVT', tests=list(GROUP_TESTS['PVT']) + list(extra_tests),
                   condition=dict(corner=corner, temp_c=float(temp_c), vdd_pct=float(vdd_pct)))
        if corner != nominal or corner in process:
            if corner not in process:
                raise ValueError('pvt.process: no model sections for corner ' + corner)
            models = process[corner]
            if (not isinstance(models, list) or not models
                    or any(not isinstance(m, dict) or not m.get('path') for m in models)):
                raise ValueError('pvt.process/%s: a list of {path, section} required' % corner)
            row['models'] = [dict(path=str(m['path']), **({'section': str(m['section'])} if m.get('section') else {}))
                             for m in models]
        corners.append(row)

    for name, point in (pvt.get('points') or {}).items():
        if not IDENTIFIER.fullmatch(name):
            raise ValueError('pvt.points: invalid point name ' + name)
        condition('PVT_' + name, point['corner'], point['temp_c'], point['vdd_pct'], point.get('code'))
    grid = pvt.get('grid')
    if grid:
        for corner in grid['corners']:
            for temp_c in grid['temps_c']:
                for pct in grid['vdd_pct']:
                    condition(_condition_name(corner, temp_c, pct), corner, temp_c, pct, grid.get('code'))
    return corners


def _annotate(spec, plan, cm2f, structure):
    """Every corner with its group and tests: the delivery plan's corners, CM2F corners, MCO corners."""
    rows = []
    for corner in spec.get('corners', []):
        group = corner['name'].split('_', 1)[0]
        group = group if group in ('CODE', 'PUSH', 'TEMP', 'MCO') else 'CODE'
        rows.append(dict(copy.deepcopy(corner), group=group, tests=list(GROUP_TESTS[group])))
    if cm2f is not None:
        from .delivery import _lut_codes, _main_register, _register_table
        main = _main_register(spec, plan['main_register'])
        others = [r for r in _register_table(spec) if r is not main]
        swept = cm2f.get('sweep_register')
        swept_reg = next((r for r in others if r['name'].replace('REG_', '', 1) == swept), None) if swept else None
        width = len(str(2 ** main['width'] - 1))
        for code in plan['codes']:
            values = {plan['main_variable']: code}
            if plan.get('lut') is not None:
                values.update(_lut_codes(plan['lut'], code, [r for r in others if r is not swept_reg]))
            if swept_reg is not None:
                values[swept_reg['code_variable']] = ' '.join(str(c) for c in range(2 ** swept_reg['width']))
            from .delivery import _hint
            guess = _hint(plan.get('frequency_hints_hz'), code)
            if guess is not None:
                values[F0_REF] = fmt(guess)
            rows.append(dict(name='CM2F_' + str(code).zfill(width), enabled=True, variables=values, group='CM2F',
                             tests=list(GROUP_TESTS['CM2F'])))
    return rows


# ------------------------------------------------------------------------------------------ install

def profile_variables(profiles, name):
    """The design variables one analysis profile sets, {variable: value}, for the testbench and for a run at that profile.

    The oversampling factor is a variable only when a profile of the request states one; the profiles that state none run at
    1, the default of Spectre."""
    row = profiles[name]
    out = {HARMS: row['harmonics'], TSTAB: fmt(row['tstab_ns'] * 1e-9)}
    if any('oversample' in p for p in profiles.values()):
        out[OVERSAMPLE] = row.get('oversample', 1)
    return out


def install_suite(spec, *, structure=None, analysis=None, pvt=None):
    """Turn an L-e spec (``install_delivery``, optionally ``install_mco``) into the multi-test suite."""
    if spec.get('completeness') != 'L-e' or spec.get('mode') != 'create_new':
        raise ValueError('the suite is built on a new L-e delivery spec')
    spec = copy.deepcopy(spec)
    analysis = dict(analysis or {})
    profile = analysis.get('profile', 'design')
    structure = normalize_structure(structure, spec)
    plan = spec['delivery']
    hb = _hb(spec)
    noise = next(a['parameters'] for a in spec['analyses'] if a['kind'] == 'hbnoise')
    positive, negative = hb['p'], hb['n']
    # the named profiles; a request may restate one (analysis.profiles = {name: {harmonics, tstab_ns, oversample}}).
    # analysis.harmonics of the single-test levels is not used here: the profile decides
    profiles = copy.deepcopy(PROFILES)
    for key, row in (analysis.get('profiles') or {}).items():
        if not IDENTIFIER.fullmatch(key) or not isinstance(row, dict) or set(row) - {'harmonics', 'tstab_ns', 'oversample'}:
            raise ValueError('analysis.profiles: {name: {harmonics, tstab_ns, oversample}}')
        merged = dict(profiles.get(key, PROFILES['design']), **row)
        if type(merged['harmonics']) is not int or merged['harmonics'] < 1 or not float(merged['tstab_ns']) > 0:
            raise ValueError('analysis.profiles/%s: positive harmonics and tstab_ns required' % key)
        if 'oversample' in merged and (type(merged['oversample']) is not int or merged['oversample'] < 1):
            raise ValueError('analysis.profiles/%s: oversample must be a positive integer' % key)
        profiles[key] = merged
    if profile not in profiles:
        raise ValueError('analysis.profile must be one of ' + ' | '.join(profiles))
    # one analysis definition for both back ends: one-tier HB after a tstab transient (the numerics of the
    # Design Studio netlist measurements), harmonics and tstab as design variables (the profile)
    variables = spec['variables']
    if hb['fundfreqs'] != [F_GUESS]:
        variables[F_GUESS] = fmt(numeric(hb['fundfreqs'][0]))
    for key in ('pinnode', 'pinnodeminus', 'pinnoderank'):
        hb.pop(key, None)
    hb.update(HBFreq1=F_GUESS, fundfreqs=[F_GUESS], HBHarm1=HARMS, maxharms=[HARMS], errpreset='conservative',
              oscic=str(analysis.get('oscic', 'lin')), oscmethod='onetier', tstab=TSTAB, tstabmethod='gear2only',
              autosteady='yes', saveinit='no')
    noise['maxsideband'] = HARMS
    settings = profile_variables(profiles, profile)
    if OVERSAMPLE in settings:
        # HBSample1 is the form field, oversample the one ADE netlists (as HBHarm1 and maxharms)
        hb.update(HBSample1=OVERSAMPLE, oversample=[OVERSAMPLE])
    variables.update(settings)
    variables.setdefault(F0_REF, fmt(numeric(variables[F_GUESS])))

    hb_ext, powers = hb_extracts(positive, negative, spec.get('supplies', []), spec.get('registers', []))
    extract = dict(hb_ext, **noise_extracts(positive, negative, plan['offsets_hz'], powers))
    z_rows, z_ext, z_saves = z2_outputs(spec, structure)
    optional = [row['name'] for row in z_rows]
    spec['outputs'] += [{k: v for k, v in row.items() if k != 'kind'} for row in z_rows]
    extract.update(z_ext)
    # the core drain currents are saved by their Spectre names, per back end
    z_stimulus = {'maestro': ['save ' + ' '.join(names[0] for names in z_saves)] if z_saves else [],
                  'spectre': ['save ' + ' '.join(names[1] for names in z_saves)] if z_saves else []}
    # control sources and registers: the command-line netlist saves what the extraction definitions name
    source_rows, source_ext, source_saves = source_outputs(spec, structure)
    optional += [row['name'] for row in source_rows]
    spec['outputs'] += [{k: v for k, v in row.items() if k != 'kind'} for row in source_rows]
    extract.update(source_ext)
    if source_saves:
        # ADE drops one backslash when it copies the stimulus file into the netlist directory: bus bits take two
        z_stimulus['maestro'].append('save ' + ' '.join(source_saves).replace('\\<', '\\\\<').replace('\\>', '\\\\>'))

    tests = []
    noise_names = {o['name'] for o in spec['outputs'] if o['name'].startswith('VCO_HBNOISE_')}
    hb_outputs = [dict(o, kind='scalar') for o in spec['outputs'] if o['name'].startswith('VCO_') and o['name'] not in noise_names]
    excluded = []
    cm2f = None
    for name, applies, reason in applicable_tests(structure, spec):
        if not applies:
            excluded.append(dict(test=name, reason=reason))
            continue
        if name == 'OSC_HB':
            saves = copy.deepcopy(spec['saves'])
            tests.append(dict(name=name, title='Oscillator HB (frequency, swing, power)',
                              analyses=[copy.deepcopy(next(a for a in spec['analyses'] if a['kind'] == 'hb'))],
                              outputs=hb_outputs, saves=saves, variables={}, sweeps=[], stimulus=z_stimulus,
                              corner_groups=['CODE', 'PVT'], initial_conditions=copy.deepcopy(spec.get('initial_conditions', {})),
                              required=_required(['hb'], hb_outputs, saves, optional), why=reason))
        elif name == 'OSC_PN':
            tests.append(dict(name=name, title='Oscillator HB and phase noise', primary=True,
                              corner_groups=['CODE', 'PUSH', 'TEMP', 'PVT', 'MCO'], stimulus=z_stimulus, why=reason))
        elif name == 'OSC_START':
            test, ext = _start_test(spec, positive, negative, float(analysis.get('start_stop_ns', 30)))
            test.update(initial_conditions=copy.deepcopy(spec.get('initial_conditions', {})), why=reason)
            tests.append(test)
            extract.update(ext)
        elif name == 'CM2F_AC':
            cm2f, ext = _cm2f_test(spec, structure, analysis)
            cm2f['why'] = reason
            tests.append(cm2f)
            extract.update(ext)
        elif name == 'BIAS_DC':
            test, ext = _bias_test(spec, structure)
            test['why'] = reason
            tests.append(test)
            extract.update(ext)
        else:
            bank = next(row for row in structure['banks'] if bank_test_name(row['register']) == name)
            test, ext = _bank_test(spec, bank)
            test['why'] = reason
            tests.append(test)
            extract.update(ext)
    banks = bank_tests(structure)
    corners = _annotate(spec, plan, cm2f, structure) + pvt_corners(spec, pvt, banks)
    if banks:
        # Maestro has no nominal point: the bank tests run on this corner at the conditions of the request
        corners.append(dict(name=BANK_CORNER, enabled=True, variables={}, group='BANK', tests=list(banks)))
    names = [c['name'] for c in corners]
    if len(names) != len(set(names)):
        raise ValueError('duplicate corner names in the suite')
    spec['maestro'] = dict(spec['maestro'], test=PRIMARY)
    spec['completeness'] = LEVEL
    spec['suite'] = dict(schema=SCHEMA, primary=PRIMARY, profile=profile, profiles=profiles, structure=structure,
                         tests=tests, corners=corners, extract=extract, excluded=excluded, optional_outputs=optional,
                         analysis={k: analysis[k] for k in sorted(analysis) if k not in ('frequency_hz', 'offsets_hz', 'harmonics')},
                         pvt=copy.deepcopy(pvt) if pvt else None)
    return spec


# ------------------------------------------------------------------------------------------ views

def test_names(spec):
    return [t['name'] for t in spec['suite']['tests']]


def delivery_view(spec):
    """The primary test as the L-e spec it was built from (delivery plan, MCO profile, sidecars)."""
    view = {k: copy.deepcopy(v) for k, v in spec.items() if k != 'suite'}
    view['completeness'] = 'L-e'
    return view


def test_view(spec, name, *, corners=None):
    """Single-test spec of one suite test: what the materializer, the runners and the coverage check read.

    ``corners``: None keeps every corner of the test, else the listed names (``nominal`` = the test
    defaults without a corner)."""
    suite = spec['suite']
    test = next((t for t in suite['tests'] if t['name'] == name), None)
    if test is None:
        reason = next((row['reason'] for row in suite.get('excluded', []) if row['test'] == name), 'unknown test')
        raise ValueError('test %s is not part of this testbench: %s' % (name, reason))
    view = {k: copy.deepcopy(v) for k, v in spec.items()
            if k != 'suite' and (test.get('primary') or k not in ('delivery', 'mco'))}
    view['maestro'] = dict(view['maestro'], test=name)
    stimulus = test.get('stimulus') or []
    if not isinstance(stimulus, dict):
        stimulus = {'maestro': list(stimulus), 'spectre': list(stimulus)}
    view['suite_test'] = dict(name=name, stimulus=copy.deepcopy(stimulus), optional_outputs=list(suite.get('optional_outputs', [])),
                              extract={}, kinds={}, profile=suite['profile'], profiles=copy.deepcopy(suite['profiles']))
    for key in ('points', 'sweep_register', 'fixture', 'note', 'design', 'bank', 'environment', 'save'):
        if key in test:
            view['suite_test'][key] = copy.deepcopy(test[key])
    # start-up kick on a node below the DUT: the Maestro netlist of a split export names it otherwise
    structure = suite.get('structure') if isinstance(suite.get('structure'), dict) else {}
    initial = view.get('initial_conditions') or {}
    renamed = {(node_paths(k[4:], spec, structure)[2] if k.startswith('DUT.') else k): v for k, v in initial.items()}
    if list(renamed) != list(initial):
        view['suite_test']['initial_conditions_maestro'] = renamed
    if test.get('primary'):
        outputs = [dict(o, kind='scalar') for o in view['outputs']]
        view['required']['outputs'] = [r for r in view['required']['outputs'] if r['name'] not in suite.get('optional_outputs', [])]
    else:
        for key in ('analyses', 'saves', 'required'):
            view[key] = copy.deepcopy(test[key])
        outputs = copy.deepcopy(test['outputs'])
        view['outputs'] = [{k: v for k, v in o.items() if k != 'kind'} for o in outputs]
        view['initial_conditions'] = copy.deepcopy(test.get('initial_conditions', {}))
        view['variables'].update(copy.deepcopy(test.get('variables', {})))
        view['sweeps'] = copy.deepcopy(test.get('sweeps', []))
    view['suite_test']['kinds'] = {o['name']: o.get('kind', 'scalar') for o in outputs}
    view['suite_test']['extract'] = {o['name']: suite['extract'][o['name']] for o in outputs if o['name'] in suite['extract']}
    rows = [c for c in suite['corners'] if name in c['tests'] and c.get('enabled', True)]
    if corners is not None:
        wanted = [c for c in corners if c != 'nominal']
        missing = sorted(set(wanted) - {c['name'] for c in rows})
        if missing:
            raise ValueError('test %s has no corner %s' % (name, ', '.join(missing)))
        rows = [c for c in rows if c['name'] in wanted]
        view['suite_test']['nominal'] = 'nominal' in corners
    else:
        view['suite_test']['nominal'] = True
    view['corners'] = [{k: copy.deepcopy(v) for k, v in c.items() if k in ('name', 'enabled', 'variables', 'models')} for c in rows]
    view['completeness'] = LEVEL
    return view


def catalog(spec):
    """Human-readable catalogue rows of a suite spec: tests, analyses, outputs, corners."""
    suite = spec['suite']
    rows = []
    for test in suite['tests']:
        view = test_view(spec, test['name'])
        rows.append(dict(test=test['name'], title=test.get('title'), why=test.get('why'),
                         analyses=[a['kind'] for a in view['analyses']],
                         outputs=[dict(name=o['name'], unit=o.get('unit'), description=o.get('description'),
                                       kind=view['suite_test']['kinds'][o['name']], expression=o['expression'],
                                       extract=view['suite_test']['extract'].get(o['name'])) for o in view['outputs']],
                         corners=[c['name'] for c in view['corners']], note=test.get('note')))
    return dict(schema='vco-tbgen.catalog.v1', profile=suite['profile'], profiles=suite['profiles'], tests=rows,
                excluded=suite.get('excluded', []))


# ------------------------------------------------------------------------------------------ validation

def suite_errors(spec):
    """Semantic checks of a suite spec (the L-e part is checked through delivery_view)."""
    suite = spec.get('suite')
    if not isinstance(suite, dict) or suite.get('schema') != SCHEMA:
        return ['/suite: expected the sealed ' + SCHEMA + ' plan; build it with install_suite']
    errors = []
    if spec.get('mode') != 'create_new':
        errors.append('/mode: the suite creates a new testbench')
    if spec['maestro'].get('test') != suite.get('primary'):
        errors.append('/maestro/test: the primary test is ' + str(suite.get('primary')))
    names = [t.get('name') for t in suite.get('tests', [])]
    known = set(TEST_ORDER) | set(bank_tests(suite.get('structure') if isinstance(suite.get('structure'), dict) else None))
    if len(names) != len(set(names)) or not set(names) <= known or suite.get('primary') not in names:
        errors.append('/suite/tests: unknown, duplicate or missing primary test')
        return errors
    if suite.get('profile') not in suite.get('profiles', {}):
        errors.append('/suite/profile: unknown profile')
    try:
        rebuilt = normalize_structure(suite.get('structure'), spec)
    except (ValueError, KeyError, TypeError) as error:
        return errors + ['/suite/structure: ' + str(error)]
    if rebuilt != suite['structure']:
        errors.append('/suite/structure: not normalized')
    expected = [n for n, applies, _ in applicable_tests(rebuilt, spec) if applies]
    if names != expected:
        errors.append('/suite/tests: differ from the tests the structure declares (%s)' % ', '.join(expected))
    hb = _hb(spec)
    if hb.get('maxharms') != [HARMS] or hb.get('tstab') != TSTAB or hb.get('fundfreqs') != [F_GUESS]:
        errors.append('/analyses/hb: the suite keeps harmonics, tstab and the frequency guess in design variables')
    oversampled = any('oversample' in row for row in suite.get('profiles', {}).values() if isinstance(row, dict))
    if hb.get('oversample') != ([OVERSAMPLE] if oversampled else None):
        errors.append('/analyses/hb/oversample: a design variable exactly when a profile states an oversampling factor')
    for name in (HARMS, TSTAB, F_GUESS) + ((OVERSAMPLE,) if oversampled else ()):
        if name not in spec.get('variables', {}):
            errors.append('/variables: the suite needs ' + name)
    corner_names = [c.get('name') for c in suite.get('corners', [])]
    if len(corner_names) != len(set(corner_names)) or 'nominal' in corner_names:
        errors.append('/suite/corners: duplicate or reserved corner name')
    delivery = [{k: v for k, v in c.items() if k in ('name', 'enabled', 'variables')} for c in suite.get('corners', [])
                if c.get('group') in ('CODE', 'PUSH', 'TEMP', 'MCO')]
    if delivery != spec.get('corners', []):
        errors.append('/suite/corners: the CODE/PUSH/TEMP corners differ from the delivery corners')
    for corner in suite.get('corners', []):
        if corner.get('group') not in GROUP_TESTS or not set(corner.get('tests', [])) <= known:
            errors.append('/suite/corners/%s: unknown group or test' % corner.get('name'))
        if not IDENTIFIER.fullmatch(str(corner.get('name', ''))):
            errors.append('/suite/corners: invalid corner name %r' % (corner.get('name'),))
    from .extract import check
    for test in suite['tests']:
        try:
            view = test_view(spec, test['name'])
        except (KeyError, ValueError, TypeError) as error:
            errors.append('/suite/tests/%s: %s' % (test['name'], error))
            continue
        for output in view['outputs']:
            if not output['name'].startswith('VCO_'):
                continue
            definition = view['suite_test']['extract'].get(output['name'])
            if definition is None:
                errors.append('/suite/extract: no extraction definition for ' + output['name'])
                continue
            problem = check(definition)
            if problem:
                errors.append('/suite/extract/%s: %s' % (output['name'], problem))
    return errors
