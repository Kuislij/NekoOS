#!/usr/bin/env python3
"""Compare a trusted local Windows QA build with two offline NekoOS boots."""
import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

import arch_vm as vm
import arch_windows_kit as kit
from arch_windows_kit import require

ROOT = vm.ROOT
CASES = ('arguments', 'binary', 'wide', 'create', 'no-clobber', 'original', 'install', 'edit', 'read',
         'play', 'load', 'update', 'reopen', 'remove', 'uninstalled-document', 'uninstalled-save')

MOUNT = r'''
test "$(id -u)" = 1000
test "$(ls -1 /sys/class/net)" = lo
test "$(cat /sys/block/vdb/ro)" = 1
printf 'neko\n' | sudo -S -p '' mount -t ext4 -o ro,nosuid,nodev,noexec,noload /dev/vdb /mnt
cd /mnt
echo '@SHA@  checksums' | sha256sum -c -
sha256sum -c checksums
'''

INSTALL = r'''
export LC_ALL=C
test ! -e /usr/bin/wine
test ! -e "$HOME/windows-qa"
pacman -Q | sort > "$HOME/windows-before"
printf '[options]\nSigLevel = Required TrustedOnly\nLocalFileSigLevel = Required TrustedOnly\n' |
    sudo -n tee /run/neko-win-qa.conf > /dev/null
sudo -n pacman --config /run/neko-win-qa.conf --noconfirm -U -- /mnt/*.pkg.tar.zst
pacman -Q | sort > "$HOME/windows-after"
test "$(comm -23 "$HOME/windows-before" "$HOME/windows-after")" = ''
test "$(comm -13 "$HOME/windows-before" "$HOME/windows-after")" = "$(printf 'ntsync-autoload 1-1\nwine 11.18-1\n')"
'''

CHECK = r'''
test "$(pacman -Q wine)" = 'wine 11.18-1'
test "$(pacman -Q ntsync-autoload)" = 'ntsync-autoload 1-1'
LC_ALL=C pacman -Q | LC_ALL=C sort | cmp "$HOME/windows-after" -
test "$(ls -1 /sys/class/net)" = lo
'''


def evaluate(events, reference):
    """Do not count matching exits alone or a truncated Windows result as full parity."""
    differences = []
    matches = 0
    for arch in kit.ARCHES:
        obs = [item for item in events if item.get('arch') == arch]
        cases = [item for item in obs if 'case' in item]
        expected = reference['samples'][arch]
        require([i['case'] for i in cases] == list(CASES) and set(expected['cases']) == set(CASES),
                'Incomplete or duplicated test cases')
        runtimes = [item for item in obs if 'runtime' in item]
        require(len(runtimes) == 1 and runtimes[0]['archive_extracted'] and not runtimes[0]['executable_bit'],
                'Missing runtime evidence')
        documents = [item for item in obs if 'document_sha256' in item]
        require(len(documents) == (4 if arch == 'x64' else 3), 'Missing save checkpoints')
        for d in documents:
            require(all(d[key] == expected[key] for key in ('document_sha256', 'save_sha256')),
                    'Document or saved game changed')
        for case in cases:
            name = case['case']
            target = expected['cases'][name]
            observed = case['observed']
            if target == observed:
                matches += 1
                continue
            limited = name == 'wide' and target['exit'] == 4660 and observed == dict(target, exit=52)
            differences.append({'arch': arch, 'case': name, 'expected': target, 'observed': observed,
                                'reason': 'low-byte' if limited else 'unexplained'})
    windows = [(i['arch'], i['window']) for i in events if 'window' in i]
    require(windows == [('x64', 'NekoPad.exe'), ('x64', 'Game.exe')], 'Missing local windows')
    return matches, differences


def collect(guest, stage, previews):
    cmd = 'set -euo pipefail\n' + vm.GUEST_HELPERS + '\ndesktop_environment\n' + (
        f'python3 -IBu /mnt/exercise.py {stage}\n' + vm.marker_command('NEKO_WIN_COMPLETE'))
    guest.send('bash -c ' + shlex.quote(cmd) + ' || ' + vm.marker_command('ARCH_GUEST_FAILED'))
    if stage == 'install':
        guest.wait('NEKO_WINDOWS_VISIBLE')
        guest.qmp.screenshot(previews / 'arch-windows-local.png')
        guest.send('NEKO_SCREEN_CAPTURED')
    guest.wait('NEKO_WIN_COMPLETE')
    events = []
    for line in guest.content().splitlines():
        if line.startswith('NEKO_WIN_EVENT '):
            events.append(vm.parse_json(line.split(' ', 1)[1], 'Win32 event'))
    require(events, 'Missing Win32 comparison log')
    return events


def run(build, timeout):
    images, hashes, mode = vm.verify_images(ROOT)
    require(mode == 'grub', 'The Windows QA run requires a GRUB disk image')
    logs = vm.safe_directory(ROOT / 'build/logs', create=True)
    previews = vm.safe_directory(ROOT / 'out/previews', create=True)
    summary = logs / 'arch-windows-summary.json'
    data = {'schema': 1, 'result': 'running', 'suite': kit.SUITE, 'system_sha256': hashes['system-template.img'],
            'packages_sha256': hashes['packages.lock'], 'snapshot': kit.SNAPSHOT, 'extra_sha256': kit.EXTRA,
            'execution': 'NekoOS on QEMU, local Wine, network disabled', 'acceleration': vm.acceleration()[1],
            'windows_guest': 'not-tested', 'remote': False, 'boots': [], 'events': [],
            'qa_packages': {name: sha for name, _, sha in kit.PACKAGES.values()},
            'inputs': {name: vm.sha256_file(ROOT / 'tools' / name) for name in
                       ('arch_windows_test.py', 'arch_windows_kit.py', 'arch_windows_guest.py')}}

    def save():
        with vm.open_guarded_log(summary) as log:
            log.write((json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode())

    save()
    with tempfile.TemporaryDirectory(prefix='win-qa-', dir=ROOT / 'build') as name:
        work = Path(name)
        media, checksum, ref = kit.medium(build, work)
        data.update(reference_build=ref['build'], binaries=ref['fixture']['binaries'],
                    reference_sha256=kit.digest(json.dumps(ref, ensure_ascii=False, indent=2).encode() + b'\n'))
        save()
        disk = work / 'system.qcow2'
        vm.create_qcow(disk, images / 'system-template.img')
        for stage in ('install', 'remove'):
            print('NEKO_WINDOWS', stage, flush=True)
            qmp = work / (stage + '.sock')
            firmware = vm.uefi_firmware(work) if stage == 'remove' else None
            cmd = vm.qemu_command(disk, mode, headless=True, qmp_path=qmp, firmware=firmware,
                                  offline=True, no_reboot=True)
            cmd += ['-drive', f'file={str(media).replace(",", ",,")},format=raw,if=virtio,readonly=on']
            with vm.Guest(cmd, logs / f'arch-windows-{stage}.log', timeout=timeout) as guest:
                guest.wait_for_shell()
                guest.qmp = vm.QMP(qmp)
                try:
                    guest.check(vm.DESKTOP_CHECK, 'NEKO_WIN_DESKTOP')
                    guest.check(MOUNT.replace('@SHA@', checksum), 'NEKO_WIN_MEDIA')
                    if stage == 'install':
                        guest.check(INSTALL, 'NEKO_WIN_PACKAGES')
                    guest.check(CHECK, 'NEKO_WIN_OFFLINE')
                    data['events'].extend(collect(guest, stage, previews))
                except (RuntimeError, ValueError, OSError):
                    if guest.process.poll() is None:
                        guest.qmp.screenshot(previews / 'arch-windows-failed.png')
                    raise
                guest.poweroff()
            data['boots'].append('uefi' if firmware else 'bios')
            save()
    require(vm.sha256_file(images / 'system-template.img') == data['system_sha256'], 'Base image changed')
    count, differences = evaluate(data['events'], ref)
    data.update(matches=count, differences=differences, total=len(CASES) * len(kit.ARCHES),
                result='differences' if differences else 'passed')
    save()
    require(all(i['reason'] == 'low-byte' for i in differences), 'Unexpected Windows differences')
    print(f'NEKO_WINDOWS_COMPARED matches={count} differences={len(differences)}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--kit', type=Path, required=True, help='trusted output directory of Test-WindowsProbes.ps1')
    parser.add_argument('--timeout', type=int, default=1200)
    args = parser.parse_args()
    if os.geteuid() == 0 or sys.platform != 'linux' or str(ROOT).startswith('/mnt/') or args.timeout < 1:
        parser.error('use the regular Linux user, native workspace and positive timeout')
    try:
        with vm.file_lock(ROOT / 'build/arch/.test.lock'), vm.file_lock(ROOT / 'build/arch/.build.lock', shared=True):
            run(vm.safe_directory(Path(os.path.abspath(args.kit))), args.timeout)
    except (RuntimeError, ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_WINDOWS_FAILED: {error}')
