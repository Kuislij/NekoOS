"""Exercise the optional Live GPU medium without attaching a user disk or claiming physical results."""
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import time

import arch_driver_kit as kit
import arch_driver_report as drivers
import arch_graphics_test as ui
import arch_render_report as scenes
from arch_report import require, same
import arch_vm as vm

# The exact image inventory and the MTREE digests from the signed base of #68.
PACKAGES = '273894777825ab51c9d28a4c87db6f183fb9b2689829402b2e4d23ca0518d9af'
KERNEL = kit.PROFILES[kit.BASE]['kernel']
FILES = sorted(path for paths in kit.tracked(KERNEL).values() for path in paths)
# Subset of the same #68 file map, extracted from the boot image separately.
EARLY = [path for path in FILES if path.endswith('.ko.zst') or path.startswith('usr/lib/firmware/')]
INIT_FILES = 'b3cb79e4ee8a3c10570b2d89cdb52649ae5c9400003bbe849e96e34822da825d'
VMLINUZ = '8ebc2c71271e000540f0a7545afd8e73504fcb724671f3d38c720b241842b901'
# Additional MTREE entries from the same signed nvidia-utils and lib32-nvidia-utils.
EXTRA = {
    'usr/lib/libnvidia-ml.so.1': '283793c0c30dc32f87c0e9fc9b5326fe764bad156e61afa3e997684c47b29a95',
    'usr/lib32/libnvidia-ml.so.1': '1d032a6516ab3b7f488aefe21138522c605dfc7b26dd860f7f8cc104261cc01e',
    'usr/share/vulkan/implicit_layer.d/nvidia_layers.json':
        '9ee88154bd4970863404e3ca9aa8665d454e283b128a06f2f9bea6cad4ea6bbb',
}
SOURCES = scenes.INPUTS + ('tools/arch_live_gpu.py', 'tools/arch_live_report.py', 'tools/arch_driver_kit.py',
                           'tools/arch_driver_report.py', 'scripts/arch-iso-build.sh', 'live/packages.x86_64',
                           'live/packages.gpu.x86_64')
BLACKLIST = 'module_blacklist=nvidia,nvidia_modeset,nvidia_drm,nvidia_uvm,nouveau'
FIRMWARES = ('bios', 'uefi')


def versions():
    result = dict(scenes.BASE)
    for name in ('glibc', 'libdrm', 'mesa', 'sdl3', 'vulkan-icd-loader'):
        result['lib32-' + name] = result[name]
    result.update({'lib32-libglvnd': '1.7.0-1', 'lib32-llvm-libs': '1:22.1.8-1', 'nvidia-prime': '1.0-6',
                   'nvidia-open': kit.PROFILES[kit.BASE]['module']})
    for prefix in ('', 'lib32-'):
        result[prefix + 'nvidia-utils'] = kit.COMMON + '-1'
        for name in ('vulkan-intel', 'vulkan-swrast'):
            result[prefix + name] = result['mesa']
    return result


def efi_offset(sector, size):
    """The pinned archiso baseline puts one EFI System Partition in the hybrid MBR."""
    require(len(sector) == 512 and sector[510:] == b'\x55\xaa', 'Missing Live GPU MBR')
    entries = [struct.unpack_from('<II', sector, i + 8)
               for i in range(446, 510, 16) if sector[i+4] == 0xef]
    require(len(entries) == 1, 'Expected one Live GPU EFI partition')
    start, count = entries[0]
    require(start > 0 and 0 < count <= 2**21 and (start + count) * 512 <= size,
            'Invalid Live GPU EFI partition bounds')
    return start * 512


def efi_files(iso):
    # Read the ESP without mounting it or handing an external program a device.
    with iso.open('rb') as image:
        offset = efi_offset(image.read(512), os.fstat(image.fileno()).st_size)
    hashes = {}
    with tempfile.TemporaryDirectory() as work:
        for name in ('vmlinuz-linux', 'initramfs-linux.img'):
            dest = Path(work) / name
            subprocess.run(['mcopy', '-i', f'{iso}@@{offset}', f'::/neko/boot/x86_64/{name}', dest],
                           env={'HOME': work, 'LC_ALL': 'C', 'PATH': os.environ['PATH']},
                           stdin=subprocess.DEVNULL, check=True, timeout=90)
            hashes[name] = vm.sha256_file(dest)
    require(hashes['vmlinuz-linux'] == VMLINUZ, 'EFI kernel differs from the signed Linux package')
    return hashes


def boot_files(guest):
    # lsinitcpio handles both early and main archives. Extract only in guest RAM, unprivileged.
    raw = ui.line(guest, 'NEKO_GPU_BOOT', r'''test "$(id -u)" = 1000
observed=$(python3 -IB - <<'PY'
from pathlib import Path
import hashlib, subprocess, tempfile
def sha(path):
    assert path.is_file() and not path.is_symlink(), path
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()
boot = Path('/run/archiso/bootmnt/neko/boot/x86_64')
ramdisk = boot / 'initramfs-linux.img'
with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
    tree = Path(tmp)
    subprocess.run(['/usr/bin/lsinitcpio', '-x', ramdisk], stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, cwd=tree, check=True, timeout=120)
    assert [p.name for p in (tree / 'usr/lib/modules').iterdir()] == ['@KERNEL@']
    print(sha(boot / 'vmlinuz-linux'), sha(ramdisk), *(sha(tree / p) for p in @PATHS@))
PY
)'''.replace('@KERNEL@', KERNEL).replace('@PATHS@', repr(EARLY)))
    kernel, ramdisk, *sums = raw.split()
    files = dict(zip(EARLY, sums, strict=True))
    return dict(iso={'vmlinuz-linux': kernel, 'initramfs-linux.img': ramdisk},
                early=hashlib.sha256(kit.encode(files)).hexdigest())


def check_boot(entry):
    esp = entry['efi']
    require(set(entry) == {'efi', 'iso', 'early'} and set(esp) == {'vmlinuz-linux', 'initramfs-linux.img'}
            and esp['vmlinuz-linux'] == VMLINUZ and vm.valid_digest(esp['initramfs-linux.img'])
            and esp['initramfs-linux.img'] != VMLINUZ and same(esp, entry['iso']) and entry['early'] == INIT_FILES,
            'Kernel or early graphics files differ between the signed packages, ISO and EFI')


def evidence(root, iso):
    require(vm.sha256_file(iso.parent / 'packages.lock') == PACKAGES, 'Review the Live GPU inventory')
    return dict(boot={'efi': efi_files(iso)}, sources={name: vm.sha256_file(root / name) for name in SOURCES},
                probe32=vm.sha256_file(root / 'build/arch/graphics-probe32'), installations={},
                accelerator='kvm' if 'kvm' in vm.acceleration() else 'qemu', fallback={})


def installation(guest, helper):
    # All filenames come from the trusted source tree. No report supplies guest commands or paths.
    script = r'''export LC_ALL=C
test "$(id -u)" = 1000
test "$(stat -c '%u:%a' /usr/local/lib/nekoos/graphics/probe32)" = '0:755'
test -x /usr/local/lib/nekoos/graphics/probe32
test -x /usr/bin/prime-run
python3 -IB - <<'PY'
import sys
sys.path.insert(0, '/usr/local/lib/nekoos/graphics')
import frames
assert frames.prime_environment() == frames.OFFLOAD
PY
test "$(uname -r)" = '@KERNEL@'
test "$(modinfo -F version nvidia)" = '@VERSION@'
test "$(modinfo -F vermagic nvidia | cut -d' ' -f1)" = "$(uname -r)"
test -z "$(grep -o 'module_blacklist=[^ ]*' /proc/cmdline || true)"
test -s /usr/share/licenses/nvidia-utils/LICENSE
python3 -IB -c 'import json; assert json.load(open("/usr/share/nekoos/live-build.json"))["profile"] == "live-gpu"'
observed=$( { pacman -Q | sha256sum
sha256sum /usr/local/lib/nekoos/graphics/probe32
cd /
sha256sum @FILES@
} | cut -d' ' -f1 | paste -sd, )
'''
    raw = ui.line(guest, 'NEKO_GPU_LIBRARIES', script.replace('@KERNEL@', KERNEL)
                  .replace('@VERSION@', kit.COMMON).replace('@FILES@', ' '.join([*FILES, *EXTRA])))
    packages, binary, *values = raw.split(',')
    files = dict(zip(FILES, values[:len(FILES)], strict=True))
    extra = dict(zip(EXTRA, values[len(FILES):], strict=True))
    require(extra == EXTRA, 'Live NVML or Optimus layer differs from the signed drivers')
    digest = hashlib.sha256(kit.encode(files)).hexdigest()
    require(digest == drivers.FILES[kit.BASE], 'Live graphics libraries do not match signed packages')
    require(binary == helper and packages == PACKAGES, 'Unexpected Live GPU probe or packages')
    return dict(packages=packages, probe32=binary, files=digest, extra=extra)


# Only files in arch_iso's private temporary directory. No drive/device argument.
SENTINEL = 'Мои документы\n'.encode()
SENTINEL_SHA = hashlib.sha256(SENTINEL).hexdigest()


def export_drive(work):
    volume = work / 'report.img'
    with volume.open('xb') as disk:
        disk.truncate(64 * 1024**2)
    subprocess.run(['mkfs.fat', '-F', '32', '-n', 'NEKOGPU', volume], check=True, timeout=30)
    before = work / 'before.txt'
    with before.open('xb') as stream:
        stream.write(SENTINEL)
    subprocess.run(['mcopy', '-i', volume, before, '::/before.txt'], check=True, timeout=30)
    return ['-drive', 'if=none,id=export,file=' + str(volume).replace(',', ',,') + ',format=raw',
            '-device', 'usb-storage,drive=export,serial=nekoexport,removable=on']


def save_to_usb(guest, capture):
    # The serial shell is not the active seat. Use the same GVfs service as Thunar.
    ui.check(guest, r'''desktop_environment
test "$(id -u)" = 1000
dev=$(readlink -e /dev/disk/by-label/NEKOGPU)
test "$(lsblk -nd -o SERIAL "$dev")" = nekoexport
test "$(lsblk -nd -o TRAN "$dev")" = usb
test -z "$(findmnt -rn -S "$dev")"
gio mount -d "$dev"
test "$(findmnt -rn -S "$dev" -o TARGET)" = /run/media/neko/NEKOGPU
test -w /run/media/neko/NEKOGPU
test -f /run/media/neko/NEKOGPU/before.txt''')
    ui.focus(guest, 'Графика NekoOS — Сравнение')
    guest.qmp.key('ctrl-s')
    ui.focus(guest, 'Сохранить отчёт о графике')
    ui.check(guest, r'''desktop_environment
read -r sw sh < <(xdotool getdisplaygeometry)
read -r x y w h < <(xdotool getwindowgeometry --shell "$(xdotool getactivewindow)" |
    awk -F= '/^(X|Y|WIDTH|HEIGHT)=/ {v[$1]=$2} END {print v["X"],v["Y"],v["WIDTH"],v["HEIGHT"]}')
(( x >= 0 && y >= 0 && w >= 480 && h >= 300 && x+w <= sw && y+h <= sh ))
xdotool key --clearmodifiers ctrl+a
xdotool type --clearmodifiers --delay 25 /run/media/neko/NEKOGPU/frames.json
sleep .4''')
    capture('save-usb')
    guest.qmp.key('ret')
    ui.focus(guest, 'Графика NekoOS — Сравнение')
    ui.check(guest, r'''desktop_environment
dev=$(readlink -e /dev/disk/by-label/NEKOGPU)
test -s /run/media/neko/NEKOGPU/frames.json
gio mount -u /run/media/neko/NEKOGPU
test -z "$(findmnt -rn -S "$dev")"''')


def read_export(work, logs, record):
    """Read after the VM has shut down. Never trust a report-supplied path."""
    hashes = {}
    for filename in ('before.txt', 'frames.json'):
        output = work / ('copied-' + filename)
        subprocess.run(['mcopy', '-i', work / 'report.img', '::/' + filename, output],
                       stdin=subprocess.DEVNULL, check=True, timeout=30)
        require(vm.safe_regular(output).st_size <= 65536, 'Unexpected USB export size')
        hashes[filename] = vm.sha256_file(output)
    require(hashes == {'frames.json': record['export_sha256'], 'before.txt': SENTINEL_SHA},
            'USB export differs from the saved file or changed the existing document')
    record['usb'] = hashes
    with vm.open_guarded_log(logs / 'arch-iso-gpu-export.json') as stream:
        stream.write(vm.read_regular(work / 'copied-frames.json'))
    print('NEKO_LIVE_GPU_USB_EXPORT', hashes['frames.json'], flush=True)


def exercise(guest, mode, record, work, previews):
    import arch_render_test as test
    record['installations'][mode] = installation(guest, record['probe32'])
    if mode == 'bios-cd':
        record['boot'].update(boot_files(guest))
        check_boot(record['boot'])
        record['automatic'] = test.automatic(guest, True)
        test.check_output(guest, record['automatic'])
        record['refusal'] = test.serial_json(guest, r'''status=0
observed=$(set -o pipefail; /usr/local/bin/neko-graphics --render --prime | base64 -w0) || status=$?
test "$status" = 1''')
    if mode == 'uefi-usb':
        pair, screens, pixels = test.manual(guest, work, previews, also_prime=True, export=save_to_usb)
        test.check_output(guest, pair['auto'])
        test.check_output(guest, pair['return'])
        saved = ui.line(guest, 'NEKO_GPU_EXPORT', r'''shopt -s nullglob
files=("$HOME"/NekoOS-GPU-*.json)
test "${#files[@]}" = 1
exported="${files[0]}"
test -f "$exported" && test ! -L "$exported"
test "$(stat -c '%u:%a' "$exported")" = 1000:600
observed=$(sha256sum "$exported" | cut -d' ' -f1)''')
        record.update(interactive=pair, screens=screens, scanout=pixels, export_sha256=saved)
    print('NEKO_LIVE_GPU', mode, f'packages=633 signed-files={len(FILES)+len(EXTRA)}', flush=True)


def choose_fallback(guest, firmware, image):
    normal = f'NekoOS Live GPU (x86_64, {firmware.upper()})'
    second = f'NekoOS Live GPU - no NVIDIA (x86_64, {firmware.upper()})'
    while time.monotonic() < guest.deadline and guest.process.poll() is None:
        text = guest.content()
        if normal in text and second in text:
            require(text.index(normal) < text.index(second), 'Recovery entry precedes the default')
            time.sleep(.35)
            guest.qmp.key('down')
            guest.qmp.screenshot(image)
            guest.qmp.key('ret')
            return
        if 'Linux version ' in text:
            break
        time.sleep(.1)
    raise RuntimeError('No Live GPU recovery menu')


def fallback(iso, work, previews, logs, headless, timeout, stamp):
    import arch_iso
    result = {}
    for fw in FIRMWARES:
        print('NEKO_LIVE_GPU_RECOVERY', fw, flush=True)
        with tempfile.TemporaryDirectory(dir=work) as temporary:
            folder = Path(temporary)
            socket = folder / 'q'
            firmware = vm.uefi_firmware(folder) if fw == 'uefi' else None
            cmd = arch_iso.qemu_command(iso, headless, True, firmware, socket, test=True)
            with vm.Guest(cmd, logs / f'arch-iso-gpu-recovery-{fw}.log', timeout=timeout) as guest:
                while not socket.exists():
                    require(guest.process.poll() is None and time.monotonic() < guest.deadline, 'No recovery QMP')
                    time.sleep(.1)
                guest.qmp = vm.QMP(socket)
                menu = previews / f'menu-{fw}.png'
                desktop = previews / f'recovery-{fw}.png'
                choose_fallback(guest, fw, menu)
                guest.wait_for_shell()
                guest.check(vm.DESKTOP_CHECK, 'NEKO_GPU_DESKTOP')
                seen = arch_iso.observe_build(guest)
                require(seen == stamp, 'Recovery booted another kernel image')
                value = ui.line(guest, 'NEKO_GPU_RECOVERY', r'''test "$(findmnt -n -o FSTYPE /)" = overlay
for module in nvidia nvidia_modeset nvidia_drm nvidia_uvm nouveau; do test ! -e "/sys/module/$module"; done
observed=$(grep -o 'module_blacklist=[^ ]*' /proc/cmdline)''')
                require(value == BLACKLIST, 'Wrong recovery kernel command line')
                guest.qmp.screenshot(desktop)
                guest.poweroff(90)
                result[fw] = dict(menu=vm.sha256_file(menu), desktop=vm.sha256_file(desktop),
                                  stamp=seen, blacklist=value, poweroff=True)
    return result


# Versions of frames.py in the three published images which stored only two runs.
PAIR_EXPORTS = {
    '6312776ee2a2b457fc6dd9a471e453a64facb37e583ff449f675e83fcaf5db69',
    '34b0ca056c15cd66370b30b33c0b79a9f44d7d93b9696df5b95e67ce5d18a3d0',
    '126a835f0c69c25c0ffbd170b1432fa62a29102de2acc3d5e0bac365afa61fac',
}


def export_digest(stamp, pair):
    data = dict(schema=2 if 'return' in pair else 1, kind='neko-gpu', build=stamp, runs=pair,
                physical_verified=False)
    return hashlib.sha256((json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2,
                                      allow_nan=False) + '\n').encode()).hexdigest()


def check_refusal(value, system, interactive):
    expected = dict(schema=1, interactive=interactive, system=system, requested='nvidia-prime',
                    physical_verified=False, cases=[dict(bits=b, api=a, status='unavailable', reason='prime-guest')
                                                    for b, a in scenes.CASES])
    require(same(value, expected), 'PRIME was not explicitly refused on a virtual GPU')


def validate(record, graphics, stamp, modes):
    require(set(record) == {'sources', 'boot', 'probe32', 'installations', 'accelerator', 'fallback', 'automatic',
                            'refusal', 'interactive', 'screens', 'scanout', 'export_sha256', 'usb'}
            and record['accelerator'] in ('kvm', 'qemu') and vm.valid_digest(record['probe32'])
            and record['probe32'] != graphics['probe'], 'Incomplete Live GPU experiment')
    ui.digests(record['sources'], SOURCES)
    check_boot(record['boot'])
    require(set(record['installations']) == set(modes) and set(record['fallback']) == set(FIRMWARES),
            'Missing GPU boot modes')
    for entry in record['installations'].values():
        require(same(entry, dict(packages=PACKAGES, files=drivers.FILES[kit.BASE], probe32=record['probe32'], extra=EXTRA)),
                'Changed kernel, module, firmware, libraries or executable')
    for entry in record['fallback'].values():
        require(set(entry) == {'menu', 'desktop', 'stamp', 'blacklist', 'poweroff'}
                and entry['poweroff'] is True and entry['blacklist'] == BLACKLIST and same(entry['stamp'], stamp)
                and all(vm.valid_digest(entry[k]) for k in ('menu', 'desktop')) and entry['menu'] != entry['desktop'],
                'Missing recovery boot proof')
    system = dict(kernel=KERNEL, nvidia_module='-', complete=True, environment=record['accelerator'],
                  cards=[dict(pci='1af4:1050', driver='virtio_gpu', module='virtio_gpu', branch='virtual')],
                  packages=versions(), helpers={'64': graphics['probe'], '32': record['probe32']})
    if ui.OUTPUTS in graphics['sources']:
        system['outputs'] = scenes.VIRTIO_OUTPUTS
    pair = record['interactive']
    source = graphics['sources'].get(ui.OVERLAY + ui.PROGRAM + 'frames.py')
    require(vm.valid_digest(source), 'Missing the source of the frame comparison')
    repeat = source not in PAIR_EXPORTS
    expected = {'auto', 'nvidia-prime', 'return'} if repeat else {'auto', 'nvidia-prime'}
    require(set(pair) == expected, 'Missing the expected automatic or PRIME runs')
    count = scenes.check_measurement(record['automatic'], system, True, False)
    count += scenes.check_measurement(pair['auto'], system, True, True)
    check_refusal(record['refusal'], system, False)
    check_refusal(pair['nvidia-prime'], system, True)
    if repeat:
        count += scenes.check_measurement(pair['return'], system, True, True)
        for before, after in zip(pair['auto']['cases'], pair['return']['cases'], strict=True):
            require(before['frame_ns'] != after['frame_ns'], 'Reused initial frame times after PRIME')
    require(record['export_sha256'] == export_digest(stamp, pair), 'Saved report differs from the compared runs')
    require(same(record['usb'], {'frames.json': record['export_sha256'], 'before.txt': SENTINEL_SHA}),
            'The Live GPU export did not survive on removable media')
    names = scenes.SCREENS + ('prime', 'save', 'save-usb')
    checks = scenes.SCREENS[1:-1]
    if repeat:
        other = tuple('return-' + name for name in checks)
        checks += other
        names += ('return', *other)
    ui.digests(record['screens'], names)
    if repeat:
        require(len({record['screens'][key] for key in (*other, 'return')}) == 5,
                'Missing the second series of windows')
    # The same still frame can appear both times, before the next keyboard/mouse event.
    original = scenes.SCREENS + ('prime', 'save', 'save-usb') + (('return',) if repeat else ())
    require(len({record['screens'][key] for key in original}) == len(original)
            and same(record['scanout'], {k: 9 for k in checks}), 'Missing GPU display or input')
    return dict(software_scenes=count, timed_frames=120*count, gpu_verified=False, recovery_boots=2,
                prime_refusals=2, signed_boot_files=len(EARLY), signed_files=len(FILES)+len(EXTRA),
                usb_export_sha256=record['export_sha256'])
