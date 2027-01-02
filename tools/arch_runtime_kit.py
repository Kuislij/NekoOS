"""Inputs for #65/#69. Nothing from Valve or the game is unpacked on the host or shipped."""
import io
import json
import os
from pathlib import Path
import re
import zipfile

import arch_openttd_kit as bases
import arch_render_kit as packages
from arch_report import require
import arch_steam_test as steam
import arch_vm as vm
import arch_wsl_report as wsl

VERSION = '3.0.20261110.268881'
RUNTIME = 'https://repo.steampowered.com/steamrt-images-sniper/snapshots/' + VERSION + '/'
INPUTS = {
    'runtime': (RUNTIME + 'SteamLinuxRuntime_sniper.tar.xz', 194943584,
                '9dc42df7e39c751017b19f7e7bca13bbc500f9d54c48abe1184225dfbcec8d4b'),
    'game': ('https://cdn.openttd.org/openttd-releases/15.3/openttd-15.3-linux-generic-amd64.tar.xz', 23046700,
             'f49eb25d61b00f8f4d332fee02b530ad75552d1efb8f2bb01e7ca5e6540fe059'),
    'graphics': (bases.ORIGIN + bases.INPUTS[2][0], *bases.INPUTS[2][1:3]),
    'sound': (bases.ORIGIN + bases.INPUTS[3][0], *bases.INPUTS[3][1:3]),
}
PROGRAM = '276d5b698a6b706154f3af588f6f885b3aebe518f4ecc8f869abf71383b1904c'
VALVE = {
    'run': '0bd13d6b0f342d5d2980c0ba6d4cca2422a799bb96c79cfef623be829543284b',
    'VERSIONS.txt': '4f24792cf0342f416a5d37087c2b448a41d25fb6412c02db5e109b2f0b9a3c1f',
    '_v2-entry-point': 'ab9beb61c7c614caeb53e70ea0f4a1736d18b71eacb907ab09832db53cf6e46d',
    'pressure-vessel/bin/steam-runtime-system-info': 'c5a6c7a01effe8d4c5a01c9736300ef1e87d7346ca89f8c306e95193f8c521d8',
    'pressure-vessel/libexec/steam-runtime-tools-0/i386-linux-gnu-check-vulkan':
        '4585785a07ea14de76d77738d64e0274b60f0676b1d39592ae3467f1470622f7',
    'pressure-vessel/libexec/steam-runtime-tools-0/x86_64-linux-gnu-check-vulkan':
        '096e25afdeeb9e28cbada424914040a420a6bbc507425a23f9bc5a7ea1113943',
}


def expected(sources=None):
    pair = wsl.reviewed_helpers(sources) if sources is not None else wsl.WINDOW_HELPERS
    probes = {'probe': pair['64'], 'probe32': pair['32']}
    return dict(inputs={k: dict(size=n, sha256=h) for k, (_, n, h) in INPUTS.items()},
                bases={name: dict(size=n, sha256=h) for name, (n, h) in bases.BASESETS.items()},
                program=PROGRAM, helpers=probes, valve=VALVE, version=VERSION)


def prepare(work, cache, *, inputs=INPUTS):
    if cache is not None:
        cache = vm.safe_directory(cache)
        require(not str(cache).startswith('/mnt/') and cache != Path('/'), 'Use a local Linux package cache')
    for key, (url, size, digest) in inputs.items():
        name = Path(url).name
        source = cache / name if cache else None
        if source is not None:
            require(vm.safe_regular(source).st_size == size, 'Unexpected archive: ' + name)
        dest = work / key
        require(not os.path.lexists(dest), 'Expected a fresh staging directory')
        packages.stage(dest, [url], digest, size, source)
        require(vm.safe_regular(dest, writable=True).st_size == size, 'Unexpected download size')
        dest.chmod(0o644)  # guest standard user must be able to read it, host parent stays private


def program(root):
    return guest_zip(root, 'arch_runtime_guest', expected())


def guest_zip(root, entry, record):
    """Use -I and a self-contained zip application instead of importing from a user directory."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as bundle:
        for module, name in ((entry, '__main__'), ('arch_steam_guest', 'arch_steam_guest')):
            bundle.writestr(zipfile.ZipInfo(name + '.py'), vm.read_regular(root / f'tools/{module}.py'))
        bundle.writestr(zipfile.ZipInfo('expected.json'), json.dumps(record, sort_keys=True))
    return buffer.getvalue()


def install(work, manager, *, inputs=INPUTS):
    """Only copy to the never-booted temporary HOME, before the first graphical sign-in."""
    with manager.locked_state():
        for key, (_, size, digest) in inputs.items():
            src = work / key
            require(vm.safe_regular(src, writable=True).st_size == size and vm.sha256_file(src) == digest,
                    'Test archive changed before transfer')
            steam.disk_tool(work, manager, 'debugfs', '-w', '-R', f'write {key} /{key}')
            info = steam.disk_tool(work, manager, 'debugfs', '-R', 'stat /' + key)
            length = re.search(rb'\bSize: *(\d+)', info)
            require(b'Type: regular' in info and length and int(length[1]) == size, 'Incomplete trial transfer')
