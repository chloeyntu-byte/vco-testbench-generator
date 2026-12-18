"""Private worker dispatch and artifact paths shared by setup and run."""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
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
    try:
        yield str(backup)
    except Exception:
        try:
            if cell.exists():
                check_unlocked(cell)
                cell.rename(folder/'failed-cell')
            backup.rename(cell)
        except Exception as rollback:
            raise RuntimeError('Replacement could not be rolled back. Original TB: ' + str(backup)
                               + '; ' + str(rollback)) from rollback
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
    env=os.environ.copy();env['PYTHONPATH']=str(native.ROOT)+os.pathsep+env.get('PYTHONPATH','');env['PYTHONDONTWRITEBYTECODE']='1'
    _save(folder/'transaction-command.json',{'command':command,'cwd':str(folder)})
    if not wait:
        with (folder/'transaction.log').open('w') as log:
            p=subprocess.Popen(command,cwd=folder,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        return {'schema':'vco-tbgen.run.v1','status':'running','pid':p.pid,'manifest_path':str(folder/'response.json'),'points':[],'issues':[]}
    with (folder/'transaction.log').open('w') as log:
        p=subprocess.run(command,cwd=folder,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT)
    if not (folder/'response.json').exists():raise RuntimeError('transaction failed: '+str(folder)+' rc='+str(p.returncode))
    return json.loads((folder/'response.json').read_text())
