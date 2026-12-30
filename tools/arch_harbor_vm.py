"""Observe both Media Foundation paths inside an isolated child of the reviewed desktop."""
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
import zlib

import arch_graphics_test as ui
import arch_harbor_audio as cable
import arch_harbor_kit as kit
import arch_harbor_plan as plan
from arch_report import object_fields, require
from arch_update import atomic_json
import arch_vm as vm
import arch_wind_vm as wind
import windows_harbor_report as ref

WORK = '/home/neko/harbor-qa'
MEDIA = WORK + '/media'


def command(disk, socket, token, iso, wav=None):
    # Reuse the locked-down Wind hardware profile, add a second playback-only device.
    driver = 'none'
    if wav is not None:
        require(wav.resolve() == wav and wav.parent == disk.parent and wav.name == 'output.wav'
                and not wav.exists() and ',' not in str(wav), 'Use a fresh private WAV')
        driver = 'wav,out.frequency=48000,out.channels=2,out.format=s16,path=' + str(wav)
    cmd = wind.command(disk, socket, token, iso) + vm.audio_device(driver, 1)
    cmd[cmd.index('-smp') + 1] = str(plan.PLATFORM['vcpus'])
    return cmd


def install(guest, token, medium, phase, variant):
    require(vm.valid_digest(medium['sha256']) and vm.valid_digest(medium['checksums'])
            and phase in kit.PHASES and variant in kit.PROFILES, 'Invalid Harbor medium or step')
    prep = r'''set -euo pipefail
export LC_ALL=C
test "$(cat /sys/class/dmi/id/product_serial)" = @ID@
test "$(cat /sys/class/dmi/id/product_name)" = NekoWindQA
test "$(ls /sys/class/net)" = lo
test "$(findmnt -rn -o SOURCE /)" = /dev/vda3
dev=/dev/disk/by-id/virtio-NEKORENDER
test -b "$dev" && test "$(readlink -f "$dev")" = /dev/vdb || exit 8
test "$(blockdev --getro "$dev")" = 1
test "$(blkid -s LABEL -o value "$dev")" = NEKOHARBOR
test "$(sha256sum <"$dev" | cut -d' ' -f1)" = @KIT@
dir=$(mktemp -d /run/harbor.XXXXXXXX)
trap 'if mountpoint -q "$dir";then umount "$dir";fi; rmdir "$dir"' EXIT
mount -t iso9660 -o ro,nosuid,nodev,noexec "$dev" "$dir"
test "$(sha256sum <"$dir/checksums" | cut -d' ' -f1)" = @CHECKS@
(cd "$dir"; sha256sum --strict -c checksums)
test "$(pacman-conf LocalFileSigLevel | sort | xargs)" = "PackageRequired PackageTrustedOnly"
mapfile -t before < <(pacman -Q | sort)
packages=("$dir"/@PHASE@/*.pkg.tar.zst)
test "${#packages[@]}" = @COUNT@
for p in "${packages[@]}"; do test -f "$p.sig"; done
pacman --noconfirm --noprogressbar -U "${packages[@]}"
cmp <(pacman -Q | sort) <({ printf '%s\n' "${before[@]}"; cat "$dir/@PHASE@/versions"; } | sort)
if test @PHASE@ = wine; then
    test "$(pacman -Q wine)" = 'wine 11.18-1'
    if test @VARIANT@ != stock; then
        # A fresh bind mount only in this offline overlay. Never replace the package's files.
        lib=$(mktemp -d /var/lib/harbor.XXXXXXXX)
        for f in @FILES@; do
            target=/usr/lib/wine/"$f"
            test "$(pacman -Qqo "$target")" = wine
            test -f "$target" && test ! -L "$target" && ! mountpoint -q "$target" || exit 8
            source=@VARIANT@
            if test "$source" = reader; then
                case "$f" in */winmm.dll) source=control ;; *) source=neko ;; esac
            fi
            install -Dm0555 -- "$dir/$source/$f" "$lib/$f"
            mount --bind "$lib/$f" "$target"
            mount -o remount,bind,ro "$target"
            cmp "$dir/$source/$f" "$target"
        done
    fi
    runuser -u neko -- cp -R -- "$dir"/{*.py,Lighthouse.mp4,x64,x86} /home/neko/harbor-qa/media
fi
echo NEKO_HARBOR_ADDED_@PHASE@'''
    prep = prep.replace('@ID@', token).replace('@KIT@', medium['sha256']).replace('@CHECKS@', medium['checksums'])
    prep = prep.replace('@PHASE@', phase).replace('@COUNT@', str(kit.PHASES[phase]))
    prep = prep.replace('@VARIANT@', variant).replace('@FILES@', ' '.join(kit.build.PARTS))
    script = wind.guard(token)
    if phase == 'wine':
        script += """test ! -e /home/neko/harbor-qa && test ! -L /home/neko/harbor-qa || exit 8
mkdir -m 700 /home/neko/harbor-qa /home/neko/harbor-qa/media
"""
    ui.check(guest, script + "printf 'neko\\n' | sudo -k -S -p '' /usr/bin/bash -c " + shlex.quote(prep) + '\nsudo -k')


def unpack(value):
    require(0 < len(value) <= 256 * 1024, 'Invalid Harbor observation')
    decoder = zlib.decompressobj()
    raw = decoder.decompress(base64.b64decode(value, validate=True), 384 * 1024)
    require(decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail, 'Unexpected compressed report')
    return json.loads(raw, object_pairs_hook=object_fields)


def observe(guest, action, key='', step='', state=''):
    args = [action]
    if key:
        require(re.fullmatch(r'x(86|64)-(Harbor|Beacon)', key) and re.fullmatch('[a-z]+', step), 'Invalid case')
        args.extend([key, step])
    if state:
        require(re.fullmatch('[a-z]+', state), 'Invalid state')
        args.append(state)
    script = f'''desktop_environment
export LC_ALL=C.UTF-8
observed=$(python3 -IB {MEDIA}/arch_harbor_guest.py {shlex.join(args)})'''
    result = unpack(ui.line(guest, 'NEKO_HARBOR', script))
    if action in ('record', 'stop') and isinstance(result, dict) and 'monitor_failure' in result:
        message = result['monitor_failure']
        require(set(result) == {'monitor_failure'} and message in cable.MONITOR_FAILURES,
                'Unexpected recorder diagnostic')
        raise RuntimeError(f'Harbor recorder {key}/{step} ({action}) — {message}')
    return result


def probe(guest, key, phase):
    inputs = observe(guest, 'play', key, phase)
    result = observe(guest, 'finish', key, phase)
    print('HARBOR_PROBE', phase, key, result['code'], result['log'].splitlines()[-1], flush=True)
    return dict(inputs=inputs, output=result)


def prepare(guest, token, medium, variant, steps):
    ui.check(guest, wind.guard(token) + vm.DESKTOP_CHECK)
    before = ui.fingerprint(guest)
    trials = {}
    components = {}
    for phase in kit.PHASES:
        print('HARBOR_INSTALL', variant, phase, flush=True)
        install(guest, token, medium, phase, variant)
        if phase != 'output':
            components[phase] = observe(guest, 'components')
        if phase == 'wine':
            info = observe(guest, 'initialize')
            require(info['parts'] == kit.PROFILES[variant], 'Unexpected Wine reader or clock in prefix')
        for key in steps.get(phase, ()):
            trials[phase + '/' + key] = probe(guest, key, phase)
    return dict(variant=variant, initialize=info, components=components, probes=trials,
                before=before, installed=ui.fingerprint(guest))


def pixels(raw, area):
    width, height, rgb = wind.colors.ppm(raw)
    require((width, height) == wind.SCREEN, 'Unexpected QEMU display')
    x, y, w, h = wind.colors.region(area, width, height)
    scale = min(w // 320, h // 180)
    require(scale >= 1, 'Image too small')
    x += (w - scale*320) // 2
    y += (h - scale*180) // 2

    def color(cx, cy):
        offset = 3*((y + cy*scale + scale//2)*width + x + cx*scale + scale//2)
        return int.from_bytes(rgb[offset:offset+3], 'big')

    image = b''.join(rgb[3*(width*row+x):3*(width*row+x+320*scale)] for row in range(y, y+180*scale))
    return dict(screen_sha256=ref.sha(raw), image_sha256=ref.sha(image),
                bits=[color(15 + 8*i, 173) for i in range(8)],
                lamps=[color(24 + 33*i, 170) for i in range(9)],
                sky=[color(82, 54), color(33, 99), color(288, 120)])


def picture(guest, work, key, step, state, images, tag=None):
    item = observe(guest, 'active', key, step, state)
    require('early' not in item, f'{key} exited at {state}')
    time.sleep(.36)
    raw = wind.capture(guest, work)
    if tag:
        images[tag] = wind.colors.png(raw)
    return dict(item, pixels=pixels(raw, item['area']))


def play(guest, work, key, step, images, preview=False):
    print('HARBOR_PLAY', key, step, flush=True)
    data = dict(inputs=observe(guest, 'play', key, step), views={})
    views = data['views']

    def show(state, name=None):
        stage = name or state
        tag = f'{step}-{stage}' if preview and stage in ('ready', 'full', 'moved') else None
        views[stage] = picture(guest, work, key, step, state, images, tag)

    press = guest.qmp.key
    show('ready')
    if step == 'again':
        press('spc')
        time.sleep(1.45)
        press('spc')
        show('paused')
        observe(guest, 'record', key, step)
        time.sleep(1.35)
        data['signals'] = observe(guest, 'stop', key, step)
        show('paused', 'still')
        press('f11')
        show('paused', 'full')
        press('alt-tab')
        ui.focus(guest, wind.report.OTHER)
        data['other'] = ui.line(guest, 'HARBOR_OTHER',
                                'desktop_environment\nobserved=$(xdotool getactivewindow getwindowname)')
        press('alt-tab')
        show('paused', 'back')
        press('f11')
        show('paused', 'window')
        press('spc')
        time.sleep(.72)
        press('spc')
        show('paused', 'later')
        press('right')
        # Wait for the real source-reader seek before sending the skip key.
        response = observe(guest, 'active', key, step, 'seek')
        require('early' not in response, 'Lost window after seek')
        data['seek'] = response
        press('k')
    else:
        if step in ('run', 'switch'):
            observe(guest, 'record', key, step)
        press('spc')
        if step == 'silent':
            data['output'] = observe(guest, 'finish', key, step)
            return data
        # The guest samples both virtual outputs and X11. Do not disturb playback with repeated host queries.
        time.sleep(8.7)
        if step in ('run', 'switch'):
            observe(guest, 'active', key, step, 'game')
            data['signals'] = observe(guest, 'stop', key, step)
    show('game')
    press('right')
    show('moved')
    press('esc')
    data['output'] = observe(guest, 'finish', key, step)
    return data


def sample_wav(path, first, last):
    """This output backend only receives samples from one virtual playback device."""
    import array
    import sys
    import wave

    require(vm.safe_regular(path).st_size <= 96*1024**2, 'Unexpected WAV size')
    with wave.open(str(path), 'rb') as wav:
        require(wav.getnchannels() == 2 and wav.getframerate() == 48000
                and wav.getsampwidth() == 2 and wav.getcomptype() == 'NONE', 'Unexpected audio format')
        count = wav.getnframes()
        peaks = []
        for pos in range(0, count, 240):
            data = array.array('h', wav.readframes(240))
            require(len(data) == min(240, count-pos)*2, 'Truncated WAV')
            if sys.byteorder == 'big':
                data.byteswap()
            left, right = (max(map(abs, data[i::2])) for i in (0, 1))
            if left or right:
                peaks.append([pos // 48, left, right])
    return dict(frames=count, sha256=vm.sha256_file(path), before=first, after=last, peaks=peaks)


def preview(images):
    require(set(images) == set(plan.PREVIEWS), 'Missing game screens')
    folder = vm.safe_directory(vm.ROOT / 'out/previews', create=True)
    for name, raw in images.items():
        dest = folder / ('harbor-' + name + '.png')
        if os.path.lexists(dest):
            vm.safe_regular(dest, writable=True)
        with tempfile.TemporaryDirectory(dir=folder) as temp:
            path = Path(temp) / 'screen.png'
            path.write_bytes(raw)
            path.replace(dest)
    return {name: ref.sha(raw) for name, raw in images.items()}


def wav_size(path):
    return vm.safe_regular(path).st_size if os.path.lexists(path) else 0


def desktop(guest, token, work, case, medium, images):
    entry = prepare(guest, token, medium, plan.VARIANTS[case], plan.PROBES[case])
    entry['case'] = case
    entry['bad'] = probe(guest, 'x64-Harbor', 'bad')
    entry['settings'] = observe(guest, 'settings')
    print('HARBOR_CLOCK', case, flush=True)
    entry['clock'] = observe(guest, 'clock')
    entry['plays'] = {}
    for pair in plan.PLAYS[case]:
        key, step = pair.split('/')
        if step == 'silent':
            entry['reserve'] = observe(guest, 'reserve')
            entry['muted_at'] = wav_size(work / 'output.wav')
        if step == 'private':
            entry['granted_at'] = wav_size(work / 'output.wav')
        save = case == 'neko' and key == 'x64-Harbor'
        entry['plays'][pair] = play(guest, work, key, step, images, save)
    entry['settings_after'] = observe(guest, 'settings')
    entry['after'] = ui.fingerprint(guest)
    guest.poweroff(timeout=150)
    entry['shutdown'] = True
    return entry


def boot(case, args, folder, logs, iso, medium, template, images):
    print('HARBOR_BOOT', case, flush=True)
    require(vm.sha256_file(iso) == medium['sha256'], 'Changed Harbor ISO')
    with tempfile.TemporaryDirectory(prefix='guest-', dir=folder) as temp:
        work = Path(temp)
        disk = work / 'system.qcow2'
        vm.create_qcow(disk, template / 'system-template.img')
        token = uuid.uuid4().hex
        socket = work / 'q.sock'
        wav = work / 'output.wav'
        cmd = command(disk, socket, token, iso, wav)
        with vm.Guest(cmd, logs / f'arch-harbor-{case}.log', timeout=args.timeout) as guest:
            guest.wait_for_shell()
            guest.qmp = vm.QMP(socket)
            entry = desktop(guest, token, work, case, medium, images)
        if case == 'repeat':
            entry['dedicated'] = sample_wav(wav, entry.pop('muted_at'), entry.pop('granted_at'))
        return entry


def exercise(args, logs, work):
    import arch_harbor_report as report

    summary = logs / 'harbor-guest.json'
    atomic_json(summary, {'result': 'incomplete'})
    template, hashes, mode = vm.verify_images()
    require(mode == 'grub' and hashes['packages.lock'] == plan.BASE, 'Need reviewed GRUB desktop')
    binaries = plan.references()
    sources = plan.hashes()
    print('HARBOR_KIT', flush=True)
    iso, medium = kit.prepare(work, vm.ROOT / 'build/arch/rootfs', args.guest.absolute(),
                              args.cache.absolute(), args.modules.absolute(), args.tide.absolute(), args.download)
    require(medium['binaries'] == binaries, 'Changed Harbor or Beacon')
    platform = dict(plan.PLATFORM, qemu=subprocess.check_output(
        ['qemu-system-x86_64', '--version'], text=True, timeout=10).split()[3])
    images = {}
    data = dict(schema=1, suite='harbor-guest', windows=plan.REFERENCE, sources=sources,
                platform=platform, images=hashes, kit=medium, boots=[], result='incomplete')
    for case in plan.BOOTS:
        entry = boot(case, args, work, logs, iso, medium, template, images)
        data['boots'].append(entry)
        if case == 'neko':
            data['png'] = preview(images)
        atomic_json(summary, data)
    data['after'] = vm.verify_images()[1]
    data['kit_after'] = vm.sha256_file(iso)
    require(sources == plan.hashes(), 'Changed test sources')
    ref.verify_kit(args.guest.absolute())
    kit.build.published(args.modules.absolute())
    data['result'] = 'observed'
    atomic_json(summary, data)
    result = report.validate(data)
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
        with tempfile.TemporaryDirectory(prefix='h-', dir=root / 'build') as temp:
            return exercise(args, logs, Path(temp))
