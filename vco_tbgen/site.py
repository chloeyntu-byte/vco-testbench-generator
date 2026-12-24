"""Site settings: local paths, limits and lock commands, kept in one file outside the shared code.

The file is ``$TBGEN_SITE`` (set but empty: no site file), else ``private/site.json`` of this checkout. Without a file
every setting is neutral: tools come from PATH, no environment script, no lock prefix. See docs/SITE.md.
"""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = 'vco-tbgen.site.v1'
_TEXT = ('python', 'virtuoso', 'environment_script', 'spectre', 'run_root')
_LISTS = ('command_template', 'spectre_command_prefix', 'mco_compat_resistor_cells')
_LIMITS = ('timeout_seconds', 'min_free_bytes')


def site_file():
    """Path of the settings file, or None."""
    named = os.environ.get('TBGEN_SITE')
    if named is not None:
        return Path(named) if named else None
    path = ROOT / 'private' / 'site.json'
    return path if path.is_file() else None


def settings():
    """The checked settings; {} without a file. A named file that is missing or wrong is an error, so that a lock
    command cannot disappear silently."""
    path = site_file()
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError('TB Generator site file %s: %s' % (path, exc)) from exc

    def need(ok, message):
        if not ok:
            raise ValueError('TB Generator site file %s: %s' % (path, message))
    need(isinstance(data, dict) and data.get('schema') == SCHEMA, 'schema must be ' + SCHEMA)
    data = {k: v for k, v in data.items() if k != 'schema' and not k.startswith('_')}
    unknown = sorted(set(data) - set(_TEXT + _LISTS + _LIMITS + ('environment_defaults',)))
    need(not unknown, 'unknown settings ' + ', '.join(unknown))
    for key, value in data.items():
        if key in _TEXT:
            need(isinstance(value, str) and value, key + ' must be a non-empty string')
        elif key in _LISTS:
            need(isinstance(value, list) and all(isinstance(v, str) and v for v in value), key + ' must be a list of strings')
        elif key in _LIMITS:
            need(type(value) is int and value > 0, key + ' must be a positive integer')
        else:
            need(isinstance(value, dict) and all(isinstance(v, str) for v in value.values()), key + ' must map names to strings')
    return data


def run_root():
    """Folder of library and cell reads that name no workspace."""
    return Path(os.environ.get('TBGEN_RUN_ROOT') or settings().get('run_root') or Path.home() / '.cache' / 'vco-tbgen')


def child_environment(env=None):
    """Environment of the started processes: ``environment_defaults`` fill variables the caller left unset or empty
    ("{pid}" is this process), for example the holder name a lock command needs."""
    env = dict(os.environ if env is None else env)
    for key, value in settings().get('environment_defaults', {}).items():
        if not env.get(key):
            env[key] = value.replace('{pid}', str(os.getpid()))
    return env
