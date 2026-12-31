"""Model groups of a Maestro setup, read from a setup database file (``.sdb``) and loaded into a new testbench.

The file is what Maestro itself saves: a ``maestro.sdb``, or the corners saved from the Corners Setup form. Its
``<modelgroups>`` (named lists of model files and sections) and its corners are merged into the new setup by the native
loader. Nothing here depends on the names of the groups."""
from pathlib import Path
import xml.etree.ElementTree as ET

from .native import guard, sl, sq

FOLDER = Path(__file__).resolve().parents[1]
DEFAULT = 'VCO_TB_gen_model_group.sdb'


def files(folder=FOLDER):
    """Setup files beside the program, the default first."""
    names = sorted((p.name for p in Path(folder).glob('*.sdb') if p.is_file()), key=str.lower)
    return sorted(names, key=lambda name: name != DEFAULT)


def resolve(text, folder=FOLDER):
    """The path a designer means: a bare name is a file in the program folder. None for an empty entry."""
    text = str(text or '').strip()
    if not text:
        return None
    path = Path(text).expanduser()
    return path if path.is_absolute() else Path(folder) / path


def read(path):
    """{'groups': [names], 'corners': [names]} of a setup file; ValueError in plain words when it cannot serve."""
    path = Path(path)
    if not path.is_file():
        raise ValueError('Model group file not found: ' + str(path))
    try:
        root = ET.parse(str(path)).getroot()
    except (ET.ParseError, OSError) as error:
        raise ValueError('Model group file cannot be read: %s (%s)' % (path, error))
    active = root.find('active')
    if root.tag != 'setupdb' or active is None:
        raise ValueError('Not a Maestro setup file (.sdb): ' + str(path))

    def names(row):
        return [(item.text or '').strip() for item in active.findall(row)]
    groups = names('modelgroups/modelgroup')
    if not groups:
        raise ValueError('No model group in ' + str(path))
    return {'groups': groups, 'corners': [n for n in names('corners/corner') if n != '_default']}


def load(spec):
    """SKILL that merges the file into the open setup ``s`` and checks that every group arrived."""
    if not spec.get('model_group_file'):
        return ''
    path = sq(spec['model_group_file'])
    return (guard("if(isCallable('maeLoadCorners) then maeLoadCorners(" + path + ' ?operation "merge" ?session s) '
                  'else axlLoadCorners(axlGetMainSetupDB(s) ' + path + '))', 'load model groups failed')
            + 'foreach(tbgenGroup ' + sl(read(spec['model_group_file'])['groups'])
            + ' unless(member(tbgenGroup cadr(axlGetModelGroups(axlGetMainSetupDB(s)))) '
              'error("Model group %s was not loaded" tbgenGroup)))\n')


def readback(spec):
    """SKILL line of the reopened setup for the receipt."""
    return ('fprintf(o "MODEL_GROUPS %L\\n" cadr(axlGetModelGroups(axlGetMainSetupDB(s))))\n'
            if spec.get('model_group_file') else '')
