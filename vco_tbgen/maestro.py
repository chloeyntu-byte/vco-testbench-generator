"""Native Maestro test creation and closed-setup augmentation."""
import datetime
from pathlib import Path
import os
import re
import shutil
import xml.etree.ElementTree as ET
from . import native
from .native import sq, sl, pairs, guard
from .spec import digest
from . import model_groups
from .transaction import _save, _target, check_unlocked, work_library_request

def _canon(element):
    return [element.tag,sorted(element.attrib.items()),(element.text or '').strip(),[_canon(c) for c in element]]

def setup_snapshot(setup):
    out={};setup=Path(setup)
    for name in ['maestro.sdb','active.state']:
        file=setup/name
        if not file.is_file():raise ValueError('incomplete saved Maestro setup: '+str(file))
        root=ET.parse(file).getroot()
        rows=root.findall('./active/tests/test') if name=='maestro.sdb' else root.findall('./Test')
        out[name]={((r.text or '').strip() if name=='maestro.sdb' else r.attrib['Name']):_canon(r) for r in rows}
        if name=='maestro.sdb':
            # Every existing global/corner/model/sweep setting must remain identical.
            out['global']=[_canon(c) for c in root.find('active') if c.tag!='tests']
    out['test_states']={str(p.relative_to(setup)):digest(p.read_bytes().hex()) for p in (setup/'test_states').rglob('*') if p.is_file()}
    return out


def open_setup(spec,mode='a'):
    m=spec['maestro']
    b='envSetVal("asimenv.startup" "projectDir" \'string '+sq(Path(spec['workspace'])/'simulation')+')\n'
    b+='envSetVal("adexl.historyNamePrefix" "showNameHistoryForm" \'boolean nil)\n'
    b+='envSetVal("adexl.simulation" "saveLastNHistoryEntries" \'int 1000)\n'
    b+='s=maeOpenSetup('+sq(m['lib'])+' '+sq(m['cell'])+' '+sq(m['view'])+' ?mode '+sq(mode)+')\n'+guard('s','open setup failed')
    if mode=='a':b+='when(axlIsSessionReadOnly(s) error("SETUP_OPEN_OR_LOCKED: close GUI or use an in-GUI plugin"))\n'
    return b


def write_suite_sidecars(rows, setup):
    """Write the ready-made files of a suite into the maestro view.  Each is a plain file name the view does not have
    yet; every name is checked before the first file is written."""
    setup = Path(setup)
    for name in rows:
        if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*', name):
            raise ValueError('sidecar must be a file name without a directory: ' + repr(name))
        if os.path.lexists(str(setup / name)):
            raise FileExistsError('sidecar would replace a file of the maestro view: ' + name)
    for name, document in rows.items():
        _save(setup / name, document)
    return [str(setup / name) for name in rows]


def _initial_conditions_path(spec, folder):
    root = Path(folder) if folder and work_library_request(spec) else Path(spec['workspace'])
    return root / 'initial_conditions.scs'


def global_variables(spec):
    """Register code variables of a newly created TB; each one is a Maestro global variable.

    This holds for every ``create_new`` spec (work-library request or standalone). A sweep of a code
    variable always acts on that global variable, whatever its ``scope`` says, so the register
    instances and every test see the same codes. Added tests inherit the saved setup instead.
    """
    if spec.get('mode') != 'create_new':
        return {}
    variables = spec.get('variables', {})
    swept = {sw['variable']: ' '.join(map(str, sw['values'])) for sw in spec.get('sweeps', [])}
    codes = {}
    for register in spec.get('registers', []):
        name = register['code_variable']
        if name in swept:
            codes[name] = swept[name]
        elif name in variables:
            codes[name] = str(variables[name])
    return codes


def test_setup(spec, folder=None):
    m=spec['maestro'];t=sq(m['test']);b=open_setup(spec)
    b+='tbgenOriginalTests=maeGetSetup(?session s) tbgenEnabledTests=maeGetSetup(?enabled t ?session s)\n'
    b+='when(member('+t+' maeGetSetup(?session s)) error("Test name already exists"))\n'
    if spec['mode']=='add_test_to_existing':b+=guard('maeCreateTest('+t+' ?sourceTest '+sq(m['source_test'])+' ?session s)','copy test failed')
    else:
        b+=guard('maeCreateTest('+t+' ?lib '+sq(m['lib'])+' ?cell '+sq(m['cell'])+' ?view "config" ?simulator "spectre" ?session s)','create test failed')
        env={'controlMode':'batch','analysisOrder':sorted((a['kind'] for a in spec['analyses']),key=lambda kind:kind!='dc'),'modelFiles':[[r['path'],r.get('section','')] for r in spec.get('models',[])]}
        if spec.get('initial_conditions'):
            # Explicit Spectre IC statements, native definitionFiles support verified separately.
            env['stimulusFile']=[str(_initial_conditions_path(spec, folder))]
        b+=guard('maeSetEnvOption('+t+' ?options '+pairs(env)+' ?session s)','set environment failed')
        variables=dict(spec.get('variables',{}))
        # Register codes of a new TB are Maestro global variables: the designer changes a code
        # once in the Variables view and every test uses it. Code sweeps sweep the global variable.
        codes=global_variables(spec)
        if spec.get('mco'):
            # MCO profile: a per-code bias expression gains a global offset (0 keeps the original bias).
            from .mco import bias_offsets, biased_expression
            for key,delta in bias_offsets(spec).items():
                variables[key]=biased_expression(variables[key],delta)
                codes=dict(codes,**{delta:'0'})
        for key,value in codes.items():
            variables.pop(key,None)
            b+=guard('maeSetVar('+sq(key)+' '+sq(value)+' ?session s)','set global variable failed')
            b+='unless(equal(maeGetVar('+sq(key)+' ?session s) '+sq(value)+') error("global variable readback mismatch"))\n'
        for sw in spec.get('sweeps',[]):
            if sw['variable'] in codes:continue
            if sw.get('scope','test')=='test':variables[sw['variable']]=' '.join(map(str,sw['values']))
            else:
                variables.pop(sw['variable'],None)
                b+=guard('maeSetVar('+sq(sw['variable'])+' '+sq(' '.join(map(str,sw['values'])))+' ?session s)','global sweep failed')
        for key,value in variables.items():
            b+=guard('maeSetVar('+sq(key)+' '+sq(value)+' ?typeValue list('+t+') ?session s)','set variable failed')
            b+='unless(equal(maeGetVar('+sq(key)+' ?typeName "test" ?typeValue '+t+' ?session s) '+sq(value)+') error("variable readback mismatch"))\n'
        if variables:b+='printf("ENABLE_TEST_VARS %L\\n" maeSetEnableTestVar('+t+' '+sl(list(variables))+' ?enabled t ?session s))\n'
        b+=model_groups.load(spec)
        for corner in spec.get('corners',[]):
            b+=guard('maeSetCorner('+sq(corner['name'])+' ?enabled '+sl(corner.get('enabled',True))+' ?enableTests list('+t+') ?session s)','set corner failed')
            for k,v in corner.get('variables',{}).items():b+=guard('maeSetVar('+sq(k)+' '+sq(v)+' ?typeName "corner" ?typeValue list('+sq(corner['name'])+') ?session s)','corner variable failed')
        if spec.get('corners'):
            b+='foreach(tbgenCorner maeGetSetup(?typeName "corners" ?session s) tbgenCorner=if(tbgenCorner=="nominal" then "_default" else tbgenCorner) unless(member(tbgenCorner '+sl([c['name'] for c in spec['corners']]+(['_default'] if (spec.get('mco') or {}).get('keep_nominal') else []))+') maeSetSetup(?corners list(tbgenCorner) ?enabled nil ?session s)))\n'
        if spec.get('simulator_options'):b+=guard('maeSetSimOption('+t+' ?options '+pairs(spec['simulator_options'])+' ?session s)','simulator options failed')
    if spec.get('hbxf_injection'):
        from .isf import stimulus_setup
        b += stimulus_setup(spec, t)
    for a in spec['analyses']:
        b+=guard('maeSetAnalysis('+t+' '+sq(a['kind'])+' ?enable '+sl(a.get('enabled',True))+' ?options '+pairs(a['parameters'])+' ?session s)','set analysis failed '+a['kind'])
        # Fail on ignored options. Some fields normalize; exact requested types should match.
        for k,v in a['parameters'].items():
            b+='unless(equal(maeGetAnalysis('+t+' '+sq(a['kind'])+' ?option '+sq(k)+' ?session s) '+sl(v)+') error('+sq('analysis option readback mismatch: '+a['kind']+'/'+k)+'))\n'
    for o in spec.get('outputs',[]):b+=guard('maeAddOutput('+sq(o['name'])+' '+t+' ?expr '+sq(o['expression'])+' ?plot '+sl(o.get('plot',True))+' ?save t ?session s)','add output failed')
    for save in spec.get('saves',[]):b+=guard('maeAddOutput('+sq('SAVE_'+save['name'])+' '+t+' ?outputType '+sq(save['kind'])+' ?signalName '+sq(save['name'])+' ?plot nil ?save t ?session s)','add save failed')
    if spec['mode']=='add_test_to_existing':
        b+='foreach(tbgenOld tbgenOriginalTests maeSetSetup(?tests list(tbgenOld) ?enabled if(member(tbgenOld tbgenEnabledTests) then t else nil) ?session s))\n'
    b+=guard('maeSaveSetup(?session s)','save setup failed')+'maeCloseSession(?session s)\n'
    b+=open_setup(spec,'r')+'o=outfile('+sq(Path(folder or spec['workspace'])/'setup-readback.txt')+')\n'
    b+='fprintf(o "TESTS %L\\n" maeGetSetup(?session s))\n'
    for a in spec['analyses']:
        b+='fprintf(o '+sq(a['kind']+' %L\n')+' maeGetAnalysis('+t+' '+sq(a['kind'])+' ?session s))\n'
        for k,v in a['parameters'].items():b+='unless(equal(maeGetAnalysis('+t+' '+sq(a['kind'])+' ?option '+sq(k)+' ?session s) '+sl(v)+') error("reopen analysis mismatch"))\n'
    b+=model_groups.readback(spec)
    b+='fprintf(o "ENV %L\\nVARS %L\\n" maeGetEnvOption('+t+' ?session s) maeGetSetup(?typeName "variables" ?session s))\nclose(o) maeCloseSession(?session s)\n'
    return b


def _materialize(spec,extra,folder,*,cell_backup=None):
    level = spec.get('completeness')
    suite = level == 'suite'
    setup=_target(spec);existing=spec['mode']=='add_test_to_existing';before=None;backup=None
    designs=[]
    if existing:
        check_unlocked(setup)
        from .preservation import qualify
        qualify(setup);before=setup_snapshot(setup)
        names=before['maestro.sdb'];m=spec['maestro']
        if m['test'] in names:raise ValueError('test name already exists')
        if m['source_test'] not in names:raise ValueError('source test not found')
        stamp=datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
        backup=Path(str(setup)+'.bak-'+stamp)
        if backup.exists():raise FileExistsError(str(backup))
        shutil.copytree(setup,backup,ignore=shutil.ignore_patterns('*.cdslck*','*.oa-lock*','results','*.sdb~'))
        check_unlocked(setup)
        _save(folder/'rollback.json',{'setup':str(setup),'backup':str(backup)})
        body='';expected=[]
    else:
        from .schematic import open_pins, prepare_fixture
        body,expected=prepare_fixture(spec,folder)
        if work_library_request(spec):body+=open_pins(spec,folder)
        if suite:
            # one stimulus file per test: its start-up kick and its extra elements
            from .suite_maestro import write_stimuli
            write_stimuli(spec, folder)
            # a stand-alone test has its own design cell (schematic and config) beside the testbench cell
            from .schematic import create_design
            for row in spec['suite']['tests']:
                if row.get('design'):
                    if (setup.parent.parent / row['design']['cell']).exists():
                        raise FileExistsError('fixture cell already exists: ' + row['design']['cell'])
                    text, wanted = create_design(spec, row['design'], folder)
                    body += text
                    designs.append((row['design']['cell'], wanted))
        elif spec.get('initial_conditions'):
            ic=_initial_conditions_path(spec, folder)
            content='simulator lang=spectre\nic '+' '.join(k+'='+str(v) for k,v in spec['initial_conditions'].items())+'\n'
            if ic.exists() and ic.read_text()!=content:raise FileExistsError(str(ic))
            if not ic.exists():ic.write_text(content)
    if spec.get('hbxf_injection'):
        from .isf import write_stimulus
        write_stimulus(spec)
    if suite:
        from .suite_maestro import suite_setup
        setup_body = suite_setup(spec, folder)
    else:
        setup_body = test_setup(spec, folder)
    if existing:
        from .preservation import native_snapshot_body
        capture = native_snapshot_body(backup, folder / 'original-native-before.txt')
        setup_body = setup_body.replace('tbgenOriginalTests=', capture + 'tbgenOriginalTests=', 1)
    body += setup_body
    in_work_library = work_library_request(spec)
    if in_work_library:
        lcv = sq(spec['maestro']['lib']) + ' ' + sq(spec['maestro']['cell'])
        body += 'o=outfile('+sq(folder/'views.tsv')+')\n'
        body += 'foreach(view ddGetObj('+lcv+')~>views fprintf(o "%s\\n" view~>name)) close(o)\n'
    receipt = native.execute(body, folder / 'native', spec['cds_lib'], spec['maestro']['lib'],
                             None if in_work_library else spec['library_path'], spec.get('runtime'), locked=True)
    if not existing:
        from .schematic import design_connectivity, open_pin_warnings, verify_connectivity
        verify_connectivity(folder, expected)
        dut_warnings = open_pin_warnings(folder)
        for cell, wanted in designs:
            verify_connectivity(folder, wanted, design_connectivity(folder, cell))
    if in_work_library:
        views = (folder/'views.tsv').read_text().splitlines()
        if set(views) != {'schematic', 'config', 'maestro'}:
            raise RuntimeError('Expected schematic, config and maestro in the TB cell: ' + repr(views))
    mco_files=None
    if spec.get('mco'):
        # Written once, still under the library lock: MCO fingerprints the whole TB cell.
        from .mco import write_sidecars
        if suite:
            # the MCO profile belongs to the primary test, an L-e delivery test
            from .suite import delivery_view
            mco_files=write_sidecars(delivery_view(spec),setup)
        else:
            mco_files=write_sidecars(spec,setup)
    # files a suite carries ready-made, written into the maestro view under the same lock
    sidecars=write_suite_sidecars((spec.get('suite') or {}).get('sidecars') or {},setup)
    preservation=None
    if before is not None:
        from .preservation import preserve_original,native_snapshot_body
        check_unlocked(setup)
        preserve_original(backup,setup,spec['maestro']['test'])
        verify_body=open_setup(spec,'r')+native_snapshot_body(backup,folder/'original-native-after.txt')
        for a in spec['analyses']:
            for k,v in a['parameters'].items():
                verify_body+='unless(equal(maeGetAnalysis('+native.sq(spec['maestro']['test'])+' '+native.sq(a['kind'])+' ?option '+native.sq(k)+' ?session s) '+native.sl(v)+') error("new test readback mismatch"))\n'
        verify_body+='maeCloseSession(?session s)\n'
        native.execute(verify_body,folder/'verify-native',spec['cds_lib'],spec['maestro']['lib'],spec['library_path'],spec.get('runtime'),locked=True)
        if (folder/'original-native-before.txt').read_bytes()!=(folder/'original-native-after.txt').read_bytes():raise RuntimeError('original effective native getter values changed')
        after=setup_snapshot(setup)
        for filename in ['maestro.sdb','active.state']:
            for key,value in before[filename].items():
                if after[filename].get(key)!=value:raise RuntimeError('ORIGINAL_TEST_CHANGED '+filename+'/'+key+'; backup '+str(backup))
        if after['global']!=before['global'] or after['test_states']!=before['test_states']:raise RuntimeError('ORIGINAL_GLOBAL_OR_STATES_CHANGED; backup '+str(backup))
        preservation={'original_tests_unchanged':True,'snapshot_before':before,'snapshot_after':after}
        _save(folder/'preservation.json',preservation)
    result={'schema':'vco-tbgen.materialized.v1','status':'prepared','spec':spec,'spec_hash':digest(spec),'plan':extra['plan'],'setup_dir':str(setup),'workspace':spec['workspace'],'receipt':receipt,'backup':str(backup) if backup else None,'preservation':str(folder/'preservation.json') if preservation else None,'manifest_path':str(folder/'materialized.json')}
    if level:
        result['completeness'] = level
    if mco_files:
        result['mco_profile'] = mco_files
    if sidecars:
        result['sidecars'] = sidecars
    if suite:
        result['tests'] = [row['name'] for row in spec['suite']['tests']]
        if designs:
            result['fixture_cells'] = [cell for cell, _wanted in designs]
    if not existing:
        if dut_warnings:
            result['dut_warnings'] = dut_warnings
        result.update(schematic_dir=str(setup.parent / 'schematic'), config_dir=str(setup.parent / 'config'))
    if in_work_library:
        result.update(views=sorted(views), cell_backup=cell_backup)
        moved = Path(folder) / 'history-backups.json'
        if moved.is_file():
            import json
            result['history_backups'] = json.loads(moved.read_text())
    _save(folder/'materialized.json',result);return result
