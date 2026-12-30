"""Read-only, offline guest media for Wind. Neither Win32 code nor DLLs are loaded on the Linux host."""
import json
import os
from pathlib import Path
import shutil
import subprocess as sp

import arch_graphics_audit as audit
from arch_render_kit import package_rows
from arch_report import require
import arch_snapshot as snapshot
import arch_vm as vm
import windows_wind_report as ref

PACKAGES = ('wine', 'vulkan-swrast', 'vkd3d', 'vulkan-tools')
PLAN = '9bbf77d3117b1623e68bc4315c4fdb3e135882e902293731786df54b35f6fd2a'
# Release asset digests from GitHub. Not Arch packages or package-signing keys.
RELEASES = (
    ('dxvk-3.2.1.tar.gz', 18671440,
     'https://github.com/doitsujin/dxvk/releases/download/v3.2.1/dxvk-3.2.1.tar.gz',
     '18798917339c189a6b310f7f72a52fb85bbffc3b2c947b7934b5d271e522405c'),
    ('vkd3d-proton-3.2.tar.zst', 5739576,
     'https://github.com/HansKristian-Work/vkd3d-proton/releases/download/v3.2/vkd3d-proton-3.2.tar.zst',
     '48c7bec7ce0846d045d97998a66a9d1a34bc7643ef6dae75a3cb81e810d08d9b'),
)
NOTICES = (
    ('dxvk-LICENSE', 1074,
     'https://raw.githubusercontent.com/doitsujin/dxvk/83247ae03db742faee609d31619a86dcdbfe0a3e/LICENSE',
     'a5cb1a6ded7d2d7e92d550ba28edd21be2d1d4044662b399887351023e30ce64'),
    ('vkd3d-proton-AUTHORS', 498,
     'https://raw.githubusercontent.com/HansKristian-Work/vkd3d-proton/16ff748bd71a8662ac993fdf66f79370357608c4/AUTHORS',
     '825ecce7c240aa4824cd80f27640cba19c74f7187b1ecdf8c1a2645ddb4d30c3'),
    ('vkd3d-proton-COPYING', 800,
     'https://raw.githubusercontent.com/HansKristian-Work/vkd3d-proton/16ff748bd71a8662ac993fdf66f79370357608c4/COPYING',
     'f51ad4bf5a3bd2b5f383fe28150b23d01e6f5d7b620b194150e7c6a620c43c1f'),
    ('vkd3d-proton-LICENSE', 26530,
     'https://raw.githubusercontent.com/HansKristian-Work/vkd3d-proton/16ff748bd71a8662ac993fdf66f79370357608c4/LICENSE',
     'dc626520dcd53a22f727af3ee42c770e56c97a64fe3adb063799d8ab032fe551'),
)
LIBRARIES = {
    'x64/d3d11.dll': '6ddc278ea2cab3bc86ccbc82d3d71f38a8c9acc5f5068e3cce8b5ec0f7db761a',
    'x64/d3d12.dll': 'c53ef84c0948df474b71c50c70dfd3e885101af3a5582c276a48e181e760c90b',
    'x64/d3d12core.dll': '9718e470804f3f1bd78fa2cb6af8dbecbb1b2184d2becab35b513723be8a5340',
    'x64/d3d9.dll': '4dfa75535232d7197e20d03a04e4929883d0c8090338cd3d6a9d611d9bedb3db',
    'x64/dxgi.dll': 'eeada6e931a810333c8888dc7eea7195c7ed735ec8f7cebbbbb9ff6eac26e401',
    'x86/d3d11.dll': '4a0d231282b66d2a2f3aabf0c1080439e7bbafd38f008d855e6342ba16e096df',
    'x86/d3d12.dll': '1476aa93b1f6dbc2a0e630a9fee2cc9a6e2ae941a2c77a1a8c711c43a531acc4',
    'x86/d3d12core.dll': '4a41b6d81086ce4501e890bf758c97171029aa314e6b43ad7ff8b7dfa5163ef0',
    'x86/d3d9.dll': 'a55b3977be2d0772acdecab9c8dd77737ca796482cc9153ebd98e4a915bcfa99',
    'x86/dxgi.dll': '2fa0fd986c7dc7991a1a615d91cbe3136af6a32f238ffcd53bb81aea08f5d8f8',
}


def verify_plan(data):
    raw = json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    require(ref.sha(raw) == PLAN, 'Unexpected Wine, VKD3D or Vulkan package versions or signatures')


def stage(base, name, size, urls, digest, download):
    path = base / name
    if download:
        snapshot.fetch(path, urls, digest, size)
    require(vm.safe_regular(path).st_size == size, 'Wrong file size ' + name)
    snapshot.verify_file(path, digest, size)
    return path


def packages(root, folder, cache, download):
    config, repos = audit.pins(root)
    stamp = config['REPOSITORY_SNAPSHOT']
    mirrors = [config['PRIMARY'], config['SECONDARY']]
    raw = audit.sandbox(root, folder, 'pacman', '-Sp', '--needed', '--noconfirm',
                        '--print-format', audit.FORMAT, *PACKAGES)
    rows = package_rows(raw.decode(), 140 * 1024**2)
    require(set(rows) == set(PACKAGES) | {'ntsync-autoload', 'vulkan-mesa-implicit-layers', 'xcb-util-keysyms'}
            and all(entry['repo'] == 'extra' for entry, _ in rows.values()), 'Unexpected dependency closure')
    result = {}
    for name, (entry, sig) in rows.items():
        urls = snapshot.package_routes(mirrors, stamp, entry['repo'], name, entry['filename'])
        cached = stage(cache, name, entry['download'], urls, entry['sha256'], download)
        shutil.copyfile(cached, folder / name, follow_symlinks=False)
        audit.inspect(root, folder, name, entry, sig)
        for suffix in ('', '.sig'):
            (folder / (name + suffix)).rename(folder / (entry['filename'] + suffix))
        result[name] = entry
    data = dict(snapshot=stamp, repos=repos, packages=result)
    verify_plan(data)
    versions = ''.join(f"{name} {entry['version']}\n" for name, entry in sorted(result.items()))
    (folder / 'versions').write_text(versions, encoding='ascii')
    return data


def libraries(root, folder, cache, download):
    assets = {}
    for name, size, url, digest in RELEASES + NOTICES:
        path = stage(cache, name, size, [url], digest, download)
        assets[name] = digest
        if name.endswith(('.gz', '.zst')):
            continue
        dest = folder / 'licenses' / name
        dest.parent.mkdir(exist_ok=True)
        shutil.copyfile(path, dest, follow_symlinks=False)
        require(vm.sha256_file(dest) == digest, 'Changed notice ' + name)

    for target, digest in LIBRARIES.items():
        arch, module = target.split('/')
        is12 = module in ('d3d12.dll', 'd3d12core.dll')
        archive = RELEASES[int(is12)][0]
        variant = 'x32' if not is12 and arch == 'x86' else arch
        member = archive.split('.tar.')[0] + '/' + variant + '/' + module
        # Select a named member. Do not extract an archive tree or execute setup scripts.
        raw = audit.sandbox(root, cache, 'bsdtar', '-xOf', archive, member)
        require(0 < len(raw) < 48*1024**2 and ref.sha(raw) == digest, 'Unexpected library ' + target)
        pe = int.from_bytes(raw[60:64], 'little')
        require(raw[:2] == b'MZ' and raw[pe:pe+4] == b'PE\0\0'
                and int.from_bytes(raw[pe+4:pe+6], 'little') == (0x14c if arch == 'x86' else 0x8664),
                'Unexpected library architecture')
        (folder / 'translations' / arch).mkdir(parents=True, exist_ok=True)
        with (folder / 'translations' / target).open('xb') as f:
            f.write(raw)
    return assets


def prepare(work, root, kit, cache, download=False):
    for path in (work, root, kit, cache):
        vm.safe_directory(path)
        require(path.resolve() == path and path != Path('/') and not str(path).startswith('/mnt/'),
                'Use a Linux working tree and private Linux storage')
    require(os.getuid() and work.stat().st_uid == os.getuid() and not work.stat().st_mode & 0o077
            and not any(work.iterdir()) and cache.stat().st_uid == os.getuid() and not cache.stat().st_mode & 0o077,
            'Use a private working directory and cache')
    original = ref.verify_kit(kit)
    folder = work / 'files'
    folder.mkdir()
    (folder / 'packages').mkdir()
    store = vm.safe_directory(cache / 'pkgs', create=download)
    plan = packages(root, folder / 'packages', store, download)
    assets = libraries(root, folder, vm.safe_directory(cache / 'git', create=download), download)
    for arch, targets in original['binaries'].items():
        (folder / arch).mkdir()
        for name, digest in targets.items():
            dest = folder / arch / name
            shutil.copyfile(kit / arch / 'kit' / name, dest, follow_symlinks=False)
            require(vm.sha256_file(dest) == digest, 'Program changed during staging')
    inputs = {}
    for name in ('windows_wind_pixels.py', 'arch_wind_guest.py', 'arch_video_desktop_guest.py'):
        raw = ref.read(vm.ROOT / 'tools' / name)
        inputs[name] = ref.sha(raw)
        (folder / name).write_bytes(raw)
    files = sorted(p for p in folder.rglob('*') if p.is_file())
    checks = ''.join(f'{vm.sha256_file(p)}  {p.relative_to(folder)}\n' for p in files)
    (folder / 'checksums').write_text(checks, encoding='ascii')
    path = work / 'wind.iso'
    sp.run(['xorriso', '-as', 'mkisofs', '-quiet', '-R', '-V', 'NEKOWIND', '-o', path, folder],
           check=True, timeout=100, stdin=sp.DEVNULL)
    size = vm.safe_regular(path).st_size
    require(84_871_950 < size < 240*1024**2, 'Unexpected Wind media size')
    return path, dict(sha256=vm.sha256_file(path), size=size, plan=plan, assets=assets, inputs=inputs,
                      modules=LIBRARIES, checksums=ref.sha(checks.encode('ascii')), binaries=original['binaries'])
