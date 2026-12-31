"""Instrument Wind in an offline, disposable qcow2 child. The user's VM is never an input."""
import base64
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

import arch_graphics_test as ui
import arch_input as controls
from arch_report import object_fields, require
import arch_render_test as render
import arch_update as update
import arch_vm as vm
import arch_wind_kit as kit
import arch_wind_report as report
import windows_wind_pixels as colors
import windows_wind_report as ref

SCREEN = (1280, 800)
WORK = '/home/neko/wind-qa'
MEDIA = WORK + '/media'


def guard(token):
    require(re.fullmatch(r'[a-f0-9]{32}', token), 'Invalid QA token')
    return r'''test "$(id -u)" = 1000
test "$HOME" = /home/neko
test "$(ls /sys/class/net)" = lo
test "$(cat /sys/class/dmi/id/product_name)" = NekoWindQA
[[ "$(systemd-detect-virt)" =~ ^(kvm|qemu)$ ]]
test "$(findmnt -rn -o SOURCE /)" = /dev/vda3
test ! -e /usr/share/nekoos/live-mode
printf 'neko\n' | sudo -k -S -p '' /usr/bin/grep -Fx @ID@ /sys/class/dmi/id/product_serial
sudo -k
'''.replace('@ID@', token)


def install(guest, token, medium):
    require(vm.valid_digest(medium['sha256']) and vm.valid_digest(medium['checksums']), 'Invalid Wind medium')
    prep = r'''set -euo pipefail
export LC_ALL=C
test "$(cat /sys/class/dmi/id/product_serial)" = @ID@
test "$(cat /sys/class/dmi/id/product_name)" = NekoWindQA
test "$(ls /sys/class/net)" = lo
test "$(findmnt -rn -o SOURCE /)" = /dev/vda3
dev=/dev/disk/by-id/virtio-NEKORENDER
test -b "$dev" && test "$(readlink -f "$dev")" = /dev/vdb || exit 8
test "$(blockdev --getro "$dev")" = 1
test "$(blkid -s LABEL -o value "$dev")" = NEKOWIND
test "$(sha256sum <"$dev" | cut -d' ' -f1)" = @KIT@
dir=$(mktemp -d /run/wind.XXXXXXXX)
trap 'if mountpoint -q "$dir";then umount "$dir";fi; rmdir "$dir"' EXIT
mount -t iso9660 -o ro,nosuid,nodev,noexec "$dev" "$dir"
test "$(sha256sum <"$dir/checksums" | cut -d' ' -f1)" = @CHECKS@
(cd "$dir"; sha256sum --strict -c checksums)
test "$(pacman-conf LocalFileSigLevel | sort | xargs)" = "PackageRequired PackageTrustedOnly"
mapfile -t before < <(pacman -Q | sort)
packages=("$dir"/packages/*.pkg.tar.zst)
test "${#packages[@]}" = 7
for p in "${packages[@]}";do test -f "$p.sig"; done
pacman --noconfirm --noprogressbar -U "${packages[@]}"
cmp <(pacman -Q | sort) <({ printf '%s\n' "${before[@]}"; cat "$dir/packages/versions"; } | sort)
runuser -u neko -- cp -R -- "$dir"/{*.py,licenses,translations,x64,x86} /home/neko/wind-qa/media
echo NEKO_WIND_ADDED_7_PACKAGES'''
    prep = prep.replace('@ID@', token).replace('@KIT@', medium['sha256']).replace('@CHECKS@', medium['checksums'])
    ui.check(guest, guard(token) + """test ! -e /home/neko/wind-qa && test ! -L /home/neko/wind-qa || exit 8
mkdir -m 700 /home/neko/wind-qa /home/neko/wind-qa/media
printf 'neko\\n' | sudo -k -S -p '' /usr/bin/bash -c """ + shlex.quote(prep) + '\nsudo -k')


def observe(guest, action, key='', n=None, stage=''):
    args = [action]
    if key:
        require(re.fullmatch('(wine|translated)-x(86|64)-(9|11|12)', key) and n in (1, 2), 'Unexpected Wind case')
        args.extend([key, str(n)])
    if stage:
        require(stage in ref.FIRST + ref.NEXT, 'Invalid step')
        args.append(stage)
    script = f'''desktop_environment
export LC_ALL=C.UTF-8
observed=$(python3 -IB {MEDIA}/arch_wind_guest.py {shlex.join(args)})'''
    raw = ui.line(guest, 'NEKO_WIND', script)
    require(0 < len(raw) <= 65536, 'Missing or oversized Wind record')
    return json.loads(base64.b64decode(raw, validate=True), object_pairs_hook=object_fields)


def command(disk, socket, token, iso):
    cmd = vm.qemu_command(disk, 'grub', headless=True, qmp_path=socket, no_reboot=True, offline=True)
    require(cmd[cmd.index('-nic')+1] == 'none' and cmd[cmd.index('-smp')+1] == '2'
            and cmd[cmd.index('-m')+1] == '2048M' and 'virtio-vga' in cmd, 'Unexpected Wind VM')
    cmd += vm.audio_device('none') + ['-smbios', 'type=1,product=NekoWindQA,serial=' + token]
    return render.attach_kit(cmd, iso) if iso else cmd


def click_and_type(guest, area):
    x, y, w, h = area
    controls.pointer(guest.qmp, SCREEN, x + w//2, y + h//2)
    controls.click(guest.qmp)
    controls.pointer(guest.qmp, SCREEN, 10, 640)
    for code in ('right', 'a', 'alt-shift', 'a'):
        guest.qmp.key(code)
        time.sleep(.26)
    # The second typed character synchronously triggers a one-second waveOut buffer.
    # Do not change the layout again or start polling X11 from the serial console
    # in the middle of the tone. The independent monitor runs throughout.
    time.sleep(2)
    guest.qmp.key('alt-shift')
    time.sleep(.26)


def capture(guest, work):
    path = work / 'display.ppm'
    require(not os.path.lexists(path), 'Stale screen')
    try:
        guest.qmp.execute('screendump', {'filename': str(path), 'format': 'ppm'})
        return ref.read(path, 3 * SCREEN[0] * SCREEN[1] + 128)
    finally:
        path.unlink(missing_ok=True)


def preview(raw, name, images):
    require((name in report.PREVIEWS or name == 'failed') and name not in images, 'Unexpected Wind screenshot')
    data = colors.png(raw)
    folder = vm.safe_directory(vm.ROOT / 'out/previews', create=True)
    target = folder / ('wind-' + name + '.png')
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as temp:
        temp.write(data)
    path = Path(temp.name)
    try:
        if os.path.lexists(target):
            vm.safe_regular(target, writable=True)
        path.replace(target)
    finally:
        path.unlink(missing_ok=True)
    images[name] = ref.sha(data)


def screen(guest, work, case, key, n, stage, windows, images, *, monitor=None):
    view = observe(guest, 'active', key, n, stage)
    require('early' not in view, f'{key} exited or lost device at {stage}: {view.get("early")}')
    time.sleep(.45)
    raw = monitor.screen() if monitor is not None else capture(guest, work)
    frame = colors.sample(raw, view['area'])
    baseline = report.original(windows, key, stage)
    colors.compare(frame, ref.size(stage, list(SCREEN)), stage != 'window', reference=baseline, screen=True)
    name = f'{key}-{stage}'
    if case == report.ORDERS[0] and name in report.PREVIEWS:
        preview(raw, name, images)
    if monitor is not None:
        monitor.observed(guest, key, stage, raw)
    return dict(view, screen=frame)


def control(guest, work, case, images):
    response = observe(guest, 'control', 'translated-x64-9', 1)
    require(response['before'] == response['after'] and response['launched'] is False,
            'No Vulkan control modified the profile or started a process')
    ui.focus(guest, report.NOTICE)
    if case == report.ORDERS[0]:
        preview(capture(guest, work), 'no-vulkan', images)
    guest.qmp.key('ret')
    ui.check(guest, r'''desktop_environment
for i in {1..100}; do if test -f /home/neko/wind-qa/acknowledged; then break; fi; sleep .1; done
test -f /home/neko/wind-qa/acknowledged
if xdotool search --onlyvisible --name '^Графика Windows — NekoOS$'; then exit 70; fi''')
    return dict(response, title=report.NOTICE, acknowledged=True)


def run_launch(guest, work, case, key, n, windows, images, *, monitor=None, started=None):
    print('NEKO_WIND_LAUNCH', case, key, n, flush=True)
    launch = observe(guest, 'play', key, n) if started is None else started
    require(launch.get('launched') is True, f'Unsupported route: {key}')
    views = {}
    trial = dict(launch=launch, views=views)

    def visit(stage):
        views[stage] = screen(guest, work, case, key, n, stage, windows, images, monitor=monitor)
    visit('window' if n == 1 else 'again')
    if n == 1:
        require(observe(guest, 'record', key, n) == {'ready': True}, 'Missing output monitor')
        click_and_type(guest, views['window']['area'])
        visit('input')
        trial['sound'] = observe(guest, 'stop', key, n)
        guest.qmp.key('f2')
        visit('size')
        guest.qmp.key('f11')
        visit('full')
        guest.qmp.key('alt-tab')
        ui.focus(guest, report.OTHER)
        trial['switched'] = ui.line(guest, 'NEKO_WIND_OTHER',
                                    'desktop_environment\nobserved=$(xdotool getactivewindow getwindowname)')
        require(trial['switched'] == report.OTHER, 'Did not switch to Thunar')
        if case == report.ORDERS[0] and key == 'translated-x64-12':
            preview(capture(guest, work), 'thunar', images)
        guest.qmp.key('alt-tab')
        visit('back')
    guest.qmp.key('esc')
    trial['exit'] = observe(guest, 'finish', key, n)
    return trial


def desktop(guest, token, work, case, medium, windows, images):
    ui.check(guest, guard(token) + vm.DESKTOP_CHECK)
    record = dict(order=case, before=ui.fingerprint(guest), runs=[])
    print('NEKO_WIND_INSTALL', case, flush=True)
    install(guest, token, medium)
    record['installed'] = ui.fingerprint(guest)
    record['guest'] = observe(guest, 'initialize')
    report.system(record['guest'], medium['plan'])
    for key in report.cases(case):
        runs = []
        for n in (1, 2):
            trial = run_launch(guest, work, case, key, n, windows, images)
            runs.append(trial)
            if key == 'wine-x64-9' and n == 1:
                record['control'] = control(guest, work, case, images)
        record['runs'].append(dict(key=key, launches=runs))
    record['after'] = ui.fingerprint(guest)
    guest.poweroff(timeout=150)
    record['shutdown'] = True
    return record


def exercise(args, logs, work):
    summary = logs / 'arch-wind.json'
    update.atomic_json(summary, {'result': 'incomplete'})
    template, hashes, mode = vm.verify_images()
    require(mode == 'grub' and hashes['packages.lock'] == report.BASE, 'Need reviewed GRUB desktop')
    windows = report.windows()
    sources = {f: vm.sha256_file(vm.ROOT / f) for f in report.SOURCES}
    print('NEKO_WIND_KIT', flush=True)
    iso, medium = kit.prepare(work, vm.ROOT / 'build/arch/rootfs', args.guest.absolute(),
                              args.packages.absolute(), args.download)
    platform = dict(report.PLATFORM, qemu=subprocess.check_output(
        ['qemu-system-x86_64', '--version'], text=True, timeout=10).split()[3])
    data = dict(schema=1, suite='wind-guest', windows=report.WINDOWS, sources=sources,
                platform=platform, images=hashes, kit=medium, boots=[], png={}, result='incomplete')
    for case in report.ORDERS:
        print('NEKO_WIND_BOOT', case, flush=True)
        require(vm.sha256_file(iso) == medium['sha256'], 'Changed Wind kit')
        disk = work / (case + '.qcow2')
        vm.create_qcow(disk, template / 'system-template.img')
        token = uuid.uuid4().hex
        socket = work / (case + '.sock')
        cmd = command(disk, socket, token, iso)
        with vm.Guest(cmd, logs / f'arch-wind-{case}.log', timeout=args.timeout) as guest:
            guest.wait_for_shell()
            guest.qmp = vm.QMP(socket)
            try:
                data['boots'].append(desktop(guest, token, work, case, medium, windows, data['png']))
            except Exception:
                if guest.process.poll() is None:
                    preview(capture(guest, work), 'failed', {})
                raise
        update.atomic_json(summary, data)
    data['after'] = vm.verify_images()[1]
    data['kit_after'] = vm.sha256_file(iso)
    require(sources == {f: vm.sha256_file(vm.ROOT / f) for f in report.SOURCES}, 'Test sources changed')
    ref.verify_kit(args.guest.absolute())
    data['result'] = 'passed'
    try:
        result = report.validate(data)
    except (ValueError, KeyError, TypeError):
        update.atomic_json(logs / 'arch-wind-failed.json', data)
        raise
    update.atomic_json(summary, data)
    return dict(result, report_sha256=vm.sha256_file(summary))


def run(args):
    root = vm.ROOT
    require(sys.platform == 'linux' and os.geteuid() and root.resolve() == root
            and not str(root).startswith('/mnt/') and vm.acceleration()[1] == 'kvm',
            'Run as an ordinary user in Linux storage with KVM')
    logs = vm.safe_directory(root / 'build/logs', create=True)
    folder = vm.safe_directory(root / 'build/arch')
    require(shutil.disk_usage(folder).free >= 6 * 1024**3, 'Need 6 GiB free under build/arch')
    with vm.file_lock(folder / '.test.lock'), vm.file_lock(folder / '.build.lock', shared=True):
        with tempfile.TemporaryDirectory(prefix='w-', dir=root / 'build') as temp:
            return exercise(args, logs, Path(temp))
