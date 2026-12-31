"""Build pinned control and patched Wine modules for separate, offline QA trials."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import tempfile
from typing import NamedTuple

import arch_graphics_audit as audit
from arch_render_kit import package_rows
from arch_report import require
import arch_snapshot as snapshot
import arch_vm as vm
from arch_wind_kit import stage

PATCH = 'compat/windows/media/0001-mpeg4-native-tracks.patch'
PATCH_SHA = '5e34969583e2e97de962d50c433b665ed02bf36be5096b113229b0334deece92'
WINE = 'wine-11.18'
COMMIT = '7b3fff76fa5178f6ce0141b2c776afa2a822f101'
TAG = '13d8768d82317c04dc26fda506f6fd689a6ecf9257f9166654bc689ff7be79eb'
FINGERPRINT = 'DA23579A74D4AD9AF9D3F945CEFAC8EAAF17519D'
RECIPE = '08d72ca02d0be6ac8d9e923f67b48871c335115f787817ba066c5e4503557fa7'
ARCHIVE = ('0e2ee824744f322bdf172190a516046c28eefad425ab38ab17138199fa5a144e'
           '625573e5b0bf021deb2976f28d861f0c07b5cc3b27f3ad0214cfc8b1368dbf11')
TOOLCHAIN = 'c854ea4f7414157e8cc1657c6304cfecb1ab1d15ba1acf30ca1afd5452d3d8ff'
COMPILERS = ('binutils', 'crt', 'headers', 'winpthreads', 'gcc')
CLOCK = 'compat/windows/media/0002-waveout-position.patch'
CLOCK_SHA = '76ef7683754a2f0feb6fda722c684bed869d36215ee544ce95b4a5e63fe38f89'
READER = ('i386-windows/winegstreamer.dll', 'x86_64-windows/winegstreamer.dll', 'x86_64-unix/winegstreamer.so')
PARTS = (*READER, 'i386-windows/winmm.dll', 'x86_64-windows/winmm.dll')

MODULES = {
    'control': {
        'i386-windows/winmm.dll': 'ab71a10f8b1b11c168dbe673d898c99a2b9b59881c6691a1c269421b67680ab3',
        'x86_64-windows/winmm.dll': 'e47d0fdad6294fd561634fd475b898ee3f00a60288f18e7f68815e0ec448a8d0',
        'i386-windows/winegstreamer.dll': '3b2e909c70e01ba5ab8a1fe4355724f1d7c6644c6bbe943053523bf71d8f1961',
        'x86_64-windows/winegstreamer.dll': 'f38b10bd623e928f40d4781006e9cc7d2f518ce096803787395b22db0b4ab14a',
        'x86_64-unix/winegstreamer.so': '5833952c0e65646ac9fc7f9762e0779fed22ce85966ea52bcc9aded52b6fc9fc',
    },
    'neko': {
        'i386-windows/winmm.dll': 'bd72899ff3ff64de7c1178e44b08013cee64e233a1416d485ef31bbdd1c08102',
        'x86_64-windows/winmm.dll': '30e640b1fc29bf796041c0cfe0746ade5104dfc8b235d0dc59416b34a101127d',
        'i386-windows/winegstreamer.dll': '86746118ef3286826f785e30f4a046edbfcd8bd992df54144521882fb69380c3',
        'x86_64-windows/winegstreamer.dll': 'd24b4c784d221af332d2e9479da3101dbdee0c7ef64629dce982355037a74ff4',
        'x86_64-unix/winegstreamer.so': 'd61859c03c3ce3738e74a28c0c5329d3cb082ecd84f20842fb708a83477b085e',
    },
}


class Pair(NamedTuple):
    """Only recipes pinned in source may select files. Never trust a build.json for paths."""
    name: str
    parts: tuple
    patches: dict
    modules: dict

    def hashes(self):
        return {key: sha for key, (_, sha) in self.patches.items()}


HARBOR = Pair('harbor', PARTS, {'patch': (PATCH, PATCH_SHA), 'clock': (CLOCK, CLOCK_SHA)}, MODULES)


def digest(path):
    require(0 < vm.safe_regular(path).st_size <= 512 * 1024**2, 'Unexpected Wine source size')
    with path.open('rb') as f:
        h = hashlib.sha512()
        for block in iter(lambda: f.read(1024**2), b''):
            h.update(block)
    return h.hexdigest()


def release(root, path):
    """Check the archived tag offline in an ephemeral keyring, including on a cache hit."""
    snapshot.verify_file(path / 'PKGBUILD', RECIPE, 16384)
    snapshot.verify_file(path / 'release.tag', TAG, 4096)
    snapshot.verify_file(path / 'signer.asc', None, 3 * 1024**2)
    recipe = (path / 'PKGBUILD').read_text()
    require(ARCHIVE in recipe and FINGERPRINT in recipe and '?signed#tag=wine-' in recipe,
            'Wrong Arch source pin')
    source = path / (WINE + '.tar')
    require(digest(source) == ARCHIVE, 'Unexpected upstream source archive')
    raw = (path / 'release.tag').read_bytes()
    require(raw.startswith(f'object {COMMIT}\ntype commit\ntag {WINE}\n'.encode()), 'Wrong tag target')
    status = audit.sandbox(root, path, '/usr/bin/bash', '-euc', r'''
mkdir -m 700 /tmp/keys
gpg=(/usr/bin/gpg --batch --homedir /tmp/keys --no-options --no-autostart --no-tty --no-auto-key-retrieve)
"${gpg[@]}" --import signer.asc
sed '/^-----BEGIN PGP SIGNATURE-----$/,$d' release.tag >/tmp/body
sed -n '/^-----BEGIN PGP SIGNATURE-----$/,$p' release.tag >/tmp/signature
"${gpg[@]}" --status-fd 1 --verify /tmp/signature /tmp/body
''').decode('utf-8', 'replace')
    valid = [s.split()[2] for s in status.splitlines() if s.startswith('[GNUPG:] VALIDSIG ')]
    require(valid == [FINGERPRINT] and not any('[GNUPG:] '+s in status for s in
            ('EXPKEYSIG', 'EXPSIG', 'REVKEYSIG', 'BADSIG', 'ERRSIG')), 'Invalid Wine tag signature')
    return source


def source_archive(root, cache, download):
    path = cache / 'source'
    if download and not os.path.lexists(path):
        # Never execute PKGBUILD or trust the working tree of an existing Git checkout.
        with tempfile.TemporaryDirectory(dir=cache, prefix='.wine-') as name:
            tmp = Path(name)
            folder = tmp / 'source'
            folder.mkdir(mode=0o700)
            snapshot.fetch(folder / 'PKGBUILD', [
                'https://gitlab.archlinux.org/archlinux/packaging/packages/wine/-/raw/11.18-1/PKGBUILD',
            ], RECIPE, 16384)
            snapshot.fetch(folder / 'signer.asc', [
                'https://keyserver.ubuntu.com/pks/lookup?op=get&search=0x' + FINGERPRINT,
                'https://keys.openpgp.org/vks/v1/by-fingerprint/' + FINGERPRINT,
            ], None, 3 * 1024**2)

            def git(*args):
                return sp.run(['/usr/bin/git', '-c', 'core.abbrev=no', '-c', 'http.version=HTTP/1.1', *args],
                              cwd=tmp, stdin=sp.DEVNULL, stdout=sp.PIPE, check=True, timeout=300,
                              env=dict(PATH='/usr/bin', LC_ALL='C', HOME=name, GIT_CONFIG_NOSYSTEM='1',
                                       GIT_CONFIG_GLOBAL='/dev/null', GIT_TERMINAL_PROMPT='0')).stdout

            git('init', '--quiet', '--bare', 'upstream')
            ref = 'refs/tags/' + WINE
            git('-C', 'upstream', 'fetch', '--depth=1', '--no-tags',
                'https://gitlab.winehq.org/wine/wine.git', ref + ':' + ref)
            (folder / 'release.tag').write_bytes(git('-C', 'upstream', 'cat-file', 'tag', ref))
            git('-C', 'upstream', 'archive', '--format=tar', '--output=' + str(folder / (WINE + '.tar')), ref)
            release(root, folder)
            require(not os.path.lexists(path), 'Wine cache already exists')
            folder.rename(path)
    return release(root, vm.safe_directory(path))


def check_recipe(root, work, cache, download):
    cfg, _ = audit.pins(root)
    store = vm.safe_directory(cache / 'packages', create=download)
    raw = audit.sandbox(root, work, 'pacman', '-Sp', '--needed', '--noconfirm',
                        '--print-format', audit.FORMAT, 'wine')
    entry, signature = package_rows(raw.decode(), 96 * 1024**2)['wine']
    require(entry['version'] == '11.18-1' and entry['repo'] == 'extra', 'Unexpected Wine version')
    urls = snapshot.package_routes([cfg['PRIMARY'], cfg['SECONDARY']], cfg['REPOSITORY_SNAPSHOT'],
                                   entry['repo'], 'wine', entry['filename'])
    cached = stage(store, 'wine', entry['download'], urls, entry['sha256'], download)
    dest = work / 'recipe'
    dest.mkdir()
    shutil.copyfile(cached, dest / 'wine', follow_symlinks=False)
    audit.inspect(root, dest, 'wine', entry, signature)
    lines = audit.sandbox(root, dest, 'bsdtar', '-xOf', 'wine', '.BUILDINFO').decode().splitlines()
    fields = [line for line in lines if line.startswith('pkgbuild_sha256sum = ')]
    require(fields == ['pkgbuild_sha256sum = ' + RECIPE], 'PKGBUILD does not match signed Wine package')


def compiler(root, work, cache, download):
    cfg, repos = audit.pins(root)
    stamp = cfg['REPOSITORY_SNAPSHOT']
    store = vm.safe_directory(cache / 'toolchain', create=download)
    raw = audit.sandbox(root, work, 'pacman', '-Sp', '--needed', '--noconfirm',
                        '--print-format', audit.FORMAT, 'mingw-w64-gcc')
    rows = package_rows(raw.decode(), 336 * 1024**2)
    require(set(rows) == {'mingw-w64-' + suffix for suffix in COMPILERS}, 'Changed compiler dependencies')
    packages = work / 'packages'
    packages.mkdir()
    for name, (entry, signature) in rows.items():
        urls = snapshot.package_routes([cfg['PRIMARY'], cfg['SECONDARY']], stamp, entry['repo'], name, entry['filename'])
        cached = stage(store, name, entry['download'], urls, entry['sha256'], download)
        # Work from the exact copies whose signatures were checked.
        shutil.copyfile(cached, packages / name, follow_symlinks=False)
        audit.inspect(root, packages, name, entry, signature)
    plan = dict(snapshot=stamp, repos=repos, packages={n: e for n, (e, _) in rows.items()})
    metadata = json.dumps(plan, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    require(hashlib.sha256(metadata).hexdigest() == TOOLCHAIN, 'Wrong cross-compiler, snapshot or signer')
    return packages, plan


def run_box(root, mounts, cwd, *argv, log):
    command = ['bwrap', '--unshare-all', '--die-with-parent', '--new-session', '--cap-drop', 'ALL',
               '--ro-bind', root / 'usr', '/usr', '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib', '/lib64',
               '--symlink', 'usr/bin', '/bin', '--ro-bind', root / 'etc/ld.so.cache', '/etc/ld.so.cache',
               '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp', '--tmpfs', '/run', '--clearenv',
               '--setenv', 'PATH', '/cc/usr/bin:/usr/bin', '--setenv', 'HOME', '/tmp', '--setenv', 'LANG', 'C',
               '--setenv', 'CFLAGS', '-O2', '--setenv', 'CROSSCFLAGS', '-O2', '--setenv', 'SOURCE_DATE_EPOCH', '1789763783']
    for local, guest, writable in mounts:
        command.extend(['--bind' if writable else '--ro-bind', local, guest])
    sp.run(command + ['--chdir', cwd, '--', *argv], stdin=sp.DEVNULL, stdout=log, stderr=sp.STDOUT,
           check=True, timeout=1800)


def extract_compiler(root, cc, packages, log):
    run_box(root, [(cc, '/cc', True), (packages, '/pkgs', False)], '/cc',
            '/bin/sh', '-ec', 'for p do bsdtar -xf /pkgs/mingw-w64-$p --no-same-owner usr; done',
            'sh', *COMPILERS, log=log)


def build(root, work, cache, download, log, *, pair=HARBOR):
    """Build the stock and patched sources on identical inputs. Keep both out of the system."""
    for path in (root, work, cache):
        vm.safe_directory(path)
        require(path.resolve() == path and path != Path('/') and not str(path).startswith('/mnt/'), 'Linux paths only')
    for path in (work, cache):
        require(os.getuid() and path.stat().st_uid == os.getuid() and not path.stat().st_mode & 0o077,
                'Use a private working directory and cache')
    require(not any(work.iterdir()), 'Use an empty working directory')
    check_recipe(root, work, cache, download)
    source = source_archive(root, cache, download)
    packages, plan = compiler(root, work, cache, download)
    patches = []
    for path, digest in pair.patches.values():
        patch = work / Path(path).name
        shutil.copyfile(vm.ROOT / path, patch, follow_symlinks=False)
        snapshot.verify_file(patch, digest, 65536)
        patches.append(patch)
    cc, src, out = (work / s for s in ('cc', 'src', 'out'))
    for d in (cc, src, out):
        d.mkdir()
    extract_compiler(root, cc, packages, log)
    run_box(root, [(src, '/src', True), (source, '/archive', False)], '/src',
            'bsdtar', '--no-same-owner', '-xf', '/archive', log=log)
    inputs = [(cc, '/cc', False), (src, '/src', False), (out, '/out', True)]
    run_box(root, inputs, '/out', '/src/configure', '--prefix=/usr', '--libdir=/usr/lib', '--disable-tests',
            '--enable-archs=x86_64,i386', '--enable-build-id', '--with-gstreamer', log=log)
    parts = {p: f'dlls/{Path(p).stem}/' + (Path(p).name if p.endswith('.so') else p) for p in pair.parts}
    computed = {}
    for variant in ('control', 'neko'):
        if variant == 'neko':
            for patch in patches:
                run_box(root, [(src, '/src', True), (patch, '/changes.patch', False)], '/src', 'patch',
                        '--batch', '--forward', '--fuzz=0', '-p1', '-i', '/changes.patch', log=log)
        run_box(root, inputs, '/out', 'make', '-s', '-j4', *parts.values(), log=log)
        for name, path in parts.items():
            dest = work / variant / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(out / path, dest, follow_symlinks=False)
        computed[variant] = {p: vm.sha256_file(work / variant / p) for p in pair.parts}
    require(computed == pair.modules, 'Unexpected control or patched modules, review the complete build')
    return dict(toolchain=plan, release=WINE, commit=COMMIT, archive=ARCHIVE, signer=FINGERPRINT,
                recipe=RECIPE, tag=TAG, modules=computed, **pair.hashes())


def validate(info, *, pair=HARBOR):
    require(type(info) is dict, 'Invalid Wine build metadata')
    toolchain = info.get('toolchain')
    blob = json.dumps(toolchain, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    require(hashlib.sha256(blob).hexdigest() == TOOLCHAIN and info == dict(
        toolchain=toolchain, release=WINE, commit=COMMIT, archive=ARCHIVE, signer=FINGERPRINT,
        recipe=RECIPE, tag=TAG, modules=pair.modules, **pair.hashes()),
        'Wrong source or module checksums')


def published(base, *, pair=HARBOR):
    from arch_report import object_fields

    path = vm.safe_directory(base)
    require(path.resolve() == path and not str(path).startswith('/mnt/'), 'Use private Linux storage')
    require(vm.safe_regular(path / 'build.json').st_size <= 16384, 'Invalid build manifest')
    info = json.loads((path / 'build.json').read_bytes(), object_pairs_hook=object_fields)
    validate(info, pair=pair)
    for variant, parts in pair.modules.items():
        for name, digest in parts.items():
            snapshot.verify_file(path / variant / name, digest, 4 * 1024**2)
    return info


def publish(dest, cache, download, *, pair=HARBOR):
    import sys

    root = vm.ROOT
    require(sys.platform == 'linux' and os.geteuid() and root.resolve() == root
            and not str(root).startswith('/mnt/'), 'Use Linux storage and an ordinary user')
    parent = vm.safe_directory(dest.absolute().parent)
    dest = parent / dest.name
    require(dest.name and not os.path.lexists(dest) and parent.resolve() == parent
            and not str(parent).startswith('/mnt/'), 'Choose a new directory in Linux storage')
    arch = vm.safe_directory(root / 'build/arch')
    logs = vm.safe_directory(root / 'build/logs', create=True)
    require(shutil.disk_usage(arch).free >= 6 * 1024**3, 'Need 6 GiB free under build/arch')
    with vm.file_lock(arch / '.test.lock'), vm.file_lock(arch / '.build.lock', shared=True):
        with tempfile.TemporaryDirectory(prefix='wg-', dir=arch) as stage_dir, \
                tempfile.TemporaryDirectory(prefix='.reader-', dir=parent) as output_dir:
            stage_dir = Path(stage_dir)
            result = Path(output_dir) / 'modules'
            result.mkdir(mode=0o700)
            with vm.open_guarded_log(logs / f'arch-{pair.name}-build.log') as log:
                info = build(vm.safe_directory(arch / 'rootfs'), stage_dir, vm.safe_directory(cache), download, log,
                             pair=pair)
            for variant in pair.modules:
                shutil.copytree(stage_dir / variant, result / variant, symlinks=True)
            (result / 'build.json').write_text(json.dumps(info, indent=2, sort_keys=True) + '\n', encoding='ascii')
            require(published(result, pair=pair) == info and not os.path.lexists(dest), 'Inconsistent output')
            result.rename(dest)
    return dict(mode='modules', variants=sorted(pair.modules), release=WINE, **pair.hashes())
