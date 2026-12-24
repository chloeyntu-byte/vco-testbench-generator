"""Backend-independent output definitions and their Python evaluator.

Every suite output has, beside its OCEAN expression (Maestro), an extraction definition: one expression
in the small language below.  The command-line Spectre back end evaluates it on the ASCII PSF of a point.

Signals are named as in the OA testbench: a voltage ``"/OUTP"`` or ``"/DUT/S"`` (a node below the DUT),
a terminal current ``"/VDD_SRC/PLUS"``; a name with a colon (``"DUT.MN1:1"``) is a Spectre terminal name
used as it is.

    f0()                 HB fundamental frequency (Hz)
    hbv(node, k)         complex peak amplitude of harmonic k of a node voltage (k = 0: DC)
    hbi(terminal, k)     the same for a terminal current
    pm(offset)           hbnoise PM output at a relative frequency (V/sqrt(Hz))
    var(name)            design variable of the point
    acv(node)            AC node voltage versus the swept quantity (frequency, or the swept design variable)
    aci(terminal)        AC terminal current versus the swept quantity (complex wave)
    dci(terminal)        DC sweep terminal current versus the swept variable (wave)
    tranv(node)          transient node voltage versus time (wave)
    at(wave, x)          linear interpolation (real and imaginary parts) at x; the nearest end outside
    clip(wave, x1, x2)   the samples with x1 <= x <= x2
    xmax(wave) ymax(wave) ymin(wave)     abscissa of the largest value / largest / smallest value
    crossfreq(wave)      average frequency from the rising crossings of the wave's mean
    started(wave, amplitude, crossings)  1 when (max-min)/2 >= amplitude with that many rising crossings
    mag real imag phase_deg log10 abs min max    ind(x, k) = 1 at x == k (integer selector) else 0
"""
import ast
import cmath
import math

from . import psf

FUNCTIONS = ('f0', 'hbv', 'hbi', 'pm', 'var', 'acv', 'aci', 'dci', 'tranv', 'at', 'clip', 'xmax', 'ymax', 'ymin',
             'crossfreq', 'started', 'mag', 'real', 'imag', 'phase_deg', 'log10', 'abs', 'min', 'max', 'ind')
_NODES = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Call, ast.Name, ast.Load, ast.Constant, ast.Add, ast.Sub,
          ast.Mult, ast.Div, ast.USub, ast.UAdd)


class ExtractionError(ValueError):
    pass


def check(definition):
    """None when the definition is well formed, else the problem."""
    try:
        tree = ast.parse(definition, mode='eval')
    except SyntaxError as error:
        return 'syntax error: ' + str(error.msg)
    for node in ast.walk(tree):
        if not isinstance(node, _NODES):
            return 'unsupported syntax: ' + type(node).__name__
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in FUNCTIONS or node.keywords:
                return 'unknown function'
        elif isinstance(node, ast.Name) and node.id not in FUNCTIONS:
            return 'unknown name ' + node.id
        elif isinstance(node, ast.Constant) and (isinstance(node.value, bool) or not isinstance(node.value, (int, float, str))):
            return 'unsupported constant'
    return None


class Wave:
    """Samples y(x); arithmetic is element-wise, between waves on the same abscissa."""

    def __init__(self, x, y):
        self.x, self.y = list(x), list(y)

    def _with(self, other, op):
        if isinstance(other, Wave):
            if len(other.x) != len(self.x) or any(not math.isclose(a, b, rel_tol=1e-12, abs_tol=0) for a, b in zip(self.x, other.x)):
                raise ExtractionError('waves on different abscissas')
            return Wave(self.x, [op(a, b) for a, b in zip(self.y, other.y)])
        return Wave(self.x, [op(a, other) for a in self.y])

    def __add__(self, other): return self._with(other, lambda a, b: a + b)
    def __radd__(self, other): return self._with(other, lambda a, b: b + a)
    def __sub__(self, other): return self._with(other, lambda a, b: a - b)
    def __rsub__(self, other): return self._with(other, lambda a, b: b - a)
    def __mul__(self, other): return self._with(other, lambda a, b: a * b)
    def __rmul__(self, other): return self._with(other, lambda a, b: b * a)
    def __truediv__(self, other): return self._with(other, lambda a, b: a / b)
    def __rtruediv__(self, other): return self._with(other, lambda a, b: b / a)
    def __neg__(self): return Wave(self.x, [-a for a in self.y])
    def __pos__(self): return self


def spectre_name(name, current=False):
    """OA result name -> Spectre PSF signal name."""
    if ':' in name or not name.startswith('/'):
        return name
    parts = name.strip('/').split('/')
    if current:
        terminal = {'PLUS': 'p', 'MINUS': 'n'}.get(parts[-1], parts[-1])
        return '.'.join(parts[:-1]) + ':' + terminal
    return '.'.join(parts)


class PointData:
    """PSF results of one simulated point, read on demand."""

    def __init__(self, files, variables):
        self.files, self.variables, self._cache = dict(files), dict(variables), {}

    def rows(self, kind):
        if kind not in self._cache:
            path = self.files.get(kind)
            if path is None:
                raise ExtractionError('no %s result at this point' % kind)
            # ac: frequency, or the design variable an ac analysis sweeps at a fixed frequency (read from the file)
            axis = {'hb': 'freq', 'pm': 'relative frequency', 'ac': None, 'tran': 'time', 'dc': None}[kind]
            rows = psf.values(path, axis)
            if not rows:
                raise ExtractionError('empty %s result: %s' % (kind, path))
            self._cache[kind] = rows
        return self._cache[kind]

    def harmonic(self, k):
        rows = self.rows('hb')
        positive = [r for r in rows if r['freq'] > 0]
        if not positive:
            raise ExtractionError('HB result without a fundamental')
        f0 = min(r['freq'] for r in positive)
        return min(rows, key=lambda r: abs(r['freq'] - k * f0)), f0

    def signal(self, row, name, current=False):
        key = spectre_name(name, current)
        if not current and key in ('0', 'gnd!'):
            return 0.0
        if key not in row:
            raise ExtractionError('signal %s (%s) was not saved' % (name, key))
        return row[key]

    def wave(self, kind, name, current=False):
        rows = self.rows(kind)
        axis = next(iter(rows[0]))
        return Wave([r[axis] for r in rows], [self.signal(r, name, current) for r in rows])


def _each(value, function):
    return Wave(value.x, [function(v) for v in value.y]) if isinstance(value, Wave) else function(value)


def _interpolate(wave, x):
    if not isinstance(wave, Wave) or not wave.x:
        raise ExtractionError('at() needs a wave')
    for (x1, y1), (x2, y2) in zip(zip(wave.x, wave.y), zip(wave.x[1:], wave.y[1:])):
        if x1 <= x <= x2 or x2 <= x <= x1:
            return y1 if x2 == x1 else y1 + (y2 - y1) * (x - x1) / (x2 - x1)
    return min(zip(wave.x, wave.y), key=lambda row: abs(row[0] - x))[1]


def _crossings(wave):
    values = [v.real if isinstance(v, complex) else v for v in wave.y]
    if len(values) < 2:
        return [], 0.0
    mean = sum(values) / len(values)
    cross = []
    for (ta, va), (tb, vb) in zip(zip(wave.x, values), zip(wave.x[1:], values[1:])):
        va, vb = va - mean, vb - mean
        if va < 0 <= vb:
            cross.append(ta + (tb - ta) * (-va) / (vb - va))
    return cross, (max(values) - min(values)) / 2


def _functions(data):
    def reals(wave):
        if not isinstance(wave, Wave) or not wave.y:
            raise ExtractionError('wave required')
        if any(isinstance(v, complex) and v.imag for v in wave.y):
            raise ExtractionError('real wave required (use mag, real or imag)')
        return [v.real if isinstance(v, complex) else v for v in wave.y]

    def xmax(wave):
        values = reals(wave)
        return wave.x[max(range(len(values)), key=lambda i: (values[i], -i))]

    def crossfreq(wave):
        cross, _amp = _crossings(wave)
        if len(cross) < 2:
            raise ExtractionError('fewer than two rising crossings')
        return (len(cross) - 1) / (cross[-1] - cross[0])

    def started(wave, amplitude, crossings):
        cross, amp = _crossings(wave)
        return 1.0 if amp >= amplitude and len(cross) >= crossings else 0.0

    def pm(offset):
        row = min(data.rows('pm'), key=lambda r: abs(r['relative frequency'] - offset))
        if abs(row['relative frequency'] - offset) > 1e-5 * abs(offset):
            raise ExtractionError('phase-noise offset %g Hz was not simulated' % offset)
        return row['out']

    def var(name):
        if name not in data.variables:
            raise ExtractionError('unknown variable ' + name)
        return float(data.variables[name])

    def clip(wave, x1, x2):
        rows = [(x, y) for x, y in zip(wave.x, wave.y) if x1 <= x <= x2]
        return Wave([x for x, _ in rows], [y for _, y in rows])

    def log10(value):
        return _each(value, lambda v: math.log10(v))

    return {
        'f0': lambda: data.harmonic(1)[1],
        'hbv': lambda name, k: complex(data.signal(data.harmonic(k)[0], name)),
        'hbi': lambda name, k: complex(data.signal(data.harmonic(k)[0], name, True)),
        'pm': pm, 'var': var,
        'acv': lambda name: data.wave('ac', name),
        'aci': lambda name: data.wave('ac', name, True),
        'dci': lambda name: data.wave('dc', name, True),
        'tranv': lambda name: data.wave('tran', name),
        'at': _interpolate, 'clip': clip,
        'xmax': xmax,
        'ymax': lambda wave: max(reals(wave)), 'ymin': lambda wave: min(reals(wave)),
        'crossfreq': crossfreq, 'started': started,
        'mag': lambda value: _each(value, abs), 'abs': lambda value: _each(value, abs),
        'real': lambda value: _each(value, lambda v: complex(v).real),
        'imag': lambda value: _each(value, lambda v: complex(v).imag),
        'phase_deg': lambda value: _each(value, lambda v: math.degrees(cmath.phase(v))),
        'log10': log10, 'min': min, 'max': max,
        'ind': lambda x, k: 1.0 if round(float(x)) == int(k) else 0.0,
    }


def evaluate(definition, data):
    """Value of a definition on one point: float, complex or Wave."""
    problem = check(definition)
    if problem:
        raise ExtractionError(problem)
    functions = _functions(data)

    def walk(node):
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.UnaryOp):
            value = walk(node.operand)
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.BinOp):
            a, b = walk(node.left), walk(node.right)
            if isinstance(node.op, ast.Add):
                return a + b
            if isinstance(node.op, ast.Sub):
                return a - b
            if isinstance(node.op, ast.Mult):
                return a * b
            return a / b
        if isinstance(node, ast.Call):
            return functions[node.func.id](*[walk(arg) for arg in node.args])
        raise ExtractionError('unsupported syntax')
    try:
        return walk(ast.parse(definition, mode='eval'))
    except (ZeroDivisionError, ValueError, TypeError, IndexError, KeyError, OverflowError) as error:
        if isinstance(error, ExtractionError):
            raise
        raise ExtractionError('%s: %s' % (type(error).__name__, error)) from None


def scalar(definition, data):
    value = evaluate(definition, data)
    if isinstance(value, Wave):
        raise ExtractionError('a wave where a scalar is required')
    if isinstance(value, complex):
        if abs(value.imag) > 1e-12 * max(1.0, abs(value.real)):
            raise ExtractionError('complex value where a real scalar is required')
        value = value.real
    value = float(value)
    if not math.isfinite(value):
        raise ExtractionError('non-finite value')
    return value


def waveform(definition, data):
    """Wave as [[x, real, imag], ...] (the sample format of point-result.v1 waveforms)."""
    value = evaluate(definition, data)
    if not isinstance(value, Wave) or not value.x:
        raise ExtractionError('a wave is required')
    rows = [[float(x), complex(y).real, complex(y).imag] for x, y in zip(value.x, value.y)]
    if any(not math.isfinite(v) for row in rows for v in row):
        raise ExtractionError('non-finite samples')
    return rows
