"""Reference and read-only media for our offline Win32 game, never an association rule."""
import json
import re
import zipfile

import arch_vm as vm
from arch_windows_kit import ARCHES, check_pe, digest, require

SUITE = 'neko-lantern-1'
SOURCES = ('fixture.h', 'games/lantern.c', 'games/install.c')
PROGRAMS = ('Game.exe', 'Setup.exe')
SEASONS = {'x86': 'Весна', 'x64': 'Зима'}


def expected(arch):
    result = {name: dict(argument=argument, exit=code) for name, argument, code in (
        ('missing-part', '--install', 2), ('cancel', '--cancel', 1223), ('install', '--install', 0))}
    for kind in ('portable', 'installed'):
        for event, argument, position in (('first', '--first', '1 2'), ('second', '--second', '2 3'),
                                          ('reopen', '--verify', '2 3')):
            data = f'Lantern 1.0\n{SEASONS[arch]}\n{position}\n'.encode()
            result[kind + '-' + event] = dict(argument=argument, exit=0, save_sha256=digest(data))
    return result


def verify(reference, manifest, root=vm.ROOT):
    require(reference.get('result') == 'passed' and reference.get('environment') == 'windows-host'
            and reference.get('fixture') == manifest and reference.get('schema') == 1
            and manifest.get('schema') == 1 and manifest.get('suite') == SUITE, 'Expected a Windows game reference')
    require(reference.get('samples') == {a: expected(a) for a in ARCHES}, 'Incomplete Win32 results or wrong progress')
    require(manifest.get('sources') == {path: vm.sha256_file(root / 'compat/windows/probes' / path)
                                        for path in SOURCES}, 'Rebuild game and installer after source changes')
    images = manifest.get('binaries', {})
    require(set(images) == set(ARCHES) and all(set(images[a]) == set(PROGRAMS) for a in ARCHES),
            'Missing Win32 images')
    hashes = [images[a][name] for a in ARCHES for name in PROGRAMS]
    require(all(re.fullmatch('[a-f0-9]{64}', value) for value in hashes) and len(set(hashes)) == 4,
            'Invalid game image digests')


def write_archive(path, game, season):
    """Use Windows paths relative to a single folder and explicitly encode non-ASCII names."""
    with zipfile.ZipFile(path, 'x', compression=zipfile.ZIP_DEFLATED) as out:
        for name, data in {'.neko-test-root': b'NekoOS QA 1', 'Game.exe': game,
                           'Data/Карта  01.txt': season.encode()}.items():
            info = zipfile.ZipInfo('Мир  ' + season + '/' + name, date_time=(2026, 12, 29, 0, 0, 0))
            info.create_system = 0
            info.external_attr = 0x20
            out.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)


def prepare(kit, dest, root=vm.ROOT):
    """Only copy our four freshly verified test binaries, never local saves or other files."""
    reference = vm.read_json(kit / 'reference.json')
    manifest = vm.read_json(kit / 'manifest.json')
    verify(reference, manifest, root)
    for arch in ARCHES:
        folder = dest / 'lantern' / arch
        folder.mkdir(parents=True)
        for name in PROGRAMS:
            source = kit / arch / 'kit' / name
            require(vm.safe_regular(source).st_size <= 2**20, 'Game test image too large')
            data = vm.read_regular(source)
            require(digest(data) == manifest['binaries'][arch][name], 'Game test image changed since Windows run')
            check_pe(data, arch, name, gui_setup=True)
            (folder / name).write_bytes(data)
            if name == 'Game.exe':
                write_archive(folder / 'game.zip', data, SEASONS[arch])
    (dest / 'lantern/reference.json').write_text(json.dumps(reference, ensure_ascii=False), encoding='utf-8')
    return reference
