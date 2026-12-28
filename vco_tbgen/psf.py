"""ASCII PSF readers for the command-line Spectre back end (``-format psfascii``).

``values`` is copied from VCO Design Studio ``vco_studio/kernel/simulator.py`` (``psf_values``) and
``noise_contributions`` from ``vco_studio/kernel/noise.py`` (``_parse`` / ``contributors``); TB Generator does
not import Design Studio.  Both read the files Spectre 18.1 writes for hb / hbnoise / tran / ac / dc.
"""
import re
from pathlib import Path

_NUM = re.compile(r'^[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?$')


def sweep_axis(path):
    """Name of the swept variable of a PSF file (its SWEEP section), None for a single point."""
    text = Path(path).read_text(errors='replace')
    block = re.search(r'\nSWEEP\n(.*?)\n(?:TRACE|VALUE)\n', text, re.S)
    if not block:
        return None
    name = re.match(r'\s*"([^"]+)"', block.group(1))
    return name.group(1) if name else None


def values(path, axis=None):
    """[{axis: x, signal: value}] of a swept PSF file; complex signals are Python complex numbers."""
    text = Path(path).read_text(errors='strict')
    if axis is None:
        axis = sweep_axis(path) or 'freq'
    body = text.split('\nVALUE\n', 1)[1]
    points, current = [], None
    for line in body.splitlines():
        match = re.fullmatch(r'"([^"]+)"\s+(.*)', line)
        if not match:
            continue
        key, val = match.groups()
        if key == axis:
            current = {axis: float(val)}
            points.append(current)
            continue
        if current is None or val == '(':
            continue
        if val.startswith('('):
            parts = val.strip('()').split()
            if len(parts) == 2:
                current[key] = complex(*map(float, parts))
        else:
            try:
                current[key] = float(val)
            except ValueError:
                pass
    return points


def noise_contributions(path, offset_hz, top=8):
    """Per-instance noise shares at the sweep point nearest ``offset_hz`` of an hbnoise PSF.

    Every noisy instance is a STRUCT of noise terms in V^2/Hz at the output (MOS: ..., fn, total).
    Returns {'offset_hz', 'total_v2_hz', 'instances': [{'instance', 'share', 'flicker_share'}], 'rows'}: ``instances``
    are the ``top`` largest, sorted by share; ``rows`` lists every noisy instance as [instance, total, flicker]
    in V^2/Hz, in the same order, so that a caller can group the instances by its own rule.
    """
    section = None
    types, trace, sweep = {}, {}, []
    current_type, depth = None, 0
    point = inst = buf = None
    for line in Path(path).read_text(errors='replace').splitlines():
        s = line.strip()
        if s in ('HEADER', 'TYPE', 'SWEEP', 'TRACE', 'VALUE', 'END'):
            section = s
            continue
        if section == 'TYPE':
            opens, closes = s.count('('), s.count(')')
            if depth == 0:
                m = re.match(r'^"([^"]+)"\s+STRUCT\($', s)
                current_type = m.group(1) if m else None
                if current_type:
                    types[current_type] = []
            elif current_type and depth == 1:
                fm = re.match(r'^"([^"]+)"\s+FLOAT', s)
                if fm:
                    types[current_type].append(fm.group(1))
            depth += opens - closes
            if depth <= 0:
                depth, current_type = 0, None
        elif section == 'TRACE':
            m = re.match(r'^"([^"]+)"\s+"([^"]+)"', s)
            if m:
                trace[m.group(1)] = m.group(2)
        elif section == 'VALUE':
            if buf is not None:
                if s == ')':
                    point[inst] = buf
                    buf = None
                elif _NUM.match(s):
                    buf.append(float(s))
                continue
            m = re.match(r'^"([^"]+)"\s+(.*)$', s)
            if not m:
                continue
            key, rest = m.groups()
            if key in ('relative frequency', 'sweep', 'freq'):
                point = {}
                sweep.append((float(rest), point))
            elif point is not None:
                if rest == '(':
                    inst, buf = key, []
                elif _NUM.match(rest):
                    point[key] = float(rest)
    if not sweep:
        raise ValueError('no noise sweep points in ' + str(path))
    offset, point = min(sweep, key=lambda row: abs(row[0] - offset_hz))
    rows = []
    for name, vals in point.items():
        fields = types.get(trace.get(name)) if name in trace else None
        if not fields:
            continue        # device noise STRUCTs only (not out, cornerFreq, ...)
        if isinstance(vals, list):
            table = dict(zip(fields, vals))
            total, flicker = table.get('total', sum(vals)), table.get('fn', 0.0)
        else:
            total, flicker = float(vals), 0.0
        if total > 0:
            rows.append((name, total, flicker))
    grand = sum(total for _name, total, _f in rows)
    if grand <= 0:
        raise ValueError('zero total noise at the offset')
    rows.sort(key=lambda row: -row[1])
    return dict(offset_hz=offset, total_v2_hz=grand,
                instances=[dict(instance=name, share=total / grand, flicker_share=flicker / total if total else 0.0)
                           for name, total, flicker in rows[:top]],
                rows=[[name, total, flicker] for name, total, flicker in rows])
