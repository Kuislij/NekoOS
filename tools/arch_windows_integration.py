"""Exercise file associations, native Xfce input and per-application recovery."""
import shlex
import shutil

import arch_vm as vm
import arch_windows_kit as kit
from arch_windows_kit import require

SHOTS = {
    'missing': ('no-runtime',),
    'install': ('properties', 'open-with', 'association', 'plan', 'component', 'wizard', 'saved', 'msi', 'restart'),
    'reopen': ('resume', 'updated', 'manager', 'rollback', 'remove'),
}


def prepare(root, dest):
    src = root / 'tools/arch_integration_guest.py'
    target = dest / 'packages/integration.py'
    shutil.copyfile(src, target)
    require(vm.sha256_file(src) == vm.sha256_file(target), 'Integration inputs changed')
    return {'arch_integration_guest.py': vm.sha256_file(target),
            'arch_windows_integration.py': vm.sha256_file(root / 'tools/arch_windows_integration.py')}


def collect(guest, stage, previews):
    require(stage in SHOTS, 'Invalid integration test stage')
    cmd = 'set -euo pipefail\n' + vm.GUEST_HELPERS + '\ndesktop_environment\n' + (
        f'python3 -IBu /mnt/packages/integration.py {stage}\n' + vm.marker_command('NEKO_XFCE_DONE_' + stage))
    guest.send('bash -c ' + shlex.quote(cmd) + ' || ' + vm.marker_command('ARCH_GUEST_FAILED'))
    captured = []
    for label in SHOTS[stage]:
        guest.wait('NEKO_XFCE_SHOT ' + label)
        guest.qmp.screenshot(previews / f'arch-windows-{label}.png')
        captured.append(label)
    guest.wait('NEKO_XFCE_DONE_' + stage)
    marker = 'NEKO_XFCE_EVENT_' + stage + ' '
    events = [vm.parse_json(line[len(marker):], 'Desktop event') for line in guest.content().splitlines()
              if line.startswith(marker)]
    require(len(events) == 1 and events[0]['stage'] == stage, 'Expected one Xfce test record')
    events[0]['previews'] = captured
    return events


def verify(data):
    require(data['boots'] == ['bios', 'uefi'] and data['remote'] is False
            and data['windows_guest'] == 'not-tested'
            and data['execution'] == 'NekoOS on QEMU, local Wine, network disabled'
            and data['qa_packages'] == {name: sha for name, _, sha in
                                        [*kit.PACKAGES.values(), *kit.DISPLAY_PACKAGES.values()]},
            'Wrong guest, package set or boot sequence')
    require([row['stage'] for row in data['events']] == list(SHOTS), 'Wrong integration steps')
    for row in data['events']:
        require(row['uid'] == 1000 and row['previews'] == list(SHOTS[row['stage']]),
                'Incomplete desktop evidence')
    missing, install, reopen = data['events']
    require(missing['refused'] is True and missing['writes'] is False, 'Missing runtime must not execute')
    doc = kit.digest('NekoOS • Привет, мир! 025'.encode())
    require(install['document'] == reopen['document'] == doc and install['associations'] == reopen['associations']
            == ['application/vnd.microsoft.portable-executable', 'application/x-msi']
            and install['previous'] == reopen['restored'] == 'org.xfce.mousepad.desktop'
            and install['selected'] == 'neko-windows-open.desktop', 'File association or document changed across login')
    inputs = data['runner']['installers']
    sources = {'Программы  EXE/Setup.exe': 'Setup1.exe', 'Установка  MSI/Редактор  1.msi': 'Pad-x86-1.msi',
               'Обновление  EXE/Setup.exe': 'Setup2.exe'}
    require(install['sources'] == {path: inputs['media'][name]['sha256'] for path, name in sources.items()}
            and install['requests'] == [['Pad-x64-1.msi', 'ok'], ['NekoSupport.dll', 'ok'], ['Pad-x64-2.msi', 'ok']]
            and all(inputs['editors'][name]['sha256'] == data['binaries']['x64'][name]
                    for name in ('NekoPad.exe', 'NekoPad2.exe')), 'Unexpected desktop installer or download')
    require(install['versions'] == ['1.0', '1.0'] and reopen['versions'] == ['1.1', '1.0', None, None],
            'Incomplete install, update, rollback or removal')
    for phase, checks in ((install, ('properties', 'open_with', 'double_click', 'cancel_exe', 'cancel_component',
                                    'cancel_msi', 'direct_msi', 'wizard', 'saved', 'queue_restart')),
                          (reopen, ('resume', 'same_login', 'launch', 'rollback', 'remove', 'restore_association',
                                    'kept_documents', 'no_launchers'))):
        require(set(phase['checks']) == set(checks) and all(phase['checks'][check] is True for check in checks),
                'Missing Xfce installation checks')
