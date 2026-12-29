"""Reproduce the read-only graphics catalogue from one pinned Arch template.

Use the template's own pacman, keyring and tools inside a read-only namespace.
Nothing from a downloaded package is executed. No automatic refresh or install.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_snapshot as snapshot

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'arch/airootfs/usr/local/lib/nekoos/graphics'
BASE = 'linux hwdata libglvnd libdrm vulkan-icd-loader mesa archlinux-keyring'.split()
TARGETS = ('linux-firmware-intel vulkan-intel linux-firmware-amdgpu vulkan-radeon '
           'linux-firmware-nvidia vulkan-nouveau nvidia-open nvidia-utils nvidia-prime').split()
EXPECTED = set(TARGETS) | set(('linux-firmware-whence vulkan-mesa-implicit-layers xcb-util-keysyms '
                              'eglexternalplatform egl-wayland egl-wayland2 egl-gbm egl-x11').split())
VERSION = '615.71.09'
KERNEL = '7.2.7-arch1-1'
FORMAT = '%n|%s|%v|%r|%h|%f|%g'
require = snapshot.require


def digest(data):
    return hashlib.sha256(data).hexdigest()


def pins(root):
    source = (ROOT / 'arch/sources.sh').read_text(encoding='ascii')
    values = dict(re.findall(r'^ARCH_([A-Z0-9_]+)=(\S+)$', source, re.M))
    require(values['REPOSITORY_SNAPSHOT'] == '2026/09/29', 'Review the graphics mapping for the new release')
    result = {}
    for repo in ('core', 'extra'):
        path = root / f'var/lib/pacman/sync/{repo}.db'
        require(path.resolve() == path, 'Unsafe repository file')
        result[repo] = values[repo.upper() + '_SHA256']
        snapshot.verify_file(path, result[repo], 32 * 1024**2)
    return values, result


def sandbox(root, packages, *args, timeout=90):
    # No /home, host environment, X display, host network, or writes to the template.
    return subprocess.run([
        'bwrap', '--unshare-all', '--die-with-parent', '--new-session', '--cap-drop', 'ALL',
        '--ro-bind', root, '/', '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp', '--tmpfs', '/run',
        '--ro-bind', packages, '/run/archives', '--chdir', '/run/archives', '--clearenv',
        '--setenv', 'PATH', '/usr/bin', '--setenv', 'LC_ALL', 'C', '--', *args],
        stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=timeout).stdout


def package_index(text):
    rows = {}
    for line in text.splitlines():
        name, size, version, repo, sha, filename, signature = line.split('|')
        require(name in EXPECTED and name not in rows and repo in ('core', 'extra')
                and snapshot.SHA.fullmatch(sha) and 0 < int(size) < 512 * 1024**2
                and snapshot.FILE.fullmatch(filename) and filename.startswith(name + '-')
                and filename.endswith('.pkg.tar.zst'), 'Unexpected package or metadata')
        raw = base64.b64decode(signature, validate=True)
        require(64 <= len(raw) <= 8192, 'Missing package signature')
        rows[name] = (dict(version=version, repo=repo, sha256=sha, download=int(size),
                           filename=filename, signature_sha256=digest(raw)), raw)
    require(set(rows) == EXPECTED, 'Unexpected package dependency closure')
    return rows


def trusted_signer(status):
    tokens = [s.split() for s in status.splitlines() if s.startswith('[GNUPG:] ')]
    valid = [s for s in tokens if s[1] == 'VALIDSIG']
    require(len(valid) == 1 and len(valid[0]) >= 12 and re.fullmatch('[0-9A-F]{40}', valid[0][2])
            and sum(s[1] == 'GOODSIG' for s in tokens) == 1
            and [s[1] for s in tokens if s[1].startswith('TRUST_')] == ['TRUST_FULLY']
            and not any(s[1] in {'BADSIG', 'ERRSIG', 'NO_PUBKEY', 'REVKEYSIG', 'EXPKEYSIG', 'EXPSIG',
                                 'KEYREVOKED', 'KEYEXPIRED', 'SIGEXPIRED', 'FAILURE'} for s in tokens),
            'Missing or untrusted signature')
    return valid[0][2]


def inspect(root, folder, name, entry, signature):
    package = folder / name
    snapshot.verify_file(package, entry['sha256'], entry['download'])
    require(package.stat().st_size == entry['download'], 'Truncated archive')
    with (folder / (name + '.sig')).open('xb') as f:
        f.write(signature)
    status = sandbox(root, folder, '/usr/bin/bash', '-ec', """
mkdir -m 700 /tmp/keys
exec gpg --no-options --batch --no-tty --no-autostart --no-auto-key-retrieve --no-default-keyring \\
    --keyring /etc/pacman.d/gnupg/pubring.gpg --homedir /tmp/keys \\
    --trustdb-name /etc/pacman.d/gnupg/trustdb.gpg --no-auto-check-trustdb --lock-never \\
    --status-fd 1 --verify "$1.sig" "$1"
""", '--', name)
    entry['signer'] = trusted_signer(status.decode('utf-8', 'replace'))
    info = sandbox(root, folder, 'bsdtar', '-xOf', name, '.PKGINFO').decode().splitlines()
    fields = dict(line.split(' = ', 1) for line in info if ' = ' in line)
    require(fields['pkgname'] == name and fields['pkgver'] == entry['version']
            and fields['arch'] in ('any', 'x86_64') and int(fields['size']) > 0, 'Archive metadata mismatch')
    entry['installed'] = int(fields['size'])
    if name == 'nvidia-open':
        require('depend = nvidia-utils=' + VERSION in info and 'depend = linux' in info,
                'Module/userspace dependency mismatch')
    return set(sandbox(root, folder, 'bsdtar', '-tf', name).decode().splitlines())


def nvidia_ids(html, pci):
    """Only numeric support facts and family codes. Keep OEM-only matches narrow."""
    section = re.split(r'\n[0-9a-f]{4}  ', pci.split('\n10de  ', 1)[1])[0]
    names = dict(re.findall(r'^\t([0-9a-f]{4})  (\S+)', section, re.M))
    result = {}
    for branch, families, chapter in [
            ('615', {'TU', 'GA', 'AD', 'GB'}, html.split('Below are the legacy', 1)[0]),
            ('580', {'GM', 'GP', 'GV'}, html.split('name="legacy_580.xx"', 1)[1].split('</table>', 1)[0]),
            ('470', {'GK'}, html.split('name="legacy_470.xx"', 1)[1].split('</table>', 1)[0])]:
        devices = {}
        for device, oem in re.findall(r'<tr id="devid([0-9A-F]{4})((?:_[0-9A-F]{4}){0,2})">', chapter):
            device = device.lower()
            if names.get(device, '')[:2] in families:
                devices.setdefault(device, set()).add(oem.lower().replace('_', ''))
        require(len(devices) >= 100, 'Incomplete device table')
        for device, oems in devices.items():
            require(device not in result and all(len(oem) in (0, 8) for oem in oems),
                    'Ambiguous device table')
            # Only a plain device row grants support to all its subsystem IDs.
            qualifier = '*' if '' in oems else ','.join(sorted(oems))
            result[device] = f'{device} {names[device][:2]} {branch} {qualifier}'
    return ''.join(result[k] + '\n' for k in sorted(result))


def driver_files(root, work, contents):
    module = f'usr/lib/modules/{KERNEL}/extramodules/nvidia'
    require(all(module + part + '.ko.zst' in contents['nvidia-open'] for part in ('', '-drm', '-modeset', '-uvm')),
            'Missing modules for current kernel')
    data = sandbox(root, work, '/usr/bin/bash', '-ec', """
bsdtar -xOf nvidia-open "$1" > /tmp/nvidia.ko.zst
modinfo /tmp/nvidia.ko.zst
""", '--', module + '.ko.zst').decode()
    attrs = dict(re.findall(r'^(\S+?):\s+(\S+)', data, re.M))
    files = sorted(re.findall(r'^firmware:\s+(\S+)', data, re.M))
    utils = contents['nvidia-utils']
    require(attrs.get('version') == VERSION and attrs.get('vermagic') == KERNEL
            and len(files) == 4 and all('usr/lib/firmware/' + f in utils for f in files)
            and 'usr/lib/libGLX_nvidia.so.' + VERSION in utils
            and 'usr/share/vulkan/icd.d/nvidia_icd.json' in utils
            and 'usr/bin/prime-run' in contents['nvidia-prime'], 'Unmatched firmware, GLX or Vulkan')
    for api, fw, directory in [('intel', 'intel', 'i915'), ('radeon', 'amdgpu', 'amdgpu'),
                                ('nouveau', 'nvidia', 'nvidia')]:
        require({'usr/lib/libvulkan_' + api + '.so', 'usr/share/vulkan/icd.d/' + api + '_icd.json'}
                <= contents['vulkan-' + api]
                and 'usr/lib/firmware/' + directory + '/' in contents['linux-firmware-' + fw],
                'Missing firmware or Vulkan implementation')
    return dict(driver=VERSION, kernel=KERNEL, firmware=files)


def review(root, work, cache):
    config, repos = pins(root)
    base = dict(line.split() for line in sandbox(root, work, 'pacman', '-Q', *BASE).decode().splitlines())
    require(set(base) == set(BASE) and base['linux'] == '7.2.7.arch1-1'
            and base['hwdata'] == '0.411-1', 'Unreviewed kernel or PCI IDs')
    entries = package_index(sandbox(root, work, 'pacman', '-Sp', '--needed', '--print-format',
                                    FORMAT, *TARGETS).decode())
    packages, contents = {}, {}
    stamp = config['REPOSITORY_SNAPSHOT']
    mirrors = [config['PRIMARY'], config['SECONDARY']]
    for name in sorted(entries):
        entry, signature = entries[name]
        if cache:
            path = cache / name
            snapshot.verify_file(path, entry['sha256'], entry['download'])
            # Copy into the private audit directory before checking again.
            shutil.copyfile(path, work / name, follow_symlinks=False)
        else:
            urls = snapshot.package_routes(mirrors, stamp, entry['repo'], name, entry['filename'])
            snapshot.fetch(work / name, urls, entry['sha256'], entry['download'])
        contents[name] = inspect(root, work, name, entry, signature)
        packages[name] = entry
    driver = driver_files(root, work, contents)
    html = sandbox(root, work, 'bsdtar', '-xOf', 'nvidia-utils', 'usr/share/doc/nvidia/html/supportedchips.html')
    pci = (root / 'usr/share/hwdata/pci.ids').read_bytes()
    ids = nvidia_ids(html.decode(), pci.decode())
    require(pins(root) == (config, repos), 'Template changed during verification')
    output = dict(schema=1, snapshot=stamp, repositories=repos, base=base, packages=packages, module=driver,
                  pci_sha256=digest(pci), support_sha256=digest(html), ids_sha256=digest(ids.encode()))
    return {'catalog.json': json.dumps(output, indent=2, ensure_ascii=False, sort_keys=True) + '\n',
            'nvidia.ids': ids}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--root', type=Path, default=ROOT / 'build/arch/rootfs')
    parser.add_argument('--export', type=Path, help='Create a new directory for manual comparison')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--packages', type=Path, help='Read previously fetched archives named by package')
    mode.add_argument('--download', action='store_true', help='Fetch and discard the pinned archives')
    args = parser.parse_args()
    require(os.geteuid() and sys.platform == 'linux', 'Run as an ordinary Linux user')
    for path in (args.root, args.packages):
        if path:
            require(path.is_dir() and path.absolute() == path.resolve() and path.resolve() != Path('/')
                    and not str(path.resolve()).startswith('/mnt/'), 'Use a local Linux directory')
    with tempfile.TemporaryDirectory(prefix='graphics-audit-') as name:
        work = Path(name).resolve()
        require(not str(work).startswith('/mnt/'), 'Linux scratch space is required')
        generated = review(args.root.absolute(), work, args.packages)
    if args.export:
        target = args.export.absolute()
        require(target.resolve() == target and not str(target).startswith('/mnt/'), 'Unsafe output directory')
        target.mkdir(mode=0o700)
        for key, text in generated.items():
            (target / key).write_bytes(text.encode())
    else:
        for key, text in generated.items():
            require((OUT / key).read_bytes() == text.encode(), f'Unexpected changes in {key}')
    print(f'NEKO_GRAPHICS_REVIEWED packages={len(EXPECTED)} ids={len(generated["nvidia.ids"].splitlines())}')


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, KeyError, ValueError, subprocess.SubprocessError) as error:
        raise SystemExit('Graphics audit failed: ' + str(error))
