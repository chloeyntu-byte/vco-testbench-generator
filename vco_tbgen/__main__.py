import argparse
import json
from pathlib import Path
import sys
import vco_tbgen

def main():
    parser=argparse.ArgumentParser(prog='vco-tbgen');sub=parser.add_subparsers(dest='action',required=True)
    for name in ['browse','describe','classify','plan','materialize','run','results','dut-only','from-design-lab','delivery-summary']:
        cmd=sub.add_parser(name);cmd.add_argument('--json',action='store_true');cmd.add_argument('--output')
        if name in ['browse','describe']:cmd.add_argument('--cds-lib',required=True)
        if name=='describe':cmd.add_argument('--lib',required=True);cmd.add_argument('--cell',required=True);cmd.add_argument('--view',default='symbol')
        if name not in ['browse','describe']:cmd.add_argument('input');
        if name=='materialize':cmd.add_argument('--plan')
        if name=='from-design-lab':
            cmd.add_argument('--level', choices=['L-b', 'L-c', 'L-e'], required=True)
            cmd.add_argument('--delivery', help='L-e options JSON (codes, lut, push_codes, temp_codes, vdd_values, temperatures_c, offsets_hz, frequency_hints_hz)')
        if name in ('plan', 'materialize'):
            cmd.add_argument('--level', choices=['L-b', 'L-c', 'L-d', 'L-e'])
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
