#!/usr/bin/env python3
"""Verify, run and boot-test the NekoOS live ISO without using user VM disks."""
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_vm as vm
import arch_archives as archive_test

ROOT = Path(__file__).resolve().parents[1]
NAMES = ('nekoos-live-x86_64.iso', 'packages.lock', 'build-info.json', 'archiso-version.txt', 'boot-modes.txt')
MODES = ('bios-cd', 'uefi-cd', 'bios-usb', 'uefi-usb')
BUILD_INPUTS = ('scripts/arch-iso-build-root.sh', 'live/profiledef.sh', 'tools/arch_graphics_test.py',
                'live/airootfs/usr/local/bin/neko-live-info',
                'live/airootfs/usr/share/applications/neko-live-info.desktop',
                'live/airootfs/usr/local/lib/nekoos/setup-live.sh')


def iso_dir(root, gpu):
    return root / ('out/arch/iso-gpu' if gpu else 'out/arch/iso')


def verified_files(root=ROOT, *, gpu=False):
    bundle = verify_bundle(iso_dir(root, gpu))
    if bundle[1].get('profile', 'live') != ('live-gpu' if gpu else 'live'):
        raise RuntimeError('The ISO was built for a different Live profile')
    return bundle


def verify_bundle(directory):
    directory = vm.safe_directory(directory)
    manifest = vm.read_regular(directory / 'SHA256SUMS').decode('ascii')
    hashes = {}
    if not manifest.endswith('\n'):
        raise RuntimeError('ISO manifest must end with a newline')
    for line in manifest[:-1].split('\n'):
        match = re.fullmatch(r'([0-9a-f]{64})  ([a-z][a-z0-9_.-]*)', line)
        if match is None or match[2] not in NAMES or match[2] in hashes:
            raise RuntimeError('Malformed, duplicate or unsafe ISO manifest entry')
        hashes[match[2]] = match[1]
    if set(hashes) != set(NAMES):
        raise RuntimeError('Incomplete ISO manifest')
    for name in NAMES:
        if vm.sha256_file(directory / name) != hashes[name]:
            raise RuntimeError(f'ISO checksum verification failed: {name}')
    if vm.read_regular(directory / 'boot-modes.txt').decode() != ''.join(mode + '\n' for mode in MODES):
        raise RuntimeError('Unexpected ISO boot modes')
    info = vm.read_json(directory / 'build-info.json')
    if (not isinstance(info, dict) or info.get('format') != 1 or info.get('live_persistence') is not False
            or info.get('profile', 'live') not in ('live', 'live-gpu')):
        raise RuntimeError('Invalid live ISO metadata')
    return directory / NAMES[0], info, hashes


def verify_iso(root=ROOT, *, gpu=False):
    image, info, _ = verified_files(root, gpu=gpu)
    return image, info


def verify_artifact(iso_sha256, commit, root=ROOT, *, build_sha256=None, gpu=False):
    """Require the tested image and the six files accepted by Get-NekoOSLive."""
    with vm.file_lock(root / 'build/arch/.build.lock', shared=True):
        image, info, hashes = verified_files(root, gpu=gpu)
        validate_bundle(image, info, hashes, iso_sha256, commit)
        if build_sha256 is not None and hashes['build-info.json'] != build_sha256:
            raise RuntimeError('The Live ISO artifact differs from the guest build stamp')


def validate_bundle(image, info, hashes, iso_sha256=None, commit=None):
    """Check all six public files from one verified, clean build."""
    if {path.name for path in image.parent.iterdir()} != {*NAMES, 'SHA256SUMS'}:
        raise RuntimeError('Unexpected files in the Live ISO artifact')
    if iso_sha256 is not None and hashes[image.name] != iso_sha256:
        raise RuntimeError('The Live ISO artifact differs from the boot-tested image')
    if commit is None:
        commit = info.get('git_commit')
    if (type(info['format']) is not int or not isinstance(commit, str) or info.get('source_dirty') is not False
            or not re.fullmatch('[a-f0-9]{40}(?:[a-f0-9]{24})?', commit) or info.get('git_commit') != commit
            or info.get('secure_boot') is not False or not vm.valid_digest(info.get('profile_sha256'))
            or not isinstance(info.get('snapshot'), str)
            or not re.fullmatch('[0-9]{4}/[0-9]{2}/[0-9]{2}', info['snapshot'])):
        raise RuntimeError('The Live ISO artifact does not match the clean build commit or profile')
    tool = info.get('archiso')
    if (not isinstance(tool, str) or not re.fullmatch(r'[0-9.]+-[0-9]+', tool)
            or vm.read_regular(image.parent / 'archiso-version.txt') != f'archiso {tool}\n'.encode('ascii')):
        raise RuntimeError('The Live ISO artifact has inconsistent archiso versions')
    with os.fdopen(os.open(image, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as stream:
        stream.seek(32768)
        if stream.read(7) != b'\x01CD001\x01':
            raise RuntimeError('The Live ISO artifact lacks the expected ISO 9660 header')


def qemu_command(iso, headless=False, usb=False, firmware=None, qmp=None, probe=None, test=False):
    quote = lambda value: str(value).replace(',', ',,')
    command = ['qemu-system-x86_64', '-machine', 'q35', *vm.acceleration(),
               '-m', '3072M', '-smp', '2', '-nodefaults', '-monitor', 'none', '-serial', 'stdio',
               '-display', 'none' if headless else 'gtk', '-device', 'virtio-vga',
               '-device', 'qemu-xhci', '-device', 'usb-kbd', '-device', 'usb-tablet',
               '-nic', 'user,model=virtio-net-pci']
    if not test:
        command += vm.desktop_audio(headless)
    if test:
        command.append('-no-reboot')
    if usb:
        command += ['-drive', f'if=none,id=live,file={quote(iso)},format=raw,readonly=on',
                    '-device', 'usb-storage,drive=live,removable=on,bootindex=1']
    else:
        command += ['-drive', f'file={quote(iso)},format=raw,media=cdrom,readonly=on', '-boot', 'order=d']
    if probe is not None:
        command += ['-drive', f'file={quote(probe)},format=raw,if=virtio']
    if firmware is not None:
        code, variables = firmware
        command += ['-drive', f'if=pflash,format=raw,unit=0,readonly=on,file={quote(code)}',
                    '-drive', f'if=pflash,format=raw,unit=1,file={quote(variables)}']
    if qmp is not None:
        command += ['-qmp', f'unix:{quote(vm.unix_socket(qmp))},server=on,wait=off']
    return command


LIVE_CHECK = r'''
test "$(cat /usr/share/nekoos/live-mode)" = ephemeral-live
test "$(findmnt -n -o FSTYPE /)" = overlay
grep -q 'archisobasedir=neko' /proc/cmdline
test ! -e "$HOME/neko-live-check"
probe=$(readlink -e /dev/disk/by-label/NEKO_ISO_PROBE)
test -b "$probe"
test "$(printf 'neko\n' | sudo -S -p '' blkid -s LABEL -o value "$probe")" = NEKO_ISO_PROBE
if findmnt -rn -S "$probe" | grep -q .; then exit 1; fi
test "$(systemctl is-enabled sshd.service 2>/dev/null || true)" = masked
systemctl is-active --quiet neko-live-font-cache.service
test "$(systemctl show -p Result --value neko-live-font-cache.service)" = success
fit=/usr/local/lib/nekoos/fit-windows
if [[ ! -x "$fit" ]]; then fit=/usr/local/lib/nekoos/vbox-windows; fi
test -x "$fit"
"$fit" 1280 800 1440 900
'''


CATALOG_CHECK = r'''
desktop_environment
test "$(id -u)" = 1000
test -x /usr/local/bin/neko-apps
test -x /usr/local/lib/nekoos/apps/neko-apps-gtk
neko-apps access org.nekoos.TextPreview --check --json |
    python3 -c 'import json,sys; v=json.load(sys.stdin)["verified"]; assert v["granted"]["readonly"] and v["revoked"]["absent"]'
test ! -e "$HOME/.config/nekoos/apps/org.xfce.Thunar.json"
neko-apps list --json | python3 -c 'import json,sys; assert {x["package"] for x in json.load(sys.stdin)["installed"]} >= {"thunar", "firefox", "mousepad", "ristretto"}'
neko-apps plan org.xfce.ristretto --json | python3 -c 'import json,sys; assert json.load(sys.stdin)["can_open"]'
if neko-apps remove org.xfce.ristretto --confirm; then false; fi
test "$(pacman -Q ristretto)" = 'ristretto 0.14.0-1'
neko-apps search thunar --json | python3 -c 'import json,sys; assert json.load(sys.stdin)["results"][0]["id"] == "org.xfce.Thunar"'
neko-apps plan org.xfce.Thunar --json | python3 -c 'import json,sys; p=json.load(sys.stdin); assert p["can_open"] and p["selected"]["provider"] == "arch" and not p["pin"]'
nohup gio launch /usr/share/applications/neko-apps.desktop >"$HOME/.cache/neko-apps-test.log" 2>&1 </dev/null &
attempt=0
until wmctrl -xa Neko-apps-gtk; do
    attempt=$((attempt+1)); test "$attempt" -lt 90; sleep 1
done
xdotool key --clearmodifiers ctrl+f
xdotool type --delay 100 thunar
attempt=0
until xdotool search --onlyvisible --class '^[Nn]eko-apps-gtk$' |
      xargs -r -n1 xdotool getwindowname | grep -q '^Thunar '; do
    attempt=$((attempt+1)); test "$attempt" -lt 60; sleep 1
done
wmctrl -xa Neko-apps-gtk
window=$(xdotool getactivewindow)
xdotool getwindowname "$window" | grep -q '^Thunar '
xdotool windowsize "$window" 768 509
sleep 0.5
geometry=$(xdotool getwindowgeometry --shell "$window")
grep -qx 'WIDTH=768' <<< "$geometry"
grep -qx 'HEIGHT=509' <<< "$geometry"
xdotool key --clearmodifiers ctrl+3
sleep 0.5
xdotool getwindowname "$window" | grep -q '^Обновления '
xdotool key --clearmodifiers ctrl+1
sleep 1
xdotool getwindowname "$window" | grep -q '^Thunar '
'''


def check_graphics(guest, mode, previews, record):
    import arch_graphics_test as graphics
    expected = record['sources']
    manifest = '\n'.join(f'{expected[graphics.OVERLAY + path]}  {path}' for path in graphics.GUEST)
    graphics.check(guest, '''test "$(id -u)" = 1000
test "$(cat /usr/share/nekoos/live-mode)" = ephemeral-live
desktop-file-validate /usr/share/applications/neko-graphics.desktop
sha256sum -c - <<'FILES'
''' + manifest + '\n' + record['probe'] + '  ' + graphics.PROGRAM + 'probe\nFILES')
    row = graphics.inventory(guest)
    graphics.validate_inventory(row, mode.split('-')[0], live=True)
    record['modes'][mode] = row
    if mode == 'bios-usb':
        graphics.check(guest, '''desktop_environment
nohup gio launch /usr/share/applications/neko-graphics.desktop </dev/null >"$XDG_RUNTIME_DIR/graphics.log" 2>&1 &''')
        graphics.focus(guest, graphics.OVERVIEW)
        path = previews / 'arch-live-graphics.png'
        guest.qmp.screenshot(path)
        record['overview_bios_usb'] = vm.sha256_file(path)
        guest.qmp.key('esc')
        graphics.check(guest, r'''desktop_environment
for i in {1..60}; do if ! xdotool search --onlyvisible --name '^Графика NekoOS$'; then break; fi; sleep .2; done
if xdotool search --onlyvisible --name '^Графика NekoOS$'; then exit 1; fi
xdotool getdisplaygeometry''')


def observe_build(guest):
    """Read the identity from the running system before comparing it with the host."""
    import arch_graphics_test as ui
    result = ui.line(guest, 'NEKO_LIVE_REVISION', r'''stamp=/usr/share/nekoos/live-build.json
test "$(stat -c '%u:%a' "$stamp")" = 0:644
test ! -L "$stamp" && test ! -w "$stamp"
neko-live-info --json | cmp - "$stamp"
commit=$(neko-live-info --json | python3 -IBc 'import json,sys; print(json.load(sys.stdin)["git_commit"])')
hash=$(sha256sum "$stamp" | cut -d' ' -f1)
observed="$commit $hash"''')
    commit, sha = result.split()
    if not re.fullmatch('[a-f0-9]{40}(?:[a-f0-9]{24})?', commit) or not vm.valid_digest(sha):
        raise RuntimeError('Invalid Live build stamp')
    return dict(commit=commit, sha256=sha)


def build_window(guest, commit, image):
    import arch_graphics_test as ui
    if not re.fullmatch('[a-f0-9]{40}(?:[a-f0-9]{24})?', commit):
        raise RuntimeError('Unexpected build identifier')
    ui.check(guest, r'''desktop_environment
desktop-file-validate /usr/share/applications/neko-live-info.desktop
nohup gio launch /usr/share/applications/neko-live-info.desktop </dev/null >"$XDG_RUNTIME_DIR/build.log" 2>&1 &''')
    title = 'О сборке NekoOS · ' + commit[:10]
    ui.focus(guest, title)
    guest.qmp.key('ctrl-c')
    ui.check(guest, r'''desktop_environment
python3 -IB - <<'PY'
import gi, json
gi.require_version('Gtk', '3.0')
gi.require_version('Gdk', '3.0')
from gi.repository import Gdk, Gtk
if Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).wait_for_text() != json.load(open('/usr/share/nekoos/live-build.json'))['git_commit']:
    raise SystemExit('Incorrect copied build')
PY''')
    guest.qmp.screenshot(image)
    guest.qmp.key('esc')
    ui.check(guest, r'''desktop_environment
for i in {1..60}; do if ! xdotool search --onlyvisible --name '^О сборке NekoOS'; then break; fi; sleep .2; done
if xdotool search --onlyvisible --name '^О сборке NekoOS'; then exit 1; fi
xdotool getdisplaygeometry''')
    return vm.sha256_file(image)


def test_iso(iso, headless, timeout, root=ROOT, apps=False, archives=False, disks=False, graphics=False,
             build_info=False, gpu_profile=False):
    build = vm.safe_directory(root / 'build/archiso', create=True)
    logs = vm.safe_directory(root / 'build/logs', create=True)
    previews = vm.safe_directory(root / 'out/previews', create=True)
    if gpu_profile:
        import arch_live_gpu as laptop
        graphics = build_info = disks = True
        trial = laptop.evidence(root, iso)
    iso_hash = vm.sha256_file(iso)
    if gpu_profile:
        previews = vm.safe_directory(previews / 'live-gpu', create=True)
    prefix = 'arch-iso-gpu-test' if gpu_profile else 'arch-iso-test'
    with vm.open_guarded_log(logs / f'{prefix}-summary.json') as stream:
        stream.write((json.dumps({'result': 'running', 'iso_sha256': iso_hash}) + '\n').encode())
    with tempfile.TemporaryDirectory(prefix='live-test-', dir=build) as temporary:
        work = Path(temporary)
        probe = work / 'internal-probe.img'
        # A generated regular file only. This test intentionally permits guest
        # writes so a hash mismatch can detect an accidental internal-disk mount.
        with probe.open('xb') as stream:
            stream.truncate(64 * 1024 * 1024)
        subprocess.run(['mkfs.ext4', '-F', '-q', '-m', '0', '-L', 'NEKO_ISO_PROBE', str(probe)], check=True)
        before = vm.sha256_file(probe)
        partitions = []
        disk_modes = {}
        if disks:
            import arch_live_disks as guards
            guards.preflight()
            disk_inputs = {name: vm.sha256_file(root / name) for name in
                           ('tools/arch_vm.py', 'tools/arch_iso.py', 'tools/arch_live_disks.py',
                            'tools/arch_live_guest.py', 'scripts/arch-iso.sh')}
            partitions = [guards.create(work, bus) for bus in guards.BUSES]
        network = {}
        if build_info:
            stamp = iso.parent / 'build-info.json'
            expected_stamp = dict(commit=vm.read_json(stamp)['git_commit'], sha256=vm.sha256_file(stamp))
            build_data = dict(modes={}, sources={name: vm.sha256_file(root / name) for name in BUILD_INPUTS})
        if graphics:
            import arch_graphics_test as gpu
            gpu_data = dict(modes={}, sources={name: vm.sha256_file(root / name) for name in gpu.SOURCES},
                            probe=vm.sha256_file(root / 'build/arch/graphics-probe'))
        samples = []
        extracted = None
        for mode in MODES:
            firmware = vm.uefi_firmware(work) if mode.startswith('uefi') else None
            qmp_path = work / 'qmp.sock'
            qmp_path.unlink(missing_ok=True)
            command = qemu_command(iso, headless, mode.endswith('usb'), firmware, qmp_path, probe, test=True)
            for drive in partitions:
                command.extend(drive.arguments())
            if gpu_profile and mode == 'uefi-usb':
                command.extend(laptop.export_drive(work))
            log = logs / f'{prefix}-{mode}.log'
            print(f'Проверяю Live ISO: {mode}', flush=True)
            with vm.Guest(command, log, timeout=timeout) as guest:
                try:
                    while not qmp_path.exists():
                        if guest.process.poll() is not None or time.monotonic() >= guest.deadline:
                            raise RuntimeError(f'No ISO QMP socket; see {log}')
                        time.sleep(0.1)
                    guest.qmp = vm.QMP(qmp_path)
                    guest.wait_for_shell()
                    guest.check(LIVE_CHECK, 'NEKO_LIVE_ROOT_READY')
                    guest.check(vm.DESKTOP_CHECK, 'NEKO_LIVE_DESKTOP_READY')
                    if build_info:
                        seen = observe_build(guest)
                        if seen != expected_stamp:
                            raise RuntimeError('The running Live system differs from build-info.json')
                        build_data['modes'][mode] = seen
                        print('NEKO_LIVE_BUILD', mode, seen['commit'], flush=True)
                    if partitions:
                        disk_modes[mode] = {'desktop': guards.guest_check(guest, partitions, 'desktop')}
                    samples.append(vm.guest_storage(guest, mode + '-desktop'))
                    network[mode] = vm.check_network_with_retries(guest)
                    guest.check('test -s /usr/share/licenses/nekoos-archiso-templates/LICENSE\n'
                                'test -s /usr/share/licenses/nekoos-archiso-templates/AUTHORS.rst\n'
                                'attempt=0\nwhile ! test -e "$HOME/.config/nekoos/desktop-initialized"; do\n'
                                'attempt=$((attempt+1)); test "$attempt" -lt 30; sleep 1\ndone\nsleep 1\n'
                                'if journalctl --user -b --no-pager | grep "glycin-svg.*dumped core" >/dev/null; then exit 1; fi',
                                'NEKO_LIVE_WALLPAPER_READY')
                    mice = guest.qmp.execute('query-mice')
                    if not any(mouse['current'] and mouse['absolute'] for mouse in mice):
                        raise RuntimeError('Live USB tablet is not an active absolute pointer')
                    width, height = guest.qmp.screenshot(previews / f'arch-live-{mode}.png')
                    guest.qmp.move(30000, 25000)
                    x, y = 30000 * (width - 1) // 32767, 25000 * (height - 1) // 32767
                    guest.check('desktop_environment\neval "$(xdotool getmouselocation --shell)"\n'
                                f'dx=$((X-{x})); dy=$((Y-{y}))\n'
                                'test "$dx" -ge -4; test "$dx" -le 4\n'
                                'test "$dy" -ge -4; test "$dy" -le 4\n'
                                'wmctrl -xa Thunar\nattempt=0\n'
                                'until xdotool search --onlyvisible --class "^[Tt]hunar$" | '
                                'grep -Fx "$(xdotool getactivewindow)"; do\n'
                                'attempt=$((attempt+1)); test "$attempt" -lt 30; sleep 1\ndone',
                                'NEKO_LIVE_POINTER_READY')
                    guest.qmp.key('ctrl-shift-n')
                    guest.check('desktop_environment\nattempt=0\n'
                                'until xprop -id "$(xdotool getactivewindow)" _NET_WM_WINDOW_TYPE '
                                '| grep -q "_NET_WM_WINDOW_TYPE_DIALOG"; do\n'
                                'attempt=$((attempt+1)); test "$attempt" -lt 30; sleep 1\ndone\n'
                                'xdotool search --onlyvisible --class "^[Tt]hunar$" | '
                                'grep -Fx "$(xdotool getactivewindow)"', 'NEKO_LIVE_FILE_DIALOG_READY')
                    guest.qmp.key('ctrl-a')
                    guest.qmp.type_ascii('neko-live-check')
                    guest.qmp.key('ret')
                    guest.check('attempt=0\nwhile ! test -d "$HOME/neko-live-check"; do\n'
                                'attempt=$((attempt+1)); test "$attempt" -lt 60; sleep 1\ndone\n'
                                'test -O "$HOME/neko-live-check"\n'
                                'printf "Live data is temporary\\n" > "$HOME/neko-live-check/note.txt"\n'
                                'test "$(cat "$HOME/neko-live-check/note.txt")" = "Live data is temporary"',
                                'NEKO_LIVE_KEYBOARD_READY')
                    guest.qmp.screenshot(previews / f'arch-live-{mode}.png')
                    if partitions:
                        disk_modes[mode]['access'] = guards.guest_check(guest, partitions, 'access')
                    if graphics:
                        check_graphics(guest, mode, previews, gpu_data)
                    if gpu_profile:
                        laptop.exercise(guest, mode, trial, work, previews)
                    if build_info and mode == 'uefi-cd':
                        build_data['window_uefi_cd'] = build_window(
                            guest, seen['commit'], previews / 'arch-live-build.png')
                    if apps and mode == 'bios-cd':
                        guest.check(CATALOG_CHECK, 'NEKO_LIVE_APPS_READY')
                        guest.qmp.screenshot(previews / 'arch-live-apps.png')
                    if archives and mode == 'uefi-usb':
                        extracted = archive_test.exercise(guest, previews, 'arch-live-archives')
                    samples.append(vm.guest_storage(guest, mode + '-end'))
                    if partitions:
                        recorded = disk_modes[mode]
                        recorded['end'] = guards.guest_check(guest, partitions, 'end')
                        if recorded['end'] != recorded['desktop']:
                            raise RuntimeError('Live device identity changed during the session')
                        stats = guest.qmp.execute('query-blockstats')
                        recorded['qmp'] = {disk.bus: disk.counters(stats) for disk in partitions}
                    guest.poweroff()
                except Exception:
                    if guest.qmp is not None and guest.process.poll() is None:
                        try:
                            guest.qmp.screenshot(previews / 'arch-live-failed.png')
                        except (OSError, RuntimeError, ValueError):
                            pass
                    raise
            if gpu_profile and mode == 'uefi-usb':
                laptop.read_export(work, logs, trial)
            if vm.sha256_file(probe) != before:
                raise RuntimeError(f'Live {mode} changed the test internal disk')
            if partitions:
                disk_modes[mode]['after_sha256'] = {disk.bus: disk.unchanged() for disk in partitions}
            if firmware is not None:
                (work / 'OVMF_VARS.fd').unlink()
        if gpu_profile:
            trial['fallback'] = laptop.fallback(iso, work, previews, logs, headless, timeout, expected_stamp)
        if vm.sha256_file(iso) != iso_hash:
            raise RuntimeError('ISO changed while the Live tests were running')
        summary = {'result': 'passed', 'iso_sha256': iso_hash,
                   'boot_modes': list(MODES), 'internal_probe_sha256': before,
                   'internal_disk_unchanged': True, 'live_state_reset_between_boots': True,
                   'catalog_search_bios_cd': apps, 'network': network, 'guest_storage': samples}
        if partitions:
            if any(vm.sha256_file(root / name) != digest for name, digest in disk_inputs.items()):
                raise RuntimeError('Live disk test sources changed')
            summary['internal_gpt'] = {
                'fixtures': {disk.bus: dict(serial=disk.identifier, partitions=disk.partitions,
                                            before_sha256=disk.sha256) for disk in partitions},
                'negative_control': 'one byte changed, detected and restored on each fixture before first boot',
                'modes': disk_modes,
                'inputs_sha256': disk_inputs}
        if build_info:
            if vm.sha256_file(stamp) != expected_stamp['sha256'] or any(
                    vm.sha256_file(root / name) != digest for name, digest in build_data['sources'].items()):
                raise RuntimeError('Build identity or Live sources changed')
            summary['build_info'] = build_data
        if archives:
            if not extracted:
                raise RuntimeError('Live USB archive check did not run')
            summary['archives_uefi_usb'] = extracted
        if graphics:
            if any(vm.sha256_file(root / name) != digest for name, digest in gpu_data['sources'].items()):
                raise RuntimeError('Live graphics test sources changed')
            summary['graphics'] = gpu_data
        if gpu_profile:
            if any(vm.sha256_file(root / name) != checksum for name, checksum in trial['sources'].items()):
                raise RuntimeError('Live GPU test sources changed')
            laptop.validate(trial, gpu_data, expected_stamp, MODES)
            summary['gpu_profile'] = trial
        with vm.open_guarded_log(logs / f'{prefix}-summary.json') as stream:
            stream.write((json.dumps(summary, indent=2) + '\n').encode())
    print('NEKO_LIVE_ISO_TEST_PASSED: BIOS/UEFI CD+USB, desktop/input/HTTPS/GCC, ephemeral home, untouched internal disk')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('verify', 'run', 'test'))
    parser.add_argument('--no-build', action='store_true')
    parser.add_argument('--gpu', action='store_true', help='use the separate Intel + NVIDIA Live profile')
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--uefi', action='store_true')
    parser.add_argument('--usb', action='store_true')
    parser.add_argument('--apps', action='store_true', help='also open the application catalog in Xfce')
    parser.add_argument('--archives', action='store_true', help='also open and extract ZIP and 7z in Thunar')
    parser.add_argument('--disks', action='store_true', help='test disposable GPT disks on virtio, SATA and NVMe')
    parser.add_argument('--graphics', action='store_true', help='verify the Live graphics panel in Xfce')
    parser.add_argument('--build-info', action='store_true', help='compare four guest stamps and copy the commit')
    parser.add_argument('--timeout', type=int, default=900)
    args = parser.parse_args(argv)
    if sys.platform != 'linux' or os.geteuid() == 0 or str(ROOT).startswith('/mnt/'):
        parser.error('use a regular user in the native Linux workspace')
    if args.timeout < 1:
        parser.error('--timeout must be positive')
    if args.apps and args.action != 'test':
        parser.error('--apps is a Live ISO test option')
    if args.archives and args.action != 'test':
        parser.error('--archives is a Live ISO test option')
    if args.disks and args.action != 'test':
        parser.error('--disks is a Live ISO test option')
    if args.graphics and args.action != 'test':
        parser.error('--graphics is a Live ISO test option')
    if args.build_info and args.action != 'test':
        parser.error('--build-info is a Live ISO test option')
    if args.action == 'test' and (args.uefi or args.usb):
        parser.error('ISO test always checks both firmwares and both media types')
    if args.gpu and args.action == 'test':
        args.disks = True
        for tool in ('mkfs.fat', 'mcopy'):
            if shutil.which(tool) is None:
                raise RuntimeError(f'Missing Live GPU test tool: {tool}')
    if args.disks:
        import arch_live_disks
        arch_live_disks.preflight()
    build = vm.safe_directory(ROOT / 'build/archiso', create=True)
    # Same lock as publication: do not replace an ISO while QEMU reads it.
    if not os.path.lexists(iso_dir(ROOT, args.gpu)):
        options = ['--gpu'] if args.gpu else []
        if args.no_build or args.action == 'verify':
            raise RuntimeError('Live ISO is missing; run bash os arch iso build' + (' --gpu' if args.gpu else ''))
        subprocess.run(['bash', str(ROOT / 'scripts/arch-iso-build.sh'), *options], check=True)
    with vm.file_lock(ROOT / 'build/arch/.build.lock', shared=True):
        iso, _ = verify_iso(ROOT, gpu=args.gpu)
        if args.action == 'verify':
            print('NEKO_LIVE_ISO_VERIFIED')
            return
        for tool in ('qemu-system-x86_64', 'mkfs.ext4'):
            if shutil.which(tool) is None:
                raise RuntimeError(f'Missing host tool: {tool}')
        with vm.file_lock(build / '.vm.lock'):
            if args.action == 'test':
                test_iso(iso, args.headless, args.timeout, apps=args.apps, archives=args.archives, disks=args.disks,
                         graphics=args.graphics, build_info=args.build_info, gpu_profile=args.gpu)
            else:
                print('NekoOS Live: файлы сеанса временные; пользователь и пароль — neko.', flush=True)
                with tempfile.TemporaryDirectory(prefix='live-run-', dir=build) as directory:
                    firmware = vm.uefi_firmware(Path(directory)) if args.uefi else None
                    vm.run_vm(qemu_command(iso, args.headless, args.usb, firmware), args.headless, ROOT)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f'NEKO_LIVE_ISO_FAILED: {error}', file=sys.stderr)
        sys.exit(1)
