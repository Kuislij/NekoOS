"""Exercise file associations, the graphics window and Firefox on a disposable Xfce desktop."""
import base64
import gzip
import hashlib
import json
from pathlib import Path
import re
import shlex
import tempfile
import textwrap
import time
import uuid

import arch_graphics_test as ui
import arch_input as controls
from arch_report import object_fields, require
import arch_render_test as render
import arch_update as update
from arch_video_desktop_report import FILES, SCREEN, SOURCES, validate
import arch_video_report as codecs
import arch_vm as vm

ROOT = vm.ROOT
WORK = '/run/user/1000/neko-video'
VIDEO = 'Графика NekoOS — Видео'
RESULT = 'Графика NekoOS — Результаты видео'


def deploy(guest, token, manifest):
    ui.check(guest, f'''desktop_environment
test "$(id -u)" = 1000
test "$(cat /sys/class/dmi/id/product_name)" = NekoVideoQA
test "$(cat /sys/class/dmi/id/product_version)" = "{token}"
test "$(ls /sys/class/net)" = lo
test "$(xdotool getdisplaygeometry)" = "1280 800"
umask 077
mkdir -m 700 {WORK}
sha256sum -c - <<'FILES'
{manifest}
FILES''')
    for name, path in FILES.items():
        raw = vm.read_regular(ROOT / path)
        blob = '\n'.join(textwrap.wrap(base64.b64encode(gzip.compress(raw, mtime=0)).decode(), 768))
        ui.check(guest, f"""umask 077
set -C
base64 -d <<'DATA' | gzip -dc > {WORK}/{name}
{blob}
DATA
echo '{hashlib.sha256(raw).hexdigest()}  {WORK}/{name}' | sha256sum -c -""")


def observe(guest, action):
    require(re.fullmatch('[a-z-]+', action), 'Invalid desktop observation')
    token = uuid.uuid4().hex
    script = f'desktop_environment\nexport LC_ALL=C.UTF-8\npython3 -IB {WORK}/guest.py {action} {token}'
    ui.check(guest, script)
    prefix = 'NEKO_CLIP ' + token + ' '
    lines = [line[len(prefix):] for line in guest.content().splitlines() if line.startswith(prefix)]
    require(len(lines) == 1, 'No observation for ' + action)
    return json.loads(lines[0], object_pairs_hook=object_fields)


def active(guest):
    raw = ui.line(guest, 'NEKO_VIDEO_AREA', r'''desktop_environment
eval "$(xdotool getactivewindow getwindowgeometry --shell)"
observed="$X $Y $WIDTH $HEIGHT"''')
    x, y, width, height = (int(v) for v in raw.split())
    require(x >= 0 and y >= 0 and width > 320 and height >= 180, 'Inactive player window')
    return x, y, width, height


def wait_closed(guest, pattern):
    ui.check(guest, f'''desktop_environment
for i in {{1..150}}; do
    if ! xdotool search --onlyvisible --class {shlex.quote(pattern)}; then break; fi
    sleep .1
done
if xdotool search --onlyvisible --class {shlex.quote(pattern)}; then exit 1; fi''')


def launch_from_thunar(guest, take, stage):
    print('NEKO_VIDEO_THUNAR', stage, flush=True)
    ui.check(guest, r'''desktop_environment
nohup thunar "$HOME/Videos" </dev/null >"$XDG_RUNTIME_DIR/neko-video/thunar.log" 2>&1 &
for i in {1..100}; do
    name=$(xdotool getactivewindow getwindowname 2>/dev/null || true)
    if [[ "$name" =~ ^(Videos|Видео).*Thunar ]]; then break; fi
    sleep .15
done
echo "NEKO_MOVIES $name"
[[ "$name" =~ ^(Videos|Видео).*Thunar ]]''')
    guest.qmp.key('ctrl-1')
    time.sleep(.42)
    x, y, _, _ = active(guest)
    controls.pointer(guest.qmp, SCREEN, x + 245, y + 110)
    take('folder')
    controls.click(guest.qmp)
    controls.click(guest.qmp)
    info = observe(guest, 'player')
    time.sleep(.8)
    take('file')
    guest.qmp.key('f')
    time.sleep(.65)
    full = observe(guest, 'player')
    take('fullscreen')
    guest.qmp.key('q')
    wait_closed(guest, '^mpv$')
    return dict(window=info, full=full)


def clipboard(guest):
    guest.qmp.key('ctrl-shift-c')
    return render.serial_json(guest, r'''observed=$(timeout 10 /usr/bin/python3 -IB - <<'PY'
import base64, gi
gi.require_version('Gtk','3.0')
gi.require_version('Gdk','3.0')
from gi.repository import Gdk,Gtk
raw = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).wait_for_text()
assert raw and len(raw) < 40000
print(base64.b64encode(raw.encode()).decode())
PY
)''')


def graphics(guest, take):
    print('NEKO_VIDEO_GRAPHICS', flush=True)
    ui.check(guest, r'''desktop_environment
nohup gio launch /usr/share/applications/neko-graphics.desktop </dev/null >"$XDG_RUNTIME_DIR/neko-video/window.log" 2>&1 &''')
    ui.focus(guest, ui.OVERVIEW)
    guest.qmp.key('ctrl-4')
    ui.focus(guest, VIDEO)
    take('video')
    observe(guest, 'start-mpv')
    guest.qmp.key('ctrl-ret')
    ui.focus(guest, 'Маяк.*H[.]264 High')
    # Avoid PNG encoding in QEMU while measuring frame and sound delivery.
    ui.focus(guest, RESULT)
    audio = observe(guest, 'stop-mpv')
    take('summary')
    automatic = clipboard(guest)
    guest.qmp.key('ctrl-shift-ret')
    ui.focus(guest, 'Маяк.*H[.]264 High')
    ui.focus(guest, RESULT)
    software = clipboard(guest)
    print('NEKO_VIDEO_HIGH10', flush=True)
    x, y, _, _ = active(guest)
    controls.pointer(guest.qmp, SCREEN, x + 608, y + 169)
    controls.click(guest.qmp)
    time.sleep(.25)
    for key in ('home', 'down', 'ret'):
        guest.qmp.key(key)
    ui.focus(guest, VIDEO)
    controls.pointer(guest.qmp, SCREEN, 20, 85)
    guest.qmp.key('ctrl-ret')
    ui.focus(guest, 'Маяк.*High 10')
    guest.qmp.key('spc')
    guest.qmp.key('f')
    time.sleep(.65)
    take('paused')
    guest.qmp.key('right')
    time.sleep(.45)
    guest.qmp.key('spc')
    ui.focus(guest, RESULT)
    take('fallback')
    high10 = clipboard(guest)
    guest.qmp.key('esc')
    ui.check(guest, r'''desktop_environment
for i in {1..60};do
    if ! xdotool search --onlyvisible --name '^Графика NekoOS' >/dev/null;then break;fi
    sleep .1
done
if xdotool search --onlyvisible --name '^Графика NekoOS' >/dev/null; then exit 1; fi
if compgen -G "/tmp/neko-video-*" >/dev/null; then exit 1; fi''')
    return dict(auto=automatic, cpu=software, high10=high10, monitor=audio)


def firefox(guest, take, quick=False):
    print('NEKO_VIDEO_FIREFOX', flush=True)
    first = observe(guest, 'open')
    controls.pointer(guest.qmp, SCREEN, 5, 720)
    time.sleep(.55)
    take('browser')
    states = {'ready': first}
    for key, name in (('spc', 'play'), ('spc', 'pause'), ('right', 'seek'), ('f', 'full')):
        guest.qmp.key(key)
        states[name] = observe(guest, 'browser-' + name)
    idle_ms = None
    player = 'replay' if quick else 'firefox'
    if quick:
        observe(guest, 'start-replay')
    guest.qmp.key('r')
    states['reset'] = observe(guest, 'browser-reset')
    if not quick:
        since_reset = time.monotonic()
        time.sleep(8)
        states['settled'] = observe(guest, 'browser-reset')
        idle_ms = round(1000 * (time.monotonic() - since_reset))
        observe(guest, 'start-firefox')
    guest.qmp.key('spc')
    states['end'] = observe(guest, 'browser-end')
    audio = observe(guest, 'stop-' + player)
    take('web')
    guest.qmp.key('f')
    states['exit'] = observe(guest, 'browser-exit')
    guest.qmp.key('alt-f4')
    wait_closed(guest, '^firefox$')
    decoder = observe(guest, 'decoder')
    ui.check(guest, 'cmp /run/user/1000/neko-video/firefox.html "/home/neko/Videos/Маяк NekoOS.html"\n'
                    'unlink "/home/neko/Videos/Маяк NekoOS.html"')
    return dict(states=states, decoder=decoder, monitor=audio, idle_ms=idle_ms)


def observe_session(guest, stage, previews, token, manifest, *, create, extended, quick=False,
                    prefix='arch-video'):
    """The owner checks its own desktop and powers down the machine after this session."""
    shots = {}

    def capture(name):
        shot = previews / f'{prefix}-{stage}-{name}.png'
        require(guest.qmp.screenshot(shot) == SCREEN, 'Unexpected desktop resolution')
        shots[name] = vm.sha256_file(shot)

    deploy(guest, token, manifest)
    first = ui.fingerprint(guest)
    system = observe(guest, 'prepare' if create else 'again')
    record = dict(firmware=stage, system=system, before=first, shots=shots,
                  thunar=launch_from_thunar(guest, capture, stage))
    if extended:
        record['graphics'] = graphics(guest, capture)
        record['firefox'] = firefox(guest, capture, quick)
    record['after'] = ui.fingerprint(guest)
    require(vm.valid_digest(system['clip']), 'Invalid movie digest')
    ui.check(guest, 'echo ' + system['clip'] + '  "/home/neko/Videos/Маяк NekoOS.mp4" | sha256sum -c -')
    return record


def observe_boot(guest, stage, previews, token, manifest, *, quick=False):
    ui.check(guest, vm.DESKTOP_CHECK)
    record = observe_session(guest, stage, previews, token, manifest, create=stage == 'bios',
                             extended=stage == 'bios', quick=quick)
    guest.poweroff(timeout=150)
    record['shutdown'] = True
    return record


def exercise(timeout, *, quick=False, cpus=2):
    logs = vm.safe_directory(ROOT / 'build/logs', create=True)
    tag = 'arch-video-desktop' + ('-quick' if quick else '') + ('-4cpu' if cpus == 4 else '')
    summary = logs / (tag + '.json')
    update.atomic_json(summary, {'result': 'incomplete'})
    images, hashes, mode = vm.verify_images()
    require(mode == 'grub' and hashes['packages.lock'] == codecs.BASE, 'Run on the current reviewed desktop image')
    previews = vm.safe_directory(ROOT / 'out/previews', create=True)
    if quick or cpus != 2:
        previews = vm.safe_directory(previews / tag, create=True)
    sources = {n: vm.sha256_file(ROOT / n) for n in SOURCES}
    probe = vm.sha256_file(ROOT / 'build/arch/graphics-probe')
    manifest = '\n'.join([f'{sources[ui.OVERLAY + path]}  {path}' for path in ui.GUEST]
                         + [f'{probe}  {ui.PROGRAM}probe'])
    boots = []
    with tempfile.TemporaryDirectory(prefix='video-', dir=ROOT / 'build') as temp:
        work = Path(temp)
        disk = work / 'system.qcow2'
        vm.create_qcow(disk, images / 'system-template.img')
        for fw in ('bios', 'uefi'):
            token = uuid.uuid4().hex
            socket = work / (fw + '.sock')
            firmware = vm.uefi_firmware(work) if fw == 'uefi' else None
            cmd = vm.qemu_command(disk, mode, headless=True, qmp_path=socket,
                                  firmware=firmware, no_reboot=True, offline=True, cpus=cpus)
            cmd += vm.audio_device('none') + ['-smbios', 'type=1,product=NekoVideoQA,version=' + token]
            print('NEKO_VIDEO_BOOT', fw, flush=True)
            with vm.Guest(cmd, logs / f'{tag}-{fw}.log', timeout=timeout) as guest:
                guest.wait_for_shell()
                guest.qmp = vm.QMP(socket)
                try:
                    boots.append(observe_boot(guest, fw, previews, token, manifest, quick=quick))
                except Exception:
                    if guest.process.poll() is None:
                        guest.qmp.screenshot(previews / 'arch-video-failed.png')
                    raise
    data = dict(schema=2, suite='video-desktop', inputs=sources, probe=probe, template=hashes, boots=boots,
                restart='quick' if quick else 'paused', cpus=cpus,
                after=vm.verify_images()[1], display=list(SCREEN), network=False, physical_linux=False)
    require(sources == {n: vm.sha256_file(ROOT / n) for n in SOURCES}
            and probe == vm.sha256_file(ROOT / 'build/arch/graphics-probe'), 'Video test inputs changed')
    try:
        verified = validate(data)
    except (ValueError, KeyError, TypeError):
        update.atomic_json(logs / (tag + '-failed.json'), data)
        raise
    update.atomic_json(summary, data)
    return dict(verified, path=str(summary.relative_to(ROOT)), report_sha256=vm.sha256_file(summary))
