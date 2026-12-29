#!/usr/bin/env python3
"""Exercise the emulated keyboard and tablet on two ordinary and two managed logins."""
import argparse
import base64
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import uuid

import arch_disk_test as disk_test
from arch_input_guest import MIXED, ROWS
import arch_update as update
import arch_vm as vm

ROOT = vm.ROOT
OBSERVER = ROOT / 'tools/arch_input_guest.py'
PREFIX = 'arch-input'
CHORDS = ('ctrl-l', 'ctrl-s', 'alt-shift', 'alt-tab', 'ctrl-end')


def require(value, message):
    if not value:
        raise RuntimeError(message)


def put_observer(guest):
    digest = vm.sha256_file(OBSERVER)
    text = '\n'.join(textwrap.wrap(base64.b64encode(vm.read_regular(OBSERVER)).decode(), 768))
    guest.check(f'''test "$(id -u)" = 1000
test "$(ls /sys/class/net)" = lo
umask 077
set -C
base64 -d > /run/user/1000/neko-input.py <<'DATA'
{text}
DATA
echo '{digest}  /run/user/1000/neko-input.py' | sha256sum -c -
''', 'NEKO_INPUT_OBSERVER')


def read(guest, action):
    require(action in ('begin', 'editor', 'view', 'first', 'second', 'saved', 'reopened'), 'Unexpected observation')
    token = uuid.uuid4().hex
    guest.check("printf '\\n'\npython3 -IB /run/user/1000/neko-input.py " + action, 'NEKO_OBS_' + token)
    prefix = 'NEKO_INPUT_OBSERVED ' + action + ' '
    lines = [s for s in guest.content().splitlines() if s.startswith(prefix)]
    require(lines, 'No input observations')
    return vm.parse_json(lines[-1][len(prefix):], 'Xfce input')


def button(qmp, name, down):
    require(name in ('left', 'wheel-down') and type(down) is bool, 'Invalid pointer input')
    qmp.execute('input-send-event', {'events': [{'type': 'btn', 'data': {'button': name, 'down': down}}]})
    time.sleep(.095)


def pointer(qmp, screen, x, y):
    w, h = screen
    require(0 <= x < w and 0 <= y < h, 'Outside the guest display')
    qmp.move(round(x * 32767 / (w - 1)), round(y * 32767 / (h - 1)))


def click(qmp):
    button(qmp, 'left', True)
    button(qmp, 'left', False)


def shortcut(qmp, chord):
    require(chord in CHORDS, 'Unexpected keyboard shortcut')
    qmp.key(chord)
    time.sleep(.25)


def switch_focus(guest, target):
    """Send exactly one Alt+Tab. Observe Xfwm's asynchronous focus change."""
    require(target in ('thunar', 'mousepad'), 'Unexpected focus target')
    start = time.monotonic()
    shortcut(guest.qmp, 'alt-tab')
    samples = []
    while True:
        current = read(guest, 'view')
        samples.append(current['active'])
        elapsed = time.monotonic() - start
        if current['active'] == target:
            # Includes the serial round trip and observer startup. This is
            # diagnostic context, not a measurement of keyboard latency.
            return dict(current, focus_samples=samples, host_observation_ms=round(elapsed * 1000))
        require(elapsed < 4, f'Alt+Tab expected {target}, observed {samples}')
        time.sleep(.12)


def edit_at(guest, screen, x, y, letter):
    pointer(guest.qmp, screen, x, y)
    click(guest.qmp)
    guest.qmp.key('home')
    guest.qmp.key(letter)
    shortcut(guest.qmp, 'ctrl-s')


def open_note(guest):
    qmp = guest.qmp
    shortcut(qmp, 'ctrl-l')
    for ch in '/home/neko/input.txt':
        qmp.key({'/': 'slash', '.': 'dot'}.get(ch, ch))
    time.sleep(.45)
    qmp.key('ret')
    guest.check("""desktop_environment
for n in {1..30}; do
    if wmctrl -lx | grep -i mousepad | grep -F 'input.txt'; then break; fi
    sleep 1
done
wmctrl -lx | grep -i mousepad | grep -F 'input.txt'
""",
                'NEKO_EDITOR_OPEN_' + uuid.uuid4().hex)


def fit(guest, width, height):
    guest.check(f"""desktop_environment
display=$(xrandr --query | awk '$2=="connected" {{print $1}}')
[[ $display =~ ^[A-Za-z0-9._-]+$ ]]
xrandr --output "$display" --mode {width}x{height}
sleep 0.8
test "$(xdotool getdisplaygeometry)" = "{width} {height}"
""", 'NEKO_INPUT_SIZE_' + uuid.uuid4().hex)


def drive(guest, capture):
    qmp = guest.qmp
    points = {}
    initial = points['initial'] = read(guest, 'begin')
    screen = initial['screen']
    before = initial['windows']['thunar']
    x, y = before[0] + 175, before[1] - 12
    pointer(qmp, screen, x, y)
    points['moved'] = read(guest, 'view')
    require(all(abs(a - b) <= 4 for a, b in zip(points['moved']['pointer'], [x, y])), 'Tablet misaligned')
    button(qmp, 'left', True)
    try:
        for i in range(1, 9):
            pointer(qmp, screen, x + 16 * i, y + 10 * i)
    finally:
        button(qmp, 'left', False)
    dragged = points['dragged'] = read(guest, 'view')
    capture('dragged')
    require(all(abs(a - b - d) <= 5 for a, b, d in zip(dragged['windows']['thunar'], before, [128, 80])),
            'Thunar did not follow the drag')
    open_note(guest)
    editor = points['editor'] = read(guest, 'editor')
    rect = editor['windows']['mousepad']
    x, y = rect[0] + 172, rect[1] + 184
    edit_at(guest, screen, x, y, 'q')
    points['first'] = read(guest, 'first')
    for _ in range(6):
        button(qmp, 'wheel-down', True)
        button(qmp, 'wheel-down', False)
    time.sleep(.6)
    edit_at(guest, screen, x, y, 'w')
    points['second'] = read(guest, 'second')
    shortcut(qmp, 'ctrl-end')
    qmp.key('ret')
    qmp.type_ascii('neko ')
    shortcut(qmp, 'alt-shift')
    qmp.type_ascii('ghbdtn')
    shortcut(qmp, 'ctrl-s')
    points['saved'] = read(guest, 'saved')
    capture('saved')
    shortcut(qmp, 'alt-shift')
    for kind in ('thunar', 'mousepad'):
        points['returned' if kind == 'mousepad' else kind] = switch_focus(guest, kind)
    fit(guest, 800, 600)
    points['small'] = read(guest, 'saved')
    capture('small')
    fit(guest, *screen)
    points['expanded'] = read(guest, 'saved')
    qmp.key('ctrl-q')
    time.sleep(.6)
    require('mousepad' not in read(guest, 'view')['windows'], 'Mousepad stayed open')
    return points


def session(guest, tag, previews, again, managed=False):
    def capture(label):
        guest.qmp.screenshot(previews / f'{PREFIX}-{tag}-{label}.png')
        print('NEKO_INPUT_STEP', tag, label, flush=True)

    try:
        guest.check((update.HOME_CHECK if managed else '') + vm.DESKTOP_CHECK, 'NEKO_INPUT_DESKTOP')
        require(any(mouse['current'] and mouse['absolute'] for mouse in guest.qmp.execute('query-mice')),
                'No absolute pointer')
        put_observer(guest)
        if again:
            open_note(guest)
            result = read(guest, 'reopened')
            require(result['active'] == 'mousepad', 'Mousepad not active after reboot')
            guest.qmp.key('ctrl-end')
            time.sleep(.6)
            capture('reopened')
            guest.qmp.key('ctrl-q')
        else:
            result = drive(guest, capture)
    except Exception:
        if guest.process.poll() is None:
            capture('failed')
        raise
    guest.poweroff()
    return result


@contextmanager
def plain(work, verified, again, timeout):
    path = work / 'plain.qcow2'
    if not again:
        vm.create_qcow(path, verified[0] / 'system-template.img')
    socket = work / 'input.sock'
    firmware = vm.uefi_firmware(work) if again else None
    cmd = vm.qemu_command(path, 'grub', headless=True, qmp_path=socket, firmware=firmware,
                          no_reboot=True, offline=True)
    tag = 'uefi' if again else 'bios'
    with vm.Guest(cmd, ROOT / f'build/logs/{PREFIX}-plain-{tag}.log', timeout=timeout) as guest:
        guest.wait_for_shell()
        guest.qmp = vm.QMP(socket)
        yield guest


def scenario(verified, profile, timeout, previews):
    with tempfile.TemporaryDirectory(prefix='pointer-', dir=ROOT / 'build') as name:
        work = Path(name)
        managed = profile == 'managed'
        if managed:
            for file in disk_test.INPUTS:
                (work / file).parent.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(ROOT / file, work / file)
            manager = update.Manager(work, timeout=timeout)
            manager.initialize(verified)
        try:
            for again in (False, True):
                kind = 'uefi' if again else 'bios'
                print('NEKO_INPUT_LOGIN', profile, kind, flush=True)
                boot = (manager.guarded_boot(tag='input-' + kind, uefi=again, timeout=timeout, offline=True)
                        if managed else plain(work, verified, again, timeout))
                with boot as guest:
                    result = session(guest, profile, previews, again, managed)
                if again:
                    points['reopened'] = result
                else:
                    points = result
        finally:
            if managed:
                for path in manager.logs.glob('arch-update-input-*.log'):
                    with vm.open_guarded_log(ROOT / 'build/logs' / path.name) as dest:
                        dest.write(vm.read_regular(path))
        return points


def note_sha256(q, w=None, *, saved=False):
    rows = ROWS.copy()
    rows[q - 1] = 'q' + rows[q - 1]
    if w is not None:
        rows[w - 1] = 'w' + rows[w - 1]
    if saved:
        rows.append(MIXED)
    return hashlib.sha256('\n'.join(rows).encode()).hexdigest()


def verify_points(points, *, live=False):
    first, after = points['initial'], points['dragged']
    require(first['active'] == 'thunar' and first['layout'] == 'us,ru' and first['toggle'] == 'Alt+Shift'
            and after['active'] == 'thunar' and points['editor']['active'] == 'mousepad', 'Missing initial windows')
    x, y = first['windows']['thunar'][:2]
    px, py = points['moved']['pointer']
    dx, dy = after['windows']['thunar'][:2]
    require(abs(px - x - 175) <= 4 and abs(py - y + 12) <= 4 and
            abs(dx - x - 128) <= 5 and abs(dy - y - 80) <= 5, 'Incorrect tablet or drag position')
    q, w = points['first']['marks']['q'], points['second']['marks']['w']
    require(type(q) is int and type(w) is int and 0 < q < w <= len(ROWS) and
            points['first']['marks'] == {'q': q} and points['second']['marks'] == dict(q=q, w=w)
            and points['saved']['marks'] == dict(q=q, w=w)
            and all(points[k]['active'] == 'mousepad' for k in ('first', 'second', 'saved', 'returned'))
            and points['thunar']['active'] == 'thunar', 'Mousepad or focus validation failed')
    ex, ey = points['editor']['windows']['mousepad'][:2]
    px, py = points['first']['pointer']
    require(points['first']['pointer'] == points['second']['pointer'] and
            abs(px - ex - 172) <= 4 and abs(py - ey - 184) <= 4,
            'The pointer moved between edits, so a wheel event is unproven')
    require(re.fullmatch('[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', first['boot'])
            and all(points[step]['boot'] == first['boot'] for step in ('first', 'second', 'saved'))
            and points['first']['sha256'] == note_sha256(q)
            and points['second']['sha256'] == note_sha256(q, w)
            and points['saved']['sha256'] == note_sha256(q, w, saved=True)
            and points['first']['mixed'] is False and points['second']['mixed'] is False
            and points['saved']['mixed'] is True, 'Unexpected editor contents')
    require(points['small']['screen'] == [800, 600] and points['expanded']['screen'] == first['screen']
            and first['screen'][0] > 800 and first['screen'][1] > 600, 'Resize check missing')
    for app in ('mousepad', 'thunar'):
        x, y, width, height = points['small']['windows'][app]
        require(x >= 0 and y >= 0 and width > 0 and height > 0 and x + width <= 800 and y + height <= 600,
                'Clipped application after a display change')
    if not live:
        require(all(points[name]['sha256'] == points['saved']['sha256'] and points[name]['mixed'] is True
                    and points[name]['marks'] == dict(q=q, w=w)
                    and points[name]['active'] == 'mousepad' for name in ('small', 'expanded', 'reopened'))
                and points['small']['boot'] == points['expanded']['boot'] == first['boot']
                and re.fullmatch('[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', points['reopened']['boot'])
                and points['reopened']['boot'] != first['boot'],
                'Persistence or second login not verified')


def run(profiles, timeout):
    inputs = ('tools/arch_input.py', 'tools/arch_input_guest.py', 'tools/arch_vm.py', 'tools/arch_update.py')
    logs = vm.safe_directory(ROOT / 'build/logs', create=True)
    previews = vm.safe_directory(ROOT / 'out/previews', create=True)
    report = logs / f'{PREFIX}-summary.json'
    data = dict(schema=1, result='incomplete', profiles={}, acceleration=vm.acceleration()[1],
                version=subprocess.check_output(['qemu-system-x86_64', '--version'], text=True).splitlines()[0],
                input='QMP, USB tablet and keyboard', physical=False, fullscreen='not-tested',
                host_scaling='not-tested', network='offline', boots=['bios', 'uefi'],
                sources={f: vm.sha256_file(ROOT / f) for f in inputs})
    update.atomic_json(report, data)
    verified = vm.verify_images(ROOT)
    require(verified[2] == 'grub', 'The two-boot test requires GRUB')
    data['template'] = verified[1]['system-template.img']
    for name in profiles:
        points = scenario(verified, name, timeout, previews)
        verify_points(points)
        data['profiles'][name] = points
        update.atomic_json(report, data)
    require(data['template'] == vm.sha256_file(verified[0] / 'system-template.img')
            and data['sources'] == {f: vm.sha256_file(ROOT / f) for f in inputs}, 'Input sources changed')
    data['result'] = 'passed'
    update.atomic_json(report, data)
    print('NEKO_INPUT_PASSED')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--profile', choices=('plain', 'managed', 'both'), default='both')
    parser.add_argument('--timeout', type=int, default=600)
    args = parser.parse_args()
    if os.geteuid() == 0 or sys.platform != 'linux' or str(ROOT).startswith('/mnt/') or args.timeout < 1:
        parser.error('use the regular Linux user, native workspace and positive timeout')
    try:
        with vm.file_lock(ROOT / 'build/arch/.test.lock'), vm.file_lock(ROOT / 'build/arch/.build.lock', shared=True):
            run(('plain', 'managed') if args.profile == 'both' else (args.profile,), args.timeout)
    except (RuntimeError, ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_INPUT_FAILED: {error}')
