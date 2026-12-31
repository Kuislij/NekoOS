"""Read-only XAudio2 module media for a disposable offline NekoOS game VM."""
import json
from pathlib import Path
import re
import shutil

import arch_graphics_test as ui
import arch_harbor_audio as audio
from arch_report import object_fields, require, same
import arch_vm as vm
import arch_windows_preview as preview
import arch_xaudio_build as trial

HELPERS = ('tools/arch_xaudio_guest.py', 'tools/arch_harbor_audio.py', 'tools/arch_video_desktop_guest.py')
SOURCES = ('tools/arch_xaudio_vm.py', 'tools/arch_xaudio_build.py', 'tools/arch_harbor_build.py',
           'tools/arch_graphics_audit.py', 'tools/arch_render_kit.py', 'tools/arch_wind_kit.py',
           'tools/arch_snapshot.py', trial.PATCH, trial.SOURCE, *HELPERS)
STEPS = ('reserve', 'muted-x64', 'output-x64', 'muted-x86', 'output-x86')
MOUNT = r'''set -euo pipefail
export LC_ALL=C
test "$(cat /sys/class/dmi/id/product_name)" = NekoGameQA
test "$(ls /sys/class/net)" = lo
test "$(findmnt -rn -o SOURCE /)" = /dev/vda3
test "$(readlink -f /dev/disk/by-id/virtio-NEKOXAUDIO)" = /dev/vdd
test "$(cat /sys/block/vdd/ro)" = 1
test "$(pacman -Q wine)" = 'wine 11.18-1'
test "$(printf 'neko\n' | sudo -S -p '' cat /sys/class/dmi/id/product_serial)" = @TOKEN@
sudo -n mkdir -m0755 /mnt/xaudio
sudo -n mount -t ext4 -o ro,nosuid,nodev,noexec,noload /dev/vdd /mnt/xaudio
cd /mnt/xaudio
echo '@EXPECTED@  checksums' | sha256sum -c -
sha256sum --strict -c checksums
lib=$(sudo -n mktemp -d /var/lib/xaudio.XXXXXXXX)
sudo -n chmod 0755 "$lib"
for f in {x86_64,i386}-windows/xaudio2_8.dll; do
    target=/usr/lib/wine/"$f"
    test "$(pacman -Qqo "$target")" = wine
    test -f "$target" && test ! -L "$target" && ! mountpoint -q "$target" || exit 8
    sudo -n install -Dm0555 -- "$f" "$lib/$f"
    sudo -n mount --bind "$lib/$f" "$target"
    sudo -n mount -o remount,bind,ro "$target"
    cmp "$f" "$target"
    findmnt -rn -o OPTIONS -M "$target" | grep -qw ro
done
cd "$HOME"'''


def media(work, modules, probes, variant, sources):
    require(variant in trial.PAIR.modules, 'Unknown Wine variant')
    trial.wine.published(modules, pair=trial.PAIR)
    trial.verify_probes(probes)
    stage = work / 'files'
    target = stage / 'xaudio'
    target.mkdir(mode=0o700, parents=True)

    def store(path, relative, expected):
        item = target / relative
        item.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        vm.safe_regular(path)
        shutil.copyfile(path, item, follow_symlinks=False)
        trial.wine.snapshot.verify_file(item, expected, 4 * 1024**2)

    for name in HELPERS:
        store(vm.ROOT / name, Path(name).name, sources[name])
    for arch, sha in trial.PROBES.items():
        store(probes / (arch + '.exe'), arch + '.exe', sha)
    for name, sha in trial.PAIR.modules[variant].items():
        store(modules / variant / name, name, sha)
    return preview.media(work, stage, 'xaudio', '32M')


def command(disk, socket, media, token, *, record=False, record_desktop=False):
    require(re.fullmatch('[a-f0-9]{32}', token) and len(media) == 3, 'Unexpected QA configuration')
    cmd = vm.qemu_command(disk, 'grub', headless=True, qmp_path=socket, offline=True, no_reboot=True)
    cmd += ['-smbios', 'type=1,product=NekoGameQA,serial=' + token]
    backend = 'none'
    require(type(record) is bool and type(record_desktop) is bool and not (record and record_desktop),
            'Select at most one virtual output')
    if record or record_desktop:
        wav = disk.parent / 'output.wav'
        require(wav.resolve() == wav and not wav.exists() and ',' not in str(wav), 'Need a fresh QA recording')
        backend = 'wav,out.frequency=48000,out.channels=2,out.format=s16,path=' + str(wav)
    cmd += vm.audio_device(backend if record_desktop else 'none')
    cmd += vm.audio_device(backend if record else 'none', 1)
    # As in arch_render_test.attach_kit, keep all disks explicit. An implicit
    # boot drive would sort behind the QA media and change every device path.
    pos = cmd.index('-drive') + 1
    require(cmd.count('-drive') == 1 and cmd[pos].endswith(',format=qcow2,if=virtio'), 'Wrong disk layout')
    cmd[pos] = cmd[pos].removesuffix('if=virtio') + 'if=none,id=systemdisk'
    cmd += ['-device', 'virtio-blk-pci,drive=systemdisk,bootindex=1']
    for i, file in enumerate(media):
        path = str(file).replace(',', ',,')
        serial = ',serial=NEKOXAUDIO' if i == 2 else ''
        cmd += ['-drive', f'file={path},format=raw,if=none,id=medium{i},readonly=on',
                '-device', f'virtio-blk-pci,drive=medium{i}{serial}']
    return cmd


def bind(guest, key, token):
    require(vm.valid_digest(key) and re.fullmatch('[a-f0-9]{32}', token), 'Invalid QA media')
    ui.check(guest, MOUNT.replace('@EXPECTED@', key).replace('@TOKEN@', token))


def observe(guest, action):
    require(action in STEPS, 'Unknown probe')
    script = f'''desktop_environment
export LC_ALL=C.UTF-8
observed=$(python3 -IB /mnt/xaudio/arch_xaudio_guest.py {action})'''
    raw = ui.line(guest, 'NEKO_XAUDIO', script)
    require(0 < len(raw) < 1024, 'Invalid probe size')
    return json.loads(raw, object_pairs_hook=object_fields)


def expected(arch, enabled, variant):
    require(arch in trial.PROBES and variant in trial.PAIR.modules, 'Unknown PE probe')
    count = 64 if arch == 'x64' else 32
    endpoint = '00000000' if enabled else '80070490'
    lines = [f'PE{count} render={endpoint} engine=00000000']
    status = 0
    if not enabled and variant == 'control':
        # The probe exits without dereferencing a spurious pointer from the unmodified wrapper.
        lines.append('try=1 master=00000000 assigned=1')
        status = 12
    else:
        for i in (1, 2):
            lines.append(f'try={i} master={endpoint} assigned={int(enabled)}')
            if enabled:
                lines.append('stream=00000000 queued=0 frames=4800')
    return dict(sha256=trial.PROBES[arch], exit=status, lines=lines)


def check_probes(results, variant):
    require(set(results) == set(STEPS), 'Incomplete XAudio2 comparison')
    card = results['reserve'].get('card')
    require(card in ('0', '1') and same(results['reserve'], dict(
        card=card, output=audio.PRIMARY, sources=[audio.PRIMARY + '.monitor'])), 'Unexpected output device')
    for action in STEPS[1:]:
        mode, arch = action.split('-')
        require(same(results[action], expected(arch, mode == 'output', variant)), 'XAudio2 mismatch ' + action)
