"""MCO variable rows (``ds.mco_variables.v1``) of the knobs a block design names in ``packaged.json``.

A knob (``slots[].params.knobs``) is a quantity of the generator, such as ``w_sw_um``; MCO tunes parameters of
instances.  ``devices`` of a knob lists the sizes it sets, ``{path below the DUT, param, factor or derived}``.  Each such
device gets the range of the knob, scaled from its size in ``graph.json``: the finger width or the length of a
transistor or resistor, the copies when the knob counts them, the fingers of a capacitor.
"""
from .blocks import fmt

# Generic manufacturing grid default for real-valued device sizes, in metres: a knob's bounds and step are rounded to it.
# No request or binding option overrides it; the binding limits only bound the range.
DEFAULT_GRID = 5e-9

ROLES = {'cap': 'cap_mom'}          # role in the graph: role in the binding, where they differ


def table(packaged):
    """{engineering parameter: knob}; a parameter that two slots name is one knob."""
    return {k['param']: k for slot in packaged.get('slots', []) for k in slot['params'].get('knobs', {}).values()}


def listed(packaged):
    """{parameter: {device path: names of the sizes it sets}} from ``devices``, None when the design lists none."""
    knobs = table(packaged)
    if any('devices' not in knob for knob in knobs.values()):
        return None
    found = {key: {} for key in knobs}
    for key, knob in knobs.items():
        for row in knob['devices']:
            found[key].setdefault(row['path'], []).append(row['param'])
    return found


def devices(graph):
    """{path below the DUT: (cell, instance)} and {(cell, instance): graph instance} of the PDK devices."""
    cells, paths, kinds = {c['name']: c for c in graph['subcircuits']}, {}, {}

    def walk(cell, name, path):
        for item in cell['instances']:
            if item['role'] == 'subckt':
                walk(cells[item['master']], item['master'], path + item['name'] + '/')
            elif not item.get('ideal'):
                paths[path + item['name']] = (name, item['name'])
                kinds[name, item['name']] = item
    walk(graph, graph['name'], '')
    return paths, kinds


def tuned(role, sizes, changed, value):
    """The parameter MCO moves for a knob of this value that sets the sizes ``changed`` of a device."""
    if type(value) is int and sizes.get('m', 1) % value == 0:
        return 'm'                   # the knob counts copies; ``devices`` gives them as total width
    if role == 'cap':
        return 'nv'
    if role == 'res':
        return 'w' if set(changed) == {'w'} else 'l'
    return 'l' if set(changed) == {'l'} else 'w'


def rows(library, packaged, graph, binding, values, found, variables, testbench=()):
    """(rows, what was left out).  ``values``: the engineering parameters of the design; ``found``: as ``listed`` gives
    it; ``variables``: {parameter: design variable} for a quantity that is a source of the testbench; ``testbench``: cells
    of the library that the testbench uses itself."""
    paths, kinds = devices(graph)
    out, skipped = [], []
    for key, knob in table(packaged).items():
        (low, high), value = knob['range'], values[key]
        if key in variables:
            out.append(dict(kind='design_variable', id=key, name=variables[key], value=fmt(value), min=fmt(low), max=fmt(high), step='0.005'))
            continue
        sizes = {}
        for path, unit in paths.items():
            if path in found[key]:
                sizes.setdefault(unit, set()).update(found[key][path])
        # a shared cell changes wherever it is used, so a knob has to set all its uses
        used = {cell for (cell, instance) in sizes if cell in testbench or any(
            unit == (cell, instance) and path not in found[key] for path, unit in paths.items())}
        reason = ('no PDK device depends on it' if not sizes else 'its present value is 0, there is no size to scale' if not value
                  else 'MCO would also change other uses of ' + ', '.join(sorted(used)) if used else None)
        if reason:
            skipped.append(dict(what=key, reason=reason))
            continue
        first, spans = len(out), set()
        for (cell, instance), changed in sizes.items():
            item = kinds[cell, instance]
            role = binding['roles'][ROLES.get(item['role'], item['role'])]
            name = tuned(item['role'], item['parameters'], changed, value)
            now, limits = item['parameters'][name], role['limits'].get(name, [1, 1024])
            grid = 1 if isinstance(now, int) else DEFAULT_GRID
            bounds = [round(min(max(now * x / value, limits[0]), limits[1]) / grid, 6) for x in (low, high)]
            ends = -int(-bounds[0] // 1), int(bounds[1] // 1)
            spans.add(ends[1] - ends[0])
            text = lambda n: str(n) if grid == 1 else fmt(n * grid)
            where = ['/' + path for path, unit in paths.items() if unit == (cell, instance)]
            row = dict(id='%s.%s.%s' % (key, cell, instance), param=role['parameter_map'][name], value=text(round(now / grid)),
                       min=text(ends[0]), max=text(ends[1]), step=text(1))
            if len(where) == 1:      # MCO lists a device as shared only when it occurs more than once
                row.update(kind='instance', path=where[0], cell=cell, master_library=role['library'], master_cell=role['cell'])
            else:
                row.update(kind='master', implementation_library=library, implementation_cell=cell,
                           implementation_instance=instance, paths=where)
            if grid == 1:
                row['value_type'] = 'int'
            if len(sizes) > 1:
                row['link_group'] = key
            out.append(row)
        # MCO starts a link group only when all members have the same number of steps; without a step they share the
        # position in their ranges and MCO puts each on the grid of the PDK
        for row in out[first:] if len(spans) > 1 else []:
            if row.get('value_type') != 'int':
                del row['step']
    return out, skipped
