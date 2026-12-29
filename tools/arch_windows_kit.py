"""Build the read-only, offline test medium. No mounted host shares or downloaded EXE files."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tarfile
import tempfile
import zipfile

import arch_snapshot
import arch_vm as vm
from arch_window_packages import PACKAGES as WINDOW_PACKAGES

KIT_TOOLS = ('arch_windows_kit.py', 'arch_snapshot.py', 'arch_window_packages.py')
MIRRORS = ('https://archive.archlinux.org', 'https://umea.archive.pkgbuild.com')
SUITE = 'neko-win32-1'
ARCHES = {'x86': (0x14c, 0x10b), 'x64': (0x8664, 0x20b)}
PROGRAMS = ('Probe.exe', 'NekoPad.exe', 'NekoPad2.exe', 'Game.exe', 'Setup.exe')
SOURCES = ('fixture.h', 'console.c', 'editor.c', 'game.c', 'setup.c')
SNAPSHOT = '2026/09/29'
EXTRA = '399231e477e0aaf0afe0a79dd1cd82695236ba8259e454219b4254898112aed1'
PACKAGES = {
    'ntsync-autoload-1-1': ('ntsync-autoload-1-1-any.pkg.tar.zst', 3142,
                            '415b719fd68cc4c663692a400c2418743dd8dacad8fff541119505e25eecefa4'),
    'wine-11.18-1': ('wine-11.18-1-x86_64.pkg.tar.zst', 81033011,
                     'e840f6eb348d5c9520aec61978d1c3ec114d7dfd25f21094175c7536c7092e53'),
}
MONO_PACKAGES = {
    'wine-mono-11.3.0-1': ('wine-mono-11.3.0-1-x86_64.pkg.tar.zst', 46305155,
                           '830ddb0e7bb57dcaff20cbf42f0f9ec76e6608a0afae43242079ea07d98af370'),
}
DISPLAY_PACKAGES = {
    'xorg-server-xephyr-21.1.24-1': ('xorg-server-xephyr-21.1.24-1-x86_64.pkg.tar.zst', 1037836, '7df2a07fd8722b72e1bc0cb1ef957819289fc612d7a09c9e974e7f3c954b5828'),
    'xcb-util-image-0.4.1-3': ('xcb-util-image-0.4.1-3-x86_64.pkg.tar.zst', 17724, 'c77aec71c7fc172a8b6cf8af98ff9886fc290f7fc5715ec4cc9591842491e075'),
    'xcb-util-renderutil-0.3.10-2': ('xcb-util-renderutil-0.3.10-2-x86_64.pkg.tar.zst', 9522, '4855eaf033ec72f27cce311ebf4b7c9bd8518c73ee3a372bd9b1cf7baaafa4dd'),
    'xcb-util-wm-0.4.2-2': ('xcb-util-wm-0.4.2-2-x86_64.pkg.tar.zst', 33792, 'aa4becb215290dc33fcf2938b4e5604fceaf1189e4d2d5688861001413fc888c'),
    'xcb-util-keysyms-0.4.1-5': ('xcb-util-keysyms-0.4.1-5-x86_64.pkg.tar.zst', 7729, '312213911881c0742e2a825432feac761e863945b74bb3a6daca97a99778d35e'),
}
OLDER = '2026/09/19'
BUILD_PACKAGES = {
    'compiler-rt-22.1.8-1': ('compiler-rt-22.1.8-1-x86_64.pkg.tar.zst', 4824931,
                               'e7531589d13fcbacf3fe4a64624b2a62081f2532b690e77bbf88fbe0a5d1b75e'),
    'libgit2-1:1.9.7-1': ('libgit2-1:1.9.7-1-x86_64.pkg.tar.zst', 1042400,
                            '8968269a65683c87c0edde6d9e45844939770a6f1cccc3678849fd8fe7124223'),
    'llhttp-9.3.1-1': ('llhttp-9.3.1-1-x86_64.pkg.tar.zst', 31498,
                         'e93332a577aacebdef11d0626df9a4f45dd6468187309693ccaa8de1547dc71c'),
    'lld-22.1.8-1': ('lld-22.1.8-1-x86_64.pkg.tar.zst', 2168467,
                       '3032282365f09110922c8df0ef6afc56be2427b9396044334e22dced1aadc31c'),
    'rust-1:1.98.1-1': ('rust-1:1.98.1-1-x86_64.pkg.tar.zst', 82208555,
                          'a0e72c52cf8b8cbc9a16a82fca439e6fe502c6dc4a27b7c1d805f0399ad709ba'),
}
OLDER_DB = ('extra-20260919.db', 8846331, '10193e9c50bbd53c15bee70e0297f78a9f399f12e2799cd05e8d3980d5f2b0a5')
OLDER_PACKAGES = {
    'wine-11.17-1': ('wine-11.17-1-x86_64.pkg.tar.zst', 81886262,
                     'd251b09f2c7a46b5c434b3b3830c8e0632aeadfff4de9ce7aa0ea0a887f89285')
}


def require(value, message):
    if not value:
        raise RuntimeError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def check_pe(data, arch, name, *, gui_setup=False):
    """Sanity check for our pinned PE fixtures, not a general executable loader."""
    require(len(data) >= 64 and data[:2] == b'MZ' and arch in ARCHES, 'Not a supported DOS/PE header')
    offset, = struct.unpack_from('<I', data, 60)
    require(64 <= offset <= len(data) - 96 and data[offset:offset+4] == b'PE\0\0', 'Invalid PE offset')
    machine, sections = struct.unpack_from('<HH', data, offset + 4)
    header, flags = struct.unpack_from('<HH', data, offset + 20)
    magic, = struct.unpack_from('<H', data, offset + 24)
    subsystem, = struct.unpack_from('<H', data, offset + 24 + 68)
    require((machine, magic) == ARCHES[arch] and flags & 2 and not flags & 0x2000, 'Unexpected PE target')
    require(0 < sections <= 96 and header >= 72 and offset + 24 + header + sections * 40 <= len(data),
            'Truncated PE section table')
    console = name in ('Probe.exe', 'Trace.exe') or (name == 'Setup.exe' and not gui_setup)
    require(subsystem == (3 if console else 2), 'Unexpected PE subsystem')


def programs(kit, dest, root=vm.ROOT):
    reference = vm.read_json(kit / 'reference.json')
    manifest = vm.read_json(kit / 'manifest.json')
    require(reference.get('result') == 'passed' and reference.get('environment') == 'windows-host'
            and reference.get('schema') == 1 and reference.get('suite') == SUITE
            and reference.get('fixture') == manifest and manifest.get('suite') == SUITE
            and set(reference['samples']) == set(ARCHES), 'Missing matching Windows reference')
    for src in SOURCES:
        require(vm.sha256_file(root / 'compat/windows/probes' / src) == manifest['sources'][src],
                'Rebuild the Windows probes after changing their source')
    for arch in ARCHES:
        folder = dest / arch / 'kit'
        folder.mkdir(parents=True)
        for name in PROGRAMS:
            path = kit / arch / 'kit' / name
            require(vm.safe_regular(path).st_size <= 2**20, 'Probe too large')
            data = vm.read_regular(path)
            require(digest(data) == manifest['binaries'][arch][name], 'Different EXE from Windows reference')
            check_pe(data, arch, name)
            if name == 'Game.exe':
                with zipfile.ZipFile(folder.parent / 'Orbit.zip', 'x') as archive:
                    # The review binds the full medium. Wall-clock ZIP timestamps
                    # would make identical binaries look like different builds.
                    archive.writestr(zipfile.ZipInfo(name, (2026, 12, 28, 0, 0, 0)), data)
            (folder / name).write_bytes(data)
    (dest / 'reference.json').write_text(json.dumps(reference, ensure_ascii=False), encoding='utf-8')
    return reference


def package_set(*, older=False, compiler=False, display=False, seamless=False, mono=False):
    sets = [(older, OLDER_PACKAGES), (compiler, BUILD_PACKAGES), (display, DISPLAY_PACKAGES),
            (seamless, WINDOW_PACKAGES), (mono, MONO_PACKAGES)]
    selected = [packages for enabled, packages in sets if enabled]
    require(len(selected) <= 1, 'Expected one pinned package set')
    return selected[0] if selected else PACKAGES


def signatures(db, *, older=False, compiler=False, display=False, seamless=False, mono=False):
    versions = package_set(older=older, compiler=compiler, display=display, seamless=seamless, mono=mono)
    data = vm.read_regular(db)
    expected, snapshot = (OLDER_DB[2], OLDER) if older else (EXTRA, SNAPSHOT)
    require(digest(data) == expected, 'Expected the reviewed extra.db from ' + snapshot)
    result = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as archive:
        for directory, (name, size, sha) in versions.items():
            entry = archive.getmember(directory + '/desc')
            require(entry.isfile() and entry.size < 65536, 'Invalid package entry')
            fields = {}
            for block in archive.extractfile(entry).read().decode('utf-8').strip().split('\n\n'):
                field, _, value = block.partition('\n')
                require(field not in fields, 'Repeated package field')
                fields[field] = value
            require((fields['%FILENAME%'], int(fields['%CSIZE%']), fields['%SHA256SUM%']) == (name, size, sha),
                    'Incorrect Windows QA package metadata')
            sig = base64.b64decode(fields['%PGPSIG%'], validate=True)
            require(sig, 'Missing package signature')
            result[name] = sig
    return result


def download(cache, name, size, expected, *, offline=False):
    entry = (name, size, expected)
    if entry == OLDER_DB:
        routes = [f'{host}/repos/{OLDER}/extra/os/x86_64/extra.db' for host in MIRRORS]
    else:
        require(entry in PACKAGES.values() or entry in OLDER_PACKAGES.values()
                or entry in BUILD_PACKAGES.values() or entry in DISPLAY_PACKAGES.values()
                or entry in WINDOW_PACKAGES.values() or entry in MONO_PACKAGES.values(), 'Unreviewed test package')
        snapshot = OLDER if entry in OLDER_PACKAGES.values() else SNAPSHOT
        package = name.rsplit('-', 3)[0]
        routes = arch_snapshot.package_routes(MIRRORS, snapshot, 'extra', package, name)
    target = cache / name
    if os.path.lexists(target):
        require(vm.safe_regular(target).st_size == size and vm.sha256_file(target) == expected,
                'Invalid cached package: ' + name)
        return target
    require(not offline, 'Missing cached test input: ' + name)
    # The shared downloader verifies SHA-256 and caps the transfer. Also
    # enforce this kit's exact size and private permissions before linking.
    with tempfile.TemporaryDirectory(prefix='.kit-', dir=cache) as work:
        verified = Path(work) / name
        arch_snapshot.fetch(verified, routes, expected, size)
        require(vm.safe_regular(verified).st_size == size, 'Unexpected test archive size: ' + name)
        verified.chmod(0o600)
        os.link(verified, target, follow_symlinks=False)
    return target


def packages(root, dest, *, older=False, compiler=False, display=False, seamless=False, mono=False, offline=False):
    group = dict(older=older, compiler=compiler, display=display, seamless=seamless, mono=mono)
    versions = package_set(**group)
    cache = vm.safe_directory(root / 'cache/arch/windows', create=True)
    db = download(cache, *OLDER_DB, offline=offline) if older else root / 'build/arch/rootfs/var/lib/pacman/sync/extra.db'
    sig = signatures(db, **group)
    for name, size, sha in versions.values():
        cached = download(cache, name, size, sha, offline=offline)
        shutil.copyfile(cached, dest / name)
        require(vm.sha256_file(dest / name) == sha, 'Archive changed during staging')
        (dest / (name + '.sig')).write_bytes(sig[name])


def medium(kit, work, root=vm.ROOT, *, runner=False, profiles=False, desktop=False, archive=None,
           rebuild=False, access=False, history=None, window_access=False, installers=False, integration=False,
           games=False, review=None, compare_only=False, local=False):
    require(not local or (runner and not any((access, rebuild, profiles, desktop, archive, history, window_access,
                                             installers, integration, games, review, compare_only))),
            'Local file tests require a separate offline image')
    require(not compare_only or review is not None, 'Offline comparison requires a runtime review')
    require(review is None or (runner and profiles and not any((access, rebuild, desktop, archive, history,
            window_access, installers, integration, games))), 'Runtime review requires two dedicated test kits')
    require(not games or (runner and not any((access, rebuild, profiles, desktop, archive, history, window_access,
                                             installers, integration))), 'Games need a separate offline image')
    require(not integration or not installers, 'Separate graphical and fault-injection tests')
    installers = installers or integration
    require(not installers or (runner and not any((access, rebuild, profiles, desktop, archive, history, window_access))),
            'Installation tests require a separate offline environment')
    require(not window_access or (runner and not any((access, rebuild, profiles, desktop, archive, history))),
            'Window access tests require a separate offline environment')
    require(not history or (runner and not any((access, rebuild, profiles, desktop, archive))),
            'Historical media require a separate offline test')
    require(not access or (runner and not desktop and not profiles), 'Separate access suite required')
    require(not rebuild or (runner and desktop and not profiles), 'Rebuilding needs the desktop suite')
    dest = work / 'files'
    dest.mkdir()
    if local:
        import arch_windows_local
        reference = arch_windows_local.prepare_images(kit, dest, root)
    elif games:
        import arch_windows_lantern
        reference = arch_windows_lantern.prepare(kit, dest, root)
    else:
        reference = programs(kit, dest, root)
    packages(root, dest, offline=compare_only)
    if profiles:
        require(runner, 'Runtime comparison requires the local runner')
        (dest / 'older').mkdir()
        packages(root, dest / 'older', older=True, offline=compare_only)
        shutil.copyfile(root / 'tools/arch_profiles_guest.py', dest / 'profiles.py')
    shutil.copyfile(root / 'tools/arch_windows_guest.py', dest / 'exercise.py')
    runner_info = None
    if runner:
        import arch_windows_runner
        runner_info = arch_windows_runner.build(root, dest / 'runner', work)
        if review is not None:
            import arch_windows_lantern
            runner_info['review'] = arch_windows_lantern.prepare(review, dest, root)
            shutil.copyfile(root / 'tools/arch_windows_update_guest.py', dest / 'review.py')
        if history:
            import arch_windows_history
            runner_info['history'] = arch_windows_history.prepare(root, history, dest, reference)
        if access:
            import arch_windows_access
            runner_info['permissions'] = arch_windows_access.prepare(root, dest)
        if window_access:
            import arch_windows_x11
            runner_info['window_access'] = arch_windows_x11.prepare(root, dest)
        shutil.copyfile(root / 'tools/arch_runner_guest.py', dest / 'run_tests.py')
        if desktop or installers or games or local:
            import arch_windows_desktop
            runner_info = {'base': runner_info,
                           'with_planner': arch_windows_desktop.build(root, dest / 'runner', work, archive)}
            if local:
                runner_info['local'] = arch_windows_local.prepare(root, dest)
            if games:
                import arch_windows_games
                runner_info['games'] = arch_windows_games.prepare(root, dest)
            if installers:
                import arch_windows_packages
                runner_info['installers'] = arch_windows_packages.prepare(root, dest)
                if integration:
                    import arch_windows_integration
                    runner_info['integration'] = arch_windows_integration.prepare(root, dest)
            if rebuild:
                import arch_windows_rebuild as rebuild_test
                (dest / 'build-tools').mkdir()
                packages(root, dest / 'build-tools', compiler=True)
                runner_info['native_source'] = rebuild_test.prepare(root, dest, work)
    size = '320M' if rebuild else ('224M' if profiles or history or installers else '144M')
    image, checksum = pack(work, dest, size=None if compare_only else size)
    return image, checksum, reference, runner_info


def pack(work, dest, size='144M'):
    files = sorted(f for f in dest.rglob('*') if f.is_file())
    checks = ''.join(f'{vm.sha256_file(f)}  {f.relative_to(dest)}\n' for f in files)
    (dest / 'checksums').write_text(checks, encoding='ascii')
    if size is None:
        return None, vm.sha256_file(dest / 'checksums')
    image = work / 'test.img'
    subprocess.run(['mkfs.ext4', '-q', '-F', '-m', '0', '-d', str(dest), '-L', 'NEKOWINQA',
                    str(image), size], check=True)
    return image, vm.sha256_file(dest / 'checksums')
