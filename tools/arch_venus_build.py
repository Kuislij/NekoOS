"""Build the opt-in Venus QA renderer without installing any host packages."""
import json
import lzma
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import tempfile

import arch_render_kit as kit
from arch_report import require
import arch_vm as vm

FIXTURES = 'tests/fixtures/venus/renderer/'
PATCH = 'virglrenderer-1.2.0-staging.patch'
LOCK = 'ubuntu-26.04.json'
PINS = {
    PATCH: 'f380de468856395852c4aeb6b1bd96fa1e6b301c9c59023692b9c707f1f0e841',
    LOCK: '4452dcc09343c8538499daccfb0311cc29e5d47f6e6ef4b670abcc8147e015db',
    'build.sh': '3ff4a74cbaf4484e3efe4df0e8d2273e39dfbc7df574d13022dcd40a7b40c4af',
}
SOURCES = tuple(FIXTURES + name for name in PINS) + ('tools/arch_venus_build.py',)
SERVER = 'a3a2f5dba2d955e96b667844434cebd6a336010a0a55473c0925bc29794a9371'
ARCHIVE = 'https://archive.ubuntu.com/ubuntu/'
RELEASE = '45f95ce276cdba3e41870516a130e03c58b8b7a79e9546b0efe9e526d255740c'
SIGNER = 'F6ECB3762474EDA9D21B7022871920D1991BC93C'
BUILD = dict(release=RELEASE, signer=SIGNER, version='1.2.0-2ubuntu2', sha256=SERVER, ubuntu=PINS[LOCK], patch=PINS[PATCH],
             script=PINS['build.sh'], files=16, size=5401257, libraries=['libc.so.6', 'libvulkan.so.1'])


def archive(index, inputs, cache):
    """Match the pins to the signed Ubuntu base release, independently of the .dsc uploader."""
    lists = Path('/var/lib/apt/lists')
    prefix = 'archive.ubuntu.com_ubuntu_dists_resolute_'
    release = lists / (prefix + 'InRelease')
    require(vm.safe_regular(release).st_size == 135549 and vm.sha256_file(release) == RELEASE,
            'Need Ubuntu 26.04 base InRelease from archive.ubuntu.com')
    checked = sp.run(['/usr/bin/gpgv', '--keyring', '/usr/share/keyrings/ubuntu-archive-keyring.gpg',
                      '--status-fd=1', str(release)], stdin=sp.DEVNULL, capture_output=True, check=True, timeout=15)
    require(re.findall(rb'^\[GNUPG:\] VALIDSIG ([0-9A-F]+) ', checked.stdout, re.M) == [SIGNER.encode()],
            'Wrong Ubuntu signing key')
    metadata = release.read_text(encoding='ascii')
    wanted = {row['path']: (row['bytes'], row['sha256']) for row in index}
    for path in ('main/source/Sources.xz', 'main/binary-amd64/Packages', 'universe/binary-amd64/Packages'):
        [(digest, size)] = re.findall(r'^ ([a-f0-9]{64}) +(\d+) ' + re.escape(path) + '$', metadata, re.M)
        if path.endswith('.xz'):
            db = inputs / 'Sources.xz'
            kit.stage(db, [ARCHIVE + 'dists/resolute/' + path], digest, int(size), cache / db.name if cache else None)
            text = lzma.decompress(db.read_bytes()).decode()
            [entry] = [row for row in text.split('\n\n') if row.startswith('Package: virglrenderer\n')]
            require('\nVersion: 1.2.0-2ubuntu2\n' in entry and '\nDirectory: pool/main/v/virglrenderer\n' in entry,
                    'Unexpected Ubuntu source package')
            for sha, length, name in re.findall(r'^ ([a-f0-9]{64}) (\d+) (\S+)$', entry, re.M):
                require(wanted.pop('pool/main/v/virglrenderer/' + name, None) == (int(length), sha),
                        'Renderer source differs from signed archive')
        else:
            db = lists / (prefix + path.replace('/', '_'))
            require(vm.safe_regular(db).st_size == int(size) and vm.sha256_file(db) == digest,
                    'Wrong Ubuntu amd64 package index')
            with db.open('rb') as stream:
                current = None
                for line in stream:
                    if line.startswith(b'Filename: '):
                        current = line[10:].strip().decode()
                        length = None
                    elif current in wanted and line.startswith(b'Size: '):
                        length = int(line[6:])
                    elif current in wanted and line.startswith(b'SHA256: '):
                        require(wanted.pop(current) == (length, line[8:].strip().decode()),
                                'Deb archive differs from signed index')
    require(not wanted, 'Missing package in the signed Ubuntu base release')


def sources(inputs, cache):
    """The lock pins the .dsc, both source archives, Meson and the private dev tree."""
    inputs.mkdir(mode=0o700)
    for name, digest in PINS.items():
        path = vm.ROOT / FIXTURES / name
        vm.safe_regular(path)
        dest = inputs / name
        shutil.copyfile(path, dest, follow_symlinks=False)
        require(vm.safe_regular(dest).st_size <= 65536 and vm.sha256_file(dest) == digest, 'Changed renderer inputs')
    index = json.loads((inputs / LOCK).read_bytes())
    require(len(index) == BUILD['files'] and sum(it['bytes'] for it in index) == BUILD['size'],
            'Unexpected build input set')
    if cache is not None:
        cache = vm.safe_directory(cache)
    archive(index, inputs, cache)
    for entry in index:
        name = Path(entry['path']).name
        target = inputs / name
        require(not os.path.lexists(target) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.+_-]+', name),
                'Unexpected package path')
        kit.stage(target, [ARCHIVE + entry['path']], entry['sha256'], entry['bytes'], cache / name if cache else None)
        require(vm.safe_regular(target).st_size == entry['bytes'], 'Incomplete renderer inputs')


def command(inputs, output):
    # No host home, working copy, credentials, network or graphics devices at build time.
    return ['/usr/bin/bwrap', '--unshare-all', '--die-with-parent', '--new-session', '--clearenv',
            '--cap-drop', 'ALL', '--ro-bind', '/usr', '/usr', '--symlink', 'usr/bin', '/bin',
            '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64',
            '--ro-bind', '/etc/alternatives', '/etc/alternatives', '--dev', '/dev', '--proc', '/proc',
            '--tmpfs', '/tmp', '--ro-bind', str(inputs), '/inputs', '--bind', str(output), '/work',
            '--chdir', '/work', '--', '/bin/bash', '/inputs/build.sh']


def verify(server):
    info = vm.safe_regular(server, writable=True)
    require(info.st_uid == os.getuid() and 0 < info.st_size < 8 * 1024**2 and info.st_mode & 0o100
            and not info.st_mode & 0o6022 and vm.sha256_file(server) == SERVER,
            'Renderer mismatch. Use the documented Ubuntu compiler and private build inputs.')


def build(work, cache):
    """Return one verified private executable. The caller owns its temporary parent."""
    vm.safe_directory(work)
    server = work / 'virgl_render_server'
    require(os.getuid() != 0 and not os.path.lexists(server), 'Need an unused user-owned QA directory')
    with tempfile.TemporaryDirectory(dir=work, prefix='compiler-') as name:
        inputs, output = Path(name) / 'inputs', Path(name) / 'out'
        sources(inputs, cache)
        output.mkdir(mode=0o700)
        proc = sp.run(command(inputs, output), stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.STDOUT,
                      env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'}, timeout=360)
        if proc.returncode:
            raise RuntimeError('Building private renderer failed\n' + proc.stdout[-1200:].decode('utf-8', 'replace'))
        needed = sorted(re.findall(rb'\(NEEDED\).*?\[(.*?)\]', (output / 'dynamic').read_bytes()))
        require(needed == [s.encode() for s in BUILD['libraries']], 'Unexpected renderer dependencies')
        binary = output / 'obj/server/virgl_render_server'
        verify(binary)
        os.link(binary, server, follow_symlinks=False)
    verify(server)
    return server
