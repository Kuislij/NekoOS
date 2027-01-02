#!/usr/bin/env python3
"""Exercise NekoOS graphics at first login, then replace the GPU on the same disposable disk."""
import argparse
import base64
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import uuid

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import arch_input as controls
from arch_report import object_fields, replay, require, same, verify_blob
import arch_update as update
import arch_vm as vm

ROOT = vm.ROOT
OVERLAY = 'arch/airootfs'
PROGRAM = '/usr/local/lib/nekoos/graphics/'
GUEST = ('/usr/local/bin/neko-graphics', '/usr/share/applications/neko-graphics.desktop',
         '/etc/skel/.config/autostart/neko-desktop-defaults.desktop',
         '/usr/local/lib/nekoos/desktop-first-login.sh',
         *(PROGRAM + name for name in ('window.py', 'diagnostics.py', 'renderer.py', 'catalog.json', 'nvidia.ids')))
SOURCES = ('tools/arch_graphics_test.py', 'tools/arch_vm.py', 'tools/arch_input.py',
           'tools/arch_report.py', 'arch/graphics/probe.rs', 'arch/graphics/build.sh',
           'scripts/arch.sh', 'scripts/arch-build.sh', 'scripts/arch-build-root.sh',
           'arch/airootfs/usr/local/lib/nekoos/setup-desktop.sh', *(OVERLAY + path for path in GUEST))
PRE_SCENE = SOURCES
GUEST += (PROGRAM + 'frames.py',)
SOURCES += (OVERLAY + PROGRAM + 'frames.py', 'arch/graphics/scene.rs',
            *('arch/graphics/scene/' + part + '.rs' for part in ('sdl', 'gpu', 'draw', 'usage')))
PRE_VIDEO = SOURCES
VIDEO_FILES = (PROGRAM + 'video.py', '/etc/mpv/mpv.conf', '/etc/xdg/mimeapps.list')
GUEST += VIDEO_FILES
SOURCES += ('arch/video/lighthouse.rs', 'arch/packages.x86_64', *(OVERLAY + path for path in VIDEO_FILES))
NVML = 'arch/graphics/scene/nvidia.rs'
OUTPUTS = 'arch/graphics/outputs.rs'
WINDOW_INPUTS = ('arch/graphics/scene/window.rs', 'arch/graphics/scene/window/client.rs',
                 'arch/graphics/scene/window/x11.rs')
SOURCES += (NVML, OUTPUTS, *WINDOW_INPUTS)
OVERVIEW = 'Графика NekoOS'
DRIVERS = OVERVIEW + ' — Драйверы'
DEVICES = {'bios': ('1af4:1050', 'virtio', 'virtio_gpu', 'virtio_gpu'),
           'uefi': ('1234:1111', 'qemu', 'bochs-drm', 'bochs')}
STEPS = ('overview', 'drivers', 'refresh', 'back', 'close')


def validate_inventory(row, firmware, *, live=False):
    # Live CD and USB always use virtio-vga with working user-mode networking.
    pci, family, driver, module = DEVICES['bios' if live else firmware]
    require(set(row) == {'schema', 'cards', 'gl', 'free', 'default_route', 'nvidia_module', 'firmware',
                         'mode', 'reasons', 'live', 'can_install', 'physical_nvidia_tested', 'complete',
                         'options', 'secure_boot', 'kernel', 'snapshot'}, 'Неожиданные поля диагностики')
    require(type(row['free']) is int and row['free'] > 0, 'Нет свободного места для сеанса')
    expected = dict(schema=1, complete=True, default_route=live, nvidia_module='-', live=live,
                    can_install=False, physical_nvidia_tested=False, firmware=firmware,
                    mode='diagnostic', options=[], kernel='7.2.7-arch1-1', snapshot='2026/09/29')
    require(same({key: row[key] for key in expected}, expected), 'Неверный режим диагностики')
    secure = row['secure_boot']
    require(secure in (('na',) if firmware == 'bios' else ('off', 'unknown')), 'Неверная проверка EFI')
    reasons = ['live', 'virtual'] if live else ['virtual']
    if secure == 'unknown':
        reasons.append('firmware')
    if not live:
        reasons.append('offline')
    require(row['reasons'] == reasons, 'Не объяснены ограничения виртуального адаптера')
    card, = row['cards']
    require(set(card) == {'pci', 'family', 'branch', 'model', 'driver', 'module', 'boot_display'}
            and (card['pci'], card['family'], card['branch'], card['driver'], card['module'])
            == (pci, family, 'virtual', driver, module) and card['boot_display'] == 'yes',
            'Неверный виртуальный адаптер или его модуль')
    require(0 < len(card['model']) <= 160 and card['model'].isprintable()
            and not re.search(r'[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]|[0-9a-f-]{20}', card['model'], re.I),
            'Посторонние идентификаторы в модели')
    gl = row['gl']
    require(same(gl, dict(mode='software', matched=False, pci=None, renderer=gl['renderer']))
            and re.fullmatch(r'(?:llvmpipe|softpipe)(?: \([A-Za-z0-9 .,()+_-]{1,96}\))?', gl['renderer']),
            'Виртуальный экран должен подтвердить программную отрисовку')


def window_inputs(record, names):
    # Only already-published main modules were built without the X11 observer.
    if record.get('arch/graphics/probe.rs') in (
            'b325baa76e82b09464c6a0d8ff3a0da72eee727d8081fe4375df2665676cbbfc',
            '40f3379abbfee5657dd4563dd51a344b088875d377d3b2343230b2d68c071fe1',
            '132b7c713c141c7246c0e50fece72626a3ee1bf55b0bf9f251d6470f7f952d28',
            'd724067039a905a19845f2855996952774082b20674275aa2e1e4d1b99ba5898'):
        return tuple(path for path in names if path not in WINDOW_INPUTS)
    return names


def digests(mapping, names):
    require(set(mapping) == set(window_inputs(mapping, names)) and all(vm.valid_digest(v) for v in mapping.values()),
            'Неверный состав контрольных сумм')


def scene_sources(record, names):
    names = window_inputs(record, names)
    # Older, published probes did not inspect DRM connectors.
    if record.get('arch/graphics/probe.rs') in (
            '40f3379abbfee5657dd4563dd51a344b088875d377d3b2343230b2d68c071fe1',
            '132b7c713c141c7246c0e50fece72626a3ee1bf55b0bf9f251d6470f7f952d28'):
        names = tuple(path for path in names if path != OUTPUTS)
    # The published desktop/video trials predate the optional NVML sampler.
    # Only the exact earlier scene and GPU implementation used no sampler.
    if (record.get('arch/graphics/scene.rs') == '82c3a86a379ab5b8c1853d5bd182d500552c8e20df648668508a2985f791e153'
            and record.get('arch/graphics/scene/gpu.rs') == '9ec52b3125cf1548a1773b11ae4e5ce958387f8e4dc5952fc868037f47050468'):
        return tuple(path for path in names if path != NVML)
    return names


def sources(record):
    # Keep the published pre-scene desktop and Live trials reproducible.
    # A missing file in a newer report must not activate legacy handling.
    if (record.get('arch/graphics/probe.rs') == 'b325baa76e82b09464c6a0d8ff3a0da72eee727d8081fe4375df2665676cbbfc'
            and record.get(OVERLAY + PROGRAM + 'window.py') in (
                '824ddb35577dd48f0672f427ec0ac8b2f51c4d696064d883c379bc7518ce2ce5',
                'c2a94d3d4f9d031f62e42e742ad75fcca528e6efbf97c3326d32c8d77210b717')):
        return PRE_SCENE
    if (record.get('arch/graphics/probe.rs') == '40f3379abbfee5657dd4563dd51a344b088875d377d3b2343230b2d68c071fe1'
            and record.get(OVERLAY + PROGRAM + 'window.py') ==
            '69fb903f54dbd10ae38085f39cbda46eb939553e043e95b5b753070d2b74c470'):
        return PRE_VIDEO
    return scene_sources(record, SOURCES)


def validate(data):
    require(set(data) == {'schema', 'images', 'after', 'sources', 'probe', 'boots', 'result'}
            and same(data['schema'], 1) and data['result'] == 'passed', 'Незавершённый прогон')
    digests(data['sources'], sources(data['sources']))
    digests(data['images'], vm.IMAGE_NAMES)
    require(vm.valid_digest(data['probe']) and same(data['images'], data['after']), 'Шаблон изменился')
    require(len(data['boots']) == 2, 'Нужны два входа')
    baseline = None
    for fw, boot in zip(DEVICES, data['boots']):
        first = fw == 'bios'
        require(set(boot) == {'entry', 'steps', 'screens', 'inventory', 'before', 'after', 'poweroff'}
                and boot['poweroff'] is True and boot['entry'] == ('welcome-click' if first else 'desktop-file')
                and boot['steps'] == list(STEPS), 'Не проверен обычный путь через окно')
        digests(boot['screens'], ('welcome', 'overview', 'drivers') if first else ('overview', 'drivers'))
        require(len(set(boot['screens'].values())) == len(boot['screens']), 'Не сменилось содержимое окна')
        require(vm.valid_digest(boot['before']) and boot['before'] == boot['after']
                and (first or boot['before'] == baseline), 'Изменились пакеты или настройки')
        baseline = boot['before']
        a, b = boot['inventory']
        for row in (a, b):
            validate_inventory(row, fw)
        require(same(dict(a, free=0), dict(b, free=0)), 'Повторное обнаружение изменило результат')
    return dict(boots=2, cards=[d[0] for d in DEVICES.values()], physical_nvidia_tested=False,
                packages_changed=False, result='passed')


def check(guest, script):
    guest.check(script, 'NEKO_GRAPHICS_' + uuid.uuid4().hex)


def line(guest, prefix, command):
    tag = prefix + '_' + uuid.uuid4().hex
    check(guest, command + '\nprintf "\\n%s %s\\n" ' + tag + ' "$observed"')
    value, = (s[len(tag) + 1:] for s in guest.content().splitlines() if s.startswith(tag + ' '))
    return value


def inventory(guest):
    raw = line(guest, 'NEKO_VIDEO', '''desktop_environment
observed=$(timeout 45 /usr/local/bin/neko-graphics --json | base64 -w0)''')
    return json.loads(base64.b64decode(raw, validate=True), object_pairs_hook=object_fields)


def fingerprint(guest):
    # The login marker must stay the same even across the simulated hardware change.
    return line(guest, 'NEKO_VIDEO_STATE', r'''sudo -k
test "$(id -u)" = 1000
test "$(ls /sys/class/net)" = lo
observed=$({
    LC_ALL=C pacman -Q
    sha256sum /etc/pacman.conf /etc/mkinitcpio.conf /etc/pacman.d/mirrorlist
    find /etc/X11 /etc/modprobe.d /etc/modules-load.d -type f -print0 | sort -z | xargs -0r sha256sum
    stat -c '%i %y' "$HOME/.config/nekoos/desktop-initialized"
} | sha256sum | cut -d' ' -f1)''')


def focus(guest, title):
    check(guest, f'''desktop_environment
for i in {{1..180}}; do
    if xdotool search --onlyvisible --name '^{title}$' | grep -Fx "$(xdotool getactivewindow)"; then break; fi
    sleep .2
done
xdotool search --onlyvisible --name '^{title}$' | grep -Fx "$(xdotool getactivewindow)"''')
    time.sleep(.35)


def session(guest, fw, previews, manifest):
    screens = {}

    def capture(name):
        path = previews / f'arch-graphics-{fw}-{name}.png'
        size = guest.qmp.screenshot(path)
        screens[name] = vm.sha256_file(path)
        return size

    if fw == 'bios':
        # Observe before DESKTOP_CHECK, which deliberately brings Thunar to the front.
        geom = line(guest, 'NEKO_HINT', r'''until desktop_environment; do sleep .2; done
id=$(timeout 90 xdotool search --sync --onlyvisible --name '^Видеоадаптеры NekoOS$' | head -n1)
sleep .35
test "$(xdotool getactivewindow)" != "$id"
LC_ALL=C xprop -id "$id" WM_HINTS | grep -i 'accepts input or input focus: False'
eval "$(xdotool getwindowgeometry --shell "$id")"
observed="$X $Y $WIDTH $HEIGHT"''')
        x, y, width, height = map(int, geom.split())
        screen = capture('welcome')
        require(width >= 225 and height >= 100, 'Слишком маленькая карточка')
        controls.pointer(guest.qmp, screen, x + 60, y + height - 31)
        controls.click(guest.qmp)
        focus(guest, OVERVIEW)
        entry = 'welcome-click'
    else:
        check(guest, vm.DESKTOP_CHECK)
        entry = 'desktop-file'
    check(guest, '''desktop_environment
desktop-file-validate /usr/share/applications/neko-graphics.desktop
if xdotool search --onlyvisible --name '^Видеоадаптеры NekoOS$'; then exit 1; fi
sha256sum -c - <<'FILES'
''' + manifest + '\nFILES')
    before = fingerprint(guest)
    if fw == 'uefi':
        check(guest, '''desktop_environment
nohup gio launch /usr/share/applications/neko-graphics.desktop </dev/null >"$XDG_RUNTIME_DIR/graphics.log" 2>&1 &''')
    focus(guest, OVERVIEW)
    capture('overview')
    first = inventory(guest)
    print(f'NEKO_GRAPHICS_DEVICE {fw} {first["cards"]} {first["gl"]}', flush=True)
    validate_inventory(first, fw)
    guest.qmp.key('ctrl-2')
    focus(guest, DRIVERS)
    check(guest, r'''desktop_environment
id=$(xdotool getactivewindow)
timeout 20 neko-graphics
timeout 20 neko-graphics --welcome
test "$(xdotool search --onlyvisible --name '^Графика NekoOS.*$')" = "$id"
test "$(xdotool getactivewindow)" = "$id"
if xdotool search --onlyvisible --name '^Видеоадаптеры NekoOS$'; then exit 1; fi''')
    focus(guest, DRIVERS)
    print(f'NEKO_GRAPHICS_REUSED {fw}', flush=True)
    capture('drivers')
    check(guest, r'''desktop_environment
id=$(xdotool getactivewindow)
log="$XDG_RUNTIME_DIR/graphics-titles"
timeout 70 stdbuf -oL xprop -spy -id "$id" _NET_WM_NAME >"$log" 2>/dev/null </dev/null &
for i in {1..70}; do if test -s "$log"; then break; fi; sleep .1; done
test -s "$log"''')
    guest.qmp.key('f5')
    check(guest, r'''desktop_environment
log="$XDG_RUNTIME_DIR/graphics-titles"
for i in {1..120}; do if grep -F 'Проверяем графику' "$log"; then break; fi; sleep .1; done
grep -F 'Проверяем графику' "$log"''')
    focus(guest, DRIVERS)
    guest.qmp.key('ctrl-1')
    focus(guest, OVERVIEW)
    guest.qmp.key('esc')
    check(guest, r'''desktop_environment
pattern='^(Графика NekoOS.*|Проверяем графику|Видеоадаптеры NekoOS)$'
for i in {1..60}; do if ! xdotool search --onlyvisible --name "$pattern"; then break; fi; sleep .2; done
if xdotool search --onlyvisible --name "$pattern"; then exit 1; fi
xdotool getdisplaygeometry''')
    second = inventory(guest)
    if fw == 'bios':
        check(guest, vm.DESKTOP_CHECK)
    after = fingerprint(guest)
    guest.poweroff(timeout=150)
    return dict(entry=entry, steps=list(STEPS), screens=screens, inventory=[first, second],
                before=before, after=after, poweroff=True)


def run(timeout):
    images, hashes, mode = vm.verify_images(ROOT)
    require(mode == 'grub', 'Нужен образ с GRUB для BIOS и UEFI')
    logs = vm.safe_directory(ROOT / 'build/logs', create=True)
    previews = vm.safe_directory(ROOT / 'out/previews', create=True)
    sources = {n: vm.sha256_file(ROOT / n) for n in SOURCES}
    probe = vm.sha256_file(ROOT / 'build/arch/graphics-probe')
    manifest = '\n'.join([f'{sources[OVERLAY + path]}  {path}' for path in GUEST]
                         + [f'{probe}  {PROGRAM}probe'])
    summary = logs / 'arch-graphics-summary.json'
    update.atomic_json(summary, {'result': 'incomplete'})
    boots = []
    with tempfile.TemporaryDirectory(prefix='graphics-', dir=ROOT / 'build') as temp:
        work = Path(temp)
        disk = work / 'system.qcow2'
        vm.create_qcow(disk, images / 'system-template.img')
        for fw in DEVICES:
            socket = work / (fw + '.sock')
            firmware = vm.uefi_firmware(work) if fw == 'uefi' else None
            cmd = vm.qemu_command(disk, mode, headless=True, qmp_path=socket,
                                  firmware=firmware, no_reboot=True, offline=True)
            if fw == 'uefi':
                cmd[cmd.index('virtio-vga')] = 'VGA'
            print(f'NEKO_GRAPHICS_BOOT {fw}', flush=True)
            with vm.Guest(cmd, logs / f'arch-graphics-{fw}.log', timeout=timeout) as guest:
                guest.wait_for_shell()
                guest.qmp = vm.QMP(socket)
                try:
                    boots.append(session(guest, fw, previews, manifest))
                except Exception:
                    if guest.process.poll() is None:
                        guest.qmp.screenshot(previews / 'arch-graphics-failed.png')
                    raise
    data = dict(schema=1, sources=sources, probe=probe, images=hashes, boots=boots,
                after=vm.verify_images(ROOT)[1], result='passed')
    result = validate(data)
    update.atomic_json(summary, data)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--verify', type=Path)
    parser.add_argument('--commit')
    parser.add_argument('--timeout', type=int)
    args = parser.parse_args()
    if args.verify:
        if args.timeout is not None:
            parser.error('--timeout requires a new run')

        def verify_sources(data):
            for name in sources(data['sources']):
                verify_blob(args.commit, name, data['sources'][name])

        result = replay(args.verify, validate, verify_sources, args.commit is not None)
    else:
        if args.commit is not None or (args.timeout is not None and not 30 <= args.timeout <= 3600):
            parser.error('Use --commit with --verify only, timeout range 30..3600 seconds')
        with vm.file_lock(ROOT / 'build/arch/.test.lock'), vm.file_lock(ROOT / 'build/arch/.build.lock', shared=True):
            result = run(args.timeout or 480)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f'Graphics check failed: {error}')
