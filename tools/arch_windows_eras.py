#!/usr/bin/env python3
"""Compare supplied historical media with the reviewed catalog. Never start the media."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import arch_vm as vm
import arch_windows_desktop as desktop
import arch_windows_test as runner
from arch_windows_kit import digest, require, SUITE

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / 'compat/windows/generations.json'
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


def report_input(path, reference):
    data = vm.read_json(path)
    require(data['result'] == 'passed' and data['suite'] == SUITE and data['schema'] == 1
            and data['boots'] == ['bios', 'uefi'] and data['remote'] is False
            and data['windows_guest'] == 'not-tested'
            and data['execution'] == 'NekoOS on QEMU, local Wine, network disabled'
            and data['reference_sha256'] == digest((json.dumps(reference, ensure_ascii=False, indent=2) + '\n').encode())
            and data['binaries'] == reference['fixture']['binaries'], 'Wrong reference or failed run')
    return data


def collect(folder, planner, viewer=None):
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
        row['status'] = 'local-only' if row['local'] == 'passed' else 'identified-only'
    return dict(schema=1, result='passed', scope='media identification and replay of specified evidence',
                catalog_sha256=vm.sha256_file(CATALOG), planner_sha256=vm.sha256_file(planner),
                evidence=evidence, results=results,
                counts={key: sum(r['status'] == key for r in results)
                        for key in ('compared', 'local-only', 'identified-only', 'original-media-required')})


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--media', type=Path, required=True)
    parser.add_argument('--planner', type=Path, required=True, help='Trusted locally built neko executable')
    parser.add_argument('--desktop-report', type=Path, help='Successful --desktop --legacy-archive summary')
    args = parser.parse_args()
    try:
        data = collect(Path(os.path.abspath(args.media)), Path(os.path.abspath(args.planner)), args.desktop_report)
    except (OSError, KeyError, TypeError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f'NEKO_WINDOWS_ERAS_FAILED: {exc}')
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
