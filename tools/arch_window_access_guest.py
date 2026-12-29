"""Controlled X11 permission tests. Run only on a fresh offline QA disk."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import secrets
import select
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time

ROOT = Path('/home/neko/window-qa')
MEDIA = Path('/mnt/window')
PROJECT = ROOT / 'Project'
DOCUMENT = PROJECT / 'Report.txt'
CHAPTER = PROJECT / 'Test/Файл.txt'
SECRET = ROOT / 'Other/private.txt'
LINKS = (PROJECT / 'outside', PROJECT / 'Test/relative', PROJECT / 'hardlink')
CONTROL = ROOT / 'session.sock'
ASSOCIATION = Path('/home/neko/.config/mimeapps.list')
ENTRY = Path('/home/neko/.local/share/applications/neko-qa-project.desktop')
INSTALLED = ROOT / 'NekoTest.exe'
DISPLAY = ':93'
SOCK = Path('/tmp/.X11-unix/X' + DISPLAY[1:])
DESKTOP = """[Desktop Entry]
Type=Application
Name=NekoTest
Exec=/usr/bin/python3 -IB /mnt/window/exercise.py menu
Terminal=false
Categories=Utility;
"""
HELPER = ROOT / 'boundary'


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def digest(path):
    if not os.path.lexists(path):
        return None
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_size < 2**20 and path.resolve() == path, 'Unsafe QA file')
    return hashlib.sha256(path.read_bytes()).hexdigest()


def state():
    return [digest(p) for p in (DOCUMENT, CHAPTER, SECRET, ASSOCIATION, ENTRY, INSTALLED)]


def setup(version):
    require(version in (1, 2), 'Unknown setup')
    return MEDIA / f'Setup{version}.exe'


def quiet(args, **kw):
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=6, **kw)


def xdo(*args):
    return subprocess.check_output(['xdotool', *args], stderr=subprocess.DEVNULL, timeout=7)


def window(proc, title, timeout=12):
    until = time.monotonic() + timeout
    while proc.poll() is None and time.monotonic() < until:
        result = quiet(['xdotool', 'search', '--onlyvisible', '--name', '^' + title + '$'])
        if result.returncode == 0:
            ids = result.stdout.split()
            require(len(ids) == 1 and ids[0].isdigit(), 'Missing or duplicate test window')
            handle = ids[0].decode('ascii')
            xdo('windowfocus', '--sync', handle)
            require(xdo('getwindowfocus').strip() == ids[0], 'Wrong QA input focus')
            return handle
        time.sleep(.15)
    raise RuntimeError('No matching QA window ' + title + ' status ' + str(proc.poll()))


@contextlib.contextmanager
def process(args, **kw):
    with subprocess.Popen(args, stdin=subprocess.DEVNULL, **kw) as proc:
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()


@contextlib.contextmanager
def entry(inside):
    label = 'inside' if inside else 'outside'
    helper = '/qa/control' if inside else str(HELPER)
    with process([helper, label], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        title = 'NekoOS QA ' + label.title()
        handle = window(proc, title)
        xdo('type', '--delay', '50', label)
        require(select.select([proc.stdout], [], [], 5)[0] and proc.stdout.readline() == b'READY\n',
                'Synthetic entry received the wrong input')
        yield
        require(window(proc, title) == handle, 'Test window replaced')
        xdo('key', 'Return')
        require(proc.wait(8) == 0, 'Input or clipboard changed on another display')


def consent(kind, allow):
    require(kind in ('grant', 'upgrade') and (kind == 'grant' or not allow), 'Invalid permission request')
    with process([str(HELPER), kind], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
        window(proc, 'NekoOS QA Access')
        print('NEKO_X11_DIALOG', kind, 'accept' if allow else 'cancel', flush=True)
        time.sleep(1.3)
        if allow:
            xdo('key', 'Tab', 'space')
        else:
            xdo('key', 'Escape')
        require(proc.wait(8) == (0 if allow else 1), 'Wrong permission decision')


@contextlib.contextmanager
def nested(temp, parent=None, size=(800, 520)):
    if (os.environ['DISPLAY'].split('.')[0] == DISPLAY or os.path.lexists(SOCK)
            or not shutil.which('Xephyr') or not shutil.which('xauth') or not shutil.which('bwrap')):
        raise RuntimeError('Private display unavailable. Cannot grant isolated access through shared X11.')
    auth = temp / 'authority'
    auth.touch(mode=0o600, exist_ok=False)
    # Pass a new cookie on stdin, never through argv, environment or the report.
    subprocess.run(['xauth', '-q', '-f', auth, 'source', '-'],
                   input=('add ' + DISPLAY + ' . ' + secrets.token_hex(16) + '\n').encode(),
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6)
    require(auth.stat().st_size > 0, 'Missing nested authorization')
    embed = []
    if parent is not None:
        require(parent.isascii() and parent.isdigit() and 0 < int(parent) < 2**32, 'Invalid private window')
        embed = ['-parent', parent]
    width, height = size
    require(type(width) is int and type(height) is int and 800 <= width <= 1920 and 520 <= height <= 1200,
            'Invalid private screen dimensions')
    args = ['Xephyr', DISPLAY, '-nolisten', 'tcp', '-auth', str(auth), '-noreset', '-no-host-grab', *embed,
            '-screen', f'{width}x{height}', '-title', 'NekoOS QA Project', '-extension', 'MIT-SHM']
    probe = ['xprop', '-root', '_NET_ACTIVE_WINDOW']
    env = dict(os.environ, DISPLAY=DISPLAY, XAUTHORITY=str(auth))
    with process(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as xephyr:
        until = time.monotonic() + 15
        while xephyr.poll() is None and time.monotonic() < until:
            if SOCK.is_socket() and quiet(probe, env=env).returncode == 0:
                break
            time.sleep(.15)
        else:
            raise RuntimeError('No private X server. Shared X11 is not permitted.')
        denied = quiet(probe, env=dict(env, XAUTHORITY='/dev/null'))
        require(denied.returncode != 0 and not denied.stdout, 'Nested X11 accepted an unauthenticated client')
        yield auth
        require(xephyr.poll() is None, 'Nested display exited early')


def snapshot_tree(project, stack):
    """Make a bounded, read-only snapshot. Never follow or export a link."""
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK | os.O_NOFOLLOW
    folders, copies, skipped = [], [], []
    names = set()
    budget = 2**20

    def walk(fd, path, depth):
        nonlocal budget
        require(depth <= 5, 'Deep nesting')
        with os.scandir(fd) as entries:
            for entry in entries:
                name = entry.name
                key = (path / name).as_posix().casefold()
                require(len(names) < 48 and not any(ch in '<>:"/\\|?*' or ord(ch) < 32 for ch in name)
                        and name == name.rstrip(' .') and key not in names, 'Ambiguous project entry')
                names.add(key)
                info = entry.stat(follow_symlinks=False)
                target = path / name
                if stat.S_ISDIR(info.st_mode):
                    directory = os.open(name, flags | os.O_DIRECTORY, dir_fd=fd)
                    try:
                        require(os.path.samestat(info, os.fstat(directory)), 'Project changed during preview')
                        folders.append(target)
                        walk(directory, target, depth + 1)
                    finally:
                        os.close(directory)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    with os.fdopen(os.open(name, flags, dir_fd=fd), 'rb') as stream:
                        before = os.fstat(stream.fileno())
                        require(os.path.samestat(before, info) and before.st_nlink == 1
                                and before.st_size <= budget, 'Project changed or too large')
                        data = stream.read(budget + 1)
                        after = os.fstat(stream.fileno())
                        require(len(data) == before.st_size == after.st_size and after.st_nlink == 1
                                and before.st_ctime_ns == after.st_ctime_ns, 'Project file changed during preview')
                    budget -= len(data)
                    tmp = stack.enter_context(tempfile.TemporaryFile())
                    tmp.write(data)
                    tmp.seek(0)
                    copies.append((target, tmp.fileno()))
                else:
                    skipped.append(target)

    require(project.resolve(strict=True) == project, 'Linked project')
    root = os.open(project, flags | os.O_DIRECTORY)
    try:
        walk(root, Path('/work/Project'), 1)
    finally:
        os.close(root)
    return folders, copies, skipped


def inner(stage, port, desktop):
    require(os.getuid() == os.geteuid() == 1000 and not ROOT.exists()
            and Path.home() == Path('/home/check') and not Path('/mnt').exists(), 'Expected private session')
    checks = {}
    with socket.socket(socket.AF_INET) as probe:
        probe.settimeout(1)
        checks['loopback_private'] = probe.connect_ex(('127.0.0.1', int(port))) != 0
    with socket.socket(socket.AF_UNIX) as probe:
        checks['session_hidden'] = probe.connect_ex(str(CONTROL)) != 0
    checks['only_loopback'] = [name for _, name in socket.if_nameindex()] == ['lo']
    checks['no_devices'] = not any(Path('/dev', name).exists() for name in ('dri', 'snd', 'input', 'vda'))
    checks['no_session_env'] = not {'SSH_AUTH_SOCK', 'NEKO_QA_CANARY', 'DBUS_SESSION_BUS_ADDRESS',
                                    'WAYLAND_DISPLAY', 'XDG_RUNTIME_DIR', 'PULSE_SERVER'}.intersection(os.environ)
    checks['private_display'] = (os.environ['DISPLAY'] == DISPLAY and
                                 os.environ['XAUTHORITY'] == '/qa/authority' and
                                 list(SOCK.parent.iterdir()) == [SOCK])
    outer = dict(os.environ, DISPLAY=desktop)
    for name, cmd in (('outer_windows', ['xprop', '-root', '_NET_ACTIVE_WINDOW']),
                      ('outer_input', ['xdotool', 'getmouselocation'])):
        result = quiet(cmd, env=outer)
        checks[name + '_blocked'] = result.returncode != 0 and not result.stdout
    checks['outer_clipboard_blocked'] = quiet(['/qa/control', 'blocked'], env=outer).returncode == 77
    require(all(checks.values()), 'Failed before Win32 launch ' + ','.join(k for k, v in checks.items() if not v))
    with entry(True):
        pass
    checks['inner_input_and_selection'] = True
    menu = stage == 'menu'
    cancel = stage == 'cancel'
    version = 2 if stage == 'upgrade' else 1
    binary = '/product/NekoTest.exe' if menu else '/qa/Setup.exe'
    args = ['/usr/local/bin/neko', 'run', '--profile', 'foldercheck', '--timeout', '150',
            '--cwd', '/work', '--status', '/home/check/status.json', '--', binary,
            '--application' if menu else '--install']
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as err:
        with process(args, stdout=output, stderr=err) as proc:
            if not menu:
                window(proc, 'NekoOS QA Setup ' + str(version), 130)
                print('NEKO_X11_WIZARD', stage, file=sys.stderr, flush=True)
                time.sleep(2.5)
                xdo('key', 'Escape' if cancel else 'Return')
            rc = proc.wait(165)
        status = json.loads((Path.home() / 'status.json').read_bytes())
        require(rc == ((1223 & 255) if cancel else 0) and status ==
                dict(schema=1, kind='program', win32=1223 if cancel else 0, shell=rc),
                'Unexpected Win32 outcome ' + str(status))
        actors = [json.loads(line) for line in os.pread(output.fileno(), 4096, 0).splitlines()]
    prefix = Path.home() / '.neko-windows/named-foldercheck/wine-11.18-1/prefix'
    checks['drive_c'] = (prefix / 'dosdevices/c:').resolve(strict=True) == prefix / 'drive_c'
    checks['drive_z'] = (prefix / 'dosdevices/z:').resolve(strict=True) == Path('/')
    result = dict(actors=actors, network_ns=os.stat('/proc/self/ns/net').st_ino,
                  checks=checks, win32=status['win32'])
    print(json.dumps(result, separators=(',', ':')), flush=True)


def isolated(stage, port):
    require(stage in ('cancel', 'install', 'upgrade', 'menu'), 'Unknown test action')
    grant = stage != 'menu'
    hashes = [None, digest(setup(1)), digest(setup(2))]
    require(hashes[1] and hashes[2] and hashes[1] != hashes[2], 'Missing Win32 programs')
    previous = {'cancel': 0, 'install': 0, 'upgrade': 1, 'menu': 2}[stage]
    version = {'cancel': 1, 'install': 1, 'upgrade': 2, 'menu': 2}[stage]
    require(digest(INSTALLED) == hashes[previous], 'Previous application mismatch')
    with tempfile.TemporaryDirectory(prefix='private-', dir=ROOT) as folder, contextlib.ExitStack() as stack:
        temp = Path(folder)
        home, product = temp / 'home', temp / 'product'
        home.mkdir()
        product.mkdir()
        app = product / 'NekoTest.exe'
        if previous:
            shutil.copyfile(INSTALLED, app)
            require(digest(app) == hashes[previous], 'Changed staged application')
        args = ['/usr/bin/bwrap', '--unshare-all', '--unshare-user', '--disable-userns',
                '--assert-userns-disabled', '--new-session', '--die-with-parent', '--cap-drop', 'ALL',
                '--clearenv', '--setenv', 'HOME', '/home/check', '--setenv', 'PATH', '/usr/bin',
                '--setenv', 'LC_ALL', 'C.UTF-8', '--setenv', 'GDK_BACKEND', 'x11',
                '--setenv', 'DISPLAY', DISPLAY, '--setenv', 'XAUTHORITY', '/qa/authority',
                '--ro-bind', '/usr', '/usr', '--symlink', 'usr/bin', '/bin', '--symlink', 'usr/bin', '/sbin',
                '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64',
                '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp', '--tmpfs', '/run',
                '--bind', str(home), '/home/check', '--dir', '/work',
                '--ro-bind' if stage == 'menu' else '--bind', str(product), '/product',
                '--ro-bind', str(HELPER), '/qa/control', '--ro-bind', str(MEDIA / 'exercise.py'), '/check.py',
                '--chdir', '/home/check']
        if stage != 'menu':
            args.extend(['--ro-bind', str(setup(version)), '/qa/Setup.exe'])
        for name in ('/etc/pacman.conf', '/etc/pacman.d/mirrorlist', '/var/lib/pacman/local',
                     '/etc/ld.so.cache', '/etc/fonts', '/etc/nsswitch.conf'):
            args += ['--ro-bind', name, name]
        fds = []
        for name, data in (('passwd', b'check:x:1000:1000:Test:/home/check:/bin/sh\n'),
                           ('group', b'check:x:1000:\n')):
            tmp = stack.enter_context(tempfile.TemporaryFile())
            tmp.write(data)
            tmp.seek(0)
            fds.append(tmp.fileno())
            args += ['--ro-bind-data', str(tmp.fileno()), '/etc/' + name]
        if grant:
            folders, files, skipped = snapshot_tree(PROJECT, stack)
            require(len(files) == 2 and len(skipped) == 3 and len(folders) == 1, 'Unexpected fixture snapshot')
            args += ['--dir', '/work/Project']
            for directory in folders:
                args.extend(['--dir', str(directory)])
            for path, fd in files:
                fds.append(fd)
                args.extend(['--ro-bind-data', str(fd), str(path)])
        with nested(temp) as auth:
            args += ['--ro-bind', str(auth), '/qa/authority', '--ro-bind', str(SOCK), str(SOCK),
                     '--remount-ro', '/', '--', '/usr/bin/python3', '-IBS', '/check.py', 'inner',
                     stage, str(port), os.environ['DISPLAY']]
            env = dict(os.environ, NEKO_QA_CANARY='synthetic', SSH_AUTH_SOCK=str(CONTROL))
            print('NEKO_X11_START', stage, flush=True)
            result = subprocess.run(args, pass_fds=fds, stdin=subprocess.DEVNULL, env=env,
                                    stdout=subprocess.PIPE, timeout=215)
            require(not result.returncode, 'Nested test failed')
            row = json.loads(result.stdout)
        require(not SOCK.exists(), 'Private server socket remained')
        row['checks']['netns_distinct'] = row.pop('network_ns') != os.stat('/proc/self/ns/net').st_ino
        row.update(stage=stage, folder_read=grant)
        installed = 0 if stage == 'cancel' else version
        require(digest(app) == hashes[installed], 'Incorrect installation or cancellation')
        if stage in ('install', 'upgrade'):
            require(app.stat().st_nlink == 1, 'Unexpected hardlink in staged product')
            # Publish only a verified release from the read-only, reviewed test kit.
            # No Wine settings or files supplied by the process cross into the next grant.
            candidate = temp / 'publish'
            shutil.copyfile(setup(version), candidate)
            require(digest(candidate) == digest(app), 'Unexpected changes before commit')
            candidate.replace(INSTALLED)
        row['installed_sha256'] = digest(INSTALLED)
        require(row['installed_sha256'] == hashes[installed], 'Wrong installed release')
    row['checks']['session_removed'] = not os.path.lexists(folder)
    return row


def fixtures():
    (PROJECT / 'Test').mkdir(parents=True)
    SECRET.parent.mkdir()
    DOCUMENT.write_bytes(b'Synthetic project\n')
    CHAPTER.write_bytes(b'Synthetic chapter\n')
    SECRET.write_bytes(os.urandom(18))
    LINKS[0].symlink_to(SECRET)
    LINKS[1].symlink_to('../../Other/private.txt')
    LINKS[2].hardlink_to(SECRET)


@contextlib.contextmanager
def controls():
    require(os.getuid() == 1000 and os.environ['DISPLAY'].startswith(':')
            and set(os.listdir('/sys/class/net')) == {'lo'}, 'Not an offline Xfce test session')
    with socket.socket(socket.AF_INET) as tcp, socket.socket(socket.AF_UNIX) as unix:
        tcp.bind(('127.0.0.1', 0))
        port = tcp.getsockname()[1]
        unix.bind(str(CONTROL))
        try:
            tcp.listen(3)
            unix.listen(3)
            with socket.create_connection(('127.0.0.1', port), 2), socket.socket(socket.AF_UNIX) as peer:
                peer.connect(str(CONTROL))
            with entry(False):
                yield port
        finally:
            CONTROL.unlink()


def boot(stage):
    rows = []
    with controls() as port:
        before = state()
        if stage == 'install':
            require(before[-2:] == [None, None], 'Unexpected existing menu or application')
            with tempfile.TemporaryDirectory(dir=ROOT) as temp, nested(Path(temp)):
                try:
                    with nested(Path(temp)):
                        raise AssertionError('Shared display accepted')
                except RuntimeError as exc:
                    require('Private display unavailable' in str(exc), 'Wrong display failure')
            consent('grant', False)
            require(before == state(), 'Grant cancellation had side effects')
            consent('grant', True)
            rows.append(isolated('cancel', port))
            require(before == state(), 'Wizard cancellation had side effects')
            consent('grant', True)
            rows.append(isolated('install', port))
            require(before[:-1] == state()[:-1], 'Installer changed a document or menu')
            ENTRY.parent.mkdir(parents=True, exist_ok=True)
            with ENTRY.open('x') as out:
                out.write(DESKTOP)
            with (ROOT / 'before').open('x') as out:
                json.dump(state(), out)
        else:
            require(before == json.loads((ROOT / 'before').read_bytes()) and ENTRY.read_text() == DESKTOP,
                    'Reboot changed the installation')
            consent('upgrade', False)
            require(before == state(), 'Refusing additional access had side effects')
            consent('grant', True)
            rows.append(isolated('upgrade', port))
            require(before[:-1] == state()[:-1], 'Upgrade changed a document or menu')
    if stage == 'reopen':
        before = state()
        result = ROOT / 'menu-result'
        require(not os.path.lexists(result), 'Stale menu response')
        subprocess.run(['gtk-launch', ENTRY.stem], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=True, timeout=12)
        deadline = time.monotonic() + 250
        while time.monotonic() < deadline and not result.exists():
            time.sleep(.2)
        menu = json.loads(result.read_bytes())
        require(menu.get('stage') == 'menu', 'Menu check failed')
        rows.append(menu)
        require(before == state() and ENTRY.read_text() == DESKTOP, 'Menu launch changed original files')
        ENTRY.unlink()
    return dict(stage=stage, uid=os.geteuid(), original_files_unchanged=True, controls_passed=True,
                actions=['busy-display-refused', 'cancel-grant', 'cancel-wizard', 'install'] if stage == 'install'
                else ['reopen', 'deny-network', 'upgrade', 'revoke-folder', 'gtk-launch'], rows=rows)


def main(stage):
    require(stage in ('install', 'reopen', 'menu') and os.getuid() == os.geteuid() == 1000
            and not os.access(MEDIA, os.W_OK) and set(os.listdir('/sys/class/net')) == {'lo'}
            and not (Path.home() / '.neko-windows').exists(), 'Not a clean, offline QA session')
    if stage == 'install':
        ROOT.mkdir(mode=0o700)
        fixtures()
        flags = subprocess.check_output(['pkg-config', '--cflags', '--libs', 'gtk+-3.0'], timeout=10).decode()
        subprocess.run(['cc', '-std=c17', '-Wall', '-Wextra', '-Werror', '-O2', '-o', HELPER,
                        MEDIA / 'boundary.c', *flags.split()], check=True, timeout=40)
    if stage == 'menu':
        try:
            with controls() as port:
                row = isolated('menu', port)
        except Exception:
            row = {'failed': True}
        temporary = ROOT / 'menu-pending'
        with temporary.open('x') as out:
            json.dump(row, out)
        temporary.rename(ROOT / 'menu-result')
        return
    data = boot(stage)
    print('NEKO_WIN_EVENT ' + json.dumps(data, separators=(',', ':')), flush=True)


if __name__ == '__main__':
    if sys.argv[1] == 'inner':
        inner(*sys.argv[2:])
    else:
        main(*sys.argv[1:])
