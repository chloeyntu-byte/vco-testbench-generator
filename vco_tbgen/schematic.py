"""Emit and verify owned OA fixture schematics, registers and config views."""
from collections import Counter
from pathlib import Path
from .catalog import expand_bus
from .native import sq, guard

def symbol(lib,cell,ports):
    b='cv=dbOpenCellViewByType('+sq(lib)+' '+sq(cell)+' "symbol" "schematicSymbol" "w")\n'
    height=max(1,len(ports)*.5)
    b+='dbCreateRect(cv list("device" "drawing") list(list(0 -0.5) list(2 '+str(height)+')))\n'
    for i,(name,direction) in enumerate(ports):
        y=i*.5
        b+='n=dbCreateNet(cv '+sq(name)+') tm=dbCreateTerm(n '+sq(name)+' '+sq(direction)+')\n'
        b+='f=dbCreateRect(cv list("pin" "drawing") list(list(-0.025 '+str(y-.025)+') list(0.025 '+str(y+.025)+')))\ndbCreatePin(n f '+sq(name)+')\n'
        b+='dbCreateLabel(cv list("device" "label") list(0.1 '+str(y)+') '+sq(name)+' "centerLeft" "R0" "roman" 0.0625)\n'
    b+='dbReplaceProp(cv "instNamePrefix" "string" "I")\n'+guard('dbSave(cv)','symbol save failed')+'dbClose(cv)\n'
    return b


def register_cell(width):
    return f'vco_decimal_register_w{width}'

def register_source(width):
    # WIDTH is elaborated in the view identity, avoiding a misleading variable-width OA symbol.
    return '''`include "constants.vams"
`include "disciplines.vams"
module %(module)s(bits,vdd,vss);
 parameter integer WIDTH=%(w)s;
 parameter integer DEC_CODE=0;
 parameter integer INVERT=0 from [0:1];
 output [%(top)s:0] bits;
 inout vdd,vss;
 electrical [%(top)s:0] bits;
 electrical vdd,vss;
 genvar i;
 analog begin
  @(initial_step) if (WIDTH!=%(w)s || DEC_CODE<0 || DEC_CODE>=%(limit)s)
    $fatal(1,"Invalid WIDTH or DEC_CODE");
  for(i=0;i<%(w)s;i=i+1) begin
   V(bits[i],vss) <+ (((DEC_CODE>>i)&1)^INVERT)*V(vdd,vss);
  end
 end
endmodule
''' % {'w':width,'top':width-1,'limit':2**width,'module':register_cell(width)}


def register_view(lib,width):
    cell=register_cell(width)
    b='unless(ddGetObj('+sq(lib)+' '+sq(cell)+')\n'
    b+='f=ddGetObj('+sq(lib)+' '+sq(cell)+' "veriloga" "veriloga.va" nil "w")\n'+guard('f','VA view create failed')
    b+='o=outfile(f~>writePath) fprintf(o "%s" '+sq(register_source(width))+') close(o) ddReleaseObj(f)\n'
    b+=guard('ahdlUpdateViewInfo('+sq(lib)+' ?cell '+sq(cell)+' ?view "veriloga")','VA interface extraction failed')
    b+=symbol(lib,cell,[(f'bits<{width-1}:0>','output'),('vdd','inputOutput'),('vss','inputOutput')])
    b+='c=cdfGetBaseCellCDF(ddGetObj('+sq(lib)+' '+sq(cell)+'))\nunless(c c=cdfCreateBaseCellCDF(ddGetObj('+sq(lib)+' '+sq(cell)+')))\n'
    for name,val in [('WIDTH',width),('DEC_CODE',0),('INVERT',0)]:
        b+='unless(cdfFindParamByName(c '+sq(name)+') cdfCreateParam(c ?name '+sq(name)+' ?type "string" ?defValue '+sq(val)+' ?parseAsCEL "yes" ?parseAsNumber "yes"))\n'
    b+='cdfSaveCDF(c)\n)\n'
    return b


def veriloga_view(lib, row):
    """A Verilog-A cell a spec carries: source, symbol and CDF parameters.  An existing cell is used only when its
    source is the same; it is never written over."""
    cell = row['cell']
    ids = sq(lib)+' '+sq(cell)
    b = 'if(ddGetObj('+ids+') then\n'
    b += 'tbgenText="" tbgenPort=nil\ntbgenFile=ddGetObj('+ids+' "veriloga" "veriloga.va")\n'
    b += 'when(tbgenFile tbgenPort=infile(tbgenFile~>readPath))\n'
    b += 'when(tbgenPort while(gets(tbgenLine tbgenPort) tbgenText=strcat(tbgenText tbgenLine)) close(tbgenPort))\n'
    b += ('unless(equal(tbgenText '+sq(row['source'])+') error('
          + sq('Existing Verilog-A cell %s/%s differs from the request source' % (lib, cell))+'))\n')
    b += 'else\n'
    b += 'f=ddGetObj('+sq(lib)+' '+sq(cell)+' "veriloga" "veriloga.va" nil "w")\n'+guard('f', 'VA view create failed')
    b += 'o=outfile(f~>writePath) fprintf(o "%s" '+sq(row['source'])+') close(o) ddReleaseObj(f)\n'
    b += guard('ahdlUpdateViewInfo('+sq(lib)+' ?cell '+sq(cell)+' ?view "veriloga")', 'VA interface extraction failed')
    b += symbol(lib, cell, row['terminals'])
    b += 'c=cdfGetBaseCellCDF(ddGetObj('+sq(lib)+' '+sq(cell)+'))\nunless(c c=cdfCreateBaseCellCDF(ddGetObj('+sq(lib)+' '+sq(cell)+')))\n'
    for name, value in row['parameters']:
        b += 'unless(cdfFindParamByName(c '+sq(name)+') cdfCreateParam(c ?name '+sq(name)+' ?type "string" ?defValue '+sq(value)+' ?parseAsCEL "yes" ?parseAsNumber "yes"))\n'
    b += 'cdfSaveCDF(c)\n)\n'
    return b


def open_pins(spec, folder):
    """SKILL that lists the pins of the DUT hierarchy no net reaches. A schematic saved while Virtuoso still held an
    earlier symbol has lost such connections: the solver then reports a terminal count."""
    dut = spec['dut']
    return ((Path(__file__).resolve().parent/'resources/open_pins.il').read_text()
            + 'o=outfile('+sq(Path(folder)/'open-pins.tsv')+')\n'
            + 'tbgenOpenPins(o '+' '.join(sq(dut[k]) for k in ('lib', 'cell', 'view'))+" makeTable('tbgenSeen nil))\nclose(o)\n")


def open_pin_warnings(folder):
    file = Path(folder)/'open-pins.tsv'
    rows = [row.split('\t') for row in file.read_text().splitlines()] if file.is_file() else []
    return ['DUT cell %s: pin %s of %s (%s) is not connected' % (cell, pin, instance, master)
            for cell, instance, master, pin in rows]


def create_tb(spec,folder):
    lib=spec['maestro']['lib'];cell=spec['maestro']['cell'];lp=spec['library_path']
    b=(Path(__file__).resolve().parent/'resources/connectivity.il').read_text()+'\nsimulator(\'spectre)\n'
    from .transaction import work_library_request
    if work_library_request(spec):
        b += guard('ddGetObj('+sq(lib)+')', 'Work library is unavailable in cds.lib')
    else:
        b+='unless(ddGetObj('+sq(lib)+') '+guard('ddCreateLib('+sq(lib)+' '+sq(lp)+')','create library failed')+')\n'
    b+='unless(equal(ddGetObj('+sq(lib)+')~>readPath '+sq(str(Path(lp).resolve()))+') error("Target library path mismatch"))\n'
    b+='when(ddGetObj('+sq(lib)+' '+sq(cell)+') error("Refusing existing TB cell"))\n'
    for width in sorted(set(r['width'] for r in spec.get('registers',[]))):b+=register_view(lib,width)
    for row in spec.get('veriloga',[]):b+=veriloga_view(lib,row)
    b+='cv=dbOpenCellViewByType('+sq(lib)+' '+sq(cell)+' "schematic" "schematic" "w")\n'+guard('cv','TB create failed')
    expected=[];counter=0
    def instance(ml,mc,mv,name,nets,props):
        nonlocal b,counter
        x=(counter%5)*10;y=-(counter//5)*max(12,len(spec['ports'])*.6);counter+=1
        b+='master=dbOpenCellViewByType('+sq(ml)+' '+sq(mc)+' '+sq(mv)+' "" "r")\n'+guard('master','missing master '+mc)
        b+='i=dbCreateInst(cv master '+sq(name)+' list('+str(x)+' '+str(y)+') "R0")\n'+guard('i','instance create failed')
        if name == 'DUT' and work_library_request(spec):
            expected_terms = 'list(' + ' '.join(sq(term) for term in nets) + ')'
            b += guard('length(master~>terminals)=='+str(len(nets))+
                       ' && forall(term master~>terminals member(term~>name '+expected_terms+'))',
                       'Existing DUT symbol ports differ from the request')
        for term,net in nets.items():
            net='gnd!' if net in ['0','gnd!'] else net
            b+='vcoStub(cv i '+sq(term)+' '+sq(net)+')\n';expected.append([name,term,net])
        for key,value in props.items():b+='dbReplaceProp(i '+sq(key)+' "string" '+sq(value)+')\n'
    nets={p['name']:p['net'] for p in spec['ports']}
    for p in spec.get('probes',[]):nets[p['dut_port']]=p['internal_net']
    for bus, members in spec.get('source', {}).get('port_buses', {}).items():
        nets[bus] = ','.join(nets.pop(member) for member in members)
    dut=spec['dut'];instance(dut['lib'],dut['cell'],'symbol','DUT',nets,{})
    for src in spec.get('supplies',[])+spec.get('controls',[]):
        is_current=src.get('kind')=='current'
        instance('analogLib','isource' if is_current else 'vsource','symbol',src['name'],{'PLUS':src['positive'],'MINUS':src['negative']},{'srcType':'dc','idc' if is_current else 'vdc':src['value']})
    for r in spec.get('registers',[]):
        instance(lib,register_cell(r['width']),'symbol',r['name'],{'bits<'+str(r['width']-1)+':0>':','.join(reversed(r['members_lsb_first'])),'vdd':r['vdd'],'vss':r['vss']},{'WIDTH':r['width'],'DEC_CODE':r['code_variable'],'INVERT':r.get('invert',0)})
    for p in spec.get('probes',[]):
        instance('analogLib','iprobe' if p['kind']=='iprobe' else 'vdc','symbol',p['name'],{'PLUS':p['net'],'MINUS':p['internal_net']},{} if p['kind']=='iprobe' else {'vdc':'0'})
    for row in spec.get('instances',[]):
        instance(*row['master'],row['name'],row['terminals'],row.get('properties',{}))
    b+='schCheck(cv)\n'+guard('dbSave(cv)','TB save failed')+'dbClose(cv)\n'
    b+='cv=dbOpenCellViewByType('+sq(lib)+' '+sq(cell)+' "schematic" "" "r")\no=outfile('+sq(Path(folder)/'connectivity.tsv')+')\nforeach(inst cv~>instances foreach(it inst~>instTerms fprintf(o "%s\\t%s\\t%s\\n" inst~>name it~>name it~>net~>name))) close(o) dbClose(cv)\n'
    b+='h=hdbOpen('+sq(lib)+' '+sq(cell)+' "config" "w")\n'+guard('h','config create failed')
    for call in ['hdbSetTopCellViewName(h '+sq(lib)+' '+sq(cell)+' "schematic")','hdbSetDefaultViewListString(h "spectre veriloga schematic")','hdbSetDefaultStopListString(h "spectre veriloga")','hdbSave(h)']:b+=guard(call,'config write failed')
    # Explicit occurrence binding honors dut.view without changing other leaves.
    b+='hdbClose(h)\n'
    b+='h=hdbOpen('+sq(lib)+' '+sq(cell)+' "config" "a")\n'
    b+=guard('hdbSetObjBindRule(h list(list('+sq(lib)+' '+sq(cell)+' "schematic" "DUT")) list(\'hdbcBindingRule list('+sq(dut['lib'])+' '+sq(dut['cell'])+' '+sq(dut['view'])+')))','DUT view binding failed')
    for row in spec.get('cell_views') or []:
        b+=guard('ddGetObj('+' '.join(sq(row[k]) for k in ('library','cell','view'))+')','missing view '+row['cell']+'/'+row['view'])
        b+=guard('hdbSetObjBindRule(h list(list('+sq(row['library'])+' '+sq(row['cell'])+' nil nil)) list(\'hdbcBindingRule list(nil nil '+sq(row['view'])+')))','cell view binding failed')
    b+=guard('hdbSave(h)','bound config save failed')+'hdbClose(h)\n'
    return b,expected


def design_connectivity(folder, cell):
    return Path(folder) / ('connectivity-' + cell + '.tsv')


def create_design(spec, design, folder):
    """Schematic and config of a stand-alone test fixture: a suite test whose design is its own small cell beside
    the testbench cell (a capacitor bank alone with its sources).  Returns the SKILL and the expected connections;
    the helpers of ``create_tb`` are already loaded."""
    lib = spec['maestro']['lib']; cell = design['cell']
    b = 'when(ddGetObj('+sq(lib)+' '+sq(cell)+') error('+sq('Refusing existing fixture cell '+cell)+'))\n'
    b += 'cv=dbOpenCellViewByType('+sq(lib)+' '+sq(cell)+' "schematic" "schematic" "w")\n'+guard('cv', 'fixture create failed')
    expected = []
    sources = [row for row in design['instances'] if row['master'][0] == 'analogLib']
    for index, row in enumerate(design['instances']):
        # sources in one row, the fixture cells far below and apart: the pin stubs of two instances never touch
        if row in sources:
            x, y = sources.index(row) * 6, 0
        else:
            x, y = (index - len(sources)) * 80, -60
        ml, mc, mv = row['master']
        b += 'master=dbOpenCellViewByType('+sq(ml)+' '+sq(mc)+' '+sq(mv)+' "" "r")\n'+guard('master', 'missing master '+mc)
        b += 'i=dbCreateInst(cv master '+sq(row['name'])+' list('+str(x)+' '+str(y)+') "R0")\n'+guard('i', 'instance create failed')
        if row not in sources:
            names = 'list(' + ' '.join(sq(term) for term in row['terminals']) + ')'
            b += guard('length(master~>terminals)=='+str(len(row['terminals']))+
                       ' && forall(term master~>terminals member(term~>name '+names+'))',
                       'The symbol terminals of '+mc+' differ from the request')
        for term, net in row['terminals'].items():
            net = 'gnd!' if net in ['0', 'gnd!'] else net
            b += 'vcoStub(cv i '+sq(term)+' '+sq(net)+')\n'; expected.append([row['name'], term, net])
        for key, value in row.get('properties', {}).items():
            b += 'dbReplaceProp(i '+sq(key)+' "string" '+sq(value)+')\n'
    b += 'schCheck(cv)\n'+guard('dbSave(cv)', 'fixture save failed')+'dbClose(cv)\n'
    b += 'cv=dbOpenCellViewByType('+sq(lib)+' '+sq(cell)+' "schematic" "" "r")\no=outfile('+sq(design_connectivity(folder, cell))+')\nforeach(inst cv~>instances foreach(it inst~>instTerms fprintf(o "%s\\t%s\\t%s\\n" inst~>name it~>name it~>net~>name))) close(o) dbClose(cv)\n'
    b += 'h=hdbOpen('+sq(lib)+' '+sq(cell)+' "config" "w")\n'+guard('h', 'fixture config create failed')
    for call in ['hdbSetTopCellViewName(h '+sq(lib)+' '+sq(cell)+' "schematic")', 'hdbSetDefaultViewListString(h "spectre veriloga schematic")',
                 'hdbSetDefaultStopListString(h "spectre veriloga")', 'hdbSave(h)']:
        b += guard(call, 'fixture config write failed')
    b += 'hdbClose(h)\n'
    # an instance that names a view is bound to it, like the DUT of the testbench cell
    for row in design['instances']:
        if row.get('view'):
            b += 'h=hdbOpen('+sq(lib)+' '+sq(cell)+' "config" "a")\n'
            b += guard('hdbSetObjBindRule(h list(list('+sq(lib)+' '+sq(cell)+' "schematic" '+sq(row['name'])+')) list(\'hdbcBindingRule list('
                       +sq(row['master'][0])+' '+sq(row['master'][1])+' '+sq(row['view'])+')))', 'fixture view binding failed')
            b += guard('hdbSave(h)', 'fixture config save failed') + 'hdbClose(h)\n'
    return b, expected


def verify_connectivity(folder, expected, file=None):
    actual = [row.split('\t') for row in Path(file or Path(folder) / 'connectivity.tsv').read_text().splitlines()]
    def bit_connections(rows):
        for instance, terminal, net in rows:
            terminals = expand_bus(terminal)
            nets = [member for segment in net.split(',') for member in expand_bus(segment)]
            if len(terminals) != len(nets):
                raise RuntimeError('Unexpected bus connection: ' + repr((instance, terminal, net)))
            for term_bit, net_bit in zip(terminals, nets):
                yield instance, term_bit, net_bit

    want, found = Counter(bit_connections(expected)), Counter(bit_connections(actual))
    if want != found:
        raise RuntimeError('Connectivity mismatch. Missing: ' + repr(list(want - found))
                           + '; unexpected: ' + repr(list(found - want)))


def prepare_fixture(spec, folder):
    from .transaction import _target

    setup = _target(spec)
    if setup.parent.exists():
        raise FileExistsError('TB cell already exists')
    Path(spec['library_path']).parent.mkdir(parents=True, exist_ok=True)
    return create_tb(spec, folder)


def materialize_fixture(spec, extra, folder):
    from .native import execute
    from .spec import digest
    from .transaction import _save, _target, work_library_request

    body, expected = prepare_fixture(spec, folder)
    receipt = execute(body, folder/'native', spec['cds_lib'], spec['maestro']['lib'],
                      None if work_library_request(spec) else spec['library_path'], spec.get('runtime'), locked=True)
    verify_connectivity(folder, expected)
    cell = _target(spec).parent
    result = dict(schema='vco-tbgen.materialized.v1', status='fixture_ready',
                  completeness='L-b', spec=spec, spec_hash=digest(spec), plan=extra['plan'],
                  workspace=spec['workspace'], schematic_dir=str(cell/'schematic'),
                  config_dir=str(cell/'config'), setup_dir=None, receipt=receipt,
                  manifest_path=str(folder/'materialized.json'))
    _save(folder/'materialized.json', result)
    return result
