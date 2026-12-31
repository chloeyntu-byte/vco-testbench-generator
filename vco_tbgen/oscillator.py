"""HB and HBNOISE oscillator analyses for Design Lab."""
import copy
import math
from .effective import numeric

def lc_hb_defaults(frequency, *, p='/OUTP', n='/OUTN'):
    """IC618 LC initialization: solve directly with linear IC and two tiers.

    Only new specs call this helper. Existing B-mode tests never receive it.
    Two-tier convergence is qualified by native inner/outer residual norms;
    the transient autosteady detector is not run by this native algorithm.
    """
    if numeric(frequency)<=0:raise ValueError('positive frequency required')
    return {'oscana':True,'p':p,'n':n,'HBFreq1':str(frequency),'HBHarm1':'15',
            'fundfreqs':[str(frequency)],'maxharms':['15'],
            'errpreset':'conservative','oscic':'lin','oscmethod':'twotier',
            'pinnode':p,'pinnodeminus':n,'pinnoderank':'1','autosteady':'yes'}


def relative_sweep(positive, negative, offsets, sidebands):
    return dict(sweeptype='relative', relharmvec=['1'], outType='voltage',
                p=positive, n=negative, maxsideband=str(sidebands),
                start='', stop='', incrType='Automatic', dec='',
                useDiscrete=True, values=[str(value) for value in offsets])


REPORT_OFFSETS_HZ = (1e5, 1e6, 1e7)
SWEEP_DEFAULT = dict(start_hz=1e5, stop_hz=1e7, scale='log', points=1)


def noise_sweep(sweep):
    """A checked ``noise_sweep``: start, stop, scale (log: points per decade; linear: total points)."""
    unknown = set(sweep) - set(SWEEP_DEFAULT)
    if unknown:
        raise ValueError('Unknown noise_sweep field: ' + ', '.join(sorted(unknown)))
    sweep = dict(SWEEP_DEFAULT, **sweep)
    start, stop = float(sweep['start_hz']), float(sweep['stop_hz'])
    if not (math.isfinite(start) and math.isfinite(stop) and 0 < start < stop):
        raise ValueError('Noise sweep: 0 < start < stop is required')
    if sweep['scale'] not in ('log', 'linear'):
        raise ValueError('Noise sweep: the scale is log or linear')
    points, least = sweep['points'], 1 if sweep['scale'] == 'log' else 2
    if type(points) is not int or not least <= points <= 100000:
        raise ValueError('Noise sweep: %s must be a whole number from %d' %
                         ('points per decade' if least == 1 else 'points', least))
    return dict(start_hz=start, stop_hz=stop, scale=sweep['scale'], points=points)


def _hz(value):
    return format(value, '.12g')


def sweep_grid(sweep):
    """The offsets the solver steps through, both ends included."""
    start, stop, points = sweep['start_hz'], sweep['stop_hz'], sweep['points']
    if sweep['scale'] == 'linear':
        grid = [start + (stop - start) * k / (points - 1) for k in range(points)]
    else:
        steps = int(math.floor(math.log10(stop / start) * points + 1e-9))
        grid = [start * 10 ** (k / points) for k in range(steps + 1)] + [stop]
    return sorted({float(_hz(value)) for value in grid})


def report_offsets(sweep):
    """100 kHz, 1 MHz and 10 MHz as far as the sweep covers them; the two ends when it covers none."""
    inside = [v for v in REPORT_OFFSETS_HZ if sweep['start_hz'] <= v <= sweep['stop_hz']]
    return inside or [sweep['start_hz'], sweep['stop_hz']]


def swept_noise(positive, negative, sweep, sidebands):
    """HBNOISE over a range. A reported offset between two points is added to them: never interpolated."""
    form = relative_sweep(positive, negative, [], sidebands)
    grid = sweep_grid(sweep)
    extra = [v for v in report_offsets(sweep) if v not in grid]
    form.update(start=_hz(sweep['start_hz']), stop=_hz(sweep['stop_hz']), useDiscrete=bool(extra),
                values=[_hz(v) for v in extra])
    if sweep['scale'] == 'log':
        form.update(incrType='Logarithmic', stepTypeLog='Points Per Decade', dec=str(sweep['points']))
    else:
        form.pop('dec')
        form.update(incrType='Linear', stepTypeLin='Number of Steps', lin=str(sweep['points'] - 1))
    if not extra:
        form.pop('values')
    return form


def computed_offsets(noise):
    """The offsets an HBNOISE form computes: listed ones, and the points of a start-stop sweep."""
    found = {numeric(v) for v in noise.get('values') or []}
    if noise.get('start') and noise.get('stop'):
        log = noise.get('incrType') == 'Logarithmic'
        found.update(sweep_grid(dict(start_hz=numeric(noise['start']), stop_hz=numeric(noise['stop']),
                                     scale='log' if log else 'linear',
                                     points=int(noise['dec']) if log else int(noise['lin']) + 1)))
    return found


def install_dc(spec):
    """A DC analysis that saves the operating point of every device."""
    spec['analyses'].append(dict(kind='dc', parameters={'saveOppoint': True}))
    return spec


def install_oscillator(spec, *, frequency, positive, negative, offsets_hz=(10000.,), sidebands=15, harmonics=15,
                       sweep=None):
    """Install the Design Lab oscillator test and scalar measurement contract. ``sweep`` (``noise_sweep``) takes the
    place of the offset list."""
    from .output_templates import oscillator_outputs

    spec = copy.deepcopy(spec)
    if sweep is not None:
        sweep = noise_sweep(sweep)
        offsets_hz = report_offsets(sweep)
    offsets = sorted({numeric(value) for value in offsets_hz})
    if not offsets or any(not math.isfinite(value) or value <= 0 for value in offsets):
        raise ValueError('At least one finite positive phase-noise offset is required')
    if not positive or not negative:
        raise ValueError('Select two distinct oscillator output nets')
    positive, negative = ('/' + node.lstrip('/') for node in (positive, negative))
    if positive == negative or '/' in (positive, negative):
        raise ValueError('Select two distinct oscillator output nets')
    hb = lc_hb_defaults(frequency, p=positive, n=negative)
    if type(harmonics) is not int or harmonics < 1:
        raise ValueError('HB harmonics must be a positive integer')
    hb.update(HBHarm1=str(harmonics), maxharms=[str(harmonics)])
    native_offsets = offsets if len(offsets) > 1 else [offsets[0], offsets[0]*2]
    noise = (relative_sweep(positive, negative, native_offsets, sidebands) if sweep is None
             else swept_noise(positive, negative, sweep, sidebands))
    noise.update(noisetype='timeaverage', noiseout=['pm'])
    spec['completeness'] = 'L-c'
    spec['analyses'] = [dict(kind='hb', parameters=hb), dict(kind='hbnoise', parameters=noise)]
    outputs = oscillator_outputs(positive, negative, offsets, supplies=spec.get('supplies', []))
    spec['outputs'] = [row for row in spec.get('outputs', []) if not row['name'].startswith('VCO_')] + outputs
    spec['required'] = dict(schema='vco-tbgen.required.v1', analyses=['hb', 'hbnoise'],
                            outputs=[dict(name=row['name'], kind='scalar') for row in outputs],
                            saves=[row['name'] for row in spec.get('saves', [])])
    return spec
