"""L-e delivery test: the L-c oscillator test plus what the VCO delivery UI needs.

L-c measures one operating point. A delivered VCO is judged over its code table,
its supply and its temperature, so L-e adds, without changing L-c or L-d:

* scalar outputs: total and per-supply DC power, differential peak and
  peak-to-peak swing, single-ended fundamental and DC (output common mode),
  2f/3f differential harmonic ratios, single-ended 2f ratio, 2f common-mode
  amplitude, FoM at every phase-noise offset (four offsets by default) and the
  register codes echoed as outputs;
* native corners (independent of each other, so no cross product): one corner
  per code (main code plus the LUT-selected codes of the other registers), a
  supply sweep at a few codes (pushing) and a temperature sweep at a few codes
  (temperature drift);
* ``summarize`` turns the qualified run points into the per-code table with
  step / Kvco / monotonicity, pushing (Hz/V) and drift (ppm/degC).

Every corner only carries ``vars`` (the qualified native corner format), so the
existing effective-setup reader and multiset coverage check apply unchanged.
"""
import copy
import math

from .effective import numeric

DEFAULT_OFFSETS_HZ = (1e4, 1e5, 1e6, 1e7)
DEFAULT_TEMPERATURES_C = (-40, 27, 125)
DEFAULT_VDD_FACTORS = (0.95, 1.0, 1.05)
FREQUENCY_VARIABLE = 'VCO_F_GUESS'
SCHEMA = 'vco-tbgen.delivery.v1'


def _fmt(value):
    return format(float(value), '.10g')


def offset_label(offset):
    """Stable column label of a phase-noise offset: 10000, 1000000, 2500.5."""
    offset = float(offset)
    return str(int(offset)) if offset.is_integer() else format(offset, '.10g')


def _register_table(spec):
    rows = spec.get('registers', [])
    if not rows:
        raise ValueError('L-e needs at least one code register (the main tuning register)')
    return rows


def _main_register(spec, name=None):
    rows = _register_table(spec)
    if name:
        for row in rows:
            if row['name'] in (name, 'REG_' + name):
                return row
        raise ValueError('unknown main register: ' + str(name))
    for row in rows:
        if row['name'] in ('REG_main', 'main'):
            return row
    return rows[0]


def _code_list(value, width, allow_empty=False):
    top = 2 ** width - 1
    if value in (None, 'all'):
        return list(range(top + 1))
    codes = sorted({int(v) for v in value})
    if (not codes and not allow_empty) or any(c < 0 or c > top for c in codes):
        raise ValueError('delivery codes must be integers in 0..' + str(top))
    return codes


def _lut_codes(lut, main_code, others):
    """Codes of the other registers for one main code (LUT rows or a mapping)."""
    row = {}
    if isinstance(lut, dict):
        row = lut.get(str(main_code), lut.get(main_code, {}))
    elif isinstance(lut, list):
        for item in lut:
            if int(item.get('main', item.get('code', -1))) == main_code:
                row = item
                break
    if not isinstance(row, dict):
        # A bare integer applies to the single other register.
        if len(others) != 1:
            raise ValueError('LUT rows need named register codes when there are several registers')
        row = {others[0]['name'].replace('REG_', '', 1): row}
    result = {}
    for reg in others:
        short = reg['name'].replace('REG_', '', 1)
        for key in (short, reg['name'], reg['code_variable']):
            if key in row:
                code = int(row[key])
                if not 0 <= code < 2 ** reg['width']:
                    raise ValueError('LUT code out of range for ' + short)
                result[reg['code_variable']] = code
                break
    return result


def _hint(hints, code):
    if not hints:
        return None
    table = {int(k): float(v) for k, v in hints.items()}
    if code in table:
        return table[code]
    keys = sorted(table)
    if len(keys) == 1:
        return table[keys[0]]
    lo = max([k for k in keys if k < code] or [keys[0]])
    hi = min([k for k in keys if k > code] or [keys[-1]])
    if lo == hi:
        lo, hi = (keys[0], keys[1]) if code < keys[0] else (keys[-2], keys[-1])
    return table[lo] + (table[hi] - table[lo]) * (code - lo) / (hi - lo)


def delivery_options(spec, options=None):
    """Normalize the caller's delivery options against the actual fixture spec."""
    options = copy.deepcopy(options or {})
    main = _main_register(spec, options.get('main_register'))
    others = [r for r in _register_table(spec) if r is not main]
    codes = _code_list(options.get('codes', 'all'), main['width'])
    top = 2 ** main['width'] - 1
    default_few = sorted({0, (top + 1) // 2, top})
    push_codes = _code_list(options.get('push_codes', default_few), main['width'], True)
    temp_codes = _code_list(options.get('temp_codes', default_few), main['width'], True)
    offsets = sorted({numeric(v) for v in options.get('offsets_hz', DEFAULT_OFFSETS_HZ)})
    if not offsets or any(not math.isfinite(v) or v <= 0 for v in offsets):
        raise ValueError('delivery offsets must be finite and positive')
    vdd_variable = options.get('vdd_variable', 'VDD')
    nominal = spec.get('variables', {}).get(vdd_variable)
    if nominal is None:
        raise ValueError('pushing needs the supply variable ' + vdd_variable)
    nominal = numeric(nominal)
    vdd_values = options.get('vdd_values')
    if vdd_values is None:
        vdd_values = [nominal * f for f in options.get('vdd_factors', DEFAULT_VDD_FACTORS)]
    vdd_values = sorted({float(_fmt(numeric(v))) for v in vdd_values})
    temperatures = sorted({float(numeric(v)) for v in options.get('temperatures_c', DEFAULT_TEMPERATURES_C)})
    if len(vdd_values) < 2 and push_codes:
        raise ValueError('pushing needs at least two supply values')
    if len(temperatures) < 2 and temp_codes:
        raise ValueError('temperature drift needs at least two temperatures')
    lut = options.get('lut')
    hints = options.get('frequency_hints_hz')
    return dict(schema=SCHEMA, main_register=main['name'], main_variable=main['code_variable'],
                other_variables=[r['code_variable'] for r in others],
                codes=codes, lut=copy.deepcopy(lut), push_codes=push_codes, temp_codes=temp_codes,
                vdd_variable=vdd_variable, vdd_nominal=nominal, vdd_values=vdd_values,
                temperatures_c=temperatures, offsets_hz=offsets,
                frequency_hints_hz=({str(k): float(v) for k, v in hints.items()} if hints else None),
                frequency_variable=FREQUENCY_VARIABLE if hints else None)


def delivery_corners(spec, plan):
    """Independent native corners: per code, supply sweep, temperature sweep."""
    main = _main_register(spec, plan['main_register'])
    others = [r for r in _register_table(spec) if r is not main]
    width = len(str(2 ** main['width'] - 1))
    corners = []

    def code_vars(code):
        values = {plan['main_variable']: code}
        if plan.get('lut') is not None:
            values.update(_lut_codes(plan['lut'], code, others))
        guess = _hint(plan.get('frequency_hints_hz'), code)
        if guess is not None:
            values[plan['frequency_variable']] = _fmt(guess)
        return values

    for code in plan['codes']:
        corners.append(dict(name='CODE_' + str(code).zfill(width), enabled=True, variables=code_vars(code)))
    for code in plan['push_codes']:
        values = code_vars(code)
        values[plan['vdd_variable']] = ' '.join(_fmt(v) for v in plan['vdd_values'])
        corners.append(dict(name='PUSH_' + str(code).zfill(width), enabled=True, variables=values))
    for code in plan['temp_codes']:
        values = code_vars(code)
        values['temperature'] = ' '.join(_fmt(v) for v in plan['temperatures_c'])
        corners.append(dict(name='TEMP_' + str(code).zfill(width), enabled=True, variables=values))
    return corners


def delivery_outputs(positive, negative, supplies, registers, prefix='VCO_'):
    """Outputs added on top of the L-c oscillator contract (same IC618 conventions)."""
    import json
    q = lambda v: json.dumps(str(v))
    voltage = lambda node: 'getData(' + q(node) + ' ?result "hb_fd")'
    vp, vn = voltage(positive), voltage(negative)
    diff = '(' + vp + '-' + vn + ')'
    f0 = 'drGetElem(drGetWaveformXVec(' + vp + ') 1)'
    fund = 'mag(value(' + diff + ' ' + f0 + '))'
    rows = []

    def add(name, expression, unit, description):
        rows.append(dict(name=prefix + name, expression=expression, unit=unit, description=description, plot=True))

    add('HB_DIFF_VPP_V', '2*' + fund, 'V', 'Differential peak-to-peak swing = 2*abs(Vp[1]-Vn[1])')
    add('HB_P_PEAK_V', 'mag(value(' + vp + ' ' + f0 + '))', 'V', 'Single-ended fundamental peak at the positive output')
    add('HB_N_PEAK_V', 'mag(value(' + vn + ' ' + f0 + '))', 'V', 'Single-ended fundamental peak at the negative output')
    add('HB_P_DC_V', 'real(value(' + vp + ' 0))', 'V', 'DC level (output common mode) at the positive output')
    add('HB_N_DC_V', 'real(value(' + vn + ' 0))', 'V', 'DC level (output common mode) at the negative output')
    for k in (2, 3):
        add('HB_H' + str(k) + '_RATIO', 'mag(value(' + diff + ' ' + str(k) + '*' + f0 + '))/' + fund, '1',
            'Differential harmonic ' + str(k) + ' / fundamental amplitude ratio')
    add('HB_SE_H2_RATIO', 'mag(value(' + vp + ' 2*' + f0 + '))/mag(value(' + vp + ' ' + f0 + '))', '1',
        'Single-ended (positive output) 2f / fundamental amplitude ratio')
    add('HB_CM_H2_V', 'mag(value((' + vp + '+' + vn + ')/2 2*' + f0 + '))', 'V',
        'Common-mode 2f amplitude (Vp[2]+Vn[2])/2; the 2f return of a class-B/Murphy core')
    powers = []
    for src in supplies:
        current = 'real(value(getData(' + q('/' + src['name'].lstrip('/') + '/PLUS') + ' ?result "hb_fd") 0))'
        v = '(0+' + voltage('/' + src['positive'].lstrip('/'))
        if src['negative'] not in ('0', 'gnd!', '/0', '/gnd!'):
            v += '-' + voltage('/' + src['negative'].lstrip('/'))
        v += ')'
        powers.append('(0-real(value(' + v + ' 0))*' + current + ')')
    if powers:
        add('HB_PDC_TOTAL_W', '(0+' + '+'.join(powers) + ')', 'W', 'Sum of the DC power of all fixture supplies')
    for reg in registers:
        add('CODE_' + reg['code_variable'], 'VAR(' + q(reg['code_variable']) + ')', '1',
            'Register code of this point, echoed from the design variable')
    return rows


def install_delivery(spec, *, frequency, positive, negative, options=None, sidebands=15):
    """Return an L-e spec: the L-c test plus delivery outputs and corners."""
    from .oscillator import install_oscillator
    plan = delivery_options(spec, options)
    spec = install_oscillator(spec, frequency=frequency, positive=positive, negative=negative,
                              offsets_hz=plan['offsets_hz'], sidebands=sidebands)
    if plan['frequency_variable']:
        spec['variables'][plan['frequency_variable']] = _fmt(numeric(frequency))
        hb = next(a for a in spec['analyses'] if a['kind'] == 'hb')['parameters']
        hb.update(HBFreq1=plan['frequency_variable'], fundfreqs=[plan['frequency_variable']])
    positive, negative = ('/' + node.lstrip('/') for node in (positive, negative))
    extra = delivery_outputs(positive, negative, spec.get('supplies', []), spec.get('registers', []))
    names = {row['name'] for row in extra}
    spec['outputs'] = [row for row in spec['outputs'] if row['name'] not in names] + extra
    spec['required']['outputs'] = [r for r in spec['required']['outputs'] if r['name'] not in names] + \
        [dict(name=row['name'], kind='scalar') for row in extra]
    spec['corners'] = delivery_corners(spec, plan)
    spec['completeness'] = 'L-e'
    spec['delivery'] = plan
    return spec


REQUIRED_EXTRA = ('VCO_HB_DIFF_VPP_V', 'VCO_HB_H2_RATIO', 'VCO_HB_H3_RATIO', 'VCO_HB_PDC_TOTAL_W')


def delivery_errors(spec):
    """Semantic checks of an L-e spec; derived corners must match the sealed plan."""
    errors = []
    plan = spec.get('delivery')
    if not isinstance(plan, dict) or plan.get('schema') != SCHEMA:
        return ['/delivery: L-e requires the sealed delivery plan']
    try:
        expected = delivery_corners(spec, plan)
    except (KeyError, TypeError, ValueError) as error:
        return ['/delivery: invalid plan: ' + str(error)]
    if spec.get('corners') != expected:
        errors.append('/corners: differ from the delivery plan; rebuild with install_delivery')
    if spec.get('mode') != 'create_new':
        errors.append('/mode: L-e creates a new delivery test')
    if spec.get('sweeps'):
        errors.append('/sweeps: L-e uses independent corners only; a sweep would multiply every corner')
    required = {row['name'] for row in spec.get('required', {}).get('outputs', [])}
    outputs = {row['name'] for row in spec.get('outputs', []) if row.get('plot', True)}
    for name in REQUIRED_EXTRA:
        if name not in required or name not in outputs:
            errors.append('/required/outputs: L-e requires ' + name)
    for offset in plan.get('offsets_hz', []):
        token = format(offset, '.15g').replace('.', 'p').replace('+', '')
        for name in ('VCO_HBNOISE_PN_' + token + 'Hz_dBc_Hz', 'VCO_HBNOISE_FOM_' + token + 'Hz_dB'):
            if name not in required:
                errors.append('/required/outputs: L-e requires ' + name)
    variable = plan.get('frequency_variable')
    if variable:
        hb = next((a['parameters'] for a in spec.get('analyses', []) if a['kind'] == 'hb'), {})
        if hb.get('fundfreqs') != [variable] or variable not in spec.get('variables', {}):
            errors.append('/analyses/hb/fundfreqs: per-code frequency hints need ' + variable)
    return errors


# ---------------------------------------------------------------- run summary

def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _value(point, name):
    record = point.get('outputs', {}).get(name, {})
    value = record.get('value') if isinstance(record, dict) else record
    return float(value) if _finite(value) else None


def _variable(point, name):
    value = point.get('variables', {}).get(name)
    try:
        return numeric(value)
    except (ValueError, TypeError):
        return None


def _slope(xs, ys):
    pairs = [(x, y) for x, y in zip(xs, ys) if x is not None and y is not None]
    if len(pairs) < 2:
        return None
    mx = sum(p[0] for p in pairs) / len(pairs)
    my = sum(p[1] for p in pairs) / len(pairs)
    sxx = sum((p[0] - mx) ** 2 for p in pairs)
    if sxx == 0:
        return None
    return sum((p[0] - mx) * (p[1] - my) for p in pairs) / sxx


def summarize(run, spec=None):
    """Delivery tables from a qualified run (``vco-tbgen.run.v1`` or results)."""
    spec = spec or {}
    plan = spec.get('delivery') or {}
    points = run.get('points', [])
    offsets = plan.get('offsets_hz') or sorted({
        float(name.split('_')[3][:-2].replace('p', '.')) for p in points for name in p.get('outputs', {})
        if name.startswith('VCO_HBNOISE_PN_')})
    main_var = plan.get('main_variable', 'MAIN_CODE')
    others = plan.get('other_variables', [])
    vdd_var = plan.get('vdd_variable', 'VDD')
    token = lambda o: format(o, '.15g').replace('.', 'p').replace('+', '')
    rows, push, temp, issues = [], {}, {}, []
    for p in points:
        # IC618 names the sub-corners of a multi-valued corner <corner>_<index> (PUSH_08_1).
        corner = str(p.get('corner', ''))
        kind = corner.split('_', 1)[0].lower() if corner.split('_', 1)[0] in ('CODE', 'PUSH', 'TEMP') else 'other'
        state = p.get('completion', {}).get('state', 'unknown')
        code = _variable(p, main_var)
        if code is None:
            code = _value(p, 'VCO_CODE_' + main_var)
        row = dict(corner=corner, kind=kind, state=state, main=int(code) if code is not None else None,
                   vdd=_variable(p, vdd_var), temperature_c=_variable(p, 'temperature'),
                   f_hz=_value(p, 'VCO_HB_F0_Hz'), p_w=_value(p, 'VCO_HB_PDC_TOTAL_W'),
                   amp_diff_peak_v=_value(p, 'VCO_HB_DIFF_PEAK_V'), vpp_diff_v=_value(p, 'VCO_HB_DIFF_VPP_V'),
                   h2_ratio=_value(p, 'VCO_HB_H2_RATIO'), h3_ratio=_value(p, 'VCO_HB_H3_RATIO'),
                   se_h2_ratio=_value(p, 'VCO_HB_SE_H2_RATIO'), cm_h2_v=_value(p, 'VCO_HB_CM_H2_V'),
                   out_dc_p_v=_value(p, 'VCO_HB_P_DC_V'), out_dc_n_v=_value(p, 'VCO_HB_N_DC_V'))
        for var in others:
            value = _variable(p, var)
            row[var] = int(value) if value is not None else None
        for name, record in p.get('outputs', {}).items():
            if name.startswith('VCO_HB_') and name.endswith('_PDC_W') and name != 'VCO_HB_PDC_TOTAL_W':
                row['p_' + name[len('VCO_HB_'):-len('_PDC_W')] + '_w'] = _value(p, name)
        for o in offsets:
            row['pn_' + offset_label(o)] = _value(p, 'VCO_HBNOISE_PN_' + token(o) + 'Hz_dBc_Hz')
            # The output is the positive FoM (20log(f0/df) - PN - 10log(P/mW), about +190 dB),
            # larger is better. Results of releases before 1.2.2 hold the signed (negative) value.
            fom = _value(p, 'VCO_HBNOISE_FOM_' + token(o) + 'Hz_dB')
            row['fom_' + offset_label(o)] = (-fom if fom < 0 else fom) if fom is not None else None
        rows.append(row)
        if kind == 'push' and row['main'] is not None:
            push.setdefault(row['main'], []).append(row)
        if kind == 'temp' and row['main'] is not None:
            temp.setdefault(row['main'], []).append(row)
    codes = sorted((r for r in rows if r['kind'] == 'code' and r['main'] is not None), key=lambda r: r['main'])
    previous = None
    for r in codes:
        r['step_hz'] = (r['f_hz'] - previous['f_hz']) if previous and r['f_hz'] is not None and previous['f_hz'] is not None else None
        r['kvco_hz_per_lsb'] = (r['step_hz'] / (r['main'] - previous['main'])) if r['step_hz'] is not None else None
        previous = r
    steps = [r['step_hz'] for r in codes if r.get('step_hz') is not None]
    increasing = bool(steps) and all(s > 0 for s in steps)
    decreasing = bool(steps) and all(s < 0 for s in steps)
    freqs = [r['f_hz'] for r in codes if r['f_hz'] is not None]
    if plan.get('codes') and len(codes) != len(plan['codes']):
        issues.append('code corners: %d of %d points' % (len(codes), len(plan['codes'])))
    pushing = []
    for code, group in sorted(push.items()):
        slope = _slope([g['vdd'] for g in group], [g['f_hz'] for g in group])
        pushing.append(dict(main=code, points=len(group), pushing_hz_per_v=slope,
                            pushing_mhz_per_v=slope / 1e6 if slope is not None else None,
                            vdd=[g['vdd'] for g in group], f_hz=[g['f_hz'] for g in group]))
        if slope is None:
            issues.append('pushing at code %d: fewer than two finite supply points' % code)
    drift = []
    for code, group in sorted(temp.items()):
        slope = _slope([g['temperature_c'] for g in group], [g['f_hz'] for g in group])
        ref = [g['f_hz'] for g in group if g['f_hz'] is not None]
        mean = sum(ref) / len(ref) if ref else None
        drift.append(dict(main=code, points=len(group), drift_hz_per_c=slope,
                          drift_ppm_per_c=slope / mean * 1e6 if slope is not None and mean else None,
                          temperature_c=[g['temperature_c'] for g in group], f_hz=[g['f_hz'] for g in group]))
        if slope is None:
            issues.append('temperature drift at code %d: temperature or frequency not read back' % code)
    summary = dict(codes=len(codes), f_lo_hz=min(freqs) if freqs else None, f_hi_hz=max(freqs) if freqs else None,
                   monotonic=increasing or decreasing,
                   direction='increasing' if increasing else 'decreasing' if decreasing else 'non-monotonic' if steps else None,
                   max_step_hz=max((abs(s) for s in steps), default=None),
                   min_step_hz=min((abs(s) for s in steps), default=None),
                   p_max_w=max((r['p_w'] for r in codes if r['p_w'] is not None), default=None))
    if freqs and summary['f_lo_hz']:
        centre = (summary['f_lo_hz'] + summary['f_hi_hz']) / 2
        summary['tuning_range_pct'] = (summary['f_hi_hz'] - summary['f_lo_hz']) / centre * 100
    for o in offsets:
        pns = [r['pn_' + offset_label(o)] for r in codes if r['pn_' + offset_label(o)] is not None]
        foms = [r['fom_' + offset_label(o)] for r in codes if r['fom_' + offset_label(o)] is not None]
        summary['pn_worst_' + offset_label(o)] = max(pns) if pns else None
        summary['fom_worst_' + offset_label(o)] = min(foms) if foms else None
    failed = [r['corner'] for r in rows if r['state'] not in ('completed', 'unknown')]
    if failed:
        issues.append('points not qualified: ' + ', '.join(sorted(set(failed))))
    return dict(schema='vco-tbgen.delivery-summary.v1', history=run.get('history'), rdb=run.get('rdb'),
                status=run.get('status'), offsets_hz=offsets, summary=summary, codes=codes,
                pushing=pushing, drift=drift, points=rows, issues=issues)


def summary_csv(summary):
    """Per-code CSV (one row per CODE corner), columns stable for the UI."""
    import csv
    import io
    rows = summary.get('codes', [])
    keys = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=keys, lineterminator='\n')
    writer.writeheader()
    for r in rows:
        writer.writerow({k: ('' if r.get(k) is None else r.get(k)) for k in keys})
    return out.getvalue()
