"""Native Maestro setup of a multi-test suite: every test of ``spec.suite`` on the one fixture.

Per test: its own analyses, outputs, saves, test variables and one stimulus file (start-up kick and the
test's extra elements: the 2f injection sources, the bias replica).  A stand-alone test (a capacitor bank
alone) has its own design cell, built with the testbench cell; it needs no stimulus file.  Register codes are global variables;
corners are global with the tests they do not apply to disabled; process corners carry their model
sections.  The nominal corner is disabled as for an L-e delivery test: every test runs on its corners.
"""
from pathlib import Path

from . import model_groups
from .maestro import global_variables, open_setup
from .native import guard, pairs, sl, sq
from .suite import delivery_view, test_names, test_view
from .transaction import work_library_request


def stimulus_path(spec, folder, test):
    root = Path(folder) if folder and work_library_request(spec) else Path(spec['workspace'])
    return root / ('suite-' + test + '.scs')


def stimulus_text(view):
    lines = ['simulator lang=spectre']
    initial = view['suite_test'].get('initial_conditions_maestro') or view.get('initial_conditions') or {}
    if initial:
        lines.append('ic ' + ' '.join(k + '=' + str(v) for k, v in initial.items()))
    lines += view['suite_test']['stimulus'].get('maestro', [])
    return '\n'.join(lines) + '\n' if len(lines) > 1 else None


def write_stimuli(spec, folder):
    """Write the per-test stimulus files; returns {test: path}."""
    written = {}
    for name in test_names(spec):
        text = stimulus_text(test_view(spec, name))
        if text is None:
            continue
        path = stimulus_path(spec, folder, name)
        if path.exists() and path.read_text() != text:
            raise FileExistsError(str(path))
        if not path.exists():
            path.write_text(text)
        written[name] = path
    return written


CORNER_MODELS = '''procedure(tbgenCornerModels(session cornerName rows)
 let((corner model (index 0))
  corner=axlGetCorner(axlGetMainSetupDB(session) cornerName)
  unless(corner error("corner for model sections not found"))
  foreach(row rows
   model=axlPutModel(corner sprintf(nil "m%d" index))
   unless(model error("corner model creation failed"))
   axlSetModelFile(model car(row))
   when(cadr(row) axlSetModelSection(model cadr(row)))
   axlSetModelTest(model "All")
   axlSetModelBlock(model "Global")
   unless(equal(axlGetModelFile(model) car(row)) error("corner model readback mismatch"))
   index=index+1)
  t))
'''


def suite_setup(spec, folder=None):
    """SKILL that creates every suite test, the global code variables and the corners."""
    names = test_names(spec)
    primary = delivery_view(spec)
    stimuli = {name: stimulus_path(spec, folder, name) for name in names
               if stimulus_text(test_view(spec, name)) is not None}
    b = open_setup(spec)
    b += CORNER_MODELS
    b += 'when(maeGetSetup(?session s) error("The suite needs a new, empty Maestro setup"))\n'
    codes = global_variables(primary)
    if spec.get('mco'):
        from .mco import bias_offsets
        for delta in bias_offsets(primary).values():
            codes = dict(codes, **{delta: '0'})
    for name in names:
        view = test_view(spec, name)
        t = sq(name)
        m = view['maestro']
        # a stand-alone test simulates its own fixture cell, every other test the testbench cell
        design = (view['suite_test'].get('design') or {}).get('cell', m['cell'])
        b += guard('maeCreateTest('+t+' ?lib '+sq(m['lib'])+' ?cell '+sq(design)+' ?view "config" ?simulator "spectre" ?session s)',
                   'create test failed '+name)
        env = {'controlMode': 'batch', 'analysisOrder': [a['kind'] for a in view['analyses']],
               'modelFiles': [[r['path'], r.get('section', '')] for r in view.get('models', [])]}
        if name in stimuli:
            # ADE reads a stimulus file as a template, where "[" starts a command; a definition file is included as it is
            env['definitionFiles' if '[' in stimulus_text(view) else 'stimulusFile'] = [str(stimuli[name])]
        env.update(view['suite_test'].get('environment') or {})
        b += guard('maeSetEnvOption('+t+' ?options '+pairs(env)+' ?session s)', 'set environment failed '+name)
        for k, v in (view['suite_test'].get('environment') or {}).items():
            b += 'unless(equal(maeGetEnvOption('+t+' ?option '+sq(k)+' ?session s) '+sl(v)+') error('+sq('environment readback mismatch: '+name+'/'+k)+'))\n'
        if view['suite_test'].get('save'):
            # the ADE "save" keep option of this test; without it the environment default (allpub) applies
            b += 'asiSetKeepOptionVal(maeGetTestSession('+t+' ?session s) \'save '+sq(view['suite_test']['save'])+')\n'
        variables = dict(view.get('variables', {}))
        if view.get('mco'):
            from .mco import bias_offsets, biased_expression
            for key, delta in bias_offsets(view).items():
                variables[key] = biased_expression(variables[key], delta)
        for key in codes:
            variables.pop(key, None)
        for key, value in variables.items():
            b += guard('maeSetVar('+sq(key)+' '+sq(value)+' ?typeValue list('+t+') ?session s)', 'set variable failed '+key)
            b += 'unless(equal(maeGetVar('+sq(key)+' ?typeName "test" ?typeValue '+t+' ?session s) '+sq(value)+') error("variable readback mismatch"))\n'
        if variables:
            b += 'maeSetEnableTestVar('+t+' '+sl(list(variables))+' ?enabled t ?session s)\n'
        if view.get('simulator_options'):
            b += guard('maeSetSimOption('+t+' ?options '+pairs(view['simulator_options'])+' ?session s)', 'simulator options failed')
        for a in view['analyses']:
            b += guard('maeSetAnalysis('+t+' '+sq(a['kind'])+' ?enable '+sl(a.get('enabled', True))+' ?options '+pairs(a['parameters'])+' ?session s)',
                       'set analysis failed '+name+'/'+a['kind'])
            for k, v in a['parameters'].items():
                b += 'unless(equal(maeGetAnalysis('+t+' '+sq(a['kind'])+' ?option '+sq(k)+' ?session s) '+sl(v)+') error('+sq('analysis option readback mismatch: '+name+'/'+a['kind']+'/'+k)+'))\n'
        for o in view.get('outputs', []):
            b += guard('maeAddOutput('+sq(o['name'])+' '+t+' ?expr '+sq(o['expression'])+' ?plot '+sl(o.get('plot', True))+' ?save t ?session s)',
                       'add output failed '+o['name'])
        for save in view.get('saves', []):
            b += guard('maeAddOutput('+sq('SAVE_'+save['name'])+' '+t+' ?outputType '+sq(save['kind'])+' ?signalName '+sq(save['name'])+' ?plot nil ?save t ?session s)',
                       'add save failed')
    for key, value in codes.items():
        b += guard('maeSetVar('+sq(key)+' '+sq(value)+' ?session s)', 'set global variable failed')
        b += 'unless(equal(maeGetVar('+sq(key)+' ?session s) '+sq(value)+') error("global variable readback mismatch"))\n'
    b += model_groups.load(spec)
    corners = spec['suite']['corners']
    for corner in corners:
        disabled = [n for n in names if n not in corner['tests']]
        b += guard('maeSetCorner('+sq(corner['name'])+' ?enabled '+sl(corner.get('enabled', True))+' ?disableTests '+sl(disabled)+' ?session s)',
                   'set corner failed '+corner['name'])
        for k, v in corner.get('variables', {}).items():
            b += guard('maeSetVar('+sq(k)+' '+sq(v)+' ?typeName "corner" ?typeValue list('+sq(corner['name'])+') ?session s)',
                       'corner variable failed')
        if corner.get('models'):
            b += guard('tbgenCornerModels(s '+sq(corner['name'])+' '+sl([[r['path'], r.get('section')] for r in corner['models']])+')',
                       'corner model sections failed '+corner['name'])
    b += ('foreach(tbgenCorner maeGetSetup(?typeName "corners" ?session s) tbgenCorner=if(tbgenCorner=="nominal" then "_default" else tbgenCorner) '
          'unless(member(tbgenCorner '+sl([c['name'] for c in corners])+') maeSetSetup(?corners list(tbgenCorner) ?enabled nil ?session s)))\n')
    b += guard('maeSaveSetup(?session s)', 'save setup failed')+'maeCloseSession(?session s)\n'
    b += open_setup(spec, 'r')+'o=outfile('+sq(Path(folder or spec['workspace'])/'setup-readback.txt')+')\n'
    b += 'fprintf(o "TESTS %L\\n" maeGetSetup(?session s))\n'
    b += 'unless(equal(sort(maeGetSetup(?session s) \'alphalessp) sort('+sl(names)+' \'alphalessp)) error("reopened suite tests differ"))\n'
    for name in names:
        view = test_view(spec, name)
        t = sq(name)
        for a in view['analyses']:
            b += 'fprintf(o '+sq(name+' '+a['kind']+' %L\n')+' maeGetAnalysis('+t+' '+sq(a['kind'])+' ?session s))\n'
            for k, v in a['parameters'].items():
                b += 'unless(equal(maeGetAnalysis('+t+' '+sq(a['kind'])+' ?option '+sq(k)+' ?session s) '+sl(v)+') error("reopen analysis mismatch"))\n'
        b += 'fprintf(o '+sq(name+' ENV %L\n')+' maeGetEnvOption('+t+' ?session s))\n'
        if view['suite_test'].get('save'):
            b += ('unless(equal(asiGetKeepOptionVal(maeGetTestSession('+t+' ?session s) \'save) '+sq(view['suite_test']['save'])
                  + ') error('+sq('reopen save option mismatch: '+name)+'))\n')
    b += model_groups.readback(spec)
    b += 'fprintf(o "VARS %L\\nCORNERS %L\\n" maeGetSetup(?typeName "variables" ?session s) maeGetSetup(?typeName "corners" ?session s))\nclose(o) maeCloseSession(?session s)\n'
    return b
