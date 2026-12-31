"""Build the private Xfce component twice, offline. No install or signing key."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
APP = Path('compat/windows')
DESKTOP = APP / 'desktop'
RUNNER = APP / 'runner'
VERSION = '0.1.0-3'
PKG = f'neko-windows-{VERSION}-x86_64.pkg.tar.zst'
SOURCES = f'neko-windows-{VERSION}-sources.tar.zst'
EPOCH = 1798502400
INPUTS = (APP / 'Cargo.toml', APP / 'Cargo.lock', Path('tools/windows_desktop_build.py'),
          *(RUNNER / n for n in ('bridge.c', 'open.c', 'install-ui.c', 'frame.c', 'games-ui.c', 'viewer.h',
                                  'main.rs', 'local.rs', 'games.rs', 'store.rs', 'cli.rs', 'formats.rs',
                                  'game_tree.rs', 'protocol.rs', 'runtime.rs')),
          *(DESKTOP / n for n in ('defaults.rs', 'associations.rs', 'boundary.py', 'session.py',
                                   'org.nekoos.Windows.desktop', 'PKGBUILD', 'NOTICE.ru')))
FILES = {'neko-windows-open': 'usr/local/bin/neko-windows-open',
         'org.nekoos.Windows.desktop': 'usr/local/share/applications/org.nekoos.Windows.desktop',
         'sources.json': 'usr/share/doc/neko-windows/sources.json',
         **{n: 'usr/local/lib/nekoos/windows/' + n for n in ('neko', 'neko-win32.exe', 'neko-windows-defaults')},
         **{n: 'usr/local/share/nekoos/windows/' + n for n in ('session.py', 'boundary.py', 'local-enabled')}}
EXECUTABLES = {'neko', 'neko-win32.exe', 'neko-windows-open', 'neko-windows-defaults'}
FORBIDDEN = (b'windows-qa', b'NekoOS QA', b'qa-local', b'qa-games', b'qa-apps', b'qa-rules',
             b'neko-pad-', b'NekoPad', b'neko-test-root', b'games-enabled', b'SetupTest',
             b'localhost:', b'127.0.0.1:', b'/mnt/f/', b'/home/neko/', b'sudo -S')
COMPILE = r'''
cd /tmp/input/compat/windows
desktop-file-validate desktop/org.nekoos.Windows.desktop
cc -std=c17 -O2 -Wall -Wextra -Werror -fPIE -pie -Wl,-z,relro,-z,now -Wl,--build-id=sha1 \
   -fstack-protector-strong -D_FORTIFY_SOURCE=3 -DNEKO_DESKTOP \
   -o /tmp/build/neko-windows-open runner/{open,install-ui,games-ui,frame}.c \
   $(pkg-config --cflags --libs gtk+-3.0 jansson x11)
pacman -Q gcc glibc gtk3 jansson libx11 pacman fakeroot libarchive zstd
'''
PACKAGE = r'''
export HOME=/tmp/user PACKAGER='NekoOS' LANG=C.UTF-8 LC_ALL=C.UTF-8
mkdir -m 0700 "$HOME"
umask 022
makepkg --nodeps
'''


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(data):
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode()


def regular(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 64 * 2**20, f'Invalid input {path.name}')
    return path.read_bytes()


def archive(path, files):
    with tarfile.open(path, 'x:', format=tarfile.PAX_FORMAT) as tar:
        for name, data in sorted(files.items()):
            require(name and not name.startswith('/') and '..' not in Path(name).parts
                    and str(Path(name)) == name, 'Unexpected archive name')
            member = tarfile.TarInfo(name)
            member.size = len(data)
            member.mtime = EPOCH
            member.mode = 0o644
            tar.addfile(member, io.BytesIO(data))


def arch(rootfs, source, work, script):
    # The only writable host path is this new, temporary build directory.
    args = ['bwrap', '--unshare-all', '--die-with-parent', '--new-session', '--cap-drop', 'ALL',
            '--ro-bind', rootfs, '/', '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp', '--tmpfs', '/run',
            '--ro-bind', source, '/tmp/input', '--bind', work, '/tmp/build', '--chdir', '/tmp/build',
            '--clearenv', '--setenv', 'PATH', '/usr/bin', '--setenv', 'SOURCE_DATE_EPOCH', str(EPOCH),
            '--', '/usr/bin/bash', '-euc', script]
    return subprocess.check_output(args, timeout=180, stdin=subprocess.DEVNULL, text=True)


def crates(repo, cargo, messages):
    lock = tomllib.loads((repo / APP / 'Cargo.lock').read_text())['package']
    locked = {(r['name'], r['version']): r['checksum'] for r in lock if 'checksum' in r}
    metadata, licenses, archives = {}, {}, {}
    for value in map(json.loads, messages.splitlines()):
        if value['reason'] != 'compiler-artifact':
            continue
        manifest = Path(value['manifest_path']).resolve(strict=True)
        if manifest == repo / APP / 'Cargo.toml':
            continue
        require(manifest.is_relative_to(cargo / 'registry/src'), 'Undeclared crate source')
        origin = tomllib.loads(manifest.read_text())['package']
        name, version = origin['name'], origin['version']
        key = f'{name}-{version}'
        require(manifest.parent.name == key and (name, version) in locked, 'Unpinned package')
        if key in metadata:
            continue
        copy = cargo / 'registry/cache' / manifest.parent.parent.name / (key + '.crate')
        data = regular(copy)
        require(sha(data) == locked[name, version], 'Crate archive does not match Cargo.lock')
        archives['crates/' + copy.name] = data
        docs = [p for p in manifest.parent.iterdir() if p.is_file()
                and p.name.lower().startswith(('license', 'copying', 'copyright', 'notice'))]
        require(docs and origin.get('license'), 'Missing license for ' + key)
        for doc in docs:
            licenses[f'licenses/crates/{key}/{doc.name}'] = regular(doc)
        metadata[key] = dict(license=origin['license'], sha256=sha(data))
    require(metadata, 'No crate inventory')
    return metadata, licenses, archives


def contents(payload):
    return {FILES[k] if k in FILES else 'usr/share/licenses/neko-windows/' + k.removeprefix('licenses/'): v
            for k, v in payload.items()}


def inspect(package, payload):
    raw = subprocess.check_output(['zstd', '-qd', '-c', package], timeout=20)
    expected = contents(payload)
    seen = set()
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        for member in tar:
            name = member.name
            require(name not in seen and member.uid == member.gid == 0 and not member.mode & 0o6022
                    and name == str(Path(name)) and not name.startswith('/') and '..' not in Path(name).parts,
                    'Unexpected archive metadata ' + name)
            seen.add(name)
            if member.isdir():
                require(any(p.startswith(name + '/') for p in expected), 'Foreign directory')
                continue
            require(member.isfile() and member.mtime == EPOCH, 'Unexpected file type or time')
            data = tar.extractfile(member).read()
            if name in ('.PKGINFO', '.BUILDINFO', '.MTREE'):
                require(data, 'Empty metadata')
                continue
            require(name in expected and data == expected[name], 'Unexpected package contents ' + name)
            mode = 0o755 if name in {FILES[k] for k in EXECUTABLES} else 0o644
            require(stat.S_IMODE(member.mode) == mode, 'Unexpected permissions')
    require(set(expected) | {'.PKGINFO', '.BUILDINFO', '.MTREE'} <= seen, 'Incomplete build')


def build(base, rootfs, files, cache, wincc):
    source, work, cargo, target = (base / name for name in ('source', 'work', 'cargo', 'target'))
    for folder in (source, work, cargo, target):
        folder.mkdir(mode=0o700)
    for name, data in files.items():
        dest = source / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    # Start with immutable archives and the cached index. No caller-supplied
    # Cargo config, credentials, extracted source or previous build products.
    for name in ('cache', 'index'):
        shutil.copytree(cache / 'registry' / name, cargo / 'registry' / name)
    env = {k: os.environ[k] for k in ('PATH', 'LD_LIBRARY_PATH', 'RUSTUP_HOME') if k in os.environ}
    env.update(HOME=str(base), TMPDIR=str(base), LC_ALL='C.UTF-8', CARGO_HOME=str(cargo),
               CARGO_NET_OFFLINE='true', CARGO_BUILD_JOBS='2', CARGO_TARGET_DIR=str(target),
               SOURCE_DATE_EPOCH=str(EPOCH), RUSTFLAGS=f'--remap-path-prefix={base}=/build -Dwarnings')
    def execute(*args):
        return subprocess.check_output(args, cwd=source / APP, env=env, stdin=subprocess.DEVNULL,
                                       timeout=420, text=True).strip()

    messages = execute('cargo', 'build', '--frozen', '--release', '--no-default-features', '--features', 'desktop',
                       '--bin', 'neko', '--message-format=json', '--quiet')
    deps, licenses, archives = crates(source, cargo, messages)
    execute('rustc', '--edition=2024', '-Dwarnings', '-Copt-level=s', '-Cstrip=symbols', '-Cpanic=abort',
            '--remap-path-prefix', f'{base}=/build', 'desktop/defaults.rs', '-o', work / 'neko-windows-defaults')
    execute(wincc, '-std=c17', '-O2', '-Wextra', '-Wall', '-Werror', '-municode', '-s',
            '-Wl,--no-insert-timestamp', '-o', work / 'neko-win32.exe', 'runner/bridge.c')
    arch_versions = arch(rootfs, source, work, COMPILE).splitlines()
    tools = dict(rustc=execute('rustc', '--version'), cargo=execute('cargo', '--version'),
                 mingw=execute(wincc, '-dumpfullversion'), arch=arch_versions)
    archive(base / 'sources.tar', files | archives)
    with (base / SOURCES).open('xb') as stream:
        subprocess.run(['zstd', '-q', '-T1', '-c', base / 'sources.tar'], stdout=stream, timeout=60, check=True)
    metadata = dict(schema=1, files={path: sha(data) for path, data in files.items()},
                    source_archive=sha(regular(base / SOURCES)), crates=deps, tools=tools)
    payload = {'neko': regular(target / 'release/neko'), 'local-enabled': b'NekoOS Windows desktop 1\n',
               'sources.json': encode(metadata), 'licenses/NOTICE.ru': files[str(DESKTOP / 'NOTICE.ru')], **licenses}
    for key in EXECUTABLES - {'neko'}:
        payload[key] = regular(work / key)
    for key in ('session.py', 'boundary.py', 'org.nekoos.Windows.desktop'):
        payload[key] = files[str(DESKTOP / key)]
    for key, data in payload.items():
        if key.startswith('licenses/'):
            continue
        require(not any(word in data for word in (*FORBIDDEN, os.fsencode(base))), 'Private test input in ' + key)
    recipe = files[str(DESKTOP / 'PKGBUILD')].decode()
    require(recipe.count('@PAYLOAD_SHA256@') == 1, 'Expected one digest')
    archive(work / 'application.tar', payload)
    digest = sha(regular(work / 'application.tar'))
    (work / 'PKGBUILD').write_text(recipe.replace('@PAYLOAD_SHA256@', digest))
    arch(rootfs, source, work, PACKAGE)
    inspect(work / PKG, payload)
    return {PKG: work / PKG, SOURCES: base / SOURCES}, metadata


def reproduce(repo, rootfs, destination):
    require(sys.platform == 'linux' and os.geteuid() != 0 and not str(repo).startswith('/mnt/'),
            'Build as a regular Linux user in the Linux workspace')
    require(destination.parent.resolve(strict=True) == destination.parent and not os.path.lexists(destination)
            and not str(destination).startswith('/mnt/'), 'Need an unused destination on the Linux filesystem')
    cache = Path(os.environ.get('CARGO_HOME', Path.home() / '.cargo')).resolve(strict=True)
    wincc = shutil.which(os.environ.get('WINCC', 'x86_64-w64-mingw32-gcc'))
    require(wincc and (rootfs / 'usr/bin/makepkg').is_file(), 'Need the Arch build tree and MinGW')
    files = {str(path): regular(repo / path) for path in INPUTS}
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix='reproduce-') as name:
        work = Path(name)
        runs = []
        for label in ('first', 'second-build'):
            print('NEKO_COMPONENT_BUILD', label, flush=True)
            base = work / label
            base.mkdir()
            outputs, metadata = build(base, rootfs, files, cache, wincc)
            runs.append({key: dict(bytes=p.stat().st_size, sha256=sha(regular(p))) for key, p in outputs.items()})
        require(runs[0] == runs[1], 'The two clean builds differ')
        require(files == {str(path): regular(repo / path) for path in INPUTS}, 'Build inputs changed')
        report = dict(schema=1, package=PKG, sources=SOURCES, epoch=EPOCH, builds=runs,
                      inputs=metadata['files'], crates=metadata['crates'], tools=metadata['tools'])
        destination.mkdir(mode=0o700)
        for key, p in outputs.items():
            with (destination / key).open('xb') as out:
                out.write(regular(p))
        (destination / 'build.json').write_bytes(encode(report))
        print('NEKO_COMPONENT_MATCH', json.dumps(runs[0], sort_keys=True))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('destination', type=Path)
    try:
        reproduce(ROOT, ROOT / 'build/arch/rootfs', parser.parse_args().destination.absolute())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f'Component build failed: {error}')
