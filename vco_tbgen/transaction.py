"""Private worker dispatch and artifact paths shared by setup and run."""
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET
from . import native

def _save(path,value):Path(path).write_text(json.dumps(value,indent=2,ensure_ascii=False,allow_nan=False)+'\n')

def _target(spec):
    work=Path(spec['workspace']).resolve();lib=Path(spec['library_path']).resolve();m=spec['maestro']
    if work_library_request(spec):
        if spec['mode'] != 'create_new' or m['lib'] != spec['dut']['lib'] or m['cell'] == spec['dut']['cell']:
            raise ValueError('Selected TB must be a distinct cell in the DUT work library')
        if not lib.is_dir():
            raise ValueError('Work library directory does not exist')
    else:
        if not lib.is_relative_to(work):raise ValueError('library_path must be inside the owned workspace')
        if lib.name!=m['lib']:raise ValueError('private library directory must match library name')
    target=lib/m['cell']/m['view']
    if target.parent.is_symlink() or not target.resolve().is_relative_to(lib):raise ValueError('setup symlink escapes owned library')
    return target


def check_unlocked(setup):
    """Never remove locks. Native axlIsSessionReadOnly is the second, race-safe gate."""
    setup=Path(setup)
    locks=[str(p) for p in setup.rglob('*') if p.name.endswith(('.cdslck','.oa-lock')) or '.cdslck.' in p.name or p.name.startswith('.oa-lock')]
    if locks:raise RuntimeError('SETUP_OPEN_OR_LOCKED: close the GUI setup or use an in-GUI plugin: '+', '.join(locks))
    return {'filesystem_locks':locks,'native_gate':'axlIsSessionReadOnly'}


def work_library_request(spec):
    return spec.get('source', {}).get('kind') == 'vco.tb-request.v1'


def cell_revision(cell):
    """Bind interactive consent to the existing cell inventory and file revisions."""
    if not os.path.lexists(cell):
        return None
    if cell.is_symlink() or not cell.is_dir():
        raise ValueError('Target cell path is not a regular directory: ' + str(cell))
    check_unlocked(cell)
    entries = []
    for path in [cell, *sorted(cell.rglob('*'))]:
        info = path.lstat()
        entries.append((str(path.relative_to(cell)), info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns))
    return hashlib.sha256(json.dumps(entries).encode()).hexdigest()


@contextlib.contextmanager
def work_library_lock(spec):
    if not work_library_request(spec):
        yield
        return
    _target(spec)
    # Lock the existing library directory inode without creating an OA-side file.
    fd = os.open(spec['library_path'], os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def history_results(setup, lib, cell):
    """Simulation result folders of the saved Maestro histories of one TB cell.

    IC618 records each history's absolute psfdir <project>/<lib>/<cell>/maestro/results/maestro/<name>.
    A replaced cell starts again at Interactive.0, which would overwrite those folders.
    """
    sdb = Path(setup) / 'maestro.sdb'
    if not sdb.is_file():
        return []
    try:
        root = ET.parse(sdb).getroot()
    except ET.ParseError:
        return []
    found = []
    for text in root.iter('psfdir'):
        run = Path((text.text or '').strip())
        results = run.parent
        if (run.is_absolute() and len(results.parts) > 5 and results.name == 'maestro' and results.parent.name == 'results'
                and results.parents[1].name == 'maestro' and results.parents[2].name == cell
                and results.parents[3].name == lib and results.is_dir() and not results.is_symlink()
                and results not in found):
            found.append(results)
    return found


def move_history(setup, lib, cell, folder, moves=None):
    """Rename the old result folders so the new setup cannot overwrite them; journal every move.

    Every results root is checked for locks before the first rename. ``moves`` is filled in place,
    one entry per completed rename, so a caller can restore exactly the moved folders after a failure.
    """
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    moves = [] if moves is None else moves
    found = history_results(setup, lib, cell)
    for results in found:
        check_unlocked(results)
    journal = Path(folder) / 'history-backups.json'
    for results in found:
        check_unlocked(results)  # a lock taken after the first check still stops the move
        target = results.with_name('maestro-replaced-' + stamp)
        index = 1
        while os.path.lexists(target):
            index += 1
            target = results.with_name('maestro-replaced-%s-%d' % (stamp, index))
        results.rename(target)
        moves.append({'from': str(results), 'to': str(target)})
        _save(journal, moves)
    return moves


def restore_history(moves):
    """Move every renamed results folder back; report all folders that could not be restored."""
    failed = []
    for move in reversed(moves):
        try:
            if not os.path.lexists(move['from']):
                Path(move['to']).rename(move['from'])
        except OSError as error:
            failed.append(move['to'] + ' -> ' + move['from'] + ': ' + str(error))
    if failed:
        raise RuntimeError('Maestro history not restored: ' + '; '.join(failed))


@contextlib.contextmanager
def replace_cell(spec, extra, folder):
    revision = extra.get('replace_revision')
    if revision is None:
        yield None
        return
    cell = _target(spec).parent
    if cell_revision(cell) != revision:
        raise FileExistsError('The existing TB changed before generation. Review it and confirm again.')
    lib = spec['maestro']['lib']
    sq = native.sq
    # Check the authoritative OA mapping before renaming anything on disk.
    body = native.guard('ddGetObj('+sq(lib)+' '+sq(cell.name)+')', 'Existing TB cell is unavailable')
    body += native.guard('equal(ddGetObj('+sq(lib)+')~>readPath '+sq(cell.parent)+')',
                         'Work library path disagrees with cds.lib')
    native.execute(body, folder/'verify-existing', spec['cds_lib'], lib,
                   runtime=spec.get('runtime'), locked=True)
    if cell_revision(cell) != revision:
        raise FileExistsError('The existing TB changed during preflight')
    backup = folder/'original-cell'
    cell.rename(backup)
    moves = []
    try:
        move_history(backup/spec['maestro']['view'], lib, cell.name, folder, moves)
        yield str(backup)
    except BaseException:
        errors = []
        try:
            restore_history(moves)
        except Exception as error:
            errors.append(str(error))
        try:
            if cell.exists():
                check_unlocked(cell)
                cell.rename(folder/'failed-cell')
            backup.rename(cell)
        except Exception as error:
            errors.append('Original TB: ' + str(backup) + '; ' + str(error))
        if errors:
            raise RuntimeError('Replacement could not be rolled back. ' + ' | '.join(errors))
        raise


def _locked(action,spec,extra=None,wait=True):
    work=Path(spec['workspace']).resolve();work.mkdir(parents=True,exist_ok=True)
    folder=native.new_folder(work,action)
    _save(folder/'request.json',{'action':action,'spec':spec,'extra':extra or {},'folder':str(folder)})
    command = [sys.executable, '-B', '-m', 'vco_tbgen.worker', str(folder/'request.json')]
    prefix = spec.get('source', {}).get('lock_command') if work_library_request(spec) else None
    if prefix:
        if not isinstance(prefix, list) or not all(isinstance(arg, str) and arg for arg in prefix):
            raise ValueError('Lock command must be a list of arguments')
        command = prefix + command
    else:
        command = native.wrap_command(command, spec['maestro']['lib'])
    env=native.lock_environment();env['PYTHONPATH']=str(native.ROOT)+os.pathsep+env.get('PYTHONPATH','');env['PYTHONDONTWRITEBYTECODE']='1'
    _save(folder/'transaction-command.json',{'command':command,'cwd':str(native.ROOT)})
    if not wait:
        with (folder/'transaction.log').open('w') as log:
            p=subprocess.Popen(command,cwd=native.ROOT,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        return {'schema':'vco-tbgen.run.v1','status':'running','pid':p.pid,'manifest_path':str(folder/'response.json'),'points':[],'issues':[]}
    with (folder/'transaction.log').open('w') as log:
        p=subprocess.run(command,cwd=native.ROOT,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT)
    if not (folder/'response.json').exists():raise RuntimeError('transaction failed: '+str(folder)+' rc='+str(p.returncode))
    return json.loads((folder/'response.json').read_text())
