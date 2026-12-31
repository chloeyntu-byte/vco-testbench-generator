"""Blocks other than the VCO.  A request that names ``block`` is turned into a spec, and that spec is checked, by the
module of its block; materialize, run and results read the resulting suite spec like any other suite.  Block ``x`` is the
module ``suite_x.py`` of this folder with its Verilog-A resources: put there it is known, taken away it is not.

``number``, ``fmt``, ``output`` and ``veriloga`` are the small helpers these modules share."""
import hashlib
from importlib import import_module
from pathlib import Path

BLOCKS = {p.stem[6:]: p.stem for p in sorted(Path(__file__).resolve().parent.glob('suite_*.py')) if p.stem != 'suite_maestro'}
RESOURCES = Path(__file__).resolve().parent / 'resources'


def module(name):
    if name not in BLOCKS:
        raise ValueError('block %r is not installed (installed: %s)' % (name, ', '.join(BLOCKS) or 'none'))
    return import_module('.' + BLOCKS[name], __package__)


def number(data, key, default=None, positive=True):
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or abs(value) == float('inf'):
        raise ValueError(key + ' must be a finite number')
    if positive and value <= 0:
        raise ValueError(key + ' must be positive')
    return value


def fmt(value):
    return format(float(value), '.12g')


def output(name, expression, unit, description):
    return dict(name=name, expression=expression, unit=unit, description=description, plot=True, kind='scalar')


def veriloga(name, terminals, parameters, fill=None):
    """A Verilog-A cell of the work library from ``resources/<name>.va`` with its ``@KEY@`` marks filled in.  The cell
    name carries the hash of the source, so an older cell is never reused."""
    text = (RESOURCES / (name + '.va')).read_text()
    for key, value in (fill or {}).items():
        text = text.replace('@%s@' % key, value)
    cell = 'tbgen_%s_%s' % (name, hashlib.sha1(text.encode()).hexdigest()[:8])
    return dict(cell=cell, source=text.replace('@MODULE@', cell), terminals=terminals, parameters=parameters)
