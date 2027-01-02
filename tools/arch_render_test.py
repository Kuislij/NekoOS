#!/usr/bin/env python3
"""Exercise real OpenGL and Vulkan frames in four isolated QEMU boots and replay the recorded control."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess as sp
import sys
import tempfile
import time
import uuid

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_graphics_test as ui
import arch_input as controls
from arch_report import object_fields, replay, require
import arch_render_kit as kit
import arch_render_report as report
import arch_update as update
import arch_vm as vm

ROOT = vm.ROOT
BASE = '/usr/local/lib/nekoos/graphics/'
DOCUMENT = '"$HOME/Documents/Ночные огни 69.txt"'
# The signs of a working driver are checked separately in the guest and in
# the virtual monitor. Check an existing frame using the QMP RGB stream.
INK = bytes((16, 22, 47))
MILK = bytes((250, 245, 217))
PEACH = bytes((255, 150, 106))
LILAC = bytes((184, 165, 255))
MINT = bytes((100, 233, 200))
STRIPE = PEACH*12 + INK*4 + LILAC*12 + INK*4 + MINT*12
POINTS = ((6, 58, PEACH), (10, 58, LILAC), (14, 58, MINT), (0, 0, bytes((26, 29, 71))),
          (87, 19, MILK), (33, 39, INK), (34, 39, MILK), (36, 44, PEACH), (0, 61, INK))


def frame(raw):
    """Locate the unscaled 448x252 game window independently of Xfce decorations."""
    header, size, maximum, data = raw.split(b'\n', 3)
    require(header == b'P6' and maximum == b'255' and re.fullmatch(rb'\d{1,4} \d{1,4}', size), 'Bad display')
    width, height = map(int, size.split())
    require(len(data) == width * height * 3 and width >= 448 and height >= 252, 'Invalid screen size')
    index = data.find(STRIPE)
    if index < 0 or index % 3:
        return None
    row, col = divmod(index // 3, width)
    x, y = col - 20, row - 232
    if not (0 <= x <= width - 448 and 0 <= y <= height - 252):
        return None
    for px, py, rgb in POINTS:
        start = ((y + py*4 + 2)*width + x + px*4 + 2)*3
        if data[start:start+3] != rgb:
            return None
    return (width, height), x, y


def visible(guest, path, read_display=None):
    deadline = min(guest.deadline, time.monotonic() + 10)
    while time.monotonic() < deadline:
        if read_display is None:
            guest.qmp.execute('screendump', {'filename': str(path), 'format': 'ppm'})
            result = frame(vm.read_regular(path))
        else:
            result = frame(read_display())
        if result is not None:
            return result
        time.sleep(.15)
    raise RuntimeError('No matching pixels on the virtual screen')


def serial_json(guest, script):
    payload = ui.line(guest, 'NEKO_FRAME_JSON', 'desktop_environment\n' + script)
    require(0 < len(payload) <= 65536, 'Unexpected JSON size')
    return json.loads(base64.b64decode(payload, validate=True), object_pairs_hook=object_fields)


def check_output(guest, result):
    """Compare the virtio connector with Xorg's independent active monitor list."""
    monitor = ui.line(guest, 'NEKO_ACTIVE_OUTPUT', r'''desktop_environment
observed=$(LC_ALL=C xrandr --listactivemonitors | awk '
    NR == 1 && $1 == "Monitors:" && $2 == 1 {single=1}
    NR == 2 && $NF ~ /^Virtual-?[0-9]+$/ {virtual=1}
    END {if (single && virtual && NR == 2) print "virtual"; else print "unknown"}')''')
    outputs = result['system'].get('outputs')
    require(monitor == 'virtual' and outputs == report.VIRTIO_OUTPUTS,
            f'DRM connector and Xorg disagree on virtio display: {outputs}, {monitor}')
    print('NEKO_RENDER_OUTPUT virtio_gpu virtual active xrandr=1', flush=True)


def automatic(guest, complete):
    return serial_json(guest, r'''status=0
file=$(mktemp "$XDG_RUNTIME_DIR/frames.XXXXXXXX")
trap 'rm -f -- "$file"' EXIT
timeout 200 /usr/local/bin/neko-graphics --render >"$file" || status=$?
test "$status" = ''' + ('0' if complete else '1') + r'''
observed=$(base64 -w0 <"$file")''')


def manual(guest, work, previews, *, also_prime=False, export=None, read_display=None, observe=None):
    screens, pixels = {}, {}

    def capture(name):
        image = previews / f'arch-render-{name}.png'
        if read_display is None:
            guest.qmp.screenshot(image)
        else:
            # A GL scanout need not be backed by a QMP-readable software surface.
            from windows_wind_pixels import png
            with image.open('xb') as out:
                out.write(png(read_display()))
        screens[name] = vm.sha256_file(image)

    ui.check(guest, '''desktop_environment
nohup gio launch /usr/share/applications/neko-graphics.desktop </dev/null >"$XDG_RUNTIME_DIR/render.log" 2>&1 &''')
    ui.focus(guest, ui.OVERVIEW)
    guest.qmp.key('ctrl-3')
    ui.focus(guest, 'Графика NekoOS — Кадры')
    capture('intro')

    def series(prefix, result_title):
        guest.qmp.key('ctrl-ret')
        for bits, api in report.CASES:
            name = prefix + api + str(bits)
            title = 'OpenGL' if api == 'opengl' else 'Vulkan'
            print('NEKO_RENDER_FRAME', name, flush=True)
            ui.check(guest, r'''desktop_environment
for i in {1..120}; do
    title=$(xdotool getactivewindow getwindowname 2>/dev/null || :)
    if [[ "$title" == "Пробел или щелчок   ·   @API@ @BITS@ бит" ]]; then break; fi
    sleep .12
done
printf 'NEKO_WINDOW %s\n' "$title"
[[ "$title" == "Пробел или щелчок   ·   @API@ @BITS@ бит" ]]'''
                     .replace('@API@', title).replace('@BITS@', str(bits)))
            screen, x, y = visible(guest, work / 'visible.ppm', read_display)
            pixels[name] = len(POINTS)
            capture(name)
            if observe is not None:
                observe(guest, name)
            if api == 'opengl':
                guest.qmp.key('spc')
            else:
                controls.pointer(guest.qmp, screen, x + 145, y + 168)
                controls.click(guest.qmp)
        ui.focus(guest, 'Графика NekoOS — ' + result_title)
        controls.pointer(guest.qmp, screen, 12, 72)

    series('', 'Результаты')
    capture('results')
    if also_prime:
        guest.qmp.key('ctrl-shift-ret')
        ui.focus(guest, 'Графика NekoOS — Сравнение')
        capture('prime')
        series('return-', 'Сравнение')
        capture('return')
    guest.qmp.key('ctrl-shift-c')
    result = serial_json(guest, r'''observed=$(timeout 10 /usr/bin/python3 -IB - <<'PY'
import base64, gi
gi.require_version('Gtk','3.0')
gi.require_version('Gdk','3.0')
from gi.repository import Gdk,Gtk
raw = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).wait_for_text()
assert raw and len(raw) < 40000
print(base64.b64encode(raw.encode()).decode())
PY
)''')
    if also_prime:
        guest.qmp.key('ctrl-s')
        ui.focus(guest, 'Сохранить отчёт о графике')
        capture('save')
        guest.qmp.key('ret')
        ui.focus(guest, 'Графика NekoOS — Сравнение')
        if export:
            export(guest, capture)
    guest.qmp.key('esc')
    ui.check(guest, r'''desktop_environment
for i in {1..60};do
    if ! xdotool search --onlyvisible --name '^Графика NekoOS' >/dev/null;then break;fi
    sleep .1
done
if xdotool search --onlyvisible --name '^Графика NekoOS' >/dev/null;then exit 1;fi''')
    return result, screens, pixels


def isolated(token):
    require(re.fullmatch('[a-f0-9]{32}', token), 'Unexpected VM identifier')
    return r'''test "$(id -u)" = 1000
test "$(ls /sys/class/net)" = lo
test "$(cat /sys/class/dmi/id/product_name)" = NekoRenderQA
[[ "$(systemd-detect-virt)" =~ ^(kvm|qemu)$ ]]
[[ "$(findmnt -rn -o SOURCE /)" == /dev/vda3 ]]
test ! -e /usr/share/nekoos/live-mode
printf 'neko\n' | sudo -k -S -p '' /usr/bin/grep -Fx @TOKEN@ /sys/class/dmi/id/product_serial
sudo -k
'''.replace('@TOKEN@', token)


def install(guest, medium, token):
    require(vm.valid_digest(medium['helper']), 'Invalid 32-bit probe')
    install_packages(guest, medium, token, 64, helper=medium['helper'])


def install_packages(guest, medium, token, count, *, helper=None):
    # The only privileged write is inside the per-test qcow2 child. Boot disks
    # and user VMs are not command-line arguments. Refuse an unexpected view.
    isolated(token)
    require(vm.valid_digest(medium['sha256']) and type(count) is int and 1 <= count <= 64
            and (helper is None or vm.valid_digest(helper)), 'Bad kit metadata')
    setup = r'''set -euo pipefail
export LC_ALL=C
test "$(cat /sys/class/dmi/id/product_serial)" = @TOKEN@
test "$(cat /sys/class/dmi/id/product_name)" = NekoRenderQA
test "$(ls /sys/class/net)" = lo
test "$(findmnt -rn -o SOURCE /)" = /dev/vda3
dev=/dev/disk/by-id/virtio-NEKORENDER
test -b "$dev" && test "$(readlink -f "$dev")" = /dev/vdb || exit 8
test "$(blockdev --getro "$dev")" = 1
test "$(blkid -s LABEL -o value "$dev")" = NEKORENDER
test "$(sha256sum <"$dev" | cut -d' ' -f1)" = @KIT@
dir=$(mktemp -d /run/render.XXXXXXXX)
trap 'if mountpoint -q "$dir";then umount "$dir";fi; rmdir "$dir"' EXIT
mount -t iso9660 -o ro,nosuid,nodev,noexec "$dev" "$dir"
if [[ -n "@HELPER@" ]];then
    test ! -e /usr/local/lib/nekoos/graphics/probe32
    test ! -L /usr/local/lib/nekoos/graphics/probe32
    test "$(sha256sum <"$dir/probe32" | cut -d' ' -f1)" = "@HELPER@"
fi
test "$(pacman-conf LocalFileSigLevel | sort | xargs)" = "PackageRequired PackageTrustedOnly"
mapfile -t before < <(pacman -Q | sort)
packages=("$dir"/*.pkg.tar.zst)
test "${#packages[@]}" = @COUNT@
for p in "${packages[@]}";do test -f "$p.sig"; done
pacman --noconfirm --noprogressbar -U "${packages[@]}"
cmp <(pacman -Q | sort) <({ printf '%s\n' "${before[@]}"; cat "$dir/versions"; } | sort)
if [[ -n "@HELPER@" ]];then
    install -m 755 "$dir/probe32" /usr/local/lib/nekoos/graphics/probe32
    test "$(sha256sum </usr/local/lib/nekoos/graphics/probe32 | cut -d' ' -f1)" = "@HELPER@"
fi
echo NEKO_RENDER_ADDED_@COUNT@_PACKAGES'''
    setup = setup.replace('@TOKEN@', token).replace('@KIT@', medium['sha256'])
    setup = setup.replace('@HELPER@', helper or '').replace('@COUNT@', str(count))
    ui.check(guest, isolated(token) + "printf 'neko\\n' | sudo -k -S -p '' /usr/bin/bash -c "
             + shlex.quote(setup) + '\nsudo -k')

def attach_kit(cmd, medium):
    """Keep the original boot disk at vda when a second virtio device is present."""
    # QEMU places implicit if=virtio devices after explicit virtio-blk-pci devices.
    # SeaBIOS would attempt to boot the non-bootable library ISO first.
    pos = cmd.index('-drive') + 1
    require(cmd.count('-drive') == 1 and cmd[pos].endswith(',format=qcow2,if=virtio'),
            'Unexpected layout for the BIOS trial')
    cmd = cmd.copy()
    cmd[pos] = cmd[pos].removesuffix('if=virtio') + 'if=none,id=renderbase'
    cmd += ['-device', 'virtio-blk-pci,drive=renderbase,bootindex=1',
            '-drive', f'if=none,id=library,readonly=on,format=raw,file={str(medium).replace(",", ",,")}',
            '-device', 'virtio-blk-pci,drive=library,serial=NEKORENDER']
    return cmd


def boot(case, disk, work, medium, data, timeout):
    token = uuid.uuid4().hex
    socket = work / 'render.sock'
    require(not os.path.lexists(socket), 'Stale QMP connection')
    fw = vm.uefi_firmware(work) if case == 'reopen' else None
    cmd = vm.qemu_command(disk, 'grub', headless=True, qmp_path=socket,
                          firmware=fw, no_reboot=True, offline=True)
    require(cmd[cmd.index('-nic')+1] == 'none' and cmd[cmd.index('-smp')+1] == '2'
            and cmd[cmd.index('-m')+1] == '2048M' and 'virtio-vga' in cmd, 'Unexpected test VM')
    cmd += ['-smbios', 'type=1,product=NekoRenderQA,serial=' + token]
    if case == 'trial':
        require(medium == work / 'render.iso' and vm.sha256_file(medium) == data['kit']['sha256'], 'Kit changed')
        cmd = attach_kit(cmd, medium)
    log = ROOT / f'build/logs/arch-render-{case}.log'
    previews = ROOT / 'out/previews'
    print('NEKO_RENDER_BOOT', case, flush=True)
    with vm.Guest(cmd, log, timeout=timeout) as guest:
        guest.wait_for_shell()
        guest.qmp = vm.QMP(socket)
        try:
            ui.check(guest, isolated(token) + vm.DESKTOP_CHECK)
            boot_id = ui.line(guest, 'NEKO_ID', 'observed=$(cat /proc/sys/kernel/random/boot_id)')
            firmware = 'uefi' if fw else 'bios'
            require(ui.inventory(guest)['firmware'] == firmware, 'Wrong boot firmware')
            manifest = [f'{data["sources"][ui.OVERLAY+path]}  {path}' for path in ui.GUEST]
            manifest.append(f'{data["probe"]}  {BASE}probe')
            ui.check(guest, "sha256sum -c - <<'FILES'\n" + '\n'.join(manifest) + '\nFILES')
            if case == 'baseline':
                ui.check(guest, "set -o noclobber\nprintf '%s' " + shlex.quote(report.NOTE) + ' > ' + DOCUMENT)
            before = ui.fingerprint(guest)
            screens, pixels = {}, {}
            if case == 'trial':
                install(guest, data['kit'], token)
                print('NEKO_RENDER_ENABLED', case, flush=True)
                result, screens, pixels = manual(guest, work, previews)
            else:
                result = automatic(guest, case == 'reopen')
            check_output(guest, result)
            print('NEKO_RENDER_CHECKED', case, [(r['bits'], r['api'], r.get('mode', r.get('reason')))
                                                for r in result['cases']], flush=True)
            after = ui.fingerprint(guest)
            marker = ui.line(guest, 'NEKO_NOTE', 'observed=$(sha256sum <' + DOCUMENT + " | cut -d' ' -f1)")
            require(marker == report.NOTE_HASH, 'Test document changed')
            guest.poweroff(timeout=125)
        except Exception:
            if guest.process.poll() is None:
                try:
                    guest.qmp.screenshot(previews / 'arch-render-failure.png')
                except (OSError, RuntimeError, ValueError):
                    pass
            raise
    return dict(case=case, firmware=firmware, boot_id=boot_id, marker=marker, before=before, after=after,
                kit=data['kit']['sha256'] if case == 'trial' else None, measurement=result,
                screens=screens, scanout=pixels, poweroff=True)


def exercise(args, logs, work):
    summary = logs / 'arch-render-summary.json'
    update.atomic_json(summary, {'result': 'incomplete'})
    images, hashes, mode = vm.verify_images(ROOT)
    require(mode == 'grub', 'Need a GRUB desktop template')
    config = dict(machine='q35', gpu='virtio-vga', physical=False, network='none', memory_mb=2048, vcpus=2,
                  qemu=sp.check_output(['qemu-system-x86_64', '--version'], text=True, timeout=10).split()[3],
                  accelerator=vm.acceleration()[1])
    sources = {f: vm.sha256_file(ROOT / f) for f in report.SOURCES}
    print('NEKO_RENDER_KIT', flush=True)
    medium, metadata = kit.prepare(work, ROOT / 'build/arch/rootfs', args.packages, args.toolchain32)
    data = dict(schema=1, sources=sources, platform=config, images=hashes, kit=metadata,
                probe=vm.sha256_file(ROOT / 'build/arch/graphics-probe'), result='incomplete', boots=[])
    baseline, candidate = work / 'baseline.qcow2', work / 'trial.qcow2'
    vm.create_qcow(baseline, images / 'system-template.img')
    for case in report.BOOTS:
        if case == 'trial':
            data['frozen'] = vm.sha256_file(baseline)
            require(not os.path.lexists(candidate), 'Unexpected trial disk')
            sp.run(['qemu-img', 'create', '-f', 'qcow2', '-F', 'qcow2', '-b', baseline.name, candidate.name],
                   cwd=work, check=True, stdout=sp.DEVNULL, timeout=30)
        if case == 'return':
            data['preserved'] = vm.sha256_file(baseline)
            require(data['preserved'] == data['frozen'], 'Trial modified the original disk')
        disk = candidate if case in ('trial', 'reopen') else baseline
        vm.safe_regular(disk, writable=True)
        data['boots'].append(boot(case, disk, work, medium, data, args.timeout))
        update.atomic_json(summary, data)
    data['after'] = vm.verify_images(ROOT)[1]
    data['kit_after'] = vm.sha256_file(medium)
    require(all(vm.sha256_file(ROOT / name) == digest for name, digest in sources.items()), 'Test code changed')
    data['result'] = 'passed'
    verified = report.validate(data)
    update.atomic_json(summary, data)
    return verified


def run(args):
    require(sys.platform == 'linux' and os.geteuid() and ROOT.resolve() == ROOT
            and not str(ROOT).startswith('/mnt/'), 'Run as an ordinary Linux user in the Linux workspace')
    logs = vm.safe_directory(ROOT / 'build/logs', create=True)
    vm.safe_directory(ROOT / 'out/previews', create=True)
    folder = vm.safe_directory(ROOT / 'build/arch')
    require(shutil.disk_usage(folder).free >= 4 * 1024**3, 'Need 4 GiB under build/arch')
    with vm.file_lock(folder / '.test.lock'), vm.file_lock(folder / '.build.lock', shared=True):
        with tempfile.TemporaryDirectory(prefix='frames-', dir=folder) as temp:
            return exercise(args, logs, Path(temp))


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--verify', type=Path, help='Read a saved report without launching a VM')
    mode.add_argument('--download', action='store_true', help='Fetch the pinned 32-bit/64-bit software test packages')
    mode.add_argument('--packages', type=Path, help='Read a local offline cache with sync/ and packages/')
    parser.add_argument('--toolchain32', type=Path, help='Private Ubuntu i386 compiler sysroot matching rustc')
    parser.add_argument('--timeout', type=int, help='Maximum seconds per boot')
    parser.add_argument('--commit', help='Check source hashes against the full commit with --verify')
    args = parser.parse_args()
    if args.verify:
        if args.timeout is not None or args.toolchain32 is not None:
            parser.error('the offline verifier takes no compiler or VM options')
        result = replay(args.verify, report.validate, lambda d: report.source_check(d, args.commit),
                        args.commit is not None)
    else:
        if args.timeout is None:
            args.timeout = 600
        if args.commit is not None or not 30 <= args.timeout <= 3600:
            parser.error('use --commit only for a saved report, timeout range 30..3600 seconds')
        result = run(args)
    print('NEKO_RENDER_PASSED', json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, TypeError, KeyError, ValueError, sp.SubprocessError) as error:
        raise SystemExit('Frame QA failed: ' + str(error))
