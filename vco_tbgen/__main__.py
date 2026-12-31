import argparse
import json
from pathlib import Path
import sys
import vco_tbgen

def main():
    parser=argparse.ArgumentParser(prog='vco-tbgen');sub=parser.add_subparsers(dest='action',required=True)
    for name in ['browse','describe','classify','plan','materialize','run','results','dut-only','from-design-lab','delivery-summary','catalog','netlist']:
        cmd=sub.add_parser(name);cmd.add_argument('--json',action='store_true');cmd.add_argument('--output')
        if name in ['browse','describe']:cmd.add_argument('--cds-lib',required=True)
        if name=='describe':cmd.add_argument('--lib',required=True);cmd.add_argument('--cell',required=True);cmd.add_argument('--view',default='symbol')
        if name not in ['browse','describe']:cmd.add_argument('input');
        if name=='materialize':cmd.add_argument('--plan')
        if name=='from-design-lab':
            cmd.add_argument('--level', choices=['L-b', 'L-c', 'L-e', 'suite'], required=True)
            cmd.add_argument('--delivery', help='L-e options JSON (codes, lut, push_codes, temp_codes, vdd_values, temperatures_c, offsets_hz, frequency_hints_hz)')
            cmd.add_argument('--mco', help='MCO profile (L-c/L-e): DS mco-variables.json (ds.mco_variables.v1) or an options JSON')
            cmd.add_argument('--cell-view', action='append', help='vco.cell_view.v1 JSON: simulate a DUT cell with another view (repeatable)')
            cmd.add_argument('--mco-switch-mode', choices=['linked', 'multiplier'],
                             help='bank switch parameterization for MCO (default linked; multiplier needs MCO CDF callbacks)')
        if name in ('plan', 'materialize'):
            cmd.add_argument('--level', choices=['L-b', 'L-c', 'L-d', 'L-e', 'suite'])
        if name in ('run', 'netlist'):
            cmd.add_argument('--test', help='suite test (OSC_HB, OSC_PN, OSC_START, CM2F_AC, BIAS_DC, BANK_AC, BANK_AC_<REGISTER>); default: the primary test')
            cmd.add_argument('--corner', action='append', help='corner name, repeatable; spectre default: nominal (the test '
                             "defaults), 'all' = every corner of the test; maestro default: every corner of the test")
            cmd.add_argument('--set', action='append', default=[], metavar='NAME=VALUE', dest='overrides',
                             help='design variable for this run (spectre back end)')
        if name == 'run':
            cmd.add_argument('--backend', choices=['maestro', 'spectre'], default='maestro')
            cmd.add_argument('--profile', help='analysis profile of the suite: design, delivery or converge')
            cmd.add_argument('--parallel', type=int, default=1, help='spectre back end: simultaneous Spectre processes')
            cmd.add_argument('--command-wrapper', help='spectre back end: argv prefix (lock command) as a JSON list or a shell-quoted string')
            cmd.add_argument('--keep-raw', action='store_true', help='spectre back end: keep the transient waveform')
        if name=='delivery-summary':
            cmd.add_argument('--spec', help='L-e spec or materialized JSON; default: the run effective contract')
            cmd.add_argument('--csv', help='also write the per-code table as CSV')

    ui = sub.add_parser('ui', help='open the testbench generator')
    ui.add_argument('--request', type=Path)
    args=parser.parse_args()
    if args.action == 'ui':
        from .ui import launch
        try:
            return launch(args.request)
        except Exception as error:
            print(str(error), file=sys.stderr)
            return 1
    try:
        if args.action=='browse':value=vco_tbgen.browse_libraries(args.cds_lib)
        elif args.action=='describe':value=vco_tbgen.describe_cell({k:getattr(args,k) for k in ['lib','cell','view']},args.cds_lib)
        else:
            data=json.loads(Path(args.input).read_text())
            if args.action == 'dut-only':
                value = vco_tbgen.dut_only(**data)
            elif args.action == 'from-design-lab':
                if args.delivery:
                    if 'delivery' in data:
                        raise ValueError('delivery options given both in the request and by --delivery')
                    data['delivery'] = json.loads(Path(args.delivery).read_text())
                if args.mco:
                    if 'mco' in data:
                        raise ValueError('MCO options given both in the request and by --mco')
                    from .mco import load_options
                    data['mco'] = load_options(args.mco)
                if args.cell_view:
                    if 'cell_views' in data:
                        raise ValueError('cell views given both in the request and by --cell-view')
                    from .cell_views import load as load_cell_views
                    data['cell_views'] = load_cell_views(args.cell_view)
                if args.mco_switch_mode:
                    from .mco import load_options
                    options = load_options(data.get('mco'))
                    if options is None:
                        raise ValueError('--mco-switch-mode needs an MCO profile')
                    options['switch_mode'] = args.mco_switch_mode
                    data['mco'] = options
                from .request import SCHEMA, to_spec
                if data.get('schema') == SCHEMA:
                    value = to_spec(data, completeness=args.level)
                else:
                    value = vco_tbgen.from_design_lab(**data, completeness=args.level)
            elif args.action == 'delivery-summary':
                from vco_tbgen.delivery import summarize, summary_csv
                spec = json.loads(Path(args.spec).read_text()) if args.spec else None
                if spec is not None and 'spec' in spec and 'schema' in spec and spec['schema'].startswith('vco-tbgen.materialized'):
                    spec = spec['spec']
                if spec is None and data.get('effective_contract') and Path(data['effective_contract']).is_file():
                    spec = json.loads(Path(data['effective_contract']).read_text())
                value = summarize(data, spec)
                if args.csv:
                    Path(args.csv).write_text(summary_csv(value))
            elif args.action in ('catalog', 'netlist') or (args.action == 'run' and args.backend == 'spectre'):
                spec = data['spec'] if str(data.get('schema', '')).startswith('vco-tbgen.materialized') else data
                overrides = {}
                for item in getattr(args, 'overrides', []):
                    key, _, text = item.partition('=')
                    if not key or not text:
                        raise ValueError('--set expects NAME=VALUE')
                    overrides[key] = text
                if args.action == 'catalog':
                    from .suite import catalog
                    value = catalog(spec)
                elif args.action == 'netlist':
                    from .spectre import netlist
                    folder, args.output = args.output, None      # --output is the netlist directory here
                    if not folder:
                        raise ValueError('netlist needs --output DIRECTORY')
                    corners = args.corner or [None]
                    if len(corners) == 1:
                        value = netlist(spec, args.test, corner=corners[0], overrides=overrides, output=folder)
                    else:
                        # several corners: one sub-directory per corner
                        rows = [netlist(spec, args.test, corner=name, overrides=overrides, output=Path(folder) / name) for name in corners]
                        value = dict(rows[0], corner=None, corners=[row['corner'] for row in rows],
                                     netlists=[item for row in rows for item in row['netlists']])
                        warnings = [w for row in rows for w in row.get('warnings', [])]
                        if warnings:
                            value['warnings'] = warnings
                else:
                    from .spectre import run as spectre_run
                    wrapper = None
                    if args.command_wrapper is not None:
                        import shlex
                        text = args.command_wrapper.strip()
                        wrapper = json.loads(text) if text.startswith('[') else shlex.split(text)
                    folder, args.output = args.output, None      # --output is the run directory here (run.json inside)
                    value = spectre_run(spec, args.test, corners=args.corner, overrides=overrides, profile=args.profile,
                                        output=folder, parallel=args.parallel, wrapper=wrapper, keep_raw=args.keep_raw)
            elif args.action == 'run':
                variables = {}
                if args.overrides:
                    raise ValueError('--set belongs to the spectre back end')
                if args.profile:
                    from .suite import profile_variables
                    profiles = (data.get('spec', {}).get('suite') or {}).get('profiles') or {}
                    if args.profile not in profiles:
                        raise ValueError('unknown profile ' + args.profile)
                    variables = {k: str(v) for k, v in profile_variables(profiles, args.profile).items()}
                value = vco_tbgen.run(data, test=args.test, corners=args.corner, variables=variables)
            else:
                if getattr(args, 'level', None):
                    if data.get('completeness', args.level) != args.level:
                        raise ValueError('Requested level differs from the prepared spec')
                    data['completeness'] = args.level
                if args.action == 'materialize':
                    value = vco_tbgen.materialize(data, json.loads(Path(args.plan).read_text()) if args.plan else None)
                else:
                    value = getattr(vco_tbgen, 'classify_ports' if args.action == 'classify' else args.action)(data)
        code=1 if value.get('status') in ['failed','needs_input'] else 0
    except Exception as e:value={'status':'failed','error':str(e)};code=1
    text=json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)
    if args.output:Path(args.output).write_text(text+'\n')
    print(text);return code
if __name__=='__main__':sys.exit(main())
