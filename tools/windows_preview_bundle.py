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

BASE = 'f534ab0320643eb1310e8745f5be0d6ef570c80032705152d0860c4e086a24b4'
COMPONENT = 'neko-windows'
# The default preview and upgrade pair stay pinned. Another reviewed pair
# is only staged by explicit version on an isolated test copy.
VERSION = '0.1.0-2'
PREVIOUS = '0.1.0-1'
PORTABLE = '0.1.0-3'
DOCUMENTS = '0.1.0-4'
GLX = '0.1.0-5'
CANDIDATE = '0.1.0-6'
UPGRADE_FROM = {VERSION: PREVIOUS, CANDIDATE: GLX}
ARCH = kit.PACKAGES | kit.DISPLAY_PACKAGES
LIMIT = 8 * 2**20
TRUST = '/usr/local/share/nekoos/windows-preview'
MEDIA = '/var/cache/nekoos/windows-preview'
CONTROL = '/usr/local/lib/nekoos/apps/windows-control'
REVIEW = 'docs/validation/windows-package-2-2026-12-29.json'
OLD_REVIEW = 'docs/validation/windows-package-2026-12-29.json'
OLD_REVIEW_SHA = '0fbcd3d6ba2e1c1850fcce5a806d3762affd65a6c6675b28774419b638bcec47'
REVIEW_SHA = 'a6eaa51082ed0e59e520df1c3a8d4195a22bb51de8c492f69b560b36b9d2cd7c'
PORTABLE_REVIEW = 'docs/validation/windows-package-3-2026-12-31.json'
CANDIDATE_REVIEW = 'docs/validation/windows-package-6-2026-12-31.json'
GLX_REVIEW = 'docs/validation/windows-package-5-2026-12-31.json'
DOCUMENTS_REVIEW = 'docs/validation/windows-package-4-2026-12-31.json'
REVIEWS = {PREVIOUS: (OLD_REVIEW, OLD_REVIEW_SHA), VERSION: (REVIEW, REVIEW_SHA),
           CANDIDATE: (CANDIDATE_REVIEW, '0323f639ed11d18648cd8eefa2fc63638dc7d836150b5e50dd83c81c11624fdf'),
           GLX: (GLX_REVIEW, '152f4e4e9dd9707af62abf27090cbcd30c68503ace4d0db18d9e304785b62261'),
           DOCUMENTS: (DOCUMENTS_REVIEW, '4102de5a02f2ba0f0dcddd5d8133805dc839122218435e6a62c435873a758def'),
           PORTABLE: (PORTABLE_REVIEW, '2ed278ec2d7a1e600d7967f12c693d3b4c0cb7c59f4dccb62bf9e6c2a3402029')}
SOURCES = ['tools/windows_preview_bundle.py', 'tools/arch_windows_kit.py',
           REVIEW,
           'compat/windows/desktop/control.rs', 'compat/windows/desktop/panel.py',
           'compat/windows/desktop/org.nekoos.windows.policy', 'arch/airootfs/usr/local/lib/nekoos/apps/catalog.c']


def reviewed(repo, version):
    require(version in REVIEWS, 'Unknown component release')
    path, digest = REVIEWS[version]
    data = regular(repo / path)
    require(sha(data) == digest, 'Changed component review')
    record = json.loads(data)
    require(record['schema'] == 1 and record['package'] == f'{COMPONENT}-{version}-x86_64.pkg.tar.zst'
            and record['sources'] == f'{COMPONENT}-{version}-sources.tar.zst'
            and len(record['builds']) == 2 and record['builds'][0] == record['builds'][1],
            'Invalid reproducible build record')
    return record


def sources_for(version):
    require(version in REVIEWS, 'Unknown component release')
    return [REVIEWS[version][0] if path == REVIEW else path for path in SOURCES]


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


def package_info(archive, rootfs, scratch, version=VERSION):
    require(version in REVIEWS and archive.name == f'{COMPONENT}-{version}-x86_64.pkg.tar.zst',
            'Unexpected archive name')
    source = scratch / 'verify'
    source.mkdir(mode=0o700)
    details = build.arch(rootfs, archive.parent, source,
                         f'bsdtar -xOf /tmp/input/{archive.name} .PKGINFO')
    fields = {}
    for line in details.splitlines():
        if line.startswith('#'):
            continue
        key, value = line.split(' = ', 1)
        fields.setdefault(key, []).append(value)
    require(fields['pkgname'] == [COMPONENT] and fields['pkgver'] == [version]
            and fields['arch'] == ['x86_64'] and fields['license'] == ['LicenseRef-NekoOS-Local']
            and len(fields['size']) == 1 and 0 < int(fields['size'][0]) < LIMIT
            and set(fields['depend']) == {'wine=11.18-1', 'ntsync-autoload=1-1', 'xorg-server-xephyr=21.1.24-1',
                                          'bubblewrap', 'xorg-xprop', 'xorg-xauth', 'gtk3', 'jansson', 'libx11',
                                          'pacman', 'python', 'glib2', 'util-linux'}, 'Unexpected package metadata')
    return int(fields['size'][0])


def verify_build(repo, folder, version=VERSION):
    report = json.loads(regular(folder / 'build.json'))
    require(report == reviewed(repo, version), 'Need matching builds from reviewed inputs')
    if version == CANDIDATE:
        require(version == build.VERSION and
                report['inputs'] == {str(name): sha(regular(repo / name)) for name in build.INPUTS},
                'Current build inputs changed')
    for key in (report['package'], report['sources']):
        data = regular(folder / key)
        require(report['builds'][0][key] == dict(bytes=len(data), sha256=sha(data)),
                'Changed build output')
    return report


def signing(home, media, anchor, rows, archive, installed, version=VERSION):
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
    rows[COMPONENT] = dict(version=version, filename=archive.name, bytes=archive.stat().st_size, installed=installed,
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


def control(repo, rootfs, stage, anchor, fingerprint, record, predecessor):
    env = dict(os.environ, NEKO_PREVIEW_VERSION=record['version'], NEKO_PREVIEW_KEY=sha(regular(anchor / 'authority.gpg')),
               NEKO_PREVIEW_PREVIOUS=predecessor,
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
bsdtar -xOf /tmp/input/{record["filename"]} {build.FILES['neko-windows-defaults']} > windows-defaults
test -s windows-defaults && chmod 755 windows-defaults
''')


def stage(repo, folder, work, *, version=VERSION, predecessor='', previous_release=None):
    require(predecessor == '' or (version == VERSION and len(predecessor) == 64
            and all(c in '0123456789abcdef' for c in predecessor)), 'Unexpected predecessor release')
    # The new pair is only for an explicitly reviewed test copy. A bare hash
    # or a version string cannot opt a fresh desktop into the trial.
    if previous_release is not None:
        import windows_preview_report as proof
        require(not predecessor and version == CANDIDATE and isinstance(previous_release, dict)
                and previous_release.get('base') == BASE and 'predecessor' not in previous_release
                and previous_release.get('packages', {}).get(COMPONENT, {}).get('version') == UPGRADE_FROM[version],
                'Unexpected predecessor release')
        proof.release(previous_release, reviewed(repo, UPGRADE_FROM[version]), verify_signature=True)
        predecessor = previous_release['trust']['release.tsv']
    require(0 < os.geteuid() and not str(work.resolve()).startswith('/mnt/')
            and work.resolve() == work and not any(work.iterdir()), 'Use a new Linux workspace')
    rootfs = repo / 'build/arch/rootfs'
    require(sha(regular(repo / 'out/arch/images/packages.lock')) == BASE, 'Different desktop package set')
    report = verify_build(repo, folder, version)
    sources = sources_for(version)
    inputs = {path: sha(regular(repo / path)) for path in sources}
    rows = inventory(rootfs / 'var/lib/pacman/sync/extra.db')
    media, anchor = work / 'packages', work / 'trust'
    for dest in (media, anchor):
        dest.mkdir()
    kit.packages(repo, media, offline=True)
    kit.packages(repo, media, display=True, offline=True)
    name = report['package']
    installed = package_info(folder / name, rootfs, work, version)
    archive = media / name
    shutil.copyfile(folder / name, archive)
    require(sha(regular(archive)) == report['builds'][0][name]['sha256'], 'Changed before signing')
    # Short Linux socket paths, independent of the length of the repository path.
    with tempfile.TemporaryDirectory(prefix='win-signer-', dir='/dev/shm') as name:
        home = Path(name)
        try:
            fingerprint = signing(home, media, anchor, rows, archive, installed, version)
        finally:
            stop(home)
    control(repo, rootfs, work, anchor, fingerprint, rows[COMPONENT], predecessor)
    require(inputs == {path: sha(regular(repo / path)) for path in sources}, 'Preview sources changed')
    record = dict(schema=1, base=BASE, snapshot=kit.SNAPSHOT, signer=fingerprint, inputs=inputs,
                  sources=report['builds'][0][report['sources']]['sha256'], packages=rows,
                  public={name: base64.b64encode(regular(anchor / name)).decode('ascii')
                          for name in ('authority.gpg', 'release.tsv.sig')},
                  trust={file.name: sha(regular(file)) for file in sorted(anchor.iterdir())})
    if predecessor:
        record['predecessor'] = predecessor
    (work / 'component.json').write_bytes(encode(record))
    return record
