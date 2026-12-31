"""Cells of the DUT that simulate with another view: ``vco.cell_view.v1`` hand-off documents.

A tool that writes an extra view into a DUT cell (an equivalent circuit of an inductor, an EM data block) describes it
in a small JSON file; this module binds that view in the TB config and adds the design variables the view reads:

    {"schema": "vco.cell_view.v1", "library": "DUTLIB", "cell": "IND_TANK", "view": "schematic_fit",
     "variables": [{"name": "TANK_ID", "value": 290, "min": 220, "max": 300, "step": 2, "unit": "um", "role": "..."}]}

``variables`` may be empty or absent (a data block has none). A variable with ``min`` and ``max`` is also offered to
MCO when the TB carries an MCO profile. Only the named cells are bound; the other cells keep the default view list.
"""
import copy
import json
import math
import re
from pathlib import Path

SCHEMA = 'vco.cell_view.v1'
_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')


def _number(value, what):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(what + ' must be a finite number')
    return value


def load(value):
    """One document or path, or a list of them -> checked documents."""
    if value in (None, False):
        return []
    rows = []
    for item in value if isinstance(value, (list, tuple)) else [value]:
        doc = json.loads(Path(item).read_text()) if isinstance(item, (str, Path)) else copy.deepcopy(item)
        if not isinstance(doc, dict) or doc.get('schema') != SCHEMA:
            raise ValueError('cell view documents must have schema ' + SCHEMA)
        row = dict(schema=SCHEMA)
        for key in ('library', 'cell', 'view'):
            if not isinstance(doc.get(key), str) or not _NAME.fullmatch(doc[key]):
                raise ValueError('cell view %s must be an OA identifier' % key)
            row[key] = doc[key]
        row['variables'] = []
        for var in doc.get('variables') or []:
            name = var.get('name') if isinstance(var, dict) else None
            if not isinstance(name, str) or not _NAME.fullmatch(name):
                raise ValueError('cell view variable names must be identifiers')
            out = dict(name=name, value=_number(var.get('value'), name + ' value'))
            if (var.get('min') is None) != (var.get('max') is None):
                raise ValueError(name + ' needs both min and max, or neither')
            if var.get('min') is not None:
                lo, hi = _number(var['min'], name + ' min'), _number(var['max'], name + ' max')
                if not lo < hi or not lo <= out['value'] <= hi:
                    raise ValueError(name + ' needs min < max and a value inside them')
                out.update(min=lo, max=hi)
                if var.get('step') is not None:
                    out['step'] = _number(var['step'], name + ' step')
                    if out['step'] <= 0:
                        raise ValueError(name + ' step must be positive')
            for key in ('unit', 'role'):
                if isinstance(var.get(key), str):
                    out[key] = var[key]
            row['variables'].append(out)
        rows.append(row)
    cells = [(r['library'], r['cell']) for r in rows]
    if len(cells) != len(set(cells)):
        raise ValueError('a cell has more than one view document')
    return rows


def choices(library_path, top):
    """{cell: [views]} of the cells below a generated DUT (named ``<top>_...``) that have more than one schematic view: the
    ones a testbench can simulate in another way (ideal, equivalent circuit, EM data). LVS views are left out."""
    out = {}
    root = Path(library_path)
    for folder in sorted(root.glob(top + '_*')) if root.is_dir() else []:
        views = sorted(v.name for v in folder.iterdir() if v.is_dir() and v.name.startswith('schematic')
                       and v.name != 'schematic_lvs')
        if len(views) > 1:
            out[folder.name] = views
    return out


def install(spec, value):
    """Return the spec with the bound cells and the variables of their views."""
    rows = load(value)
    if not rows:
        return spec
    if spec.get('mode') != 'create_new' or spec.get('completeness') == 'suite':
        raise ValueError('cell views belong to a new single test')
    spec = copy.deepcopy(spec)
    variables = spec.setdefault('variables', {})
    for row in rows:
        for var in row['variables']:
            if var['name'] in variables:
                raise ValueError('cell view variable %s already exists in the test' % var['name'])
            variables[var['name']] = var['value']
    spec['cell_views'] = rows
    return spec


def errors(spec):
    """Semantic checks of an installed ``spec.cell_views``."""
    try:
        rows = load(spec.get('cell_views'))
    except ValueError as error:
        return ['/cell_views: ' + str(error)]
    if rows and (spec.get('mode') != 'create_new' or spec.get('completeness') == 'suite'):
        return ['/cell_views: only a new single test binds cell views']
    return ['/cell_views: the test lacks the variable ' + var['name'] for row in rows for var in row['variables']
            if var['name'] not in spec.get('variables', {})]


def owned(spec):
    """{(library, cell): view} of the bound cells."""
    return {(r['library'], r['cell']): r['view'] for r in spec.get('cell_views') or []}


def split_replaced(spec, rows):
    """DS variable rows without the devices inside a bound cell (its schematic no longer simulates), and the notes."""
    bound = owned(spec)
    if not bound:
        return list(rows), []
    kept, notes = [], []
    work = (spec.get('dut') or {}).get('lib')
    for row in rows:
        lib = row.get('implementation_library') or row.get('cell_library') or work
        cell = row.get('implementation_cell') or row.get('cell')
        if row.get('kind') in ('instance', 'master') and (lib, cell) in bound:
            notes.append(dict(what=str(row.get('id') or row.get('path') or row.get('param')), severity='info',
                              reason='%s simulates with the view %s: its schematic devices are not used' % (cell, bound[(lib, cell)])))
        else:
            kept.append(row)
    return kept, notes


def mco_variables(spec):
    """The variables with a range, as MCO design-variable rows (``ds.mco_variables.v1`` row fields)."""
    rows = []
    for doc in spec.get('cell_views') or []:
        for var in doc['variables']:
            if 'min' not in var:
                continue
            row = dict(id=var['name'], kind='design_variable', name=var['name'], value=var['value'], min='%.12g' % var['min'],
                       max='%.12g' % var['max'], value_type='float', role=var.get('role') or 'cell_view',
                       default_selected=True, origin='%s/%s/%s' % (doc['library'], doc['cell'], doc['view']))
            if 'step' in var:
                row['step'] = '%.12g' % var['step']
            if var.get('unit'):
                row['unit'] = var['unit']
            rows.append(row)
    return rows
