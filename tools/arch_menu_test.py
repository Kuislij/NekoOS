"""Interrupt the real GRUB countdown on disposable BIOS and UEFI disks."""
import json
from pathlib import Path
import tempfile
import time

import arch_vm as vm


def menu(guest, path, firmware):
    # The firmware handover is asynchronous. Keep pressing a navigation key
    # until GRUB has loaded, then prove it stays interactive past the timeout.
    start = time.monotonic()
    while time.monotonic() - start < 10:
        guest.qmp.key('down')
        if guest.process.poll() is not None or 'Linux version ' in guest.content():
            raise RuntimeError(f'{firmware}: countdown not interrupted')
    guest.qmp.key('home')
    first = path / f'grub-{firmware}.png'
    moved = path / f'grub-{firmware}-down.png'
    returned = path / f'grub-{firmware}-home.png'
    time.sleep(0.35)
    screen = guest.qmp.screenshot(first)
    guest.qmp.key('down')
    time.sleep(0.35)
    guest.qmp.screenshot(moved)
    time.sleep(4)
    guest.qmp.key('home')
    time.sleep(0.35)
    guest.qmp.screenshot(returned)
    hashes = [vm.sha256_file(p) for p in (first, moved, returned)]
    if hashes[0] != hashes[2] or hashes[0] == hashes[1] or 'Linux version ' in guest.content():
        raise RuntimeError(f'{firmware}: could not confirm GRUB navigation, see {first.name}')
    guest.qmp.key('ret')
    return {'firmware': firmware, 'screen': screen, 'hold_seconds': 4,
            'selection_sha256': hashes, 'keys': ['home', 'down', 'home', 'ret']}


def test_menu(root, verified, timeout):
    images, hashes, mode = verified
    if mode != 'grub':
        raise RuntimeError('The boot menu requires a GRUB disk image')
    previews = vm.safe_directory(root / 'out/previews', create=True)
    logs = vm.safe_directory(root / 'build/logs', create=True)
    report = logs / 'arch-boot-menu.json'
    result = {'result': 'running', 'system_sha256': hashes['system-template.img'], 'boots': []}

    def save():
        with vm.open_guarded_log(report) as stream:
            stream.write((json.dumps(result, indent=2) + '\n').encode())

    save()
    for name in ('bios', 'uefi'):
        with tempfile.TemporaryDirectory(prefix='menu-', dir=root / 'build/arch') as directory:
            work = Path(directory)
            disk, channel = work / 'test.qcow2', work / 'q.sock'
            vm.create_qcow(disk, images / 'system-template.img')
            firmware = vm.uefi_firmware(work) if name == 'uefi' else None
            cmd = vm.qemu_command(disk, mode, headless=True, offline=True, no_reboot=True,
                                  qmp_path=channel, firmware=firmware)
            with vm.Guest(cmd, logs / f'arch-boot-menu-{name}.log', timeout=timeout) as guest:
                while not channel.exists():
                    if guest.process.poll() is not None or time.monotonic() >= guest.deadline:
                        raise RuntimeError('QMP unavailable')
                    time.sleep(0.05)
                guest.qmp = vm.QMP(channel)
                record = menu(guest, previews, name)
                guest.wait_for_shell()
                check = 'test ' + ('-d' if firmware else '! -d') + ' /sys/firmware/efi\n'
                guest.check(check + vm.DESKTOP_CHECK, 'NEKO_MENU_DESKTOP_READY')
                guest.poweroff()
            result['boots'].append({**record, 'desktop': 'passed'})
            print('NEKO_MENU_OK', name, flush=True)
            save()
    result.update(result='passed')
    save()
