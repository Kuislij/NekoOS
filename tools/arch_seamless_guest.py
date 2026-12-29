"""Drive the disposable Xfce desktop with two independent Windows applications."""
import contextlib
import ctypes as c
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess as sp
import sys
import time

ROOT = Path('/usr/local/share/nekoos/window-qa')
sys.path.insert(0, str(ROOT))
import arch_seamless_checks as checks
from presentation import OFFER, ready, require, stop

STATE = Path.home() / '.neko-window-qa'
EDITOR, CALC = STATE / 'folio/work', STATE / 'tally/work'
FIRST, SECOND = 'First - Folio', 'Second - Folio'
BAR, CONFIRM = 'Панель Folio', 'Разрешение для Folio'
SAMPLE = Path.home() / 'Folio Sample.txt'
WORDS, PASTE = 'hi привет', 'Hello Linux'
OFFERED = 'Выбрана только эта копия'


def emit(kind, value):
    print('NEKO_WIN_DESK_' + kind, json.dumps(value, separators=(',', ':')), flush=True)


def shot(name):
    time.sleep(.45)
    print('NEKO_WIN_DESK_SHOT', name, flush=True)
    time.sleep(1.0)


def wait(callback, label, timeout=32):
    limit = time.monotonic() + timeout
    while time.monotonic() < limit:
        value = callback()
        if value:
            return value
        time.sleep(.14)
    raise RuntimeError('No confirmation of ' + label)


def call(*args, env=None, optional=False):
    result = sp.run(args, timeout=8, capture_output=True, env=env)
    if optional and result.returncode:
        return ''
    require(result.returncode == 0, 'Command failed ' + str(args[0]))
    return result.stdout.decode().strip()


def x(*args, **kw):
    return call('xdotool', *args, **kw)


def key(*keys):
    x('key', '--clearmodifiers', '--delay', '80', *keys)
    time.sleep(.28)


def visible(title, env=None):
    handles = x('search', '--onlyvisible', '--name', '^' + re.escape(title) + '$', env=env, optional=True)
    ids = handles.split()
    if len(ids) == 1 and ids[0].isdigit():
        return ids[0]


def foreground(title, timeout=40):
    win = wait(lambda: visible(title), title, timeout)
    x('windowactivate', '--sync', win)
    time.sleep(.33)
    require(x('getactivewindow') == win, 'Wrong foreground window ' + title)
    return win


def dimensions(handle):
    result = x('getwindowgeometry', '--shell', handle)
    values = dict(line.split('=', 1) for line in result.splitlines())
    return [int(values[k]) for k in ('X', 'Y', 'WIDTH', 'HEIGHT')]


def marker(path, content, timeout=10):
    raw = content.encode()
    wait(lambda: path.is_file() and path.read_bytes() == raw, path.name, timeout)


def launch(name, item='folio'):
    result = STATE / item / 'last.json'
    result.unlink(missing_ok=True)
    sp.run(['gtk-launch', 'neko-' + name], check=True, timeout=10)


def finished(item='folio', mode='windows'):
    base = STATE / item
    path = base / 'last.json'
    wait(lambda: path.is_file() and path.stat().st_size, item + ' exit', 55)
    require(json.loads(path.read_bytes()) == dict(ok=True, app=item, mode=mode), 'Wrong exit code ' + item)
    require(not list(base.glob('screen-*')), 'Display directory retained')


def panel(handles):
    config = call('xfconf-query', '-c', 'xfce4-panel', '-l', '-v')
    require('tasklist' in config and call('pgrep', '-x', 'xfce4-panel'), 'Missing task buttons')
    clients = call('xprop', '-root', '_NET_CLIENT_LIST')
    members = {int(value, 16) for value in re.findall(r'0x[0-9a-fA-F]+', clients)}
    for h in handles:
        state = call('xprop', '-id', h, '_NET_WM_STATE', '_NET_WM_WINDOW_TYPE')
        require(int(h) in members and 'SKIP_TASKBAR' not in state and 'SKIP_PAGER' not in state,
                'Top-level hidden from desktop')
        props = call('xprop', '-id', h, 'WM_HINTS', env=dict(os.environ, LC_ALL='C'))
        label = 'Tally' if x('getwindowname', h) == 'Tally' else 'Folio'
        group = re.search(r'window id # of group leader: (0x[\da-fA-F]+)', props)
        require(group and x('getwindowname', group[1]) == label, 'Unexpected Xfce group label for ' + label)
    require(len(set(handles)) == len(handles), 'Duplicate Xfce window')


def type_layouts():
    # Physical QWERTY key positions. xdotool type can instead replace keysyms,
    # which would never test the layout chosen by the session.
    lib = c.CDLL('libX11.so.6')
    lib.XOpenDisplay.restype = c.c_void_p
    display = c.c_void_p(lib.XOpenDisplay(None))
    require(display.value, 'No test display')

    def layout():
        result = c.create_string_buffer(32)
        require(lib.XkbGetState(display, 0x100, result) == 0, 'No XKB state')
        return result.raw[0]

    try:
        require(layout() == 0, 'Expected English')
        print('NEKO_WIN_DESK_INPUT us', flush=True)
        wait(lambda: layout() == 1, 'Russian keyboard group', timeout=12)
        print('NEKO_WIN_DESK_INPUT ru', flush=True)
        wait(lambda: layout() == 0, 'restored English keyboard group', timeout=12)
    finally:
        lib.XCloseDisplay(display)


def dialogs(first):
    foreground(FIRST)
    key('F6')
    child = wait(lambda: visible('Folio Tools'), 'child window')
    owner = call('xprop', '-id', child, 'WM_TRANSIENT_FOR')
    require(hex(int(first)) in owner, 'Lost tool owner')
    shot('child')
    x('windowactivate', first)
    key('F6')
    wait(lambda: not visible('Folio Tools'), 'closing child')
    foreground(FIRST)
    # Right-click the document margin. Shift+F10 in the text field
    # opens the standard EDIT menu owned by the control.
    x('mousemove', '--sync', '--window', first, '6', '80')
    time.sleep(.35)
    x('mousedown', '3')
    time.sleep(.14)
    x('mouseup', '3')
    wait(lambda: (EDITOR / 'popup.txt').exists(), 'opening document menu', 8)
    require((EDITOR / 'popup.txt').read_bytes() != b'0', 'Menu dismissed on open')
    marker(EDITOR / 'popup.txt', '1')
    shot('popup')
    key('Down', 'Return')
    marker(EDITOR / 'popup.txt', '101')
    popup = wait(lambda: visible('Folio Details'), 'modal window')
    wait(lambda: x('getactivewindow') == popup, 'modal focus')
    owner = call('xprop', '-id', popup, 'WM_TRANSIENT_FOR')
    require(hex(int(first)) in owner, 'Lost dialog owner')
    order = [int(value, 16) for value in re.findall(r'0x[0-9a-fA-F]+',
                                                    call('xprop', '-root', '_NET_CLIENT_LIST_STACKING'))]
    require(order.index(int(popup)) > order.index(int(first)), 'Modal below its parent')
    shot('dialog')
    key('Escape')
    marker(EDITOR / 'details.txt', '3')
    wait(lambda: not visible('Folio Details'), 'dismissed modal')


def calculate():
    launch('tally', 'tally')
    foreground('Tally Setup', 100)
    shot('wizard')
    key('Left', 'Return')
    handle = foreground('Tally', 50)
    key('1', '7', 'Tab', '2', '5', 'F2')
    marker(CALC / 'sum.txt', '42')
    require((CALC / 'wizard.txt').read_text() == (CALC / 'ready.txt').read_text()
            and int((CALC / 'ready.txt').read_text()) > 0, 'Wrong wizard child')
    return handle


def control(action):
    foreground(BAR)
    key('ctrl+' + action)


def confirm(accept):
    foreground(CONFIRM)
    if accept:
        key('Tab', 'space')
    else:
        key('Escape')
    wait(lambda: not visible(CONFIRM), 'dismissal')


def choose():
    control('o')
    foreground('Файл для Folio')
    key('ctrl+l')
    key('ctrl+a')
    x('type', '--clearmodifiers', '--delay', '75', '--', str(SAMPLE))
    time.sleep(.5)
    key('Return')


def transfer():
    require(not os.path.lexists(SAMPLE), 'Expected a fresh user on the lab image')
    SAMPLE.write_text(OFFERED)
    with sp.Popen(['python3', '-IB', '-c', OFFER], stdin=sp.PIPE, stdout=sp.PIPE, bufsize=0) as source:
        try:
            source.stdin.write(PASTE.encode())
            source.stdin.close()
            ready(source, 8)
            control('t')
            confirm(False)
            foreground(SECOND)
            key('ctrl+v', 'ctrl+s')
            marker(EDITOR / 'second.txt', '')
            control('t')
            foreground(CONFIRM)
            shot('consent')
            confirm(True)
            foreground(SECOND)
            key('ctrl+v', 'ctrl+s')
            marker(EDITOR / 'second.txt', PASTE)
            choose()
            confirm(False)
            (EDITOR / 'received.txt').unlink(missing_ok=True)
            foreground(SECOND)
            key('F8')
            marker(EDITOR / 'received.txt', '0')
            choose()
            confirm(True)
            foreground(SECOND)
            key('F8', 'ctrl+s')
            marker(EDITOR / 'received.txt', str(len(OFFERED.encode())))
            marker(EDITOR / 'second.txt', OFFERED)
            foreground('Tally')
            key('F8')
            marker(CALC / 'access.txt', '0')
            control('r')
            foreground(SECOND)
            key('F8')
            marker(EDITOR / 'received.txt', '0')
            marker(SAMPLE, OFFERED)
            marker(EDITOR / 'first.txt', WORDS)
        finally:
            stop(source)


def unlock():
    def state():
        return call('busctl', '--user', 'call', 'org.xfce.ScreenSaver', '/org/xfce/ScreenSaver',
                    'org.xfce.ScreenSaver', 'GetActive')

    require(state() == 'b false', 'Screen was already locked')
    print('NEKO_WIN_DESK_LOCK', flush=True)
    wait(lambda: state() == 'b true', 'lock')
    print('NEKO_WIN_DESK_WAKE', flush=True)
    wait(lambda: call('pgrep', '-u', '1000', '-f', r'^/usr/lib/xfce4-screensaver-dialog( |$)', optional=True),
         'lock dialog')
    print('NEKO_WIN_DESK_PROMPT', flush=True)
    wait(lambda: state() == 'b false', 'unlock')
    wait(lambda: visible(FIRST) == x('getactivewindow'), 'restore focused document')
    key('ctrl+s')
    marker(EDITOR / 'first.txt', WORDS + '!')


def exercise():
    launch('folio')
    # Both documents are shown at startup. The second may take focus
    # while the first is being mapped, before any user interaction.
    wait(lambda: visible(FIRST) and visible(SECOND), 'both documents', 100)
    second = foreground(SECOND)
    first = foreground(FIRST)
    panel([first, second])
    type_layouts()
    key('ctrl+s')
    marker(EDITOR / 'first.txt', WORDS)
    key('alt+Tab')
    wait(lambda: x('getactivewindow') == second, 'switch to second document')
    key('a', 'ctrl+s')
    marker(EDITOR / 'second.txt', 'a')
    marker(EDITOR / 'first.txt', WORDS)
    key('BackSpace', 'ctrl+s')
    marker(EDITOR / 'second.txt', '')
    key('alt+Tab')
    wait(lambda: x('getactivewindow') == first, 'return to first document')
    dialogs(first)
    tally = calculate()
    panel([first, second, tally])
    shot('applications')
    transfer()
    foreground(FIRST)
    before = dimensions(first)
    x('windowmove', first, '96', '122')
    wait(lambda: dimensions(first)[:2] != before[:2], 'window move')
    x('windowminimize', first)
    wait(lambda: not visible(FIRST), 'minimize')
    require(visible(SECOND) == second, 'Other document minimized')
    x('windowmap', first)
    foreground(FIRST)
    size = dimensions(first)[2:]
    key('F11')
    marker(EDITOR / 'full.txt', '1')
    screen = [int(n) for n in x('getdisplaygeometry').split()]
    wait(lambda: dimensions(first)[2:] == screen, 'fullscreen')
    shot('full')
    key('F11')
    marker(EDITOR / 'full.txt', '0')
    wait(lambda: dimensions(first)[2:] == size, 'leave fullscreen')
    call('xrandr', '--size', '1024x768')
    wait(lambda: x('getdisplaygeometry') == '1024 768', 'smaller screen')
    foreground(FIRST)
    key('shift+1')
    call('xrandr', '--size', '1280x800')
    wait(lambda: x('getdisplaygeometry') == '1280 800', 'restore screen')
    foreground(FIRST)
    unlock()
    key('F3')
    wait(lambda: not visible(FIRST) and visible(SECOND), 'close one document')
    foreground(SECOND)
    key('F3')
    finished()
    require(visible('Tally') == tally, 'Lost second application')
    foreground('Tally')
    key('F3')
    finished('tally')
    require(not visible('Tally') and not visible(BAR), 'Windows remain')
    return size


def replay():
    marker(EDITOR / 'first.txt', WORDS + '!')
    marker(EDITOR / 'second.txt', OFFERED)
    marker(SAMPLE, OFFERED)
    launch('large')
    wait(lambda: visible(FIRST) and visible(SECOND), 'reopen both documents', 100)
    first = foreground(FIRST)
    shot('large')
    width, height = dimensions(first)[2:]
    key('ctrl+End', 'x', 'ctrl+s')
    marker(EDITOR / 'first.txt', WORDS + '!x')
    key('F3')
    foreground(SECOND)
    key('ctrl+End', 'y', 'ctrl+s')
    marker(EDITOR / 'second.txt', OFFERED + 'y')
    key('F3')
    finished(mode='larger')
    return [width, height]


def inject(chosen):
    # Measure from submission of an XTEST key to observing the program's
    # atomic marker. This deliberately does not claim motion-to-photon timing.
    lib = c.CDLL('libX11.so.6')
    lib.XOpenDisplay.restype = c.c_void_p
    test = c.CDLL('libXtst.so.6')
    display = c.c_void_p(lib.XOpenDisplay(None))
    require(display.value, 'No test display')
    path = EDITOR / 'tick.txt'
    values = []
    try:
        for i in range(1, 23):
            require(x('getactivewindow') == chosen, 'Focus changed during measurement')
            start = time.monotonic_ns()
            for pressed in (1, 0):
                require(test.XTestFakeKeyEvent(display, 68, pressed, c.c_ulong(0)), 'F2 injection failed')
            lib.XFlush(display)
            deadline = start + 5_000_000_000
            expected = str(i).encode()
            while not path.exists() or path.read_bytes() != expected:
                require(time.monotonic_ns() < deadline, 'Missing F2 response')
                time.sleep(.0005)
            elapsed = (time.monotonic_ns() - start) // 1000
            values.append(elapsed)
            time.sleep(.09)
    finally:
        lib.XCloseDisplay(display)
    return values


def usage(scope):
    cpu = dict(line.split() for line in (scope / 'cpu.stat').read_text().splitlines())
    return time.monotonic_ns(), int(cpu['usage_usec']), int((scope / 'memory.current').read_text())


def measure(mode):
    require(mode in ('windows', 'separate'), 'Unexpected transport')
    membership, = Path('/proc/self/cgroup').read_text().splitlines()
    require(membership.startswith('0::/') and membership.endswith('.scope'), 'No user scope')
    scope = Path('/sys/fs/cgroup') / membership[4:]
    require(scope.name.startswith('run-'), 'Unexpected cgroup')
    (STATE / 'folio/last.json').unlink(missing_ok=True)
    (EDITOR / 'tick.txt').unlink(missing_ok=True)
    with sp.Popen(['python3', '-IB', ROOT / 'desktop.py', 'folio', mode], stdin=sp.DEVNULL) as proc:
        try:
            if mode == 'windows':
                wait(lambda: visible(SECOND), SECOND, 100)
                target = foreground(FIRST)
            else:
                # Xephyr maps its surface before the nested desktop has settled.
                # Request focus once, after both documents are mapped.
                wait(lambda: visible('NekoOS QA Project'), 'nested display', 55)
                auth, = (STATE / 'folio').glob('screen-*/authority')
                env = dict(os.environ, DISPLAY=':93', XAUTHORITY=str(auth))
                window = wait(lambda: visible(FIRST, env), 'nested editor', 90)
                wait(lambda: visible(SECOND, env), 'other nested window')
                x('windowfocus', window, env=env)
                target = foreground('NekoOS QA Project')
                time.sleep(.35)
            time.sleep(2)
            before = usage(scope)
            time.sleep(4)
            after = usage(scope)
            samples = inject(target)
            key('F3')
            if mode == 'windows':
                foreground(SECOND)
            else:
                window = wait(lambda: visible(SECOND, env), 'nested second editor')
                x('windowfocus', window, env=env)
                time.sleep(.2)
            key('F3')
            finished(mode=mode)
            require(proc.wait(timeout=12) == 0, 'Unclean display exit')
        finally:
            stop(proc)
    peak = int((scope / 'memory.peak').read_text())
    emit('SAMPLE', dict(mode=mode, warmup_us=samples[:2], events_us=samples[2:],
                        elapsed_us=(after[0] - before[0]) // 1000, cpu_us=after[1] - before[1],
                        memory=[before[2], after[2]], peak=peak))


def main(phase):
    require(phase in ('prepare', 'reopen') and os.getuid() == 1000
            and os.listdir('/sys/class/net') == ['lo'], 'Unexpected test account or network')
    if phase == 'prepare':
        require(not os.path.lexists(STATE), 'Existing user state')
        emit('BOUNDARY', checks.check())
        size = exercise()
    else:
        size = replay()
    documents = [hashlib.sha256((EDITOR / name).read_bytes()).hexdigest() for name in ('first.txt', 'second.txt')]
    emit('PHASE', dict(phase=phase, boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                       uid=os.getuid(), wine=call('pacman', '-Q', 'wine'), documents=documents, size=size))
    if phase == 'reopen':
        for mode in ('separate', 'windows', 'windows', 'separate', 'windows', 'separate', 'separate', 'windows'):
            sp.run(['systemd-run', '--user', '--scope', '--quiet', '--property=MemoryAccounting=yes',
                    'python3', '-IBu', ROOT / 'exercise.py', 'measure', mode], check=True, timeout=165)
        require(not list(STATE.glob('*/screen-*')) and not Path('/tmp/.X11-unix/X93').exists(),
                'Private screen was not removed')
        marker(EDITOR / 'first.txt', WORDS + '!x')
        marker(EDITOR / 'second.txt', OFFERED + 'y')
        marker(SAMPLE, OFFERED)


if __name__ == '__main__':
    require((ROOT / 'qa-only').read_bytes() == b'NekoOS disposable display test\n', 'Only use in the QA image')
    try:
        if len(sys.argv) == 3 and sys.argv[1] == 'measure':
            measure(sys.argv[2])
        else:
            main(sys.argv[1])
    except Exception:
        # The guest contains only synthetic data. Keep titles in its local
        # diagnostic log, never in the published measurements.
        print(call('wmctrl', '-lG', optional=True), flush=True)
        for app in ('folio', 'tally'):
            last = STATE / app / 'last.json'
            if last.is_file():
                print(last.read_text(), flush=True)
        raise
