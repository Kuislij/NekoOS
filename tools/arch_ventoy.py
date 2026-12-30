#!/usr/bin/env python3
"""Boot two NekoOS ISOs from a disposable virtual Ventoy USB and replace one file."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_graphics_test as ui
import arch_iso as iso
import arch_live_disks as guards
import arch_live_report as disks
import arch_ventoy_stage as stage
import arch_vm as vm
from arch_report import replay, require, same, verify_blob

ROOT = vm.ROOT
SOURCES = ('tools/arch_ventoy.py', 'tools/arch_ventoy_stage.py', 'tools/arch_live_report.py',
           'tools/arch_graphics_test.py', 'tools/arch_report.py', *disks.INPUTS)
ORDER = ('recovery', 'testing', 'replacement', 'recovery')
CASES = ('before-a', 'before-b', 'after-b', 'after-a')
# White glyph masks from the Ventoy 1.1.19 x86_64 UEFI menu at 1024 x 768.
# Only these two filenames and the "Boot in normal mode" row are accepted.
MENU = ('5afdfc135430c51b064ab7ae2d1d24e88c356883f65048f089f3418ebce1b46b',
        'b6e862e64f46191142edec014b0ea8ef13dc811d5e65ec6a87272a383b794e77')
NORMAL = 'c0f78b52cfbc246c95f34acfa0bf8e21313013e7c3068bf08b5d6547266aa3d2'


def menu_state(ppm):
    header = b'P6\n1024 768\n255\n'
    if not ppm.startswith(header) or len(ppm) != len(header) + 1024 * 768 * 3:
        return None
    def pixel(x, y):
        start = len(header) + (y * 1024 + x) * 3
        return ppm[start:start + 3]
    def label(y):
        mask = bytes(min(pixel(x, yy)) > 240 for yy in range(y - 11, y + 12) for x in range(153, 440))
        return hashlib.sha256(mask).hexdigest()
    active = [y for y in (277, 308) if pixel(680, y)[2] - pixel(680, y)[0] > 40]
    if len(active) != 1:
        return None
    first = label(277)
    if first == NORMAL and active == [277]:
        return 'normal'
    if (first, label(308)) == MENU:
        return 'recovery' if active == [277] else 'testing'
    return None


def wait_menu(guest, temp, state):
    path = temp / 'screen.ppm'
    deadline = min(time.monotonic() + 85, guest.deadline)
    while time.monotonic() < deadline:
        guest.qmp.execute('screendump', dict(filename=str(path), format='ppm'))
        if menu_state(vm.read_regular(path)) == state:
            return
        time.sleep(.4)
    raise RuntimeError('Expected Ventoy menu entry was not visible: ' + state)


def select(guest, temp, name, capture):
    wait_menu(guest, temp, 'recovery')
    if name != 'recovery':
        guest.qmp.key('down')
        wait_menu(guest, temp, 'testing')
    capture('menu')
    guest.qmp.key('ret')
    wait_menu(guest, temp, 'normal')
    capture('normal')
    guest.qmp.key('ret')


def boot_command(usb, temp, probes):
    usb.check()
    qmp = temp / 'boot.sock'
    cmd = iso.qemu_command(usb.path, True, True, vm.uefi_firmware(temp), qmp, test=True)
    cmd[cmd.index('-nic') + 1] = 'none'
    # Ventoy needs a writable virtual disk for its second device-mapper table.
    # This is the newly generated regular USB file, never a caller-selected drive.
    index = cmd.index('-drive') + 1
    expected = f'if=none,id=live,file={str(usb.path).replace(",", ",,")},format=raw,readonly=on'
    require(cmd[index] == expected, 'Unexpected USB device arguments')
    cmd[index] = expected.removesuffix('readonly=on') + 'cache=none'
    for drive in probes:
        cmd.extend(drive.arguments())
    require(not {'-kernel', '-initrd', '-append'} & set(cmd), 'Use the actual UEFI boot path')
    return cmd, qmp


def running(guest, builds):
    # Derive the selection from every byte of the mounted ISO, without passing
    # a desired menu index. Older images predate the embedded build stamp.
    choices = []
    for item in builds.values():
        require(vm.valid_digest(item.sha256) and re.fullmatch('[a-f0-9]{40}(?:[a-f0-9]{24})?', item.commit),
                'Invalid reference identity')
        choices.append(f'{item.sha256}) commit={item.commit} ;;')
    result = ui.line(guest, 'NEKO_VENTOY_ID', r'''test -d /sys/firmware/efi
test "$(cat /usr/share/nekoos/live-mode)" = ephemeral-live
test "$(findmnt -rn -o FSTYPE /)" = overlay
test "$(findmnt -rn -o SOURCE /run/archiso/bootmnt)" = /dev/mapper/ventoy
test "$(findmnt -rn -o FSTYPE /run/archiso/bootmnt)" = iso9660
grep -q 'archisobasedir=neko' /proc/cmdline
test "$(ls /sys/class/net)" = lo
test ! -e "$HOME/neko-live-check"
mkdir "$HOME/neko-live-check"
printf '%s\n' live-session >"$HOME/neko-live-check/note.txt"
test "$(cat "$HOME/neko-live-check/note.txt")" = live-session
sha=$(printf 'neko\n' | sudo -k -S -p '' sha256sum /dev/mapper/ventoy | cut -d' ' -f1)
case "$sha" in
''' + '\n'.join(choices) + r'''
*) exit 12 ;;
esac
kind=manifest
if [[ -f /usr/share/nekoos/live-build.json || -e /usr/local/bin/neko-live-info ]]; then
    kind=embedded
fi
printf '\nNEKO_LIVE_COMMIT %s\n' "$commit"
observed="$sha $commit $kind"''')
    digest, commit, method = result.split()
    require(method in ('embedded', 'manifest'), 'Invalid source of the Live identity')
    return dict(sha256=digest, commit=commit, source=method)


def boot(work, logs, previews, usb, probes, builds, case, name, timeout):
    temp = work / case
    temp.mkdir(mode=0o700)
    cmd, qmp = boot_command(usb, temp, probes)
    screens, checks = {}, {}
    print('NEKO_VENTOY_BOOT', case, name, flush=True)
    with vm.Guest(cmd, logs / f'arch-ventoy-{case}.log', timeout=timeout) as guest:
        def capture(tag):
            path = previews / f'arch-ventoy-{case}-{tag}.png'
            guest.qmp.screenshot(path)
            screens[tag] = vm.sha256_file(path)
        try:
            while not qmp.exists():
                require(guest.process.poll() is None and time.monotonic() < guest.deadline, 'No QMP socket')
                time.sleep(.1)
            guest.qmp = vm.QMP(qmp)
            select(guest, temp, name, capture)
            guest.wait_for_shell()
            identity = running(guest, builds)
            item = builds[name]
            require(identity['sha256'] == item.sha256 and identity['commit'] == item.commit, 'Wrong ISO booted')
            print('NEKO_VENTOY_COMMIT', case, item.commit, identity['source'], flush=True)
            guest.check(vm.DESKTOP_CHECK, 'NEKO_VENTOY_XFCE')
            checks['desktop'] = guards.guest_check(guest, probes, 'desktop')
            capture('desktop')
            if identity['source'] == 'embedded':
                stamp = iso.observe_build(guest)
                require(stamp == dict(commit=item.commit, sha256=item.stamp), 'Guest stamp does not match the ISO')
                identity['stamp'] = stamp['sha256']
                screens['build'] = iso.build_window(guest, item.commit, previews / f'arch-ventoy-{case}-build.png')
            elif name == 'replacement':
                raise RuntimeError('Use a replacement built with the Live identification panel')
            checks['access'] = guards.guest_check(guest, probes, 'access')
            checks['end'] = guards.guest_check(guest, probes, 'end')
            stats = guest.qmp.execute('query-blockstats')
            checks['qmp'] = {disk.bus: disk.counters(stats) for disk in probes}
            guest.poweroff(timeout=125)
        except Exception:
            if guest.qmp and guest.process.poll() is None:
                try:
                    capture('failure')
                except (OSError, RuntimeError, ValueError):
                    pass
            raise
    checks['after_sha256'] = {disk.bus: disk.unchanged() for disk in probes}
    usb.check()
    return dict(case=case, identity=identity, screens=screens, internal=checks, poweroff=True,
                clean_home=True, xfce=True, firmware='uefi', live='overlay', menu='normal')


def validate(data):
    require(set(data) == {'schema', 'result', 'ventoy', 'archive', 'files', 'sources', 'images', 'after',
                          'usb', 'fixtures', 'writes', 'boots', 'physical', 'secure_boot'}
            and same(data['schema'], 1) and data['result'] == 'passed'
            and data['physical'] is False and data['secure_boot'] == 'not-tested'
            and data['archive'] == stage.ARCHIVE and data['ventoy'] == stage.VERSION,
            'Неизвестный носитель, инструмент или неполный прогон')
    require(data['usb'] == dict(bytes=stage.CAPACITY, table='gpt', filesystem='exfat', names=list(stage.NAMES)),
            'Неверный профиль виртуального USB')
    ui.digests(data['sources'], SOURCES)
    ui.digests(data['images'], vm.IMAGE_NAMES)
    require(same(data['after'], data['images']), 'Изменился исходный образ')
    files = data['files']
    require(set(files) == set(ORDER), 'Нужны три сборки')
    for item in files.values():
        require(set(item) == {'sha256', 'commit', 'size', 'stamp'} and vm.valid_digest(item['sha256'])
                and vm.valid_digest(item['stamp']) and isinstance(item['commit'], str)
                and re.fullmatch('[a-f0-9]{40}(?:[a-f0-9]{24})?', item['commit']) and type(item['size']) is int
                and 0 < item['size'] <= 3 * 1024**3 and not item['size'] % 2048, 'Неверная версия ISO')
    require(all(len({r[k] for r in files.values()}) == 3 for k in ('sha256', 'commit', 'stamp')),
            'Повторяющиеся сборки')
    before, after = data['writes']
    seal = before['boot_sha256']
    require(vm.valid_digest(seal), 'Неверная сумма загрузочной области')
    for row, action, selected in ((before, 'create', 'testing'), (after, 'replace', 'replacement')):
        require(same(row, dict(action=action, recovery=files['recovery']['sha256'], testing=files[selected]['sha256'],
                               boot_sha256=seal, poweroff=True)), 'Не подтверждена замена одного файла')
    labels, hashes = disks.fixtures(data['fixtures'])
    require(len(data['boots']) == 4, 'Нужны четыре запуска')
    for case, name, booted in zip(CASES, ORDER, data['boots'], strict=True):
        require(set(booted) == {'case', 'identity', 'screens', 'internal', 'poweroff', 'clean_home',
                                'xfce', 'firmware', 'live', 'menu'}
                and booted['case'] == case and booted['poweroff'] is True and booted['clean_home'] is True
                and booted['xfce'] is True and booted['firmware'] == 'uefi' and booted['live'] == 'overlay'
                and booted['menu'] == 'normal', 'Нужен чистый вход в Xfce и штатное выключение')
        identity = booted['identity']
        ref = files[name]
        expected = dict(sha256=ref['sha256'], commit=ref['commit'], source='manifest')
        screens = ['menu', 'normal', 'desktop']
        if identity['source'] == 'embedded':
            expected.update(stamp=ref['stamp'], source='embedded')
            screens.append('build')
        require(same(identity, expected) and (name != 'replacement' or 'stamp' in identity),
                'Запущена другая версия или не проверен встроенный номер')
        ui.digests(booted['screens'], screens)
        require(len(set(booted['screens'].values())) == len(screens), 'Повторяющиеся кадры')
        disks.check_mode(booted['internal'], labels, hashes)
    require(same(data['boots'][0]['identity'], data['boots'][-1]['identity']), 'Изменился резервный ISO')
    return dict(result='passed', boots=len(CASES), tested_commits=[files[name]['commit'] for name in ORDER],
                gpt_checks=len(CASES) * len(hashes), udisks_denials=2 * len(CASES) * len(hashes),
                firmware='uefi', physical=False, secure_boot='not-tested')


def check_sources(data, commit):
    for name in SOURCES:
        verify_blob(commit, name, data['sources'][name])


def run(args):
    require(sys.platform == 'linux' and os.geteuid() and not str(ROOT).startswith('/mnt/'),
            'Run the test as an ordinary user in Linux')
    guards.preflight()
    logs = vm.safe_directory(ROOT / 'build/logs', create=True)
    previews = vm.safe_directory(ROOT / 'out/previews', create=True)
    base = vm.safe_directory(ROOT / 'build/archiso', create=True)
    require(shutil.disk_usage(base).free >= 10 * 1024**3, 'Need 10 GiB of temporary Linux space')
    summary = logs / 'arch-ventoy-summary.json'
    with vm.file_lock(ROOT / 'build/arch/.build.lock', shared=True), vm.file_lock(base / '.vm.lock'), \
            tempfile.TemporaryDirectory(prefix='ventoy-', dir=base) as folder:
        work = Path(folder)
        with vm.open_guarded_log(summary) as out:
            out.write(b'{"result":"running"}\n')
        sources = {f: vm.sha256_file(ROOT / f) for f in SOURCES}
        archive = work / 'archive.raw'
        stage.installer(args.archive, archive)
        builds = {name: stage.bundle(getattr(args, name)) for name in dict.fromkeys(ORDER)}
        require(len({b.sha256 for b in builds.values()}) == len({b.commit for b in builds.values()}) == 3,
                'Three distinct NekoOS Live builds are required')
        require(sum(b.size for b in builds.values()) < stage.CAPACITY - 128 * 1024**2,
                'Not enough space to verify the replacement before switching')
        images, hashes, mode = vm.verify_images(ROOT)
        usb = stage.Medium(work)
        probes = [guards.create(work, bus) for bus in guards.BUSES]
        fixtures = {p.bus: dict(serial=p.identifier, partitions=p.partitions, before_sha256=p.sha256) for p in probes}
        writes, boots = [], []
        for i, (case, name) in enumerate(zip(CASES, ORDER, strict=True)):
            if i in (0, 2):
                change = dict(archive=archive) if not i else dict(replacement=builds['replacement'])
                writes.append(stage.write(work, logs, images, mode, usb, builds['recovery'], builds['testing'],
                                          **change, timeout=args.timeout))
                require(writes[-1]['boot_sha256'] == writes[0]['boot_sha256'], 'Boot area changed on replacement')
            boots.append(boot(work, logs, previews, usb, probes, builds, case, name, args.timeout))
        require(all(vm.sha256_file(ROOT / f) == h for f, h in sources.items()), 'Test scripts changed')
        require(all(stage.bundle(b.file.parent) == b for b in builds.values()), 'Input bundle changed')
        data = dict(schema=1, result='passed', ventoy=stage.VERSION, archive=stage.ARCHIVE, physical=False,
                    secure_boot='not-tested', sources=sources, images=hashes, after=vm.verify_images(ROOT)[1],
                    files={name: b.metadata() for name, b in builds.items()}, fixtures=fixtures,
                    usb=dict(bytes=stage.CAPACITY, table='gpt', filesystem='exfat', names=list(stage.NAMES)),
                    writes=writes, boots=boots)
        result = validate(data)
        with vm.open_guarded_log(summary) as out:
            out.write((json.dumps(data, indent=2) + '\n').encode())
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--archive', type=Path, help='Official ventoy-1.1.19-linux.tar.gz')
    for name in dict.fromkeys(ORDER):
        parser.add_argument('--' + name, type=Path, help='Trusted unpacked Live ISO bundle in Linux')
    parser.add_argument('--timeout', type=int, default=900, help='Deadline for each guest in seconds')
    parser.add_argument('--verify', type=Path, help='Verify an existing report without booting')
    parser.add_argument('--commit', help='Verify the test scripts against a Git commit with --verify')
    args = parser.parse_args()
    inputs = (args.archive, args.recovery, args.testing, args.replacement)
    if args.verify:
        if any(inputs):
            parser.error('do not pass media to the offline report reader')
        result = replay(args.verify, validate, lambda d: check_sources(d, args.commit), args.commit is not None)
    else:
        if not all(inputs) or args.commit or args.timeout < 1:
            parser.error('provide --archive, --recovery, --testing, --replacement and a positive timeout')
        result = run(args)
    print('NEKO_VENTOY_PASSED', json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, TypeError, KeyError, ValueError, subprocess.SubprocessError) as error:
        raise SystemExit('Ventoy QA failed: ' + str(error))
