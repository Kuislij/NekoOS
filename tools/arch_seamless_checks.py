"""Synthetic display boundary checks. Use only in a private, disposable X11 session."""
import contextlib
import os
from pathlib import Path
import select
import subprocess as sp
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from presentation import Presentation, require, file_copy, stop


# Run from a fresh process in the exact namespace used for the recipient.
# No result returns the contents of a clipboard or document.
INSPECT = r"""
import gi,os,sys,subprocess
from pathlib import Path
gi.require_version('Gtk','3.0')
gi.require_version('Gdk','3.0')
from gi.repository import Gtk,Gdk
def check(ok):
    if not ok:
        raise RuntimeError('Unexpected access or missing positive control')
def root(display, key):
    return subprocess.run(['xprop','-root','_NEKO_QA_ONLY'], env=dict(os.environ,DISPLAY=display,XAUTHORITY=key),
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=4)
name,outer,grant=sys.argv[1:]
auth=os.environ['XAUTHORITY']
own=os.environ['DISPLAY']
check(outer!=own and auth=='/qa/authority')
check(root(own,auth).stdout.strip()==b'_NEKO_QA_ONLY(STRING) = "'+name.encode()+b'"')
check(root(own,'/dev/null').returncode!=0 and root(outer,auth).returncode!=0)
check(not any(os.path.lexists(p) for p in ['/link','/home/neko','/run/user/1000','/dev/input','/dev/dri',
                                           '/qa/outer','/work/adjacent.txt','/home/check/.Xauthority']))
check(set(os.listdir('/tmp/.X11-unix'))=={'X'+own[1:]})
check(set(os.listdir('/sys/class/net') if os.path.isdir('/sys/class/net') else []) <= {'lo'})
check(len(Path('/proc/net/dev').read_text().splitlines())==3)
check(not (set(os.environ)&{'WAYLAND_DISPLAY','DBUS_SESSION_BUS_ADDRESS','XDG_RUNTIME_DIR','PULSE_SERVER'}))
check(Path('/work/own.txt').read_text()==name)
doc=Path('/inbox/selected.txt')
clip=Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).wait_for_text()
if grant=='yes':
    check(doc.read_text()=='Для одной программы' and clip=='строка один')
    try:
        doc.write_text('modification refused')
    except OSError:
        pass
    else:
        raise RuntimeError('Writable inbox')
else:
    check(not doc.exists() and clip is None)
print('PRIVATE')
"""


def desktop(display, name):
    args = display.args() if display else []
    sp.run([*args, 'xprop', '-root', '-f', '_NEKO_QA_ONLY', '8s', '-set', '_NEKO_QA_ONLY', name],
           check=True, timeout=6, capture_output=True)


def inspect(screen, base, grant=False):
    result = sp.run([*screen.args(base), 'python3', '-IB', '-c', INSPECT,
                     base.name, os.environ['DISPLAY'], 'yes' if grant else 'no'],
                    stdout=sp.PIPE, check=True, timeout=14)
    require(result.stdout == b'PRIVATE\n', 'Private display result missing')


FIELD = """
import gi, sys
gi.require_version('Gtk','3.0')
from gi.repository import Gtk
window=Gtk.Window(title='Neko QA '+sys.argv[1])
field=Gtk.Entry()
field.connect('changed',lambda entry:print('ok' if entry.get_text()==sys.argv[2] else 'wrong',flush=True))
window.add(field)
window.show_all()
field.grab_focus()
Gtk.main()
"""


def input_check(left, right):
    with contextlib.ExitStack() as stack:
        viewers = []
        for screen, title, key in ((left, 'Left', 'a'), (right, 'Right', 'b')):
            task = stack.enter_context(sp.Popen([*screen.args(), 'python3', '-IB', '-c', FIELD, title, key],
                                                stdin=sp.DEVNULL, stdout=sp.PIPE, bufsize=0))
            stack.callback(stop, task)
            for _ in range(80):
                result = sp.run(['xdotool', 'search', '--onlyvisible', '--name', '^Neko QA ' + title + '$'],
                                capture_output=True, timeout=4)
                if result.returncode == 0:
                    break
                time.sleep(.1)
            handle = result.stdout.strip()
            require(handle.isdigit() and task.poll() is None, 'Missing the private QA field')
            viewers.append((task, handle, key))
        for (task, handle, key), screen in zip(viewers, (left, right), strict=True):
            sp.run(['xdotool', 'windowfocus', '--sync', handle], check=True, timeout=5)
            time.sleep(.2)
            require(sp.check_output(['xdotool', 'getwindowfocus'], timeout=5).strip() == handle, 'Lost test focus')
            sp.run(['xdotool', 'key', key], check=True, timeout=5)
            ready = select.select([item.stdout for item, _, _ in viewers], [], [], 5)[0]
            require(ready == [task.stdout] and task.stdout.readline(16) == b'ok\n', 'Unexpected input routing')
            # The type is significant. Clients requesting XA_WINDOW cannot
            # read an XID published as a 32-bit CARDINAL.
            active = sp.check_output([*screen.args(), 'xprop', '-root', '_NET_ACTIVE_WINDOW'], timeout=5)
            require(active.startswith(b'_NET_ACTIVE_WINDOW(WINDOW): window id # 0x')
                    and int(active.split()[-1], 16) != 0, 'Invalid active-window property')
        require(not select.select([task.stdout for task, _, _ in viewers], [], [], .45)[0], 'Duplicated input')


def descendants(parent):
    pids = set()
    queue = [parent]
    while queue:
        pid = queue.pop()
        try:
            for child in Path(f'/proc/{pid}/task/{pid}/children').read_text().split():
                if int(child) not in pids:
                    queue.append(int(child))
                    pids.add(int(child))
        except FileNotFoundError:
            pass
    return pids


def stopped(pids):
    for _ in range(60):
        live = []
        for pid in pids:
            try:
                if Path(f'/proc/{pid}/stat').read_text().split(') ')[1].split()[0] != 'Z':
                    live.append(pid)
            except (FileNotFoundError, ProcessLookupError):
                pass
        if not live:
            return
        time.sleep(.1)
    raise RuntimeError('A display process outlived its controller')


def folder(base, name):
    target = base / name
    for p in (target, target / 'home', target / 'work'):
        p.mkdir(mode=0o700)
    (target / 'work/own.txt').write_text(name)
    return target


def check():
    require(os.geteuid() == os.getuid() == 1000 and
            Path(__file__).with_name('qa-only').read_bytes() == b'NekoOS disposable display test\n',
            'Use only in the disposable QA desktop')
    with tempfile.TemporaryDirectory(prefix='boundaries-') as name:
        base = Path(name)
        original = base / 'selected.txt'
        original.write_text('Для одной программы')
        peer = base / 'adjacent.txt'
        peer.write_text('Private data')
        (base / 'linked.txt').symlink_to(peer)
        for bad in (base / 'linked.txt', base / 'data.bin', base / 'large.txt', base / 'invalid.txt'):
            if not bad.is_symlink():
                bad.write_bytes({'data.bin': b'bytes', 'large.txt': b'x'*16385,
                                 'invalid.txt': b'null\0text'}[bad.name])
            try:
                file_copy(bad)
            except (RuntimeError, ValueError):
                continue
            raise RuntimeError('Unexpected document approval')
        a, b = folder(base, 'left'), folder(base, 'right')
        desktop(None, 'outer')
        try:
            with Presentation(a).open() as left, Presentation(b, '1.25').open() as right:
                desktop(left, 'left')
                desktop(right, 'right')
                inspect(left, a)
                inspect(right, b)
                input_check(left, right)
                left.offer_text('строка один')
                left.offer_file(original)
                inspect(left, a, True)
                inspect(right, b)
                left.revoke()
                inspect(left, a)
                require(original.read_text() == 'Для одной программы' and peer.read_text() == 'Private data',
                        'Source or neighbor changed')
                first = descendants(left.channel.pid)
                second = descendants(right.channel.pid)
                require(len(first) >= 9 and len(second) >= 9 and not first & second, 'Missing display processes')
                left.channel.kill()
                left.channel.wait(timeout=6)
                stopped(first)
                try:
                    left.args(a)
                except RuntimeError:
                    pass
                else:
                    raise RuntimeError('Dead display still usable')
                inspect(right, b)
        except RuntimeError as error:
            if str(error) != 'Private window transport stopped':
                raise
        else:
            raise RuntimeError('Transport failure not reported')
        stopped(second)
        with Presentation(a).open() as reopened:
            desktop(reopened, 'left')
            inspect(reopened, a)
        require(not list(a.glob('screen-*')) and not list(b.glob('screen-*')), 'Temporary files retained')
        require(b'"outer"' in sp.check_output(['xprop', '-root', '_NEKO_QA_ONLY'], timeout=5), 'Lost desktop')
        sp.run(['xprop', '-root', '-remove', '_NEKO_QA_ONLY'], check=True, timeout=5)
        return ['private-display', 'separate-roots', 'separate-input', 'active-window-type', 'clipboard-opt-in',
                'read-only-copy', 'revoke', 'peer-independent', 'crash-cleanup', 'reopen']


if __name__ == '__main__':
    print(check(), flush=True)
