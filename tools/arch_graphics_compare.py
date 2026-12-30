"""Run the actual NekoOS graphics command offline using public PCI vendor/device pairs.

Only the PCI product pairs are inputs. Driver, firmware state, network and
renderer are deliberately unavailable. Do not equate this with a Linux boot.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_graphics_audit as audit

ROOT = audit.ROOT
PAIR = re.compile('[0-9a-f]{4}:[0-9a-f]{4}')
require = audit.require


def checked(pairs):
    require(1 <= len(pairs) <= 16 and all(type(p) is str and PAIR.fullmatch(p) for p in pairs),
            'Use lowercase PCI vendor and product codes only')
    return sorted(pairs)


def fixture(folder, pairs, kernel):
    for index, pair in enumerate(checked(pairs)):
        card = folder / f'sys/bus/pci/devices/{index}'
        card.mkdir(parents=True)
        for key, value in zip(('class', 'vendor', 'device'), ('030000', *pair.split(':'))):
            (card / key).write_text('0x' + value + '\n', encoding='ascii')
    # No EFI variables, network routes, driver links, /dev/dri or actual host /proc.
    (folder / 'sys/firmware/efi').mkdir(parents=True)
    (folder / 'proc/sys/kernel').mkdir(parents=True)
    (folder / 'proc/sys/kernel/osrelease').write_text(kernel + '\n', encoding='ascii')


def sandbox(root, folder):
    """Both the driver tab and the preflight see only the synthetic devices."""
    return ['bwrap', '--unshare-all', '--die-with-parent', '--new-session', '--cap-drop', 'ALL',
            '--ro-bind', root, '/', '--ro-bind', folder / 'sys', '/sys', '--ro-bind', folder / 'proc', '/proc',
            '--dev', '/dev', '--tmpfs', '/tmp', '--tmpfs', '/run', '--chdir', '/', '--clearenv',
            '--setenv', 'PATH', '/usr/bin', '--setenv', 'LC_ALL', 'C', '--']


def observe(root, folder):
    cmd = sandbox(root, folder) + ['/usr/local/bin/neko-graphics', '--json']
    return json.loads(subprocess.run(cmd, check=True, capture_output=True, timeout=60,
                                     stdin=subprocess.DEVNULL).stdout)


def summary(row, pairs, catalog):
    require(row['schema'] == 1 and row['mode'] == 'diagnostic' and row['can_install'] is False
            and row['physical_nvidia_tested'] is False and row['live'] is False
            and row['default_route'] is False and row['secure_boot'] == 'unknown'
            and row['gl'] == dict(mode='unknown', renderer=None, pci=None, matched=False)
            and row['kernel'] == catalog['module']['kernel'] and row['snapshot'] == catalog['snapshot']
            and row['nvidia_module'] == '-' and row['complete'] is True, 'Unexpected hardware or session')
    cards = row['cards']
    require(sorted(c['pci'] for c in cards) == checked(pairs)
            and all(c['module'] == c['driver'] == '-' and c['boot_display'] == 'unknown' for c in cards),
            'Unexpected PCI device or active Linux driver')
    expected = {'firmware', 'offline'}
    branches = {c['branch'] for c in cards}
    if len(branches & {'470', '580', '615'}) > 1:
        expected.add('branch-conflict')
    elif branches & {'470', '580'}:
        expected.add('legacy')
    expected.update(branches & {'virtual', 'unknown'})
    require(set(row['reasons']) == expected, 'Check the base system or package metadata')
    valid = set() if len(expected) > 2 else {'nvidia', 'nouveau'} if '615' in branches else {'mesa'}
    require(len(row['options']) == len(valid) and {p['key'] for p in row['options']} == valid,
            'Unexpected set of package choices')
    return dict(schema=1, scope='pci-id-replay', snapshot=row['snapshot'], template_kernel=row['kernel'],
                physical_linux_tested=False, can_install=False, gl='unknown',
                cards=[{k: c[k] for k in ('pci', 'model', 'family', 'branch')} for c in cards],
                reasons=row['reasons'],
                plans=[dict(key=p['key'], targets=p['targets'], count=len(p['packages']),
                            download=p['download'], installed=p['installed'], restrictions=p['restrictions'])
                       for p in row['options']])


def compare(root, pairs):
    pairs = checked(pairs)
    require(sys.platform == 'linux' and os.geteuid() and root.is_dir() and root.resolve() == root
            and root != Path('/') and not str(root).startswith('/mnt/'), 'Use the local Linux template as a user')
    lib = root / 'usr/local/lib/nekoos/graphics'
    files = ('catalog.json', 'nvidia.ids', 'renderer.py', 'diagnostics.py', 'frames.py', 'video.py', 'window.py')
    require(all((lib / f).read_bytes() == (audit.OUT / f).read_bytes() for f in files)
            and (lib / 'probe').read_bytes() == (root.parent / 'graphics-probe').read_bytes(),
            'Rebuild the template with the current graphics command')
    catalog = json.loads((audit.OUT / 'catalog.json').read_bytes())
    require(audit.digest((root / 'usr/share/hwdata/pci.ids').read_bytes()) == catalog['pci_sha256']
            and audit.digest((lib / 'nvidia.ids').read_bytes()) == catalog['ids_sha256']
            and [d.name for d in (root / 'usr/lib/modules').iterdir()] == [catalog['module']['kernel']],
            'Unexpected hardware catalogue or kernel')
    require(audit.pins(root)[1] == catalog['repositories'], 'Unexpected package database')
    with tempfile.TemporaryDirectory(prefix='neko-pci-', dir='/dev/shm') as tmp:
        folder = Path(tmp)
        fixture(folder, pairs, catalog['module']['kernel'])
        result = summary(observe(root, folder), pairs, catalog)
        require(summary(observe(root, folder), pairs, catalog) == result, 'Results changed between reads')
    require(audit.pins(root)[1] == catalog['repositories'], 'Package database changed')
    return dict(result, reads=2, probe_sha256=audit.digest((lib / 'probe').read_bytes()))


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--root', type=Path, default=ROOT / 'build/arch/rootfs')
    parser.add_argument('--pci', nargs='+', required=True, metavar='vvvv:dddd')
    args = parser.parse_args()
    print(json.dumps(compare(args.root.absolute(), args.pci), sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except (OSError, KeyError, TypeError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        raise SystemExit('PCI comparison failed: ' + str(error))
