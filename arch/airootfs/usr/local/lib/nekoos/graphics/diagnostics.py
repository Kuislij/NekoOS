"""Read the Rust inventory and compare pacman's dry run against the reviewed snapshot."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
CATALOG = json.loads((HERE / 'catalog.json').read_text(encoding='utf-8'))
BASE = Path('/var/lib/pacman')
FORMAT = '%n|%s|%v|%r|%h|%f|%g'
UNKNOWN = dict(mode='unknown', renderer=None, pci=None)
ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError)


class Blocked(ValueError):
    pass


def require(ok, code):
    if not ok:
        raise Blocked(code)


def command(*args, deadline=6):
    env = dict(os.environ, PATH='/usr/bin', LC_ALL='C')
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=deadline,
                          text=True, encoding='utf-8', env=env).stdout


def inventory(text):
    first, *rows = text.splitlines()
    tag, kernel, firmware, secure, route, loaded, complete = first.split('\t')
    require(tag == 'system' and firmware in ('bios', 'uefi', 'wsl', 'unknown')
            and secure in ('on', 'off', 'na', 'unknown')
            and {complete, route} <= {'true', 'false'}, 'inventory')
    cards, options = [], {}
    for line in rows:
        kind, *fields = line.split('\t')
        if kind == 'card':
            pci, family, branch, name, driver, module, primary = fields
            require(re.fullmatch('[0-9a-f]{4}:[0-9a-f]{4}', pci)
                    and branch in ('virtual', 'unknown', '470', '580', '615', 'amd', 'intel')
                    and primary in ('yes', 'no', 'unknown'), 'inventory')
            cards.append(dict(pci=pci, family=family, branch=branch, model=name,
                              driver=driver, module=module, boot_display=primary))
        else:
            key, names = fields
            require(kind == 'option' and key in ('mesa', 'nouveau', 'nvidia') and key not in options
                    and names and set(names.split()) <= CATALOG['packages'].keys(), 'inventory')
            options[key] = names.split()
    return dict(kernel=kernel, firmware=firmware, secure_boot=secure, default_route=route == 'true',
                nvidia_module=loaded, complete=complete == 'true', cards=cards), options


PORTS = {'panel': 'Встроенный экран', 'hdmi': 'HDMI', 'dp': 'DisplayPort', 'dvi': 'DVI',
         'vga': 'VGA', 'virtual': 'Виртуальный экран', 'other': 'Экран'}


def check_outputs(cards, outputs):
    """Keep the saved data as narrow as the probe. Do not assign identical boards by order."""
    require(type(outputs) is dict and set(outputs) == {'complete', 'ports'}
            and type(outputs['complete']) is bool and type(outputs['ports']) is list
            and len(outputs['ports']) <= 64 and (outputs['complete'] or not outputs['ports']), 'outputs')
    for port in outputs['ports']:
        require(type(port) is dict and set(port) == {'pci', 'driver', 'kind', 'state'}
                and port['kind'] in PORTS and port['state'] in ('active', 'off')
                and re.fullmatch('[a-f0-9]{4}:[a-f0-9]{4}', port['pci'])
                and re.fullmatch('[a-zA-Z0-9_][a-zA-Z0-9_-]{0,47}', port['driver'])
                and [c['driver'] for c in cards if c['pci'] == port['pci']] == [port['driver']], 'outputs')
    return outputs


def read_outputs(cards):
    try:
        raw = command(HERE / 'probe', '--outputs', deadline=3)
        first, *rows = raw.splitlines()
        require(first == 'outputs1\ttrue' and len(rows) <= 64, 'outputs')
        ports = []
        for line in rows:
            tag, pci, driver, kind, state = line.split('\t')
            require(tag == 'port', 'outputs')
            ports.append(dict(pci=pci, driver=driver, kind=kind, state=state))
        return check_outputs(cards, dict(complete=True, ports=ports))
    except ERRORS:
        return dict(complete=False, ports=[])


def output_label(outputs):
    if not outputs['complete']:
        return 'Не удалось определить, к какой карте подключён экран.'
    labels = []
    for port in sorted(outputs['ports'], key=lambda p: p['kind'] != 'panel'):
        if port['state'] != 'active':
            continue
        vendor = {'8086': 'Intel', '1002': 'AMD', '10de': 'NVIDIA'}.get(port['pci'][:4], port['driver'])
        labels.append(f"{PORTS[port['kind']]} → {vendor} {port['pci']}")
    if not labels:
        return 'DRM не показывает активных экранов.'
    return '   ·   '.join(labels[:2]) + (f'   +{len(labels)-2}' if len(labels) > 2 else '')


def render():
    try:
        data = json.loads(command('/usr/bin/python3', '-IB', HERE / 'renderer.py', deadline=7))
        if (set(data) == set(UNKNOWN) and data['mode'] in ('accelerated', 'software', 'unknown')
                and isinstance(data['renderer'], str) and 0 < len(data['renderer']) <= 128
                and data['renderer'].isprintable() and (data['pci'] is None
                or re.fullmatch('[0-9a-f]{4}:[0-9a-f]{4}', data['pci']))):
            return data
    except ERRORS:
        pass
    return UNKNOWN.copy()


def file_hash(path):
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 32 * 1024**2:
        raise Blocked('snapshot')
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def snapshot():
    require(not os.path.lexists(BASE / 'db.lck'), 'busy')
    for repo, expected in CATALOG['repositories'].items():
        require(file_hash(BASE / f'sync/{repo}.db') == expected, 'snapshot')
    require(file_hash(Path('/usr/share/hwdata/pci.ids')) == CATALOG['pci_sha256']
            and file_hash(HERE / 'nvidia.ids') == CATALOG['ids_sha256'], 'snapshot')


def signatures(text):
    flags = {s for s in text.splitlines() if s.startswith('Package')}
    require(flags == {'PackageRequired', 'PackageTrustedOnly'}, 'policy')


def policy(run):
    cli = '/usr/bin/pacman-conf'
    require(run(cli, '-l').splitlines() == ['core', 'extra']
            and run(cli, 'RootDir', 'DBPath', 'GPGDir').splitlines()
            == ['RootDir = /', 'DBPath = /var/lib/pacman/', 'GPGDir = /etc/pacman.d/gnupg/'], 'policy')
    signatures(run(cli, 'SigLevel'))
    for repo in ('core', 'extra'):
        value = run(cli, '-r', repo, 'SigLevel')
        if value.strip():  # An empty repository directive inherits the global policy.
            signatures(value)


def installed(run):
    observed = {}
    for line in run('/usr/bin/pacman', '-Q').splitlines():
        name, version = line.split()
        require(name not in observed, 'package')
        observed[name] = version
    require(all(observed.get(n) == v for n, v in CATALOG['base'].items()), 'base')
    require(not {'nvidia-dkms', 'nvidia-open-dkms', 'nvidia', 'nvidia-580xx-utils'} & observed.keys(), 'external')
    return observed


def closure(targets):
    """Secondary checks for missing or unexpected entries in this snapshot's dry run."""
    names = set(targets)
    if any(n.startswith('linux-firmware-') for n in targets):
        names.add('linux-firmware-whence')
    if any(n.startswith('vulkan-') for n in targets):
        names.update(('vulkan-mesa-implicit-layers', 'xcb-util-keysyms'))
    if 'nvidia-open' in names:
        names.update(('eglexternalplatform', 'egl-wayland', 'egl-wayland2', 'egl-gbm', 'egl-x11', 'nvidia-utils'))
    return names


def preview(text, targets, local):
    reviewed = CATALOG['packages']
    todo = {}
    for line in text.splitlines():
        name, size, version, repo, sha, filename, signature = line.split('|')
        require(name in reviewed and name not in todo and name not in local, 'package')
        p = reviewed[name]
        require((size, version, repo, sha, filename) ==
                (str(p['download']), p['version'], p['repo'], p['sha256'], p['filename']), 'package')
        require(signature and hashlib.sha256(base64.b64decode(signature, validate=True)).hexdigest()
                == p['signature_sha256'] and re.fullmatch('[0-9A-F]{40}', p['signer']), 'signature')
        todo[name] = p
    needed = closure(targets)
    require(set(todo) == needed - local.keys() and
            all(reviewed[n]['version'] == local[n] for n in needed & local.keys()), 'missing')
    return dict(packages=[dict(name=n, version=p['version'], download=p['download'], installed=p['installed'])
                          for n, p in todo.items()], already=sorted(needed & local.keys()),
                download=sum(p['download'] for p in todo.values()),
                installed=sum(p['installed'] for p in todo.values()))


def mixed_nvidia(cards):
    # Like chwd's common-profile check, consider every member of the group.
    # Our pinned snapshot has no fallback that may silently skip a board.
    return len({c['branch'] for c in cards if c['pci'].startswith('10de:')
                and c['branch'] in ('470', '580', '615')}) > 1


def driver_group(system):
    """Public PCI model + branch, retaining multiplicity but never slot or serial.

    The controlled update trial covers only the reviewed Intel and NVIDIA
    families and the isolated virtio control. The general UI can compare more.
    """
    cards = system['cards']
    require(system['complete'] is True and 0 < len(cards) <= 64, 'inventory')
    require(not mixed_nvidia(cards), 'branch-conflict')
    rows = sorted(f"{c['pci']}={c['branch']}" for c in cards)
    if rows == ['1af4:1050=virtual']:
        return rows
    require(all(re.fullmatch(r'8086:(?:9a68|9a60)=intel|10de:[a-f0-9]{4}=615', row) for row in rows),
            'uncovered-card')
    return rows


def capture_group():
    first = driver_group(inventory(command(HERE / 'probe'))[0])
    require(first == driver_group(inventory(command(HERE / 'probe'))[0]), 'changed')
    return ','.join(first)


def checks(system, live):
    reasons = []
    if not system['complete'] or not system['cards']:
        reasons.append('inventory')
    if live:
        reasons.append('live')
    if system['firmware'] == 'wsl':
        reasons.append('wsl')
    branches = {g['branch'] for g in system['cards']}
    if 'virtual' in branches:
        reasons.append('virtual')
    if 'unknown' in branches:
        reasons.append('unknown')
    if mixed_nvidia(system['cards']):
        reasons.append('branch-conflict')
    elif branches & {'470', '580'}:
        reasons.append('legacy')
    if system['kernel'] != CATALOG['module']['kernel']:
        reasons.append('kernel')
    if system['secure_boot'] == 'on':
        reasons.append('secure')
    if system['firmware'] == 'unknown' or system['secure_boot'] == 'unknown':
        reasons.append('firmware')
    if not system['default_route']:
        reasons.append('offline')
    if system['nvidia_module'] not in ('-', CATALOG['module']['driver']):
        reasons.append('external')
    if any(card['driver'] == 'nvidia' for card in system['cards']) and system['nvidia_module'] == '-':
        reasons.append('external')
    return reasons

def compare(system, options, free, live, run=command, verify=snapshot):
    reasons = checks(system, live)
    plans = []
    if not options or {'inventory', 'wsl', 'virtual', 'unknown', 'legacy', 'branch-conflict', 'kernel', 'external'} & set(reasons):
        return reasons, plans
    try:
        verify()
        policy(run)
        local = installed(run)
        require(all(name not in local or local[name] == p['version']
                    for name, p in CATALOG['packages'].items()), 'base')
        for key, targets in options.items():
            restrictions = []
            if key == 'nouveau' and ('nvidia-utils' in local or system['nvidia_module'] != '-'):
                restrictions.append('switch')
            if key == 'nvidia' and ('vulkan-nouveau' in local or
                                    any(card['driver'] == 'nouveau' for card in system['cards'])):
                restrictions.append('switch')
            text = run('/usr/bin/pacman', '-Sp', '--needed', '--print-format', FORMAT, *targets)
            row = preview(text, targets, local)
            if free < row['download'] + row['installed']:
                restrictions.append('space')
            plans.append(dict(key=key, targets=targets, restrictions=restrictions, **row))
        verify()
        require(installed(run) == local, 'busy')
        policy(run)
    except Blocked as error:
        return [*reasons, str(error)], []
    except ERRORS:
        return [*reasons, 'unavailable'], []
    return reasons, plans


def collect():
    raw = command(HERE / 'probe')
    system, options = inventory(raw)
    gl = render()
    match = [c for c in system['cards'] if c['pci'] == gl['pci']]
    gl['matched'] = bool(gl['mode'] == 'accelerated' and len(match) == 1)
    free = shutil.disk_usage('/').free
    live = (Path('/usr/share/nekoos/live-mode').exists()
            or Path('/run/archiso/bootmnt').exists() or Path('/run/archiso/airootfs').exists())
    reasons, plans = compare(system, options, free, live)
    if raw != command(HERE / 'probe'):
        reasons, plans = ['changed'], []
    return dict(schema=1, **system, gl=gl, free=free, live=live, snapshot=CATALOG['snapshot'],
                reasons=reasons, mode='comparison' if plans and not reasons else 'diagnostic',
                physical_nvidia_tested=False, can_install=False, options=plans)


if __name__ == '__main__':
    if sys.argv[1:] == ['--driver-group']:
        try:
            print(capture_group())
        except Blocked as error:
            sys.exit('NEKO_DRIVER_REFUSED ' + str(error))
        except ERRORS:
            sys.exit('NEKO_DRIVER_REFUSED inventory')
    else:
        print(json.dumps(collect(), ensure_ascii=False))
