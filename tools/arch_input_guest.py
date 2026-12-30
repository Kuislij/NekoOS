"""Observe a disposable Xfce session. All test input arrives through the hypervisor."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

HOME = Path('/home/neko')
NOTE = HOME / 'input.txt'
ROWS = [f'Line {i:03d}     NekoOS' for i in range(1, 141)]
MIXED = 'neko привет'


def require(value, message):
    if not value:
        raise RuntimeError(message)


def command(*args):
    return subprocess.check_output(args, timeout=10, encoding='utf-8').strip()


def connect():
    require(os.getuid() == 1000 and Path.home() == HOME and HOME.resolve() == HOME, 'Wrong test session')
    pid = command('pgrep', '-u', '1000', '-x', 'xfce4-session')
    require(pid.isdecimal(), 'No unique Xfce session')
    for row in Path('/proc', pid, 'environ').read_bytes().split(b'\0'):
        key, _, value = row.partition(b'=')
        if key in (b'DISPLAY', b'XAUTHORITY', b'XDG_RUNTIME_DIR', b'DBUS_SESSION_BUS_ADDRESS'):
            os.environ[key.decode()] = value.decode()


def x(*args):
    return command('xdotool', *args)


def windows():
    result = {}
    for line in command('wmctrl', '-lx').splitlines():
        wid, desktop, cls, _ = line.split(None, 3)
        kind = cls.split('.')[-1].lower()
        if desktop == '-1' or kind not in ('thunar', 'mousepad'):
            continue
        require(kind not in result, 'Expected one ' + kind + ' window')
        result[kind] = str(int(wid, 16))
    return result


def display():
    return [int(n) for n in x('getdisplaygeometry').split()]


def rectangle(wid):
    pairs = dict(s.split('=', 1) for s in x('getwindowgeometry', '--shell', wid).splitlines())
    return [int(pairs[k]) for k in ('X', 'Y', 'WIDTH', 'HEIGHT')]


def snapshot():
    controls = windows()
    focus = x('getactivewindow')
    pointer = dict(s.split('=', 1) for s in x('getmouselocation', '--shell').splitlines())
    return dict(screen=display(), active=next((k for k, v in controls.items() if v == focus), 'other'),
                pointer=[int(pointer[k]) for k in ('X', 'Y')],
                windows={k: rectangle(v) for k, v in controls.items()})


def position(kind):
    wid = windows()[kind]
    command('wmctrl', '-i', '-r', wid, '-b', 'remove,maximized_vert,maximized_horz')
    time.sleep(.25)
    command('wmctrl', '-i', '-r', wid, '-e', '0,42,65,600,410' if kind == 'thunar' else '0,315,120,680,510')
    command('wmctrl', '-i', '-a', wid)
    time.sleep(.7)
    result = snapshot()
    require(result['active'] == kind, 'Could not position ' + kind)
    return result


def prepare():
    require(set(windows()) == {'thunar'}, 'Expected a clean desktop with Thunar')
    require(not NOTE.exists() and not NOTE.is_symlink(), 'Refusing to overwrite an existing note')
    with NOTE.open('x') as out:
        out.write('\n'.join(ROWS))
    result = position('thunar')
    layout = command('setxkbmap', '-query')
    require('us,ru' in layout and 'grp:alt_shift_toggle' in layout, 'Keyboard configuration missing')
    result.update(layout='us,ru', toggle='Alt+Shift', kernel=command('uname', '-r'),
                  apps=command('pacman', '-Q', 'thunar', 'mousepad', 'xfce4-session').splitlines(),
                  boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip())
    return result


def document(step):
    require(NOTE.is_file() and NOTE.resolve() == NOTE and NOTE.stat().st_nlink == 1, 'Expected test note')
    raw = NOTE.read_bytes()
    lines = raw.decode().rstrip('\n').splitlines()
    require(len(lines) >= len(ROWS), 'Lost text')
    marks = {}
    for idx, (before, after) in enumerate(zip(ROWS, lines)):
        if before == after:
            continue
        require(after[1:] == before and after[0] in ('q', 'w') and after[0] not in marks, 'Unexpected edit')
        marks[after[0]] = idx + 1
    require(set(marks) == ({'q'} if step == 'first' else {'q', 'w'}), 'Missing mouse-selected text')
    if 'w' in marks:
        require(marks['w'] > marks['q'], 'Wheel did not advance to another line')
    extra = [s for s in lines[len(ROWS):] if s]
    require(extra == ([MIXED] if step in ('saved', 'reopened') else []), 'Mixed layout text lost')
    result = snapshot()
    result.update(marks=marks, sha256=hashlib.sha256(raw).hexdigest(),
                  mixed=bool(extra), boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip())
    if step != 'reopened':
        require(result['active'] == 'mousepad', 'Lost editor focus')
    return result


def virtual_graphics(data):
    """Only for the offline, unaccelerated VMSVGA profile in Test-NekoLiveInput."""
    card, = data['cards']
    require(data['live'] is True and data['complete'] is True and data['firmware'] == 'bios'
            and data['secure_boot'] == 'na' and data['default_route'] is False
            and data['physical_nvidia_tested'] is False and data['can_install'] is False
            and data['mode'] == 'diagnostic' and data['options'] == []
            and data['reasons'] == ['live', 'virtual', 'offline'], 'Unsafe Live graphics plan')
    require((card['pci'], card['family'], card['branch'], card['driver'], card['module'])
            == ('15ad:0405', 'vmware', 'virtual', 'vmwgfx', 'vmwgfx'), 'Expected VMSVGA and vmwgfx')
    gl = data['gl']
    require(gl['mode'] == 'software' and gl['pci'] is None and gl['matched'] is False
            and gl['renderer'].startswith(('llvmpipe', 'softpipe')), 'Expected software OpenGL')
    return dict(pci=card['pci'], driver=card['driver'], gl=gl['mode'], renderer=gl['renderer'],
                reasons=data['reasons'], physical_nvidia_tested=False, can_install=False)


def graphics_window():
    active = x('getactivewindow')
    title = x('getwindowname', active)
    if title == 'Поиск приложений':
        return dict(page='finder')
    pages = {'Графика NekoOS': 'overview', 'Графика NekoOS — Драйверы': 'drivers'}
    require(title in pages, 'Graphics does not have focus')
    w, h = display()
    left, top, width, height = rectangle(active)
    require(left >= 0 and top >= 0 and width >= 480 and height >= 300
            and left + width <= w and top + height <= h, 'Clipped graphics window')
    return dict(page=pages[title], screen=[w, h], window=[left, top, width, height])


def build_window(stamp, copied=False):
    info = json.loads(stamp)
    commit = info['git_commit']
    require(info['source_dirty'] is False and info['live_persistence'] is False
            and len(commit) in (40, 64) and all(ch in '0123456789abcdef' for ch in commit),
            'Expected an unmodified Live build')
    active = x('getactivewindow')
    require(x('getwindowname', active) == 'О сборке NekoOS · ' + commit[:10], 'Incorrect build title')
    w, h = display()
    left, top, width, height = rectangle(active)
    require(left >= 0 and top >= 0 and width >= 320 and height >= 200
            and left + width <= w and top + height <= h, 'Clipped Live build window')
    if copied:
        import gi
        gi.require_version('Gtk', '3.0')
        gi.require_version('Gdk', '3.0')
        from gi.repository import Gdk, Gtk
        require(Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).wait_for_text() == commit, 'Wrong copied build')
    return dict(commit=commit, stamp=hashlib.sha256(stamp).hexdigest(), copied=copied,
                screen=[w, h], window=[left, top, width, height])


def observe(action):
    if action in ('build-window', 'build-copied'):
        stamp = subprocess.check_output(['/usr/local/bin/neko-live-info', '--json'], timeout=10)
        require(stamp == Path('/usr/share/nekoos/live-build.json').read_bytes(), 'Inconsistent Live stamp')
        return build_window(stamp, copied=action == 'build-copied')
    if action == 'gpu':
        return virtual_graphics(json.loads(command('/usr/local/bin/neko-graphics', '--json')))
    if action == 'gpu-window':
        return graphics_window()
    if action == 'ready':
        require('thunar' in windows() and command('pgrep', '-u', '1000', '-x', 'xfce4-panel'), 'No desktop')
        return snapshot()
    if action == 'begin':
        return prepare()
    if action == 'editor':
        require('input.txt' in x('getwindowname', windows()['mousepad']), 'Unexpected document')
        return position('mousepad')
    if action == 'view':
        return snapshot()
    if action in ('first', 'second', 'saved', 'reopened'):
        return document(action)
    raise RuntimeError('Unknown input observation')


if __name__ == '__main__':
    connect()
    step, = sys.argv[1:]
    print('NEKO_INPUT_OBSERVED', step, json.dumps(observe(step), separators=(',', ':')), flush=True)
