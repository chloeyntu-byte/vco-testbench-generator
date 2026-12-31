"""MCO profile of a Design Studio TB: three code corners, metric map and two sidecars.

A TB generated with ``spec.mco`` carries everything the Maestro Circuit Optimizer
(MCO 3.2.2) needs to optimize the VCO without a full code sweep:

* three frequency-point corners on the single test: ``MCO_FMIN`` (all bank
  capacitors connected), ``MCO_FMID`` (centre code 2^(N-1)) and ``MCO_FMAX``
  (all capacitors disconnected). Each corner sets the main code, the follower
  (aux/tail) codes from the code table and, when known, ``VCO_F_GUESS``. L-e
  reuses its ``CODE_nn`` corners of those codes instead of duplicating them;
* the outputs f0, total DC power, differential swing (Vpp) and FoM at
  100 kHz / 1 MHz / 10 MHz on that test;
* after native materialization, two files in the maestro view directory:
  ``vco_mco_profile.json`` (``vco.mco_profile.v1``: hierarchy, variables,
  corners, metric map) and ``MCO_<cell>_DS.json`` (a ``mco.configuration.v1``
  file that MCO File -> Load Configuration reads directly).

Codes follow the capacitor connection, not the number: Design Studio code 0
connects every bank capacitor (lowest f0). A register driven with ``invert``
maps a physical code ``c`` to the TB code ``c ^ (2^N-1)``.

The variable list is the Design Studio export ``ds.mco_variables.v1``. Without
it the corners, outputs and metrics are still generated from the registers and
the specification limits; the configuration then holds no parameters.
"""
import copy
import datetime
import hashlib
import json
import math
import re
from pathlib import Path

from . import site
from .effective import numeric

SCHEMA = 'vco-tbgen.mco.v1'
VARIABLES_SCHEMA = 'ds.mco_variables.v1'
PROFILE_SCHEMA = 'vco.mco_profile.v1'
CONFIGURATION_SCHEMA = 'mco.configuration.v1'
UI_SCHEMA = 'mco.ui_settings.v1'
INSTANCE_PATHS_SCHEMA = 'mco.instance_paths.v1'
PROFILE_FILE = 'vco_mco_profile.json'
ROLES = ('MCO_FMIN', 'MCO_FMID', 'MCO_FMAX')
OFFSETS_HZ = (1e5, 1e6, 1e7)
FREQUENCY_VARIABLE = 'VCO_F_GUESS'
DUT_INSTANCE = 'DUT'
DESIGN_VIEW = 'config'
F0 = 'VCO_HB_F0_Hz'
POWER = 'VCO_HB_PDC_TOTAL_W'
SWING = 'VCO_HB_DIFF_VPP_V'
DEFAULT_ALGORITHM = dict(algorithm='nsga2', generations=20, population=24, seed=1)
_SEGMENT = re.compile(r'[A-Za-z_$][A-Za-z0-9_$.\-]*(<-?[0-9]+>)?')
_IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
SWING_DEFAULT_FRACTION = 0.8
MASTER_NOTE = ('scope master: shared unit-cell parameters (ID m_...) give one value to every occurrence. MCO 3.2.2 '
               'runs them only with Native Run and same_library_views and keeps runtime.hierarchy_parameter_scope=master '
               '(the GUI default); Template/Maestro Netlist and "Save as optimized view" reject them.')
DERIVED_NOTE = ('derived: CDF fields that Design Studio wrote from the tuned value (e.g. totalW = wr*nr, sumW, '
                'as/ad/ps/pd). MCO sets the tuned instance parameter only and does not rerun the PDK callback, so '
                'these fields keep their exported values; tbgen does not recompute them. Check that the netlist '
                'uses the tuned parameter, or refresh the callbacks after adopting a result.')
_COUNT_PARAMS = {'fingers', 'nf', 'nr', 'm', 'simM', 'multi', 'nv', 'nh'}


def _fmt(value):
    return format(float(value), '.10g')


def offset_token(offset):
    """Output-name token of an offset, as in output_templates (100000, 1000000)."""
    return format(float(offset), '.15g').replace('.', 'p').replace('+', '')


def fom_output(offset):
    return 'VCO_HBNOISE_FOM_' + offset_token(offset) + 'Hz_dB'


def offset_key(offset):
    offset = float(offset)
    return str(int(offset)) if offset.is_integer() else format(offset, '.10g')


# ------------------------------------------------------------------ identities

def parameter_id(library, cell, view, path, name):
    """MCO 3.2.2 occurrence parameter ID."""
    raw = '\x1f'.join(str(part) for part in (library, cell, view, path, name))
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()[:20]


def master_parameter_id(library, cell, view, instance, name):
    """MCO 3.2.2 shared (master scope) parameter ID."""
    key = ['master', library, cell, view, instance, name]
    return 'm_' + hashlib.sha1(json.dumps(key, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()


def design_variable_id(library, cell, view, test, name):
    """MCO 3.2.2 Maestro design-variable ID."""
    return 'design_variable:%s:%s:%s:%s:%s' % (library, cell, view, test, name)


def valid_instance_path(path):
    if not isinstance(path, str) or not path.startswith('/') or path.endswith('/') or path == '/':
        return False
    return all(_SEGMENT.fullmatch(part) for part in path[1:].split('/'))


# ------------------------------------------------------------------ options

def load_options(value):
    """Accept None/True, a ds.mco_variables.v1 document, an options mapping or a JSON path."""
    if value is None or value is True:
        return {}
    if value is False:
        return None
    if isinstance(value, (str, Path)):
        value = json.loads(Path(value).read_text())
    if not isinstance(value, dict):
        raise ValueError('mco options must be a mapping, a ds.mco_variables.v1 document or a JSON path')
    value = copy.deepcopy(value)
    if value.get('schema') == VARIABLES_SCHEMA:
        return {'variables': value}
    if isinstance(value.get('variables'), (str, Path)):
        value['variables'] = json.loads(Path(value['variables']).read_text())
    doc = value.get('variables')
    if doc is not None and (not isinstance(doc, dict) or doc.get('schema') != VARIABLES_SCHEMA):
        raise ValueError('mco variables must be a ' + VARIABLES_SCHEMA + ' document')
    unknown = set(value) - {'variables', 'spec', 'center_code', 'fmin_code', 'fmax_code', 'lut',
                            'frequency_hints_hz', 'algorithm', 'dut_instance', 'switch_multiplier',
                            'switch_window', 'switch_mode', 'mco_compat', 'bias_delta'}
    if unknown:
        raise ValueError('unknown mco options: ' + ', '.join(sorted(unknown)))
    return value


def _ds_register(doc, register, main):
    rows = (doc or {}).get('registers') or []
    for row in rows:
        if row.get('variable') == register['code_variable']:
            return row
    short = register['name'].replace('REG_', '', 1)
    for row in rows:
        if row.get('name') == short:
            return row
    return None


def _main_register(spec, options):
    from .delivery import _main_register as pick
    doc = options.get('variables')
    for row in (doc or {}).get('registers') or []:
        if not row.get('follows'):
            for reg in spec.get('registers', []):
                if reg['code_variable'] == row.get('variable') or reg['name'] in (row.get('name'), 'REG_' + str(row.get('name'))):
                    return reg
    return pick(spec)


def _mask(register):
    return 2 ** register['width'] - 1 if register.get('invert') else 0


def physical_codes(width, ds_row=None, options=None):
    """Physical (capacitor connection) codes: all on, centre 2^(N-1), all off."""
    options, ds_row = options or {}, ds_row or {}
    top = 2 ** width - 1
    codes = {'MCO_FMIN': ds_row.get('all_caps_on_code', 0), 'MCO_FMID': ds_row.get('center_code', 2 ** (width - 1)),
             'MCO_FMAX': ds_row.get('all_caps_off_code', top)}
    for role, key in (('MCO_FMIN', 'fmin_code'), ('MCO_FMID', 'center_code'), ('MCO_FMAX', 'fmax_code')):
        if options.get(key) is not None:
            codes[role] = options[key]
    for role, code in codes.items():
        if isinstance(code, bool) or not isinstance(code, int) or not 0 <= code <= top:
            raise ValueError('mco %s code must be an integer in 0..%d' % (role, top))
    if len(set(codes.values())) != 3:
        raise ValueError('mco corner codes must differ: ' + json.dumps(codes))
    return codes


def tb_codes(spec, options):
    """TB code of each MCO corner; an inverted register drives the complement."""
    main = _main_register(spec, options)
    physical = physical_codes(main['width'], _ds_register(options.get('variables'), main, True), options)
    return main, {role: code ^ _mask(main) for role, code in physical.items()}, physical


def tb_lut(spec, options, main):
    """Follower codes per TB main code: explicit option LUT (TB codes) or the DS LUT (physical codes)."""
    others = [r for r in spec.get('registers', []) if r is not main]
    if options.get('lut') is not None:
        return copy.deepcopy(options['lut']), 'options'
    ds_main = _ds_register(options.get('variables'), main, True)
    lut = (ds_main or {}).get('lut')
    if not lut:
        return None, None
    table = {}
    for key, row in lut.items():
        code = int(key) ^ _mask(main)
        values = {}
        for reg in others:
            short = reg['name'].replace('REG_', '', 1)
            for name in (reg['code_variable'], short, reg['name']):
                if isinstance(row, dict) and name in row:
                    values[reg['code_variable']] = int(row[name]) ^ _mask(reg)
                    break
        table[str(code)] = values
    return table, 'ds.mco_variables.v1'


def limits(options):
    """Specification limits (DS export ``spec`` overridden by ``options.spec``)."""
    spec = dict(((options.get('variables') or {}).get('spec') or {}))
    spec.update(options.get('spec') or {})
    out = {}
    for key in ('f_lo_hz', 'f_hi_hz', 'p_max_w', 'swing_min_v', 'vdd_v'):
        if spec.get(key) is not None:
            out[key] = numeric(spec[key])
    for key in ('pn_targets_dbc_hz', 'fom_targets_db'):
        table = spec.get(key) or {}
        out[key] = {offset_key(k): (None if v is None else float(v)) for k, v in table.items()}
    return out


def fom_targets(spec_limits):
    """FoM target per MCO offset: given directly, or from the PN target at the band centre and P_max."""
    result, notes = {}, {}
    for offset in OFFSETS_HZ:
        key = offset_key(offset)
        given = spec_limits.get('fom_targets_db', {}).get(key)
        pn = spec_limits.get('pn_targets_dbc_hz', {}).get(key)
        if given is not None:
            result[key] = given
            notes[key] = 'fom_targets_db'
        elif pn is not None and all(spec_limits.get(k) for k in ('f_lo_hz', 'f_hi_hz', 'p_max_w')):
            centre = (spec_limits['f_lo_hz'] + spec_limits['f_hi_hz']) / 2
            value = 20 * math.log10(centre / offset) - pn - 10 * math.log10(spec_limits['p_max_w'] / 1e-3)
            result[key] = round(value, 3)
            notes[key] = 'from PN %.6g dBc/Hz at the band centre %.6g Hz and P_max %.6g W' % (pn, centre, spec_limits['p_max_w'])
    return result, notes


def _frequency_hints(options, spec_limits, codes):
    hints = options.get('frequency_hints_hz')
    if hints:
        from .delivery import _hint
        return {role: _hint(hints, code) for role, code in codes.items()}, 'frequency_hints_hz'
    lo, hi = spec_limits.get('f_lo_hz'), spec_limits.get('f_hi_hz')
    if lo and hi:
        return {'MCO_FMIN': lo, 'MCO_FMID': (lo + hi) / 2, 'MCO_FMAX': hi}, 'specification band ends'
    return None, None


# ------------------------------------------------------------------ install

def delivery_options(spec, delivery, options):
    """L-e options so that the delivery CODE corners hold the MCO codes, offsets and LUT."""
    options = load_options(options)
    delivery = copy.deepcopy(delivery or {})
    main, codes, _ = tb_codes(spec, options)
    if delivery.get('codes') not in (None, 'all'):
        delivery['codes'] = sorted(set(int(c) for c in delivery['codes']) | set(codes.values()))
    if delivery.get('offsets_hz') is not None:
        delivery['offsets_hz'] = sorted({numeric(v) for v in delivery['offsets_hz']} | set(OFFSETS_HZ))
    if delivery.get('lut') is None:
        lut, _ = tb_lut(spec, options, main)
        if lut is not None:
            delivery['lut'] = lut
    if delivery.get('frequency_hints_hz') is None and options.get('frequency_hints_hz'):
        delivery['frequency_hints_hz'] = options['frequency_hints_hz']
    return delivery


def _add_offsets(spec, offsets):
    """Add phase-noise offsets (HBNOISE values, PN/FoM outputs) to an L-c spec."""
    from .output_templates import oscillator_outputs
    noise = next(a for a in spec['analyses'] if a['kind'] == 'hbnoise')['parameters']
    hb = next(a for a in spec['analyses'] if a['kind'] == 'hb')['parameters']
    from .oscillator import computed_offsets
    have = computed_offsets(noise)
    names = {row['name'] for row in spec['outputs']}
    # A single requested offset is emitted with a placeholder second value (2x); keep measured offsets only.
    measured = {v for v in have if 'VCO_HBNOISE_PN_' + offset_token(v) + 'Hz_dBc_Hz' in names} or have
    missing = sorted(set(offsets) - have)
    if not missing:
        return
    if noise.get('start'):  # a start-stop sweep keeps its points; the missing offsets are added to them
        noise.update(useDiscrete=True, values=[str(v) for v in sorted({numeric(v) for v in noise.get('values') or []}
                                                                      | set(missing))])
    else:
        noise['values'] = [str(v) for v in sorted(measured | set(offsets))]
    rows = [row for row in oscillator_outputs(hb['p'], hb['n'], missing, supplies=spec.get('supplies', []))
            if row['name'].startswith('VCO_HBNOISE_') and row['name'] not in names]
    spec['outputs'] += rows
    spec['required']['outputs'] += [dict(name=row['name'], kind='scalar') for row in rows]


def _add_outputs(spec):
    """Total DC power and differential Vpp on an L-c test (same expressions as L-e)."""
    from .delivery import delivery_outputs
    hb = next(a for a in spec['analyses'] if a['kind'] == 'hb')['parameters']
    names = {row['name'] for row in spec['outputs']}
    rows = [row for row in delivery_outputs(hb['p'], hb['n'], spec.get('supplies', []), [])
            if row['name'] in (POWER, SWING) and row['name'] not in names]
    spec['outputs'] += rows
    spec['required']['outputs'] += [dict(name=row['name'], kind='scalar') for row in rows]


def install_mco(spec, options=None):
    """Return the spec with the MCO corners, outputs and the sealed ``spec.mco`` plan."""
    options = load_options(options)
    if options is None:
        return spec
    spec = copy.deepcopy(spec)
    level = spec.get('completeness')
    if level not in ('L-c', 'L-e') or spec.get('mode') != 'create_new':
        raise ValueError('the MCO profile belongs to a new L-c or L-e test')
    main, codes, physical = tb_codes(spec, options)
    others = [r for r in spec.get('registers', []) if r is not main]
    spec_limits = limits(options)
    width = len(str(2 ** main['width'] - 1))
    corners = {}
    if level == 'L-e':
        lacking = [o for o in OFFSETS_HZ if o not in spec['delivery']['offsets_hz']]
        if lacking:
            raise ValueError('L-e delivery offsets lack %s; build the delivery options with mco.delivery_options'
                             % lacking)
        by_name = {c['name']: c for c in spec['corners']}
        for role, code in codes.items():
            name = 'CODE_' + str(code).zfill(width)
            if name not in by_name:
                raise ValueError('L-e has no corner %s for %s; build the delivery options with mco.delivery_options' % (name, role))
            corners[role] = dict(name=name, created=False, variables=copy.deepcopy(by_name[name]['variables']))
        nominal_codes = None
        lut_source = 'delivery' if spec['delivery'].get('lut') is not None else None
        hint_source = 'delivery' if spec['delivery'].get('frequency_hints_hz') else None
        keep_nominal = False
    else:
        _add_offsets(spec, OFFSETS_HZ)
        _add_outputs(spec)
        lut, lut_source = tb_lut(spec, options, main)
        hints, hint_source = _frequency_hints(options, spec_limits, codes)
        if hints:
            spec['variables'].setdefault(FREQUENCY_VARIABLE, _fmt(numeric(spec['analyses'][0]['parameters']['fundfreqs'][0])))
            spec['analyses'][0]['parameters'].update(HBFreq1=FREQUENCY_VARIABLE, fundfreqs=[FREQUENCY_VARIABLE])
        from .delivery import _lut_codes
        nominal_codes = None
        default_main = spec.get('variables', {}).get(main['code_variable'])
        if lut is not None and isinstance(default_main, int) and not isinstance(default_main, bool):
            # The nominal point (global codes) follows the same code table as the three corners.
            follow = _lut_codes(lut, default_main, others)
            spec['variables'].update(follow)
            nominal_codes = dict({main['code_variable']: default_main}, **follow)
        for role in ROLES:
            values = {main['code_variable']: codes[role]}
            follow = _lut_codes(lut, codes[role], others) if lut is not None else {}
            for reg in others:
                default = spec.get('variables', {}).get(reg['code_variable'])
                if reg['code_variable'] in follow:
                    values[reg['code_variable']] = follow[reg['code_variable']]
                elif isinstance(default, int) and not isinstance(default, bool):
                    values[reg['code_variable']] = default
            if hints:
                values[FREQUENCY_VARIABLE] = _fmt(hints[role])
            corners[role] = dict(name=role, created=True, variables=values)
        existing = [c['name'] for c in spec.get('corners', [])]
        if set(existing) & set(ROLES):
            raise ValueError('corner names MCO_FMIN/MCO_FMID/MCO_FMAX are reserved for the MCO profile')
        # A test that ran its nominal point only keeps it; MCO adds three points beside it.
        keep_nominal = not existing
        spec['corners'] = spec.get('corners', []) + [dict(name=corners[r]['name'], enabled=True,
                                                          variables=copy.deepcopy(corners[r]['variables'])) for r in ROLES]
    algorithm = dict(DEFAULT_ALGORITHM, **(options.get('algorithm') or {}))
    doc = options.get('variables')
    spec['mco'] = dict(schema=SCHEMA, level=level, main_register=main['name'], main_variable=main['code_variable'],
                       width=main['width'], invert=bool(main.get('invert')), physical_codes=physical, codes=codes,
                       corners=corners, keep_nominal=keep_nominal, nominal_codes=nominal_codes, offsets_hz=list(OFFSETS_HZ),
                       outputs=dict(f0=F0, power=POWER, swing=SWING,
                                    fom={offset_key(o): fom_output(o) for o in OFFSETS_HZ}),
                       limits=spec_limits, lut_source=lut_source, frequency_hint_source=hint_source,
                       dut_instance=options.get('dut_instance', DUT_INSTANCE), algorithm=algorithm,
                       switch_multipliers=_switch_multipliers(spec, options),
                       switch_window=list(options.get('switch_window') or SWITCH_WINDOW),
                       switch_mode=_switch_mode(options),
                       mco_compat=compat_policy(options.get('mco_compat')),
                       variables=copy.deepcopy(doc), variables_sha256=_digest(doc) if doc else None)
    if options.get('bias_delta') is not None:
        spec['mco']['bias_delta'] = bias_delta(options['bias_delta'])
    return spec


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def mco_errors(spec):
    """Semantic checks: corners, outputs and offsets agree with the sealed plan."""
    plan = spec.get('mco')
    if not isinstance(plan, dict) or plan.get('schema') != SCHEMA:
        return ['/mco: expected the sealed ' + SCHEMA + ' plan; build it with install_mco']
    errors = []
    if spec.get('mode') != 'create_new' or spec.get('completeness') not in ('L-c', 'L-e'):
        errors.append('/mco: the MCO profile belongs to a new L-c or L-e test')
    if spec.get('completeness') != plan.get('level'):
        errors.append('/mco/level: differs from the spec level')
    by_name = {c['name']: c for c in spec.get('corners', [])}
    main = plan.get('main_variable')
    for role in ROLES:
        row = (plan.get('corners') or {}).get(role)
        if not row:
            errors.append('/mco/corners: missing ' + role)
            continue
        corner = by_name.get(row['name'])
        if corner is None or not corner.get('enabled', True):
            errors.append('/mco/corners: corner %s of %s is not an enabled corner of the test' % (row['name'], role))
            continue
        if corner.get('variables', {}).get(main) != plan['codes'][role]:
            errors.append('/mco/corners: %s does not set %s=%s' % (row['name'], main, plan['codes'][role]))
        if row.get('created') and corner.get('variables') != row['variables']:
            errors.append('/mco/corners: %s differs from the plan' % row['name'])
    outputs = {row['name'] for row in spec.get('outputs', []) if row.get('plot', True)}
    names = [plan['outputs']['f0'], plan['outputs']['power'], plan['outputs']['swing']] + list(plan['outputs']['fom'].values())
    for name in names:
        if name not in outputs:
            errors.append('/mco/outputs: the test lacks ' + name)
    noise = next((a['parameters'] for a in spec.get('analyses', []) if a['kind'] == 'hbnoise'), {})
    try:
        from .oscillator import computed_offsets
        have = computed_offsets(noise)
    except ValueError:
        have = set()
    for offset in plan.get('offsets_hz', []):
        if offset not in have:
            errors.append('/mco/offsets_hz: HBNOISE does not compute %g Hz' % offset)
    if plan.get('frequency_hint_source') and spec.get('completeness') == 'L-c':
        hb = next((a['parameters'] for a in spec.get('analyses', []) if a['kind'] == 'hb'), {})
        if hb.get('fundfreqs') != [FREQUENCY_VARIABLE] or FREQUENCY_VARIABLE not in spec.get('variables', {}):
            errors.append('/analyses/hb/fundfreqs: per-corner frequency hints need ' + FREQUENCY_VARIABLE)
    if plan.get('variables') is not None and plan.get('variables_sha256') != _digest(plan['variables']):
        errors.append('/mco/variables: digest mismatch')
    if not _IDENTIFIER.fullmatch(str(plan.get('dut_instance', ''))):
        errors.append('/mco/dut_instance: invalid instance name')
    return errors


# ------------------------------------------------------------------ sidecars

def _text(value):
    if isinstance(value, bool):
        raise ValueError('boolean bound')
    if isinstance(value, (int, float)):
        return _fmt(value) if isinstance(value, float) else str(value)
    return str(value)


def _default_range(value, integer):
    lo, hi = value * 0.5, value * 2.0
    if integer:
        lo, hi = max(1, math.floor(lo)), max(math.ceil(hi), math.floor(lo) + 1)
    return lo, hi


def _align(config, ident, notes):
    """MCO requires (max-min)/step to be whole; snap the maximum onto the grid and record it."""
    lo, hi, step = (numeric(config[k]) for k in ('minimum', 'maximum', 'step'))
    if step <= 0:
        raise ValueError('step must be positive')
    count = (hi - lo) / step
    if abs(count - round(count)) <= 1e-9 * max(1.0, abs(count)):
        return
    whole = max(1, math.floor(count + 1e-9))
    config['maximum'] = format(lo + whole * step, '.12g')
    notes.append(dict(what=str(ident), reason='maximum %s snapped to %s: (max-min)/step must be whole for MCO'
                      % (format(hi, '.12g'), config['maximum']), severity='warning'))


REQUIRES_MCO = '>=3.2.6'
REQUIRES_MCO_MULTIPLIER = '>=3.2.7'   # 3.2.6 cannot start with a bias variable and simM/fingers both selected
REQUIRES_NOTE = ('MCO 3.2.6 or later: earlier versions stop the run on MOM capacitor nv/nh (PDK callback at the Native Run '
                 'netlist stage), on non-integer resistor link groups and on a bias offset that refers to a corner variable. '
                 'For MCO 3.2.4/3.2.5 generate with mco_compat: true, which lists those parameters unticked. '
                 'switch_mode multiplier needs MCO 3.2.7: 3.2.6 stops at Start ("Cannot resolve selected device alias") '
                 'when a design variable is optimized together with fingers or the multiplier.')
COMPAT_APPLIES_TO = '<=3.2.5'
COMPAT_DEFAULT = dict(enabled=True, applies_to_mco=COMPAT_APPLIES_TO,
                      callback_params=[dict(master_cell='mom', params=['nv', 'nh']),
                                       dict(device_role='cap_mom', params=['nv', 'nh'])],
                      gridded_noninteger_links=[dict(device_role='res')])
COMPAT_CALLBACK_REASON = ('MCO 3.2.4 Native Run 网表阶段 PDK 回调失败（ADE-6029），MCO 3.2.6 已修复 '
                          '(PDK callback fails at the Native Run netlist stage; listed, not selected)')
COMPAT_LINK_REASON = ('MCO 链接组按 actual 值校验，网格吸附后坐标不等导致 run 中止，MCO 3.2.6 已修复 '
                      '(continuous resistor link group with a PDK grid and non-integer ratios; listed, not selected)')
VDC_DELTA_WARNING = ('%s: MCO 3.2.4 raises an error at capture because MAIN_CODE is unbound in the bias expression; '
                     'untick it before Run or use MCO 3.2.6 (the TB itself is unchanged with the default 0).')
SWITCH_MODES = ('linked', 'multiplier')
SWITCH_WINDOW = (0.5, 4.0)
LINKED_NOTE = ('switch_mode linked (default, CDF callbacks off, fast): the exported linked w group stays selected '
               '(exact exported ratios between bits); fingers stay at their exported values and are removed from '
               'the configuration (changing them by hand would break 1:2:4:8). Upsizing is limited by the bit whose '
               'per-finger w is closest to the PDK maximum.')
MULTIPLIER_NOTE = ('switch_mode multiplier: every bit shares one w and one finger count, the multiplier of bit k spans '
                   '[2^k s_min, 2^k s_max] in steps of 2^k, so total widths stay 1:2:4:8 and upsizing is no longer '
                   'limited by the top bit. Needs MCO native CDF callbacks (requirements.native_cdf_callbacks): '
                   'parameters of callback devices cannot run as one generation batch (about +24 s per candidate), and '
                   'the PDK callback may raise l of the multi-finger bits (a design rule of the process), so the bank is '
                   'electrically not strictly binary.')


def _switch_mode(options):
    mode = options.get('switch_mode') or 'linked'
    if mode not in SWITCH_MODES:
        raise ValueError('mco switch_mode must be one of ' + ', '.join(SWITCH_MODES))
    return mode


def _switch_multipliers(spec, options):
    """Multiplier CDF name per switch device role (option, else the DS binding parameter_map 'm')."""
    given = options.get('switch_multiplier')
    if isinstance(given, str):
        return {'*': given}
    if isinstance(given, dict):
        return dict(given)
    doc = options.get('variables') or {}
    roles = {v.get('device_role') for v in doc.get('variables') or []
             if v.get('bank') and v.get('device_role') and 'switch' in str(v.get('role'))}
    if not roles:
        return {}
    for folder in ((doc.get('inputs') or {}).get('design_dir'), (spec.get('source') or {}).get('generated_dir')):
        path = Path(folder) / 'binding.json' if folder else None
        if path and path.is_file():
            binding = json.loads(path.read_text())
            table = {}
            for role in roles:
                row = (binding.get('roles') or {}).get(role) or {}
                name = (row.get('parameter_map') or {}).get('m')
                if name:
                    limits = (row.get('limits') or {}).get('m')
                    table[role] = dict(name=name, limits=limits, source=str(path))
            return table
    return {}


def _ceil_grid(value, grid):
    return math.ceil(value / grid - 1e-9) * grid


def _floor_grid(value, grid):
    return math.floor(value / grid + 1e-9) * grid


def rewrite_bank_switches(variables, plan):
    """Per-bit bank switch groups (one switch instance per bit) for MCO, by ``plan.switch_mode``.

    linked: keep the exported linked w rows, drop the fingers rows. multiplier: shared w, shared fingers and a
    multiplier of 2^k x s per bit (needs MCO CDF callbacks). Returns (new variable list, notes).
    """
    mode = plan.get('switch_mode') or 'linked'
    multipliers = plan.get('switch_multipliers') or {}
    lo_factor, hi_factor = plan.get('switch_window') or SWITCH_WINDOW
    fmt = lambda x: format(x, '.12g')
    groups = {}
    for var in variables:
        bank = var.get('bank') or {}
        role = str(var.get('role') or '')
        if (var.get('kind') == 'instance' and bank.get('bit') is not None and 'switch' in role
                and var.get('canonical') in ('w', 'nf')):
            groups.setdefault((bank.get('register'), role), []).append(var)
    out, notes, removed = list(variables), [], set()
    for (register, role), rows in sorted(groups.items(), key=lambda item: str(item[0])):
        name = '%s.switch' % register
        by_path = {}
        for var in rows:
            by_path.setdefault(var['path'], {})[var['canonical']] = var
        bits = sorted(by_path, key=lambda path: by_path[path][next(iter(by_path[path]))]['bank']['bit'])
        if any(set(by_path[p]) != {'w', 'nf'} for p in bits):
            notes.append(dict(group=name, status='kept', reason='every bit needs one switch instance with a w and a fingers row'))
            continue
        first = by_path[bits[0]]
        factors = [int(by_path[p]['w']['bank'].get('factor') or 2 ** by_path[p]['w']['bank']['bit']) for p in bits]
        device = first['w'].get('device_role')
        w = [numeric(by_path[p]['w']['value']) for p in bits]
        nf = [int(round(numeric(by_path[p]['nf']['value']))) for p in bits]
        w_limits = [numeric(x) for x in (first['w'].get('limits') or [first['w']['min'], first['w']['max']])]
        # Current multipliers are not exported: infer them from total width = factor x bit-0 total (DS rule, m0 = 1).
        inferred = [factors[i] * w[0] * nf[0] / (w[i] * nf[i]) for i in range(len(bits))]
        current_m = [int(round(x)) for x in inferred]
        before = dict(w=[fmt(x) for x in w], fingers=nf, multiplier_inferred=current_m,
                      total_width=[fmt(w[i] * nf[i] * current_m[i]) for i in range(len(bits))],
                      groups=sorted({by_path[p][c].get('link_group') or '' for p in bits for c in ('w', 'nf')}))
        multiplier = multipliers.get(device) or multipliers.get('*')
        if isinstance(multiplier, str):
            multiplier = dict(name=multiplier, limits=None, source='option')
        problem = None
        if mode == 'multiplier':
            if factors[0] != 1 or len(set(factors)) != len(factors):
                problem = 'bit factors %s are not a binary bank starting at 1' % factors
            elif any(abs(x - round(x)) > 0.02 * max(1.0, x) for x in inferred):
                problem = 'total widths are not factor x bit 0 (inferred multipliers %s)' % [round(x, 3) for x in inferred]
            elif not multiplier:
                problem = 'multiplier parameter of device role %s unknown (binding parameter_map m)' % device
        if mode != 'multiplier' or problem:
            fingers_rows = {id(by_path[p]['nf']) for p in bits}
            out = [v for v in out if id(v) not in fingers_rows]
            upsizing = min(w_limits[1] / x for x in w)
            notes.append(dict(group=name, status='linked', mode='linked', register=register, role=role,
                              device_role=device, bits=bits, factors=factors, before=before,
                              upsizing_limit=round(upsizing, 4),
                              reason=LINKED_NOTE + ' Here at most %+.1f%% (w %s of %s at the limit %s).'
                              % ((upsizing - 1) * 100, fmt(max(w)), bits[w.index(max(w))], fmt(w_limits[1]))
                              + (' Requested switch_mode multiplier not applied: ' + problem if problem else '')))
            continue
        nf_limits = [int(numeric(x)) for x in (first['nf'].get('limits') or [1, max(nf)])]
        grid = numeric(first['w']['step']) if first['w'].get('step') else 1e-8
        w_lo = max(w_limits[0], _ceil_grid(w[0] * 0.5, grid))
        w_hi = min(w_limits[1], _floor_grid(w[0] * 2.0, grid))
        f_lo = max(nf_limits[0], math.ceil(nf[0] / 2))
        f_hi = min(nf_limits[1], 2 * nf[0])
        if f_hi <= f_lo:
            f_lo = max(nf_limits[0], min(f_lo, f_hi - 1))
        unit = w[0] * nf[0] * current_m[0]
        s_lo, s_hi = 1, max(2, math.ceil(hi_factor * unit / (w_hi * f_hi * current_m[0]) - 1e-9))
        m_limits = multiplier.get('limits') or [1, None]
        if m_limits[1] is not None and factors[-1] * s_hi > m_limits[1]:
            s_hi = max(1, int(m_limits[1]) // factors[-1])
        if not (w_lo < w_hi and f_lo < f_hi and s_lo < s_hi):
            notes.append(dict(group=name, status='kept', reason='no w, fingers or multiplier range inside the limits'))
            continue
        span = [w_lo * f_lo * s_lo * current_m[0] / unit, w_hi * f_hi * s_hi * current_m[0] / unit]
        new = []
        for i, path in enumerate(bits):
            k = factors[i]
            base, fing = by_path[path]['w'], by_path[path]['nf']
            common = {key: base.get(key) for key in ('kind', 'path', 'cell_library', 'cell', 'instance', 'master_library',
                                                     'master_cell', 'effects', 'role', 'device_role', 'bank')}
            new.append(dict(common, id=path + ':' + base['param'], param=base['param'], canonical='w', value=base['value'],
                            unit='m', value_type='real', min=fmt(w_lo), max=fmt(w_hi), step=fmt(grid),
                            link_group=name + '.w', link_ratio=1.0, default_selected=True,
                            derived=base.get('derived'), reason='shared per-finger width of every bit'))
            new.append(dict(common, id=path + ':' + fing['param'], param=fing['param'], canonical='nf', value=str(nf[i]),
                            unit='', value_type='int', min=str(f_lo), max=str(f_hi), step='1',
                            link_group=name + '.nf', link_ratio=1.0, default_selected=True,
                            derived=fing.get('derived'), reason='shared finger count of every bit'))
            new.append(dict(common, id=path + ':' + multiplier['name'], param=multiplier['name'], canonical='m',
                            value=str(current_m[i]), unit='', value_type='int', min=str(k * s_lo), max=str(k * s_hi),
                            step=str(k), link_group=name + '.m', link_ratio=float(k), default_selected=True,
                            derived=['totalM'], reason='multiplier %d x s: total width of bit = %d x W_unit' % (k, k)))
            removed.update(id(by_path[path][c]) for c in ('w', 'nf'))
        position = min(i for i, v in enumerate(out) if id(v) in {id(by_path[p]['w']) for p in bits})
        out = [v for v in out[:position] if id(v) not in removed] + new + [v for v in out[position:] if id(v) not in removed]
        notes.append(dict(group=name, status='rewritten', mode='multiplier', register=register, role=role,
                          device_role=device, multiplier=multiplier, bits=bits, factors=factors, before=before,
                          after=dict(w=[fmt(w_lo), fmt(w_hi), fmt(grid)], fingers=[f_lo, f_hi], s=[s_lo, s_hi],
                                     multiplier_of_bit=['%d x s' % k for k in factors],
                                     unit_width_current=fmt(unit), unit_width_span=[round(x, 4) for x in span],
                                     requested_span=[lo_factor, hi_factor]),
                          reason=MULTIPLIER_NOTE))
        if span[0] > lo_factor or span[1] < hi_factor:
            notes.append(dict(group=name, status='narrow', reason='unit width covers %.3gx..%.3gx of the current, '
                              'less than the requested %gx..%gx' % (span[0], span[1], lo_factor, hi_factor)))
    return out, notes


def switch_requirements(notes):
    """MCO requirements declared in the profile: CDF callbacks only when a multiplier group was rewritten."""
    return {'native_cdf_callbacks': True} if any(n.get('mode') == 'multiplier' and n.get('status') == 'rewritten'
                                                for n in notes) else {}


def resolve_variables(spec):
    """MCO parameter rows (with IDs and evidence) and skipped variables with a reason."""
    plan = spec['mco']
    m = spec['maestro']
    lib, cell, test = m['lib'], m['cell'], m['test']
    doc = plan.get('variables') or {}
    rows, skipped = [], []
    corner_vars = {k for c in spec.get('corners', []) for k in c.get('variables', {})}
    codes = {r['code_variable'] for r in spec.get('registers', [])}
    seen = set()
    variables_in, rewrites = rewrite_bank_switches(doc.get('variables') or [], plan)
    from .cell_views import mco_variables, split_replaced
    variables_in, replaced = split_replaced(spec, variables_in)
    skipped.extend(replaced)
    variables_in = variables_in + mco_variables(spec)
    for note in rewrites:
        if note.get('status') == 'linked' and 'not applied' in note['reason']:
            skipped.append(dict(what='switch group ' + note['group'], severity='warning', reason=note['reason']))
        elif note.get('status') in ('kept', 'narrow'):
            skipped.append(dict(what='switch group ' + note['group'], severity='warning', reason=note['reason']))
    for var in variables_in:
        ident = var.get('id') or var.get('name') or var.get('path')
        try:
            integer = var.get('value_type') == 'int'
            if var.get('kind') == 'instance':
                path = var.get('path') or ''
                tb_path = '/' + plan['dut_instance'] + (path if path.startswith('/') else '/' + path)
                if not valid_instance_path(tb_path):
                    raise ValueError('instance path not supported by MCO: ' + tb_path)
                name = var['param']
                pid = parameter_id(lib, cell, DESIGN_VIEW, tb_path, name)
                evidence = dict(design_library=lib, design_cell=cell, design_view=DESIGN_VIEW,
                                hierarchy_path=tb_path, name=name,
                                master_library=var['master_library'], master_cell=var['master_cell'])
                if not evidence['master_library'] or not evidence['master_cell']:
                    raise ValueError('master library/cell missing')
            elif var.get('kind') == 'master':
                # A shared unit cell instantiated several times: MCO 3.2.2 master scope, one value for every
                # occurrence (master_parameters.master_parameter_id; evidence settings_state.MASTER_EVIDENCE).
                name = var.get('param') or var.get('name')
                impl = (var.get('implementation_library') or var.get('cell_library'),
                        var.get('implementation_cell') or var.get('cell'),
                        var.get('implementation_view') or var.get('view') or 'schematic')
                instance = var.get('implementation_instance') or var.get('instance')
                if not all(isinstance(x, str) and x for x in impl + (instance, name)):
                    raise ValueError('master parameter needs the implementation library/cell/view, instance and param')
                pid = master_parameter_id(*impl, instance, name)
                if var.get('parameter_id') and var['parameter_id'] != pid:
                    raise ValueError('DS parameter_id %s differs from the MCO master ID %s' % (var['parameter_id'], pid))
                evidence = dict(implementation_library=impl[0], implementation_cell=impl[1],
                                implementation_view=impl[2], implementation_instance=instance, name=name)
                paths = var.get('occurrence_paths') or var.get('paths') or ([var['path']] if var.get('path') else [])
                occurrences = []
                for path in paths:
                    full = '/' + plan['dut_instance'] + (path if path.startswith('/') else '/' + path)
                    if not valid_instance_path(full):
                        raise ValueError('occurrence path not supported by MCO: ' + full)
                    occurrences.append(full)
                tb_path = occurrences[0] if occurrences else 'master:%s/%s/%s/%s' % (impl + (instance,))
            elif var.get('kind') == 'design_variable':
                name = var['name']
                if not _IDENTIFIER.fullmatch(name):
                    raise ValueError('design variable name not supported by MCO')
                if name in codes or name == FREQUENCY_VARIABLE:
                    raise ValueError('code and frequency-hint variables are set by the corners')
                if name in corner_vars:
                    raise ValueError('a corner defines this variable (MCO design-variable conflict)')
                if name not in spec.get('variables', {}):
                    raise ValueError('not a variable of the TB test')
                try:
                    current = numeric(spec['variables'][name])
                except ValueError:
                    raise ValueError('TB value is an expression (%s), not a constant' % spec['variables'][name])
                var = dict(var, value=var.get('value', current))
                tb_path = '$design_variables/' + test
                pid = design_variable_id(lib, cell, DESIGN_VIEW, test, name)
                evidence = dict(design_library=lib, design_cell=cell, design_view=DESIGN_VIEW,
                                hierarchy_path=tb_path, name=name, source_kind='top', variable_test=test)
            else:
                raise ValueError('unknown variable kind ' + repr(var.get('kind')))
            if pid in seen:
                raise ValueError('duplicate parameter')
            value = numeric(var['value']) if var.get('value') is not None else None
            lo = numeric(var['min']) if var.get('min') is not None else None
            hi = numeric(var['max']) if var.get('max') is not None else None
            if lo is None or hi is None:
                if value is None or value <= 0:
                    raise ValueError('no range and no positive current value')
                dlo, dhi = _default_range(value, integer)
                lo = dlo if lo is None else lo
                hi = dhi if hi is None else hi
            if not lo < hi:
                raise ValueError('minimum must be below maximum')
            config = dict(selected=var.get('default_selected', True) is not False, minimum=_text(var.get('min', lo)), maximum=_text(var.get('max', hi)),
                          unit='', scale='linear', value_type='integer' if integer else 'float')
            if var.get('step') is not None:
                config['step'] = _text(var['step'])
            elif integer:
                config['step'] = '1'
            if var.get('link_group'):
                config['link_group'] = str(var['link_group'])
            if config.get('step') is not None:
                _align(config, ident, skipped)
            elif var.get('kind') == 'instance' and name in _COUNT_PARAMS:
                skipped.append(dict(what=str(ident), severity='warning',
                                    reason='count parameter %s is continuous (no step): MCO may propose non-integer values' % name))
            seen.add(pid)
            row = dict(source=var, tb_path=tb_path, parameter_id=pid, evidence=evidence, config=config)
            if var.get('kind') == 'master':
                row.update(scope='master', occurrence_paths=occurrences)
            rows.append(row)
        except (KeyError, ValueError, TypeError) as error:
            skipped.append(dict(what=str(ident), reason=str(error)))
    window = plan.get('bias_delta') or BIAS_DELTA
    for name, delta in bias_offsets(spec).items():
        pid = design_variable_id(lib, cell, DESIGN_VIEW, test, delta)
        evidence = dict(design_library=lib, design_cell=cell, design_view=DESIGN_VIEW,
                        hierarchy_path='$design_variables/' + test, name=delta, source_kind='global', variable_test=test)
        source = dict(id=delta, kind='design_variable', name=delta, value='0', min=window['minimum'],
                      max=window['maximum'], step=window['step'], unit='V', role='bias.offset',
                      effects=['power', 'pn', 'loop_gain'], offsets=name, expression=spec['variables'][name],
                      reason='per-code bias table: tuned as a global offset of %s' % name)
        config = dict(selected=True, minimum=window['minimum'], maximum=window['maximum'], unit='',
                      scale='linear', value_type='float', step=window['step'])
        rows.append(dict(source=source, tb_path=evidence['hierarchy_path'], parameter_id=pid, evidence=evidence,
                         config=config))
    groups = {}
    for row in rows:
        group = row['config'].get('link_group')
        if group:
            groups.setdefault(group, []).append(row)
    for group, members in groups.items():
        if len(members) < 2:
            continue
        counts = set()
        for row in members:
            step = row['config'].get('step')
            if step is None:
                counts.add(None)
            else:
                counts.add(round((numeric(row['config']['maximum']) - numeric(row['config']['minimum'])) / numeric(step), 6))
        if len(counts) > 1:
            skipped.append(dict(what='link_group ' + group,
                                reason='members differ in step count %s; MCO rejects the group at Start' % sorted(map(str, counts))))
    apply_compat(rows, skipped, plan.get('mco_compat'))
    return rows, skipped


def compat_defaults():
    """COMPAT_DEFAULT plus the site's resistor cells (matched by name when a row carries no device role)."""
    cells = [dict(master_cell=name) for name in site.settings().get('mco_compat_resistor_cells', [])]
    return dict(COMPAT_DEFAULT, gridded_noninteger_links=COMPAT_DEFAULT['gridded_noninteger_links'] + cells)


def compat_policy(value):
    """Normalized MCO compatibility policy (option ``mco_compat``: true/false or a mapping; default off)."""
    if value in (None, False):
        return dict(enabled=False)
    policy = compat_defaults()
    if isinstance(value, dict):
        unknown = set(value) - set(COMPAT_DEFAULT)
        if unknown:
            raise ValueError('unknown mco_compat keys: ' + ', '.join(sorted(unknown)))
        policy.update(copy.deepcopy(value))
    elif value is not True:
        raise ValueError('mco_compat must be true, false or a mapping')
    return policy


def _rule_matches(rule, source):
    for key in ('master_cell', 'device_role', 'role'):
        if rule.get(key) and rule[key].lower() not in str(source.get(key) or '').lower():
            return False
    return any(rule.get(key) for key in ('master_cell', 'device_role', 'role'))


def apply_compat(rows, skipped, policy):
    """Deselect (keep listed) parameters that MCO <= 3.2.5 cannot run; record every one in the profile."""
    if not policy or not policy.get('enabled'):
        return []
    done = []
    for row in rows:
        source = row['source']
        for rule in policy.get('callback_params') or []:
            if _rule_matches(rule, source) and row['evidence'].get('name') in (rule.get('params') or []) \
                    and row['config']['selected']:
                row['config']['selected'] = False
                row['compat'] = 'callback'
                done.append(row)
                skipped.append(dict(what=str(source.get('id') or row['tb_path']), severity='warning', compat=True,
                                    reason=COMPAT_CALLBACK_REASON))
    link_rules = policy.get('gridded_noninteger_links')
    if link_rules is True:
        link_rules = compat_defaults()['gridded_noninteger_links']
    if link_rules:
        groups = {}
        for row in rows:
            if row['config'].get('link_group'):
                groups.setdefault(row['config']['link_group'], []).append(row)
        for group, members in groups.items():
            ratios = [float(m['source'].get('link_ratio') or 1.0) for m in members]
            continuous = all(m['config'].get('step') is None for m in members)
            gridded = any(m['source'].get('grid') or m['source'].get('step') or m['source'].get('limits') for m in members)
            device = any(_rule_matches(rule, m['source']) for rule in link_rules for m in members)
            if len(members) > 1 and device and continuous and gridded and any(abs(r - round(r)) > 1e-9 for r in ratios):
                for m in members:
                    if m['config']['selected']:
                        m['config']['selected'] = False
                        m['compat'] = 'link_group'
                        done.append(m)
                skipped.append(dict(what='link_group ' + group, severity='warning', compat=True,
                                    reason=COMPAT_LINK_REASON + ' (ratios %s)' % [round(r, 4) for r in ratios]))
    return done





def metrics(spec):
    """Objective/constraint rows with their output, corners and limit (profile and MCO)."""
    plan = spec['mco']
    test = spec['maestro']['test']
    name = {role: plan['corners'][role]['name'] for role in ROLES}
    lim = plan['limits']
    key = lambda output: test + '::' + output
    out = []
    targets, notes = fom_targets(lim)
    for offset in plan['offsets_hz']:
        k = offset_key(offset)
        output = plan['outputs']['fom'][k]
        row = dict(id='FoM_' + {'100000': '100k', '1000000': '1M', '10000000': '10M'}.get(k, k), kind='objective',
                   output=output, output_key=key(output), test=test, corners=[name[r] for r in ROLES],
                   aggregation='min', direction='maximize',
                   description='worst FoM of the lowest, centre and highest frequency codes at %s Hz' % k)
        if k in targets:
            row['target'] = targets[k]
            row['target_source'] = notes[k]
        out.append(row)
    def constraint(ident, output, role, operator, limit, aggregation, description, source):
        out.append(dict(id=ident, kind='constraint', output=output, output_key=key(output), test=test,
                        corners=[name[role]], aggregation=aggregation, operator=operator, limit=limit,
                        limit_source=source, description=description))
    if lim.get('f_hi_hz') is not None:
        constraint('f0_max_cover', plan['outputs']['f0'], 'MCO_FMAX', '>=', lim['f_hi_hz'], 'min',
                   'all capacitors off reaches the upper band end', 'spec.f_hi_hz')
    if lim.get('f_lo_hz') is not None:
        constraint('f0_min_cover', plan['outputs']['f0'], 'MCO_FMIN', '<=', lim['f_lo_hz'], 'max',
                   'all capacitors on reaches the lower band end', 'spec.f_lo_hz')
    if lim.get('p_max_w') is not None:
        constraint('power', plan['outputs']['power'], 'MCO_FMID', '<=', lim['p_max_w'], 'max',
                   'total DC power at the centre code', 'spec.p_max_w')
    swing, source = lim.get('swing_min_v'), 'spec.swing_min_v'
    if swing is None:
        vdd, origin = lim.get('vdd_v'), 'spec.vdd_v'
        if vdd is None:
            try:
                vdd, origin = numeric(spec.get('variables', {}).get('VDD')), 'TB variable VDD'
            except (TypeError, ValueError):
                vdd = None
        if vdd:
            swing = round(SWING_DEFAULT_FRACTION * vdd, 6)
            source = 'tbgen default %g x VDD (VDD = %g V from %s); the specification gives no swing limit' % (
                SWING_DEFAULT_FRACTION, vdd, origin)
    if swing is not None:
        constraint('swing', plan['outputs']['swing'], 'MCO_FMIN', '>=', swing, 'min',
                   'differential peak-to-peak swing with every capacitor connected', source)
    for row in [r for r in out if r['kind'] == 'objective' and 'target' in r]:
        out.append(dict(id=row['id'] + '_target', kind='constraint', output=row['output'], output_key=row['output_key'],
                        test=test, corners=list(row['corners']), aggregation='min', operator='>=', limit=row['target'],
                        limit_source=row['target_source'],
                        description='FoM target (remove in MCO to optimize without it); ' + row['target_source']))
    return out


def configuration(spec, setup_dir, rows, metric_rows):
    """A ``mco.configuration.v1`` document (MCO 3.2.2 Load Configuration)."""
    m = spec['maestro']
    plan = spec['mco']
    lib, cell, test = m['lib'], m['cell'], m['test']
    # No 'path': MCO warns "Saved configuration refers to another setup" whenever the saved path is not the opened
    # setup's (TB copied, moved or reached by another path); the identity alone names the Maestro.
    setup = dict(identity=dict(library=lib, cell=cell, view=m['view']), backend='maestro',
                 designs=[], tests=[dict(name=test, library=lib, cell=cell, view=DESIGN_VIEW)])
    outputs = []
    for row in metric_rows:
        if row['output_key'] not in [o['key'] for o in outputs]:
            outputs.append(dict(key=row['output_key'], test=test, name=row['output']))
    objectives = [dict(output_key=r['output_key'], direction=r['direction'], aggregation=r['aggregation'],
                       corners=list(r['corners'])) for r in metric_rows if r['kind'] == 'objective']
    constraints = [dict(output_key=r['output_key'], operator=r['operator'], limit=_fmt(r['limit']),
                        aggregation=r['aggregation'], corners=list(r['corners']))
                   for r in metric_rows if r['kind'] == 'constraint']
    algorithm = plan['algorithm']
    name = algorithm['algorithm']
    nested = {k: str(v) for k, v in algorithm.items() if k not in ('algorithm', 'generations')}
    # Without a shared master row MCO infers the cells from the parameter paths (qualified); a master row has no
    # path, so then the owning cells are saved explicitly.
    cells = cell_selection(lib, cell, rows, spec['dut'].get('lib')) if any(r.get('scope') == 'master' for r in rows) else []
    settings = dict(schema_version=UI_SCHEMA, setup=copy.deepcopy(setup), cells=cells,
                    parameters=[dict(parameter_id=r['parameter_id'], evidence=r['evidence'], config=r['config']) for r in rows],
                    outputs=outputs, objectives=objectives, constraints=constraints,
                    optimization=dict(algorithm=name, generations=str(algorithm['generations']),
                                      algorithm_parameters={name: nested},
                                      algorithm_parameter_manual=[[name, k] for k in nested]))
    document = dict(schema_version=CONFIGURATION_SCHEMA,
                    saved_at=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),
                    source_setup=copy.deepcopy(setup), settings=settings,
                    execution_selection=dict(tests=[test]), selection=dict(provided=bool(cells)))
    paths = [p for r in rows for p in (r.get('occurrence_paths') if r.get('scope') == 'master' else [r['tb_path']])]
    scopes = sorted({p.rsplit('/', 1)[0] for p in paths if p.startswith('/')})
    scopes = [s for s in scopes if s and valid_instance_path(s)]
    # A shared master needs every occurrence in the catalogue: master rows keep the whole-tree discovery.
    if scopes and not any(r.get('scope') == 'master' for r in rows):
        document['instance_path_selection'] = dict(
            schema_version=INSTANCE_PATHS_SCHEMA,
            scopes=[dict(design=dict(library=lib, cell=cell, view=DESIGN_VIEW), hierarchy_path=s) for s in scopes])
    return document


def cell_scope_id(library, cell, view, path):
    """MCO 3.2.2 cell scope ID: the design and the cell path."""
    return 'cell_scope:' + hashlib.sha1('\x1f'.join((library, cell, view, path)).encode('utf-8')).hexdigest()[:20]


def cell_selection(lib, cell, rows, dut_library=None):
    """The cells MCO must select so that every parameter row is in its catalogue.

    MCO 3.2.2 applies the selected cells with their direct devices only (prepared cell_selection direct_devices) and,
    without a saved selection, infers cells from parameter paths: a master-scope row has no path, so its bank unit
    cell was never selected and every shared row was skipped at Load. One owning cell per parameter: the parent of an
    instance path, and for a shared master the parent of its first occurrence (MCO's master catalogue then gathers
    every occurrence of that implementation from the whole hierarchy). Evidence = cell_scope_records."""
    design = dict(library=lib, cell=cell, view=DESIGN_VIEW)
    found = {}
    for row in rows:
        source = row['source']
        if row.get('scope') == 'master' or source.get('kind') == 'master':
            paths = row.get('occurrence_paths') or [row['tb_path']]
            owner = (source.get('implementation_library') or source.get('cell_library') or dut_library,
                     source.get('implementation_cell') or source.get('cell'),
                     source.get('implementation_view') or 'schematic')
            instance = source.get('implementation_instance') or source.get('instance')
            first = paths[0] if paths and paths[0].startswith('/') else ''
            # an occurrence is the device path (DS: .../U0_0/MSW) or the unit cell occurrence (.../U0_0)
            path = first.rsplit('/', 1)[0] if instance and first.rsplit('/', 1)[-1] == instance else first
        elif source.get('kind') == 'instance':
            owner = (source.get('cell_library') or dut_library, source.get('cell'), source.get('cell_view') or 'schematic')
            path = row['tb_path'].rsplit('/', 1)[0]
        else:
            continue
        if not path or not all(isinstance(x, str) and x for x in owner) or not valid_instance_path(path):
            continue
        found.setdefault(path, owner)
    cells = []
    for path in sorted(found):
        library, owner_cell, view = found[path]
        cells.append(dict(scope_id=cell_scope_id(lib, cell, DESIGN_VIEW, path), selected=True,
                          evidence=dict(design=dict(design), hierarchy_path=path, library=library, cell=owner_cell,
                                        view=view, master_library=library, master_cell=owner_cell, master_view=view)))
    return cells


def configuration_name(spec):
    return 'MCO_' + spec['maestro']['cell'] + '_DS.json'


def profile(spec, setup_dir, rows, skipped, metric_rows, fingerprint):
    from . import __version__
    from .spec import digest
    plan = spec['mco']
    m = spec['maestro']
    switches = rewrite_bank_switches((plan.get('variables') or {}).get('variables') or [], plan)[1]
    doc = copy.deepcopy(plan.get('variables'))
    if doc:
        by_ident = {(r['source'].get('id'), r['source'].get('path'), r['source'].get('param'), r['source'].get('name')): r for r in rows}
        for var in doc.get('variables') or []:
            row = by_ident.get((var.get('id'), var.get('path'), var.get('param'), var.get('name')))
            if row:
                var.update(tb_path=row['tb_path'], parameter_id=row['parameter_id'])
    return dict(schema=PROFILE_SCHEMA,
                generator=dict(tool='vco-tb-generator', version=__version__),
                created_at=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),
                tb=dict(library=m['lib'], cell=m['cell'], view=m['view'], test=m['test'], design_view=DESIGN_VIEW,
                        dut_instance=plan['dut_instance'], dut=copy.deepcopy(spec['dut']), maestro_dir=str(setup_dir),
                        completeness=spec.get('completeness'), spec_hash=digest(spec)),
                registers=[dict(name=r['name'], variable=r['code_variable'], width=r['width'], invert=bool(r.get('invert')),
                                main=r['name'] == plan['main_register']) for r in spec.get('registers', [])],
                corners={role: dict(name=plan['corners'][role]['name'], created=plan['corners'][role]['created'],
                                    physical_code=plan['physical_codes'][role], variables=plan['corners'][role]['variables'])
                         for role in ROLES},
                bias_offsets={name: dict(offset_variable=delta, default='0', original=spec['variables'][name],
                                         tb_value=biased_expression(spec['variables'][name], delta),
                                         range=dict(spec['mco'].get('bias_delta') or BIAS_DELTA), unit='V',
                                         note=bias_note(spec, delta))
                              for name, delta in bias_offsets(spec).items()},
                nominal_enabled=plan['keep_nominal'], nominal_codes=plan.get('nominal_codes'), lut_source=plan['lut_source'],
                frequency_hint_source=plan['frequency_hint_source'],
                switch_mode=plan.get('switch_mode', 'linked'), switch_rewrites=switches,
                requires_mco=REQUIRES_MCO_MULTIPLIER if switch_requirements(switches) else REQUIRES_MCO,
                requires_mco_note=REQUIRES_NOTE,
                requirements=switch_requirements(switches),
                spec=plan['limits'], metrics=metric_rows,
                mco_variables=doc, parameters=[dict(parameter_id=r['parameter_id'], tb_path=r['tb_path'],
                                                    name=r['evidence']['name'], link_group=r['config'].get('link_group'),
                                                    selected=r['config']['selected'],
                                                    scope=r.get('scope', 'occurrence'),
                                                    occurrence_paths=r.get('occurrence_paths'),
                                                    derived=list(r['source'].get('derived') or []))
                                               for r in rows],
                notes=([DERIVED_NOTE] if any(r['source'].get('derived') for r in rows) else []) +
                      ([MASTER_NOTE] if any(r.get('scope') == 'master' for r in rows) else []),
                skipped=skipped + list((doc or {}).get('skipped') or []),
                warnings=list((doc or {}).get('warnings') or []) +
                         ([MULTIPLIER_NOTE] if switch_requirements(switches) else []) +
                         ([VDC_DELTA_WARNING % delta for delta in bias_offsets(spec).values()]
                          if (plan.get('mco_compat') or {}).get('enabled') else []),
                mco_compat=dict(plan.get('mco_compat') or dict(enabled=False),
                                deselected=[dict(parameter_id=r['parameter_id'], tb_path=r['tb_path'],
                                                 name=r['evidence']['name'], link_group=r['config'].get('link_group'),
                                                 rule=r['compat']) for r in rows if r.get('compat')]),
                mco_configuration=configuration_name(spec),
                fingerprint=dict(algorithm=FINGERPRINT_ALGORITHM, hash='sha256', source='maestro.sdb + active.state',
                                 fields=FINGERPRINT_FIELDS, value=fingerprint, use='information only'))


FINGERPRINT_ALGORITHM = 'vco.mco_profile.semantic_setup.v1'
FINGERPRINT_FIELDS = ('tests: name, library, cell, view, enabled; outputs per test: name, expression; '
                      'corners: name, enabled, variable values; global variable names. Canonical JSON (sorted keys), '
                      'sha256. Read from maestro.sdb <active> and active.state; histories and results are excluded, so '
                      'a run or a reopen does not change it.')


def semantic_setup(setup_dir):
    """The MCO-relevant content of a saved Maestro setup (no history, no results)."""
    import xml.etree.ElementTree as ET
    from .effective import fields, literal, variables
    setup_dir = Path(setup_dir)
    active = ET.parse(setup_dir / 'maestro.sdb').getroot().find('active')
    if active is None:
        raise ValueError('maestro.sdb has no active setup')
    tests = {}
    for test in active.findall('./tests/test'):
        options = {(o.text or '').strip(): o.findtext('value', '').strip() for o in test.findall('./tooloptions/option')}
        tests[(test.text or '').strip()] = dict(library=options.get('lib'), cell=options.get('cell'),
                                                view=options.get('view'), enabled=test.get('enabled', '1') != '0',
                                                outputs={})
    state = setup_dir / 'active.state'
    if state.is_file():
        root = ET.parse(state).getroot()
        for test in root.findall('./Test'):
            row = tests.get(test.get('Name'))
            if row is None:
                continue
            for component in test.findall('./component'):
                if component.get('Name') != 'outputs':
                    continue
                for field in component.findall('./partition/field[@Name="outputList"]/field'):
                    f = fields(field)
                    if f.get('name') and (f.get('expression') or 'nil') != 'nil':
                        row['outputs'][str(literal(f['name']))] = f['expression']
    corners = {(c.text or '').strip(): dict(enabled=c.get('enabled', '1') != '0', variables=variables(c))
               for c in active.findall('./corners/corner')}
    names = sorted((v.text or '').strip() for v in active.findall('./vars/var'))
    return dict(tests=tests, corners=corners, global_variables=names)


def semantic_fingerprint(setup_dir):
    text = json.dumps(semantic_setup(setup_dir), sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


BIAS_DELTA = dict(minimum='-0.2', maximum='0.2', step='0.005')
BIAS_NOTE = ('VDC = (<per-code bias expression>) + %s. The offset is a Maestro global variable, 0 by default (the '
             'original bias); MCO tunes it in %s. Keep VDC inside [0.2 V, VDD] at every code: '
             'check the three corners after adopting an offset.')


def bias_delta(value):
    """The MCO range of a per-code bias offset in volt: {minimum, maximum[, step]}, 0 (the original bias) inside."""
    if not isinstance(value, dict) or set(value) - {'minimum', 'maximum', 'step'} or not {'minimum', 'maximum'} <= set(value):
        raise ValueError('mco bias_delta needs minimum and maximum, and optionally step')
    out = {k: _text(value.get(k, BIAS_DELTA['step'])) for k in ('minimum', 'maximum', 'step')}
    lo, hi, step = (numeric(out[k]) for k in ('minimum', 'maximum', 'step'))
    if not lo <= 0 <= hi or not lo < hi or not 0 < step <= hi - lo:
        raise ValueError('mco bias_delta needs minimum <= 0 <= maximum and a positive step inside the range')
    return out


def bias_note(spec, delta):
    window = spec['mco'].get('bias_delta')
    text = ('%s..%s V, %s V steps' % (window['minimum'], window['maximum'], window['step']) if window
            else '-0.2..+0.2 V, 5 mV steps')
    return BIAS_NOTE % (delta, text)


def bias_offsets(spec):
    """Bias controls whose value is an expression (per-code bias table) get a global offset variable.

    Only with an MCO profile. A constant bias stays a plain design variable (DS ``VDC`` row).
    Returns {variable: offset variable}.
    """
    if not spec.get('mco') or spec.get('mode') != 'create_new':
        return {}
    out = {}
    variables = spec.get('variables', {})
    for control in spec.get('controls', []):
        name = control.get('value')
        value = variables.get(name)
        if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name) or not isinstance(value, str):
            continue
        try:
            numeric(value)
        except ValueError:
            out[name] = 'VCO_%s_DELTA' % name
    return out


def biased_expression(expression, delta):
    return '(' + expression + ')+' + delta


def write_sidecars(spec, setup_dir):
    """Write both sidecars once into the maestro view directory (inside the library lock)."""
    setup_dir = Path(setup_dir)
    sdb = setup_dir / 'maestro.sdb'
    if not sdb.is_file():
        raise RuntimeError('maestro.sdb missing; cannot fingerprint the MCO profile: ' + str(sdb))
    rows, skipped = resolve_variables(spec)
    metric_rows = metrics(spec)
    fingerprint = semantic_fingerprint(setup_dir)
    config = configuration(spec, setup_dir, rows, metric_rows)
    record = profile(spec, setup_dir, rows, skipped, metric_rows, fingerprint)
    paths = {}
    for name, value in ((configuration_name(spec), config), (PROFILE_FILE, record)):
        path = setup_dir / name
        temporary = setup_dir / ('.' + name + '.tmp')
        temporary.write_text(json.dumps(value, indent=1, ensure_ascii=False, allow_nan=False) + '\n')
        temporary.replace(path)
        paths[name] = str(path)
    return dict(profile=paths[PROFILE_FILE], configuration=paths[configuration_name(spec)],
                parameters=len(rows), skipped=len(skipped),
                objectives=sum(r['kind'] == 'objective' for r in metric_rows),
                constraints=sum(r['kind'] == 'constraint' for r in metric_rows))
