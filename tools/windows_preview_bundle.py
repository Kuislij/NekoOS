"""Stage an offline Windows component for disposable VM tests.

The public key and controller are provisioned separately from package media.
The one-run signing key never leaves the temporary Linux build directory.
"""
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

import arch_windows_kit as kit
import windows_desktop_build as build
from windows_desktop_build import require, regular, sha, encode

BASE = 'f054eba8079cd696d5453d9a830ef8177f3e42c3371316aaefad50a9d65f3a33'
COMPONENT = 'neko-windows'
VERSION = '0.1.0-1'
ARCH = kit.PACKAGES | kit.DISPLAY_PACKAGES
LIMIT = 8 * 2**20
TRUST = '/usr/local/share/nekoos/windows-preview'
MEDIA = '/var/cache/nekoos/windows-preview'
CONTROL = '/usr/local/lib/nekoos/apps/windows-control'
REVIEW = 'docs/validation/windows-package-2026-12-29.json'
SOURCES = ['tools/windows_preview_bundle.py', 'tools/arch_windows_kit.py',
           REVIEW,
           'compat/windows/desktop/control.rs', 'compat/windows/desktop/panel.py',
           'compat/windows/desktop/org.nekoos.windows.policy', 'arch/airootfs/usr/local/lib/nekoos/apps/catalog.c']


def inventory(db):
    data = {}
    require(build.sha(regular(db)) == kit.EXTRA, 'Different Arch snapshot')
    with tarfile.open(db, mode='r:gz') as archive:
        for directory, (filename, size, digest) in ARCH.items():
            entry = archive.getmember(directory + '/desc')
            require(entry.isfile() and entry.size < 65536, 'Malformed Arch record')
            fields = {}
            for block in archive.extractfile(entry).read().decode().strip().split('\n\n'):
                key, value = block.split('\n', 1)
                require(key not in fields, 'Repeated Arch field')
                fields[key] = value
            name, version = fields['%NAME%'], fields['%VERSION%']
            require((name + '-' + version, fields['%FILENAME%'], int(fields['%CSIZE%']), fields['%SHA256SUM%'])
                    == (directory, filename, size, digest), 'Package does not match signed snapshot')
            signature = base64.b64decode(fields['%PGPSIG%'], validate=True)
            data[name] = dict(version=version, filename=filename, bytes=size, installed=int(fields['%ISIZE%']),
                              sha256=digest, signature=sha(signature), license=fields['%LICENSE%'].splitlines(),
                              upstream=fields['%URL%'], origin='arch-' + kit.SNAPSHOT)
    return data


def text(rows):
    require(len(rows) == 8 and COMPONENT in rows, 'Unexpected component set')
    fields = ('version', 'filename', 'bytes', 'installed', 'sha256', 'signature')
    return ''.join('\t'.join([name, *(str(entry[key]) for key in fields)]) + '\n'
                   for name, entry in sorted(rows.items())).encode('ascii')


def package_info(archive, rootfs, scratch):
    source = scratch / 'verify'
    source.mkdir(mode=0o700)
    details = build.arch(rootfs, archive.parent, source,
                         f'bsdtar -xOf /tmp/input/{build.PKG} .PKGINFO')
    fields = {}
    for line in details.splitlines():
        if line.startswith('#'):
            continue
        key, value = line.split(' = ', 1)
        fields.setdefault(key, []).append(value)
    require(fields['pkgname'] == [COMPONENT] and fields['pkgver'] == [VERSION]
            and fields['arch'] == ['x86_64'] and fields['license'] == ['LicenseRef-NekoOS-Local']
            and len(fields['size']) == 1 and 0 < int(fields['size'][0]) < LIMIT
            and set(fields['depend']) == {'wine=11.18-1', 'ntsync-autoload=1-1', 'xorg-server-xephyr=21.1.24-1',
                                          'bubblewrap', 'xorg-xprop', 'xorg-xauth', 'gtk3', 'jansson', 'libx11',
                                          'pacman', 'python', 'glib2', 'util-linux'}, 'Unexpected package metadata')
    return int(fields['size'][0])


def verify_build(repo, folder):
    report = json.loads(regular(folder / 'build.json'))
    require(report == json.loads(regular(repo / REVIEW))
            and report['schema'] == 1 and report['package'] == build.PKG and report['sources'] == build.SOURCES
            and report['inputs'] == {str(name): sha(regular(repo / name)) for name in build.INPUTS}
            and len(report['builds']) == 2 and report['builds'][0] == report['builds'][1],
            'Need matching builds from reviewed inputs')
    for key in (build.PKG, build.SOURCES):
        data = regular(folder / key)
        require(report['builds'][0][key] == dict(bytes=len(data), sha256=sha(data)),
                'Changed build output')
    return report


def signing(home, media, anchor, rows, archive, installed):
    def gpg(*args):
        return subprocess.check_output(['gpg', '--no-options', '--homedir', home, '--batch', '--no-tty',
                                        '--pinentry-mode', 'loopback', '--passphrase', '', *args],
                                       stdin=subprocess.DEVNULL, timeout=60)

    def sign(path):
        dest = path.with_suffix(path.suffix + '.sig')
        gpg('--local-user', fingerprint, '--detach-sign', '--output', dest, path)
        subprocess.run(['gpgv', '--keyring', public, dest, path], stdin=subprocess.DEVNULL,
                       check=True, timeout=15)

    gpg('--yes', '--quick-generate-key', 'NekoOS disposable component signing key', 'ed25519', 'sign', '2d')
    fingerprint, = [l.split(':')[9] for l in gpg('--with-colons', '--list-keys').decode().splitlines()
                    if l.startswith('fpr:')]
    require(len(fingerprint) == 40 and all(c in '0123456789ABCDEF' for c in fingerprint), 'Unexpected GPG key')
    public = anchor / 'authority.gpg'
    public.write_bytes(gpg('--export', fingerprint))
    require(public.stat().st_size > 0, 'Missing signer')
    sign(archive)
    rows[COMPONENT] = dict(version=VERSION, filename=archive.name, bytes=archive.stat().st_size, installed=installed,
                           sha256=sha(regular(archive)), signature=sha(regular(media / (archive.name + '.sig'))),
                           license=['LicenseRef-NekoOS-Local'], upstream='https://github.com/Kuislij/NekoOS',
                           origin='nekoos-local')
    catalog = anchor / 'release.tsv'
    catalog.write_bytes(text(rows))
    sign(catalog)
    return fingerprint


def stop(home):
    # Limit cleanup to this one private keyring. Never signal the user's agent.
    subprocess.run(['gpgconf', '--homedir', home, '--kill', 'all'],
                   stdin=subprocess.DEVNULL, check=True, timeout=20)


def control(repo, rootfs, stage, anchor, fingerprint):
    env = dict(os.environ, NEKO_PREVIEW_KEY=sha(regular(anchor / 'authority.gpg')),
               NEKO_PREVIEW_RELEASE=sha(regular(anchor / 'release.tsv')), NEKO_PREVIEW_SIGNER=fingerprint)
    subprocess.run(['rustc', '--edition=2024', '-Dwarnings', '-Copt-level=s', '-Cstrip=symbols',
                    '-Cpanic=abort', '--remap-path-prefix', f'{repo}=/source', 'compat/windows/desktop/control.rs',
                    '-o', anchor / 'windows-control'], env=env, cwd=repo, check=True, timeout=120)
    source = stage / 'catalog'
    source.mkdir()
    shutil.copyfile(repo / SOURCES[-1], source / 'catalog.c')
    build.arch(rootfs, source, anchor, r'''
cc -std=c17 -O2 -Wall -Wextra -Wformat=2 -Werror -fPIE -pie -Wl,-z,relro,-z,now \
   -fstack-protector-strong -D_FORTIFY_SOURCE=3 -DNEKO_WINDOWS_PREVIEW \
   -o neko-apps-gtk /tmp/input/catalog.c $(pkg-config --cflags --libs gtk+-3.0 jansson)
''')
    for name in ('panel.py', 'org.nekoos.windows.policy'):
        shutil.copyfile(repo / build.DESKTOP / name, anchor / name)
    # Keep the unprivileged undo path available to a second account even
    # after pacman has removed the handler. Extract only this verified file.
    build.arch(rootfs, stage / 'packages', anchor, f'''
bsdtar -xOf /tmp/input/{build.PKG} {build.FILES['neko-windows-defaults']} > windows-defaults
test -s windows-defaults && chmod 755 windows-defaults
''')


def stage(repo, folder, work):
    require(0 < os.geteuid() and not str(work.resolve()).startswith('/mnt/')
            and work.resolve() == work and not any(work.iterdir()), 'Use a new Linux workspace')
    rootfs = repo / 'build/arch/rootfs'
    require(sha(regular(repo / 'out/arch/images/packages.lock')) == BASE, 'Different desktop package set')
    report = verify_build(repo, folder)
    inputs = {path: sha(regular(repo / path)) for path in SOURCES}
    rows = inventory(rootfs / 'var/lib/pacman/sync/extra.db')
    media, anchor = work / 'packages', work / 'trust'
    for dest in (media, anchor):
        dest.mkdir()
    kit.packages(repo, media, offline=True)
    kit.packages(repo, media, display=True, offline=True)
    installed = package_info(folder / build.PKG, rootfs, work)
    archive = media / build.PKG
    shutil.copyfile(folder / build.PKG, archive)
    require(sha(regular(archive)) == report['builds'][0][build.PKG]['sha256'], 'Changed before signing')
    # Short Linux socket paths, independent of the length of the repository path.
    with tempfile.TemporaryDirectory(prefix='win-signer-', dir='/dev/shm') as name:
        home = Path(name)
        try:
            fingerprint = signing(home, media, anchor, rows, archive, installed)
        finally:
            stop(home)
    control(repo, rootfs, work, anchor, fingerprint)
    require(inputs == {path: sha(regular(repo / path)) for path in SOURCES}, 'Preview sources changed')
    record = dict(schema=1, base=BASE, snapshot=kit.SNAPSHOT, signer=fingerprint, inputs=inputs,
                  sources=report['builds'][0][build.SOURCES]['sha256'], packages=rows,
                  public={name: base64.b64encode(regular(anchor / name)).decode('ascii')
                          for name in ('authority.gpg', 'release.tsv.sig')},
                  trust={file.name: sha(regular(file)) for file in sorted(anchor.iterdir())})
    (work / 'component.json').write_bytes(encode(record))
    return record
