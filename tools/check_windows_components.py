"""Replay the non-executing dependency inventory on the original compiler outputs."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

import arch_vm as vm
from arch_windows_kit import require

SRC = Path('compat/windows/components')
CATALOG = SRC / 'fixtures/approved.json'
FAMILIES = ('x86', 'x64')


def approved(root, kit):
    raw = json.loads((root / CATALOG).read_bytes())
    require(raw['scope'] == 'offline-qa' and raw['library'] == 'NoteMath.dll', 'Wrong catalogue')
    manifest = kit / 'manifest.json'
    require(vm.safe_regular(manifest).st_size < 16384 and json.loads(manifest.read_bytes()) == raw['fixture'],
            'Use the approved MSVC/Roslyn test outputs only')
    spec = raw['fixture']
    for name, sha in spec['sources'].items():
        require(vm.sha256_file(root / SRC / 'fixtures' / name) == sha, 'Program sources changed')
    for name, sha in spec['outputs'].items():
        path = kit / name
        require(vm.safe_regular(path).st_size < 1024 ** 2 and vm.sha256_file(path) == sha, 'Unexpected sample ' + name)
    return raw


def check_inventory(report, root=vm.ROOT):
    spec = json.loads((root / CATALOG).read_bytes())['fixture']
    require(report['schema'] == 1 and report['fixture'] == spec and
            report['catalog'] == vm.sha256_file(root / CATALOG), 'Invalid fixture or catalogue')
    runs = report['inspections']
    require(set(runs) == {'x86', 'x64', 'managed', 'clr-only', 'mixed', 'mismatch'}, 'Missing inspections')
    for project, data in runs.items():
        require(data['operation'] == 'inspect-only' and data['network'] is False and data['executed'] is False
                and data['install_allowed'] is False and data['provider'] is None and data['download_bytes'] is None,
                'Metadata cannot authorize an installation')
        records = {row['file']: row for row in data['images']}
        require(len(records) == len(data['images']), 'Duplicate program')
        if project in FAMILIES:
            require(set(records) == {'Editor.exe', 'Shared.exe', 'Start.exe'}, 'Missing native client')
            for name, row in records.items():
                require(row['architecture'] == project and row['machine'] == project
                        and row['managed'] is False and row['sha256'] == spec['outputs'][project + '/' + name],
                        'Unexpected target')
                vc = [r for r in row['requirements'] if r['family'] == 'visual-cpp']
                require(len(vc) == int(name != 'Editor.exe') and all(
                    v['component'] == 'vc14' and v['architecture'] == project
                    and v['requested_version'] is None and v['evidence'] == 'load/vcruntime140.dll' for v in vc),
                    'Wrong Visual C++ inference')
                expected_manifest = 'Start.exe.manifest' if name == 'Start.exe' else 'resource/manifest/1'
                require(any(r['component'] == 'Microsoft.Windows.Common-Controls'
                            and r['requested_version'] == '6.0.0.0' and r['evidence'] == expected_manifest
                            for r in row['requirements']), 'Missing embedded or external assembly declaration')
                require(('minimum-vc-runtime-version' in row['unknown']) == bool(vc)
                        and 'runtime-only-library-requests' in row['unknown'], 'Missing uncertainty')
                if name != 'Start.exe':
                    require(dict(name='notemath.dll', when='delay-load', local='not-selected') in row['imports'],
                            'Missed a delayed dependency')
        elif project in ('managed', 'clr-only'):
            require(set(records) == {'Classic.exe', 'Modern.dll'}, 'Missing a managed file')
            for name, family, version, arch in (('Classic.exe', 'dotnet-framework', '4.8', 'anycpu'),
                                                ('Modern.dll', 'dotnet', '8.0.0', 'x64')):
                row = records[name]
                require(row['managed'] is True and row['architecture'] == arch and
                        row['sha256'] == spec['outputs']['managed/' + name], 'Wrong managed assembly')
                if project == 'clr-only':
                    require('clr-family-and-version' in row['unknown'] and
                            not any(r['family'].startswith('dotnet') for r in row['requirements']),
                            'A CLR header alone is insufficient')
                else:
                    require(any(r['family'] == family and r['requested_version'] == version
                                and r['architecture'] == arch for r in row['requirements']),
                            'Incorrect runtime configuration')
        else:
            require(set(records) == {'Start.exe', 'Editor.exe', 'NoteMath.dll'}
                    and records['Start.exe']['architecture'] == 'x86' and records['Editor.exe']['architecture'] == 'x64'
                    and records['Start.exe']['sha256'] == spec['outputs']['x86/Start.exe']
                    and records['Editor.exe']['sha256'] == spec['outputs']['x64/Editor.exe'], 'Mixed installer and child')
            arch = 'x64' if project == 'mixed' else 'x86'
            status = 'same-architecture-unverified' if project == 'mixed' else 'different-architecture'
            require(records['NoteMath.dll']['sha256'] == spec['outputs'][arch + '/v1/NoteMath.dll']
                    and dict(name='notemath.dll', when='delay-load', local=status) in records['Editor.exe']['imports']
                    and ('incompatible-local-dll' in records['Editor.exe']['unknown']) == (project == 'mismatch'),
                    'Local file not distinguished from a usable component')
    require(report['refusals'] == ['alias', 'symbolic-link', 'hard-link', 'truncated-pe', 'orphan-config'],
            'Missing control cases')


def inspect(root, kit, program, work):
    catalogue = approved(root, kit)
    report = dict(schema=1, fixture=catalogue['fixture'], catalog=vm.sha256_file(root / CATALOG),
                  inspections={}, refusals=[])
    scans = report['inspections']

    def scan(name, paths):
        p = subprocess.run([program, '--', *paths], check=True, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, timeout=15)
        scans[name] = json.loads(p.stdout)

    def rejected(name, paths):
        p = subprocess.run([program, '--', *paths], capture_output=True, timeout=15, stdin=subprocess.DEVNULL)
        require(p.returncode == 2 and p.stderr and not p.stdout, 'Unexpected success: ' + name)
        report['refusals'].append(name)

    for arch in FAMILIES:
        scan(arch, [kit / arch / name for name in ('Editor.exe', 'Shared.exe', 'Start.exe', 'Start.exe.manifest')])
    managed = kit / 'managed'
    assemblies = [managed / 'Classic.exe', managed / 'Modern.dll']
    scan('managed', [*assemblies, managed / 'Classic.exe.config', managed / 'Modern.runtimeconfig.json'])
    scan('clr-only', assemblies)
    chosen = [work / name for name in ('Start.exe', 'Editor.exe', 'NoteMath.dll')]
    shutil.copyfile(kit / 'x86/Start.exe', chosen[0])
    shutil.copyfile(kit / 'x64/Editor.exe', chosen[1])
    for case, arch in (('mixed', 'x64'), ('mismatch', 'x86')):
        shutil.copyfile(kit / arch / 'v1/NoteMath.dll', chosen[2])
        scan(case, chosen)
    temp = work / 'start.exe'
    shutil.copyfile(chosen[0], temp)
    rejected('alias', [chosen[0], temp])
    temp.unlink()
    temp.symlink_to(chosen[1])
    rejected('symbolic-link', [temp])
    temp.unlink()
    temp.hardlink_to(chosen[1])
    rejected('hard-link', [temp])
    temp.unlink()
    temp.write_bytes(chosen[0].read_bytes()[:512])
    rejected('truncated-pe', [temp])
    rejected('orphan-config', [assemblies[1], managed / 'Classic.exe.config'])
    check_inventory(report, root)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--verify', type=Path)
    mode.add_argument('--kit', type=Path)
    args = parser.parse_args()
    root = vm.ROOT
    if args.verify:
        check_inventory(json.loads(args.verify.read_bytes()))
        print('NEKO_COMPONENT_INVENTORY_VERIFIED')
        return
    base = vm.safe_directory(args.kit)
    logs = vm.safe_directory(root / 'build/logs', create=True)
    target = vm.safe_directory(root / SRC.parent / 'target', create=True)
    subprocess.run(['cargo', 'build', '--frozen', '-j1', '--target-dir', target],
                   check=True, cwd=root / SRC, timeout=600)
    with tempfile.TemporaryDirectory(prefix='win-deps-', dir=root / 'build') as name:
        report = inspect(root, base, target / 'debug/neko-component-plan', Path(name))
        with vm.open_guarded_log(logs / 'arch-windows-component-inspection.json') as stream:
            stream.write((json.dumps(report, indent=2, ensure_ascii=False) + '\n').encode())
    print('NEKO_COMPONENT_INVENTORY_PASSED')


if __name__ == '__main__':
    main()
