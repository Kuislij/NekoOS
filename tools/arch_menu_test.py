"""Interrupt the real GRUB countdown on disposable BIOS and UEFI disks."""
import json
from pathlib import Path
import tempfile
import time

import arch_vm as vm


def highlight(data):
    """Y coordinate of the wide grey selection band in the stock text menu."""
    header = data.split(b'\n', 3)
    if len(header) != 4 or header[0] != b'P6' or header[2] != b'255':
        raise ValueError('Expected a binary QEMU PPM frame')
    width, height = map(int, header[1].split())
    pixels = header[3]
    if width < 320 or height < 200 or len(pixels) != 3 * width * height:
        raise ValueError('Invalid QEMU PPM dimensions')
    start = None
    bands = []
    for y in range(height // 16, height // 2):
        indexes = [3 * (y * width + (width * pct // 100)) for pct in (46, 54, 62, 70, 78, 86)]
        if all(min(pixels[i:i+3]) >= 112 for i in indexes):
            if start is None:
                start = y
        elif start is not None:
            if 8 <= y - start <= 48:
                bands.append(start)
            start = None
    return bands[0] if len(bands) == 1 else None


def selection(guest, frame, match, *, interrupt=False):
    limit = min(guest.deadline, time.monotonic() + (24 if interrupt else 6))
    previous = None
    while time.monotonic() < limit:
        if guest.process.poll() is not None or 'NEKO_ARCH_READY' in guest.content():
            raise RuntimeError('GRUB did not keep the menu open')
        # Home is idempotent while the firmware hands input to GRUB.
        if interrupt:
            guest.qmp.key('home')
        guest.qmp.execute('screendump', {'filename': str(frame), 'format': 'ppm'})
        current = highlight(vm.read_regular(frame))
        if current is not None and current == previous and match(current):
            return current
        previous = current
        time.sleep(0.1)
    raise RuntimeError('No stable GRUB row for the requested selection')


def menu(guest, path, firmware, frame):
    first = path / f'grub-{firmware}.png'
    moved = path / f'grub-{firmware}-down.png'
    held = path / f'grub-{firmware}-held.png'
    returned = path / f'grub-{firmware}-home.png'
    top = selection(guest, frame, lambda y: True, interrupt=True)
    time.sleep(0.5)
    selection(guest, frame, lambda y: y == top)
    screen = guest.qmp.screenshot(first)
    guest.qmp.key('down')
    second = selection(guest, frame, lambda y: 8 <= y - top <= 48)
    guest.qmp.screenshot(moved)
    time.sleep(4)
    selection(guest, frame, lambda y: y == second)
    guest.qmp.screenshot(held)
    guest.qmp.key('home')
    selection(guest, frame, lambda y: y == top)
    guest.qmp.screenshot(returned)
    hashes = [vm.sha256_file(p) for p in (first, moved, returned)]
    if hashes[0] != hashes[2] or hashes[0] == hashes[1] or hashes[1] != vm.sha256_file(held):
        raise RuntimeError(f'{firmware}: could not confirm GRUB navigation, see {first.name}')
    guest.qmp.key('ret')
    return {'firmware': firmware, 'screen': screen, 'hold_seconds': 4,
            'selection_sha256': hashes, 'held_sha256': vm.sha256_file(held), 'highlight_y': [top, second, top],
            'keys': ['home', 'down', 'home', 'ret']}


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
                record = menu(guest, previews, name, work / 'frame.ppm')
                guest.wait_for_shell()
                check = 'test ' + ('-d' if firmware else '! -d') + ' /sys/firmware/efi\n'
                guest.check(check + vm.DESKTOP_CHECK, 'NEKO_MENU_DESKTOP_READY')
                guest.poweroff()
            result['boots'].append({**record, 'desktop': 'passed'})
            print('NEKO_MENU_OK', name, flush=True)
            save()
    result.update(result='passed')
    save()
