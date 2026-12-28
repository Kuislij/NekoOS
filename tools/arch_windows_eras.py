#!/usr/bin/env python3
"""Compare supplied historical media with the reviewed catalog. Never start the media."""
import argparse
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

import arch_vm as vm
import arch_windows_desktop as desktop
import arch_windows_history as historical
import arch_windows_test as runner
from arch_windows_kit import digest, require, SUITE

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / 'compat/windows/generations.json'
WIN16 = ROOT / 'compat/windows/win16.json'
PYTHON_101 = ROOT / 'compat/windows/historical-101.json'
REFERENCE = ROOT / 'docs/validation/windows-reference-2026-12-28.json'
RUNNER = ROOT / 'docs/validation/windows-runner-2026-12-28.json'


def inspect(planner, path, item):
    """Compare the digest returned by the parser as well as that of the local media."""
    expected = item.get('member_sha256', item['sha256'])
    fmt = 'pe-console' if item.get('member') else item['installer']
    proc = subprocess.run([planner, 'plan', '--json', '--', path], capture_output=True, timeout=16,
                          stdin=subprocess.DEVNULL, check=True)
    data = vm.parse_json(proc.stdout, 'local plan')
    require(data['schema'] == 1 and data['sha256'] == expected and data['format'] == fmt
            and data['machine'] == item['architecture'] and data['suffix_matches'] is True
            and data['kind'] == ('installer' if fmt == 'msi' else 'unknown')
            and all(data[k] is False for k in ('automatic_download', 'windows_guest',
                                               'can_launch', 'verified_build'))
            and data['confirmation'] is None, 'Unexpected classification or execution permission')
    return {k: data[k] for k in ('format', 'machine', 'kind', 'size', 'sha256', 'can_launch')}


def identify_101(folder, planner, include_dos=True):
    """Keep the original 1994 DOS build and Windows 3.1 build distinct."""
    spec = vm.read_json(PYTHON_101)
    expected = [('qwpython.exe', 'win16-ne'), ('16python.exe', 'dos-mz')]
    require(spec['schema'] == 1 and [(r['program'], r['format']) for r in spec['entries']] == expected,
            'Unexpected Python 1.0.1 files')
    result = []
    with tempfile.TemporaryDirectory() as work:
        for item in spec['entries']:
            if not include_dos and item['format'] == 'dos-mz':
                continue
            require(item['material'] == item['program'] + '.gz', 'Invalid release filename')
            source = folder / item['material']
            require(vm.safe_regular(source).st_size == item['size'] < 2**20, 'Incorrect size of ' + source.name)
            payload = vm.read_regular(source)
            data = historical.uncompress(payload, item)
            path = Path(work) / item['program']
            with path.open('xb') as f:
                f.write(data)
            observed = inspect(planner, path, {'installer': item['format'], 'architecture': item['architecture'],
                                               'sha256': item['program_sha256']})
            result.append(dict(target=item['target'], material=item['material'], version=spec['edition'],
                               status='identified-only', observed=observed, local='not-tested',
                               windows_reference='missing', cpu_emulation='not-tested', windows_guest='not-tested'))
    return result


def fixed_member(payload, name, expected):
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        require(archive.namelist().count(name) == 1, 'Expected exactly one ' + name)
        size = archive.getinfo(name).file_size
        require(size == expected['size'] and 0 < size < 4 * 2**20, 'Incorrect size of ' + name)
        data = archive.read(name)
    require(len(data) == size and digest(data) == expected['sha256'], 'Incorrect contents of ' + name)
    return data


def identify_win16(folder, planner):
    """This later Win16 release is not a substitute for the original Windows 3.1 application."""
    spec = vm.read_json(WIN16)
    require(spec['schema'] == 1 and spec['material'] == 'tc16v658.zip', 'Unrecognised Win16 fixture')
    source = folder / spec['material']
    require(vm.safe_regular(source).st_size == spec['size'] == 1718422, 'Unexpected Win16 archive size')
    payload = vm.read_regular(source)
    require(digest(payload) == spec['sha256'], 'Wrong Win16 archive')
    members = spec['members']
    inner = fixed_member(payload, 'INSTALL.BIN', members['INSTALL.BIN'])
    observed = {}
    with tempfile.TemporaryDirectory() as work:
        for name, archive in [('INSTALL.EXE', payload), ('TCMD16.EXE', inner)]:
            data = fixed_member(archive, name, members[name])
            path = Path(work) / name
            with path.open('xb') as f:
                f.write(data)
            observed[name] = inspect(planner, path, {'installer': 'win16-ne', 'architecture': 'x86-16',
                                                     'sha256': members[name]['sha256']})
    return {'material': spec['material'], 'target': spec['target'], 'edition': spec['edition'],
            'archive_date': spec['archive_date'], 'status': 'identified-only', 'observed': observed,
            'supplementary': True, 'local': 'not-tested', 'windows_reference': 'missing'}


def report_input(path, reference):
    data = vm.read_json(path)
    require(data['result'] == 'passed' and data['suite'] == SUITE and data['schema'] == 1
            and data['boots'] == ['bios', 'uefi'] and data['remote'] is False
            and data['windows_guest'] == 'not-tested'
            and data['execution'] == 'NekoOS on QEMU, local Wine, network disabled'
            and data['reference_sha256'] == digest((json.dumps(reference, ensure_ascii=False, indent=2) + '\n').encode())
            and data['binaries'] == reference['fixture']['binaries'], 'Wrong reference or failed run')
    return data


def collect(folder, planner, viewer=None, history=None, win16=False, python101=False):
    vm.safe_directory(folder)
    vm.safe_regular(planner)
    catalog = vm.read_json(CATALOG)
    require(catalog['schema'] == 1, 'Unknown generation schema')
    reference = vm.read_json(REFERENCE)
    normal = report_input(RUNNER, reference)
    runner.verify_runner(normal['events'], reference)
    evidence = {'reference': vm.sha256_file(REFERENCE), 'runner': vm.sha256_file(RUNNER)}
    if viewer:
        check = report_input(viewer, reference)
        desktop.verify(check['events'], reference, True)
        tools = check['runner']['with_planner']
        require(tools['archive_sha256'] == desktop.ZIP and tools['files']['7za.exe']['sha256'] == desktop.ARCHIVER,
                'Viewer used other historical media')
        evidence['desktop'] = vm.sha256_file(viewer)
    outcomes = {}
    if history:
        source = report_input(history, reference)
        require(source['history_suite'] == historical.SUITE and source['runner']['history'] ==
                {key: vm.sha256_file(ROOT / key) for key in historical.INPUTS}, 'Different historical test inputs')
        historical.verify(source['events'], reference)
        outcomes = {r['material']: r for r in source['events'] if r['stage'] == 'reopen'}
        evidence['history'] = vm.sha256_file(history)
    results = []
    for item in catalog['entries']:
        name = item['material']
        require(name and Path(name).name == name and name not in ('.', '..'), 'Invalid media name')
        row = dict(target=item['target'], material=name, local='not-tested', windows_reference='missing',
                   windows_guest='not-tested', cpu_emulation='not-tested')
        results.append(row)
        if name == 'original-media-required':
            row.update(status=name)
            continue
        if name == SUITE:
            for arch, binaries in item['binaries'].items():
                require(all(normal['binaries'][arch][p] == h for p, h in binaries.items()), 'Different native build')
            row.update(status='compared', local='passed', windows_reference=reference['build'])
            continue
        path = folder / name
        require(vm.safe_regular(path).st_size == item['size'] and vm.sha256_file(path) == item['sha256'],
                f'Unexpected original media: {name}')
        if 'member' in item:
            require(item['member'] == '7za.exe' and item['member_sha256'] == desktop.ARCHIVER
                    and item['sha256'] == desktop.ZIP, 'Unreviewed member')
            with tempfile.TemporaryDirectory() as work:
                desktop.legacy(path, Path(work))
                row['observed'] = inspect(planner, Path(work) / item['member'], item)
            if viewer:
                row['local'] = 'passed'
        else:
            row['observed'] = inspect(planner, path, item)
        if name in outcomes:
            event = outcomes[name]
            require(event['installer'] == item['sha256'], 'Different installation media')
            row.update(local='passed' if event['unicode_path'] else 'partial',
                       program_sha256=event['executable'], interpreter_sha256=event['library'],
                       runtime=event['runtime'], document_sha256=event['document_sha256'],
                       unicode_path=event['unicode_path'], uninstalled=event['uninstalled'],
                       removal=event['removal'], retained=event['retained'])
        row['status'] = 'local-only' if row['local'] == 'passed' else 'identified-only'
        if row['local'] == 'partial':
            row['status'] = 'partial'
    counts = ('compared', 'local-only', 'identified-only', 'original-media-required')
    if viewer:
        require(tools['files']['neko']['sha256'] == vm.sha256_file(planner), 'Other planner used in desktop run')
    extra = {}
    if history:
        counts += ('partial',)
    if win16:
        extra['supplementary'] = [identify_win16(folder, planner)]
        evidence['win16_catalog'] = vm.sha256_file(WIN16)
    if python101 or history:
        windows, *others = identify_101(folder, planner, include_dos=python101)
        require(results[0]['target'] == windows['target'] and results[0]['status'] == 'original-media-required',
                'Unexpected first generation')
        extra.setdefault('supplementary', []).extend([results[0], *others])
        if history:
            event = outcomes[windows['material']]
            require(event['executable'] == windows['observed']['sha256'], 'Different Win16 program')
            windows.update(status='partial', local='partial', runtime=event['runtime'], window=event['window'],
                           document_sha256=event['document_sha256'], unicode_path=event['unicode_path'],
                           uninstalled=event['uninstalled'], removal=event['removal'])
        results[0] = windows
        evidence['python101_catalog'] = vm.sha256_file(PYTHON_101)
    return dict(schema=1, result='passed', scope='media identification and replay of specified evidence',
                catalog_sha256=vm.sha256_file(CATALOG), planner_sha256=vm.sha256_file(planner),
                evidence=evidence, results=results, **extra,
                counts={k: sum(row['status'] == k for row in results) for k in counts})


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--media', type=Path, required=True)
    parser.add_argument('--planner', type=Path, required=True, help='Trusted locally built neko executable')
    parser.add_argument('--desktop-report', type=Path, help='Successful --desktop --legacy-archive summary')
    parser.add_argument('--history-report', type=Path, help='Successful --history summary')
    parser.add_argument('--win16', action='store_true', help='Also identify both Win16 executables from tc16v658.zip')
    parser.add_argument('--python101', action='store_true', help='Compare the 1994 Python Win16 and DOS binaries')
    args = parser.parse_args()
    try:
        data = collect(Path(os.path.abspath(args.media)), Path(os.path.abspath(args.planner)), args.desktop_report,
                       args.history_report, args.win16, args.python101)
    except (OSError, EOFError, KeyError, TypeError, RuntimeError, ValueError,
            zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        sys.exit(f'NEKO_WINDOWS_ERAS_FAILED: {exc}')
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
