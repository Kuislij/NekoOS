"""Package and check known installation media for two offline NekoOS boots."""
import gzip
import io
import json
from pathlib import Path
import shutil

import arch_vm as vm
from arch_windows_kit import digest, require

CATALOG = 'compat/windows/generations.json'
PROGRAMS = 'compat/windows/historical-python.json'
QUICKWIN = 'compat/windows/historical-101.json'
GUEST = 'tools/arch_history_guest.py'
HOST = 'tools/arch_windows_history.py'
INPUTS = (CATALOG, PROGRAMS, QUICKWIN, HOST, GUEST)
MEDIA = ('python-2.5.msi', 'python-3.4.2.amd64.msi', 'py152.exe')
SUITE = 'neko-python-history-1'


def specs(root, reference):
    entries = vm.read_json(root / CATALOG)['entries']
    cases = vm.read_json(root / PROGRAMS)
    rows = cases['programs']
    require(cases['schema'] == 1 and cases['suite'] == SUITE and cases['catalog'] == 'generations.json'
            and tuple(row['material'] for row in rows) == MEDIA, 'Unexpected Python suite')
    for row in rows:
        filename = row['material']
        found = [item for item in entries if item['material'] == filename]
        require(len(found) == 1, 'Expected exactly one catalog entry')
        record = found[0]
        require(record['candidate'] == 'Python' and record['architecture'] == row['architecture']
                and record['edition'].split()[0] == row['version']
                and 0 < record['size'] <= 32 * 2**20
                and (record['installer'] == 'msi') == ('product' in row), 'Mismatched or unsafe release')
        row.update(sha256=record['sha256'], size=record['size'],
                   probe_sha256=reference['fixture']['binaries'][row['architecture']]['Probe.exe'])
    portable = vm.read_json(root / QUICKWIN)
    entry = portable['entries'][0]
    require(portable['schema'] == 1 and portable['edition'] == '1.0.1' and
            entry['program'] == 'qwpython.exe' and entry['material'] == 'qwpython.exe.gz'
            and entry['architecture'] == 'x86-16' and entry['format'] == 'win16-ne'
            and entry['installer'] == 'none' and 0 < entry['size'] < 2**20
            and 0 < entry['program_size'] < 2**20, 'Expected QuickWin, not the DOS build')
    return [*rows, dict(entry, version=portable['edition'], exe_sha256=entry['program_sha256'])]


def uncompress(payload, spec):
    require(len(payload) == spec['size'] < 2**20 and digest(payload) == spec['sha256'],
            'Unexpected Python 1.0.1 archive')
    with gzip.GzipFile(fileobj=io.BytesIO(payload)) as archive:
        data = archive.read(2**20 + 1)
    require(len(data) == spec['program_size'] <= 2**20 and digest(data) == spec['program_sha256'],
            'Unexpected Python 1.0.1 executable')
    return data


def prepare(root, folder, dest, reference):
    rows = specs(root, reference)
    vm.safe_directory(folder)
    target = dest / 'historical'
    target.mkdir()
    for row in rows:
        name = row['material']
        source = folder / name
        require(vm.safe_regular(source).st_size == row['size'], 'Unexpected size of ' + name)
        data = vm.read_regular(source)
        require(len(data) == row['size'] and digest(data) == row['sha256'], 'Wrong original installer ' + name)
        if row.get('format') == 'win16-ne':
            data = uncompress(data, row)
            name = row['program']
        with (target / name).open('xb') as out:
            out.write(data)
    shutil.copyfile(root / GUEST, dest / 'history.py')
    (dest / 'history.json').write_text(json.dumps(rows, sort_keys=True), encoding='ascii')
    return {path: vm.sha256_file(root / path) for path in INPUTS}


def collect(guest, stage):
    require(stage in ('install', 'reopen'), 'Unknown test stage')
    guest.check('desktop_environment\npython3 -IBu /mnt/history.py ' + stage, 'NEKO_HISTORY_COMPLETE')
    return [dict(vm.parse_json(line.split(' ', 1)[1], 'Historical result'), stage=stage)
            for line in guest.content().splitlines() if line.startswith('NEKO_WIN_EVENT ')]


def verify(events, reference, root=vm.ROOT):
    rows = specs(root, reference)
    require(len(events) == 2 * len(rows), 'Both sessions and all four releases are required')
    sample = digest('NekoOS • Привет, мир! — изменено в Python'.encode())
    for i, stage in enumerate(('install', 'reopen')):
        install = stage == 'install'
        codes = ('create', 'setup', 'edit') if install else ('reopen', 'uninstall', 'after')
        for index, row in enumerate(rows):
            item = events[i * len(rows) + index]
            wise = row['material'] == 'py152.exe'
            expected = dict(stage=stage, material=row['material'], version=row['version'], runtime='wine-11.18-1',
                            architecture=row['architecture'], executable=row['exe_sha256'], document_sha256=sample,
                            unicode_path='product' in row, uninstalled=not (install or wise), launch='neko run')
            if row.get('format') == 'win16-ne':
                expected.update(archive=row['sha256'], window='winevdm.exe',
                                codes={'edit' if install else 'reopen': 0},
                                removal='pending' if install else 'portable-exe')
            else:
                expected.update(installer=row['sha256'], library=row['library_sha256'],
                                codes={key: 0 for key in codes},
                                removal='pending' if install else 'executable-only' if wise else 'exe-and-dll',
                                retained=['python15.dll', 'UNWISE.EXE', 'INSTALL.LOG'] if wise and not install else [])
            require(item == expected and all(type(value) is int for value in item['codes'].values())
                    and item['uninstalled'] is expected['uninstalled'] and item['unicode_path'] is ('product' in row),
                    'Wrong interpreter, exit status, document or phase')
