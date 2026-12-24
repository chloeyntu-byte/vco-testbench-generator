"""Byte-compatibility snapshot of the single-test paths (L-b, L-c, L-e, MCO profile, ISF).

The multi-test suite (1.4.0) must leave every artifact of these paths unchanged: the spec, the plan, the
fixture SKILL, the Maestro setup SKILL, the run SKILL and the expected point list.  ``artifacts()`` builds
them for a fixed set of cases; ``tests/snapshots/compat-1.3.3.json`` holds their SHA-256 as written by
release 1.3.3 (commit f4333ce, the base of the suite branch; the same check held on 1.3.1 / 3cb2d07 before the
rebase).  1.4.2 regenerated the four ``*-mco/spec`` entries: ``mco_compat`` is off by
default.  1.5.0 regenerated the two ``design-lab/*-mco/spec`` entries: the test input uses invented library and cell
names.  Regenerate only for an intended contract change:

    python -B tests/compat_snapshot.py --write
"""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
SNAPSHOT = HERE / 'snapshots' / 'compat-1.3.3.json'
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))


def _text(value, root):
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, indent=1, ensure_ascii=False)
    return text.replace(str(root), '/ROOT')


def _spec_artifacts(name, spec, root, out):
    from vco_tbgen.effective import expected_conditions
    from vco_tbgen.maestro import test_setup
    from vco_tbgen.runner import run_script
    from vco_tbgen.schematic import create_tb
    from vco_tbgen.spec import plan
    folder = root / 'folder'
    out[name + '/spec'] = _text(spec, root)
    # spec_hash covers the temporary root; the spec artifact above already pins the spec
    out[name + '/plan'] = _text({k: v for k, v in plan(spec).items() if k != 'spec_hash'}, root)
    body, wired = create_tb(spec, folder)
    out[name + '/fixture.il'] = _text(body, root)
    out[name + '/wired'] = _text(wired, root)
    if spec.get('completeness') != 'L-b':
        out[name + '/setup.il'] = _text(test_setup(spec, folder), root)
        out[name + '/run.il'] = _text(run_script(spec, folder), root)
        out[name + '/expected'] = _text(expected_conditions(spec), root)


def artifacts():
    """{artifact name: text} with the temporary root replaced by /ROOT."""
    from test_delivery import OPTIONS, request as design_request
    from test_mco import variables_doc
    from test_request import fixture as work_request
    from vco_tbgen import from_design_lab
    from vco_tbgen.isf import analysis_bundle, injection_for_device, install_isf
    from vco_tbgen.request import to_spec

    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        # work-library requests
        for level, extra in (('L-b', {}), ('L-c', {}), ('L-e', {'delivery': {'codes': [0, 2, 3], 'vdd_variable': 'RAIL'}}),
                             ('L-c', {'mco': True}), ('L-e', {'mco': True, 'delivery': {'vdd_variable': 'RAIL'}})):
            case = root / ('req-%s%s' % (level, '-mco' if 'mco' in extra else ''))
            case.mkdir()
            data = dict(work_request(case), **copy.deepcopy(extra))
            _spec_artifacts('request/%s%s' % (level, '-mco' if 'mco' in extra else ''),
                            to_spec(data, completeness=level), case, out)
        # Design Lab generated directory
        for level, kwargs in (('L-b', {}), ('L-c', {}), ('L-e', {'delivery': OPTIONS}),
                              ('L-c', {'mco': variables_doc()}), ('L-e', {'delivery': OPTIONS, 'mco': variables_doc()}),
                              (None, {})):
            tag = '%s%s' % (level or 'legacy', '-mco' if 'mco' in kwargs else '')
            case = root / ('dl-' + tag)
            case.mkdir()
            spec = from_design_lab(**design_request(case), completeness=level, **copy.deepcopy(kwargs))
            if level is None:
                out['design-lab/legacy/spec'] = _text(spec, case)
                continue
            _spec_artifacts('design-lab/' + tag, spec, case, out)
        # ISF (L-d): fixture from the Design Lab L-b spec, bundle and a selected D-S injection
        case = root / 'isf'
        case.mkdir()
        spec = from_design_lab(**design_request(case), completeness='L-b')
        bundle = analysis_bundle([], frequency='9.49G', positive='/OUTP', negative='/OUTN', offsets_hz=[1e4, 1e6],
                                 sidebands=15, conditions=dict(temperature_c=27, variables=spec['variables']),
                                 initial_conditions=spec['initial_conditions'])
        device = dict(target_instance='/DUT/MN1', terminals={'D': dict(resolved_net='/OUTP', formal='1'),
                                                             'G': dict(resolved_net='/OUTN'),
                                                             'S': dict(resolved_net='/DUT/S'),
                                                             'B': dict(resolved_net='/gnd!')})
        isf = install_isf(spec, bundle, injection=injection_for_device(device), device=device, supplies=spec['supplies'])
        _spec_artifacts('isf/L-d', isf, case, out)
    return out


def digests():
    return {name: hashlib.sha256(text.encode()).hexdigest() for name, text in sorted(artifacts().items())}


if __name__ == '__main__':
    current = digests()
    if '--write' in sys.argv:
        SNAPSHOT.write_text(json.dumps(current, indent=1, sort_keys=True) + '\n')
        print('wrote', SNAPSHOT, len(current))
    else:
        saved = json.loads(SNAPSHOT.read_text())
        changed = sorted(k for k in set(saved) | set(current) if saved.get(k) != current.get(k))
        print('changed:', changed or 'none')
        sys.exit(1 if changed else 0)
