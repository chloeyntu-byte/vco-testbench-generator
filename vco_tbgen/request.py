"""Translate a versioned editor request into the existing fixture contract."""
import copy
import math
import re

from . import blocks
from .catalog import expand_bus
from .oscillator import install_dc, install_oscillator, noise_sweep, report_offsets
from .spec import validate

SCHEMA = 'vco.tb-request.v1'
ROLES = ('supply', 'ground', 'output_p', 'output_n', 'bias', 'control',
         'register', 'unused', 'external', 'unknown')
IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')


def finite(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(field + ' must be a finite number')
    return value


def driven_nets(request):
    """Fixture nets a source can drive: DUT port nets and register rails."""
    nets = {port['net'] for port in request.get('ports', [])}
    for register in request.get('registers', []):
        nets.update((register.get('vdd'), register.get('vss')))
    return nets


def drop_unconnected_drivers(data):
    """Remove supplies/controls whose positive net is not on the DUT (e.g. no VDC port).

    The decision is generic, from the request's ports; returns the removed source names.
    Variables only those sources used are removed as well.
    """
    nets = driven_nets(data)
    removed = []
    for category in ('supplies', 'controls'):
        kept = []
        for source in data.get(category, []):
            (kept if source['positive'] in nets else removed).append(source)
        data[category] = kept
    used = {source['value'] for category in ('supplies', 'controls') for source in data[category]}
    used.update(register['code_variable'] for register in data.get('registers', []))
    for source in removed:
        if source['value'] in data.get('variables', {}) and source['value'] not in used:
            del data['variables'][source['value']]
    return [source['name'] for source in removed]


def to_spec(request, *, completeness='L-c'):
    if request.get('schema') != SCHEMA:
        raise ValueError('Expected ' + SCHEMA)
    if request.get('block'):
        return blocks.module(request['block']).to_spec(request, completeness=completeness)
    suite = completeness == 'suite'
    if completeness not in ('L-b', 'L-c', 'L-e', 'suite'):
        raise ValueError('TB requests support L-b, L-c, L-e and suite')
    if 'delivery' in request and completeness not in ('L-e', 'suite'):
        raise ValueError('Delivery options require L-e')
    if request.get('mco') not in (None, False) and completeness not in ('L-c', 'L-e', 'suite'):
        raise ValueError('The MCO profile requires L-c or L-e')
    data = copy.deepcopy(request)
    dut, target = data['dut'], data['maestro']
    if dut['lib'] != target['lib'] or dut['cell'] == target['cell'] or target['view'] != 'maestro':
        raise ValueError('Choose a distinct TB cell in the DUT work library with a maestro view')
    if not IDENTIFIER.fullmatch(target['cell']):
        raise ValueError('TB cell must be an OA identifier')
    if dut.pop('symbol_view', 'symbol') != 'symbol':
        raise ValueError('The DUT instance requires a symbol view')
    variables = data['variables']
    for name, value in variables.items():
        if not IDENTIFIER.fullmatch(name):
            raise ValueError('Invalid variable name ' + name)
        finite(value, name)

    ports = data['ports']
    buses = {}
    members = {port['name'] for port in ports}
    for name in data.get('buses', []):
        bits = expand_bus(name)
        if len(bits) < 2 or not set(bits) <= members or set(bits).intersection(
                bit for group in buses.values() for bit in group):
            raise ValueError('Bus must map to distinct expanded ports: ' + name)
        buses[name] = bits
    for port in ports:
        # Ground follows the edited role. Keep the declared net for all other roles.
        if port['role'] == 'ground':
            port['net'] = '0'
    dropped = drop_unconnected_drivers(data)
    supplies = data['supplies']
    saves = [save for src in supplies for save in (
        dict(name='/' + src['positive'], kind='net'),
        dict(name='/' + src['name'] + '/PLUS', kind='terminal'))]
    analysis = data['analysis']
    temperature = finite(data.get('temperature_c', 27), 'Temperature')
    source = {'kind': SCHEMA, 'port_buses': buses}
    if dropped:
        source['dropped_sources'] = dropped
    if data.get('lock_command'):
        source['lock_command'] = data['lock_command']
    if data.get('spectre_lock_command'):
        # lock prefix of command-line solver runs (no library access, so no library lock)
        source['spectre_lock_command'] = data['spectre_lock_command']
    if data.get('netlist'):
        # the DUT netlist of the command-line Spectre back end (Design Studio generated directory)
        source['netlist'] = copy.deepcopy(data['netlist'])
        if data['netlist'].get('generated_dir'):
            source['generated_dir'] = data['netlist']['generated_dir']
    spec = dict(schema='vco-tbgen.spec.v1', completeness='L-b', mode='create_new',
                workspace=data['workspace'], cds_lib=data['cds_lib'], library_path=data['library_path'],
                dut=dut, maestro=target, ports=ports, supplies=supplies, controls=data.get('controls', []),
                registers=data.get('registers', []), variables=variables, models=data.get('models', []),
                corners=data.get('corners', []), analyses=[], outputs=[], saves=saves,
                simulator_options={'temp': str(temperature), 'reltol': '1e-4'},
                runtime=data.get('runtime', {}), source=source)
    if completeness != 'L-b':
        pair = []
        for role in ('output_p', 'output_n'):
            nets = {port['net'] for port in ports if port['role'] == role}
            if len(nets) != 1:
                raise ValueError('Assign exactly one net to ' + role)
            pair.append(nets.pop())
        positive, negative = pair
        saves[:0] = [dict(name='/' + name, kind='net') for name in pair]
        frequency = finite(analysis['frequency_hz'], 'Frequency guess')
        harmonics = analysis.get('harmonics', 15)
        sweep = analysis.get('noise_sweep')
        if sweep is not None:
            # the L-e and suite tests compute single offsets: those the range covers
            offsets = analysis.get('offsets_hz') or report_offsets(noise_sweep(sweep))
        else:
            offsets = analysis.get('offsets_hz', [10000.])
        if supplies:
            # The first supply is the nominal core rail, independent of pin naming.
            value = supplies[0]['value']
            vdd = float(variables[value] if value in variables else value)
            spec['initial_conditions'] = {positive: vdd + .0005, negative: vdd - .0005}
        if suite and data.get('initial_conditions'):
            # the structure's start-up kick (node or DUT.node -> value or expression of the variables)
            spec['initial_conditions'] = copy.deepcopy(data['initial_conditions'])
        args = dict(frequency=str(frequency), positive='/' + positive, negative='/' + negative)
        if completeness in ('L-e', 'suite'):
            from .delivery import install_delivery
            options = dict(data.get('delivery', {}))
            options.setdefault('offsets_hz', offsets)
            if data.get('mco') not in (None, False):
                from .mco import delivery_options
                options = delivery_options(spec, options, data['mco'])
            spec = install_delivery(spec, **args, options=options)
            if type(harmonics) is not int or harmonics < 1:
                raise ValueError('HB harmonics must be a positive integer')
            spec['analyses'][0]['parameters'].update(HBHarm1=str(harmonics), maxharms=[str(harmonics)])
        else:
            spec = install_oscillator(spec, **args, offsets_hz=offsets, harmonics=harmonics, sweep=sweep)
        if data.get('mco') not in (None, False):
            from .mco import install_mco
            spec = install_mco(spec, data['mco'])
        if analysis.get('dc_operating_point') and not suite:
            spec = install_dc(spec)
        if suite:
            from .suite import install_suite
            analysis = {k: v for k, v in analysis.items() if k not in ('noise_sweep', 'dc_operating_point')}
            spec = install_suite(spec, structure=data.get('structure'), analysis=analysis, pvt=data.get('pvt'))
    if data.get('model_group_file'):
        from .model_groups import read
        read(data['model_group_file'])
        spec['model_group_file'] = str(data['model_group_file'])
    if data.get('cell_views'):
        from .cell_views import install as install_cell_views
        spec = install_cell_views(spec, data['cell_views'])
    errors = validate(spec)
    if errors:
        raise ValueError('\n'.join(errors))
    return spec
