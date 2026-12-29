"""A compatibility decision applies only to the exact tested inputs and disk pair."""
import hashlib
import json
import re

STAGES = ('baseline', 'damaged', 'candidate', 'restored')
VERSIONS = dict(baseline='11.17-1', damaged='11.18-1', candidate='11.18-1', restored='11.17-1')
BLOCKERS = ('permission-denied', 'hardware-unavailable', 'unsupported', 'incomplete')
CASES = ('arguments', 'binary', 'wide', 'create', 'no-clobber', 'original', 'install', 'edit', 'read',
         'play', 'load', 'update', 'reopen')
EDITED = 'NekoOS • Привет, мир! — изменено в NekoPad'
SUFFIX = ' 060'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def identity(value):
    return digest(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode())


def checksum(value):
    return isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value) is not None


def expected(stage, inputs):
    """The host computes the oracle independently from the guest observations."""
    if stage not in STAGES:
        raise ValueError('Unknown compatibility stage')
    editor = inputs['reference']['samples']['x64']
    puzzle = inputs['game_reference']['samples']['x86']
    early = stage in ('baseline', 'damaged')
    wanted = {'uid': 1000, 'network': ['lo'], 'kernel': inputs['kernel'], 'desktop': 'xfce',
              'wine': 'wine ' + VERSIONS[stage], 'wine_binary': 'wine-' + VERSIONS[stage].rsplit('-', 1)[0],
              'ntsync': 'ntsync-autoload 1-1', 'profiles': ['run-x64', 'run-x86'],
              'before_document': editor['document_sha256'] if stage != 'restored' else digest((EDITED + SUFFIX).encode()),
              'before_save': puzzle['portable-second' if stage == 'restored' else 'portable-first']['save_sha256'],
              'open_save': 0, 'registry_preserved': True}
    if stage in ('baseline', 'candidate'):
        wanted.update({'case/' + name: editor['cases'][name] for name in CASES})
    if stage != 'damaged':
        wanted.update({
            'editor_image': inputs['reference']['fixture']['binaries']['x64']['NekoPad2.exe'],
            'puzzle_image': inputs['game_reference']['fixture']['binaries']['x86']['Game.exe'],
            'orbit_save': editor['save_sha256'], 'orbit_open': 0,
            'shortcut': 'neko-return.desktop', 'association': 'text/plain', 'menu_write': True,
            'menu_exit': dict(schema=1, kind='program', win32=0, shell=0),
            'association_exit': dict(schema=1, kind='program', win32=0, shell=0),
            'association_write': True, 'after_document': editor['document_sha256'] if early else digest((EDITED + SUFFIX).encode()),
            'after_save': puzzle['portable-first' if early else 'portable-second']['save_sha256'],
            'verify_save': 0, 'profile_version': 'wine-' + VERSIONS[stage],
        })
    return wanted


def decide(stage, inputs, observations, *, pair=None, blocker=None):
    """A missing step cannot become a pass, even after a fault was expected by the test."""
    if blocker is not None and blocker not in BLOCKERS:
        raise ValueError('Invalid compatibility blocker')
    oracle = expected(stage, inputs)
    rows = []
    for name in sorted(oracle.keys() | observations.keys()):
        wanted, actual = oracle.get(name), observations.get(name)
        # Compare the JSON types too: False is not a successful Win32 exit 0.
        result = ('missing' if name not in observations else 'unexpected' if name not in oracle
                  else 'match' if identity(wanted) == identity(actual) else 'different')
        rows.append(dict(step=name, expected=wanted, actual=actual, result=result))
    bound = isinstance(pair, dict) and set(pair) == {'system', 'data'} and all(checksum(h) for h in pair.values())
    result = (blocker or ('incomplete' if not bound or any(r['result'] in ('missing', 'unexpected') for r in rows)
                          else 'regression' if any(r['result'] == 'different' for r in rows) else 'verified'))
    # The disposable fault branch can never become selectable, even if the
    # injection itself failed and the program happened to work.
    eligible = stage != 'damaged' and result == 'verified'
    return dict(schema=1, stage=stage, inputs_sha256=identity(inputs), pair=pair, result=result, checks=rows,
                eligible=eligible, approval=identity([stage, inputs, pair, rows]) if eligible else None)


def allows(review, inputs, pair, stage):
    """Recompute at selection time. Reports aren't signatures or a distribution trust root."""
    if not isinstance(review, dict) or stage not in STAGES or not isinstance(review.get('checks'), list):
        return False
    try:
        actual = {row['step']: row['actual'] for row in review['checks']}
        again = decide(stage, inputs, actual, pair=pair)
        return again['eligible'] and identity(review) == identity(again)
    except (ValueError, KeyError, TypeError):
        return False
