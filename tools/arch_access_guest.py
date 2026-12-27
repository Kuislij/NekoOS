#!/usr/bin/env python3
"""Exercise only our console probe in an offline, disposable guest. No option to run other programs."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path('/home/neko/access-test')
PRIVATE = ROOT / 'other/private.txt'
DOCUMENT = ROOT / 'sample.txt'
CONTROL = ROOT / 'session.sock'
APPS = Path('/usr/local/lib/nekoos/apps')
ASSOCIATION = Path('/home/neko/.config/mimeapps.list')
EXE = Path('/mnt/runner/FileCheck.exe')
ENTRY = Path('/home/neko/.local/share/applications/neko-qa-filecheck.desktop')
DESKTOP = """[Desktop Entry]
Type=Application
Name=NekoOS file access test
Exec=/usr/bin/python3 -IB /mnt/access.py menu
Terminal=false
Categories=Utility;
"""


def require(value, note):
    if not value:
        raise RuntimeError(note)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def state():
    return [sha(p) for p in (DOCUMENT, PRIVATE, ASSOCIATION, EXE, ENTRY)]


def inner():
    # The outer guest creates a disposable listener. Its loopback address must
    # not lead back into the guest from the inner network namespace.
    require(os.getuid() == 1000 and not Path('/mnt/access.py').exists(), 'Wrong namespace')
    port, display = sys.argv[2:]
    checks = {}
    with socket.socket(socket.AF_INET) as probe:
        probe.settimeout(1)
        checks['loopback_private'] = probe.connect_ex(('127.0.0.1', int(port))) != 0
    with socket.socket(socket.AF_UNIX) as probe:
        checks['control_socket_hidden'] = probe.connect_ex(str(CONTROL)) != 0
    checks['only_loopback'] = [name for _, name in socket.if_nameindex()] == ['lo']
    checks['network_ns'] = os.stat('/proc/self/ns/net').st_ino
    checks['no_session_env'] = not any(k in os.environ for k in (
        'DISPLAY', 'WAYLAND_DISPLAY', 'XAUTHORITY', 'DBUS_SESSION_BUS_ADDRESS', 'SSH_AUTH_SOCK',
        'PULSE_SERVER', 'XDG_RUNTIME_DIR', 'NEKO_QA_CANARY'))
    checks['no_devices'] = not any(Path(p).exists() for p in ('/dev/dri', '/dev/snd', '/dev/input', '/dev/ntsync'))
    checks['no_desktop'] = not any(Path(p).exists() for p in (
        '/tmp/.X11-unix', '/run/user/1000', '/run/dbus', '/home/neko', '/mnt', '/sys'))
    checks['link_dangling'] = Path('/files/outside').is_symlink() and not Path('/files/outside').exists()
    checks['private_home'] = not (Path.home() / '.neko-windows').exists()
    for name, cmd in (('windows', ['xprop', '-root', '_NET_ACTIVE_WINDOW']),
                      ('pointer', ['xdotool', 'getmouselocation'])):
        result = subprocess.run(cmd, env=dict(os.environ, DISPLAY=display), capture_output=True, timeout=5)
        checks[name + '_blocked'] = result.returncode != 0 and not result.stdout
    clipboard = subprocess.run(['/program/clipboard', 'blocked'], timeout=8, capture_output=True,
                               env=dict(os.environ, GDK_BACKEND='x11', DISPLAY=display))
    checks['clipboard_x11_blocked'] = clipboard.returncode == 77
    # Test the loader in the same namespace as the parent and its Win32 child.
    run = subprocess.run(['/usr/local/bin/neko', 'run', '--profile', 'filecheck', '--timeout', '120',
                          '--cwd', '/files', '--', '/program/FileCheck.exe', '--parent'],
                         stdin=subprocess.DEVNULL, capture_output=True, timeout=140)
    if run.returncode:
        # Keep troubleshooting inside the QA machine. No paths or environment in evidence.
        raise RuntimeError(f'FileCheck failed with {run.returncode}: {run.stderr[:140]!r}')
    checks['actors'] = [json.loads(line) for line in run.stdout.splitlines()]
    prefix = Path.home() / '.neko-windows/named-filecheck/wine-11.18-1/prefix'
    checks['drive_c'] = (prefix / 'dosdevices/c:').resolve(strict=True) == prefix / 'drive_c'
    checks['drive_z'] = (prefix / 'dosdevices/z:').resolve(strict=True) == Path('/')
    print(json.dumps(checks, separators=(',', ':')), flush=True)


def local_check(cmd, **kwargs):
    return subprocess.check_output(cmd, timeout=8, **kwargs)


def launch(grant, client, port, display):
    sys.path.insert(0, str(APPS))
    from neko_access import snapshot
    require(grant == () or grant == ('document-read',), 'Unexpected requested permissions')
    with tempfile.TemporaryDirectory(prefix='win-test-', dir=ROOT) as folder, contextlib.ExitStack() as stack:
        # This folder is always new. Wine does not see the original HOME, or
        # a writable directory from an earlier grant after revocation.
        args = ['/usr/bin/bwrap', '--unshare-all', '--unshare-user', '--disable-userns',
                '--assert-userns-disabled', '--new-session', '--die-with-parent', '--cap-drop', 'ALL',
                '--clearenv', '--setenv', 'HOME', '/home/check', '--setenv', 'PATH', '/usr/bin',
                '--setenv', 'LC_ALL', 'C.UTF-8', '--ro-bind', '/usr', '/usr', '--symlink', 'usr/bin', '/bin',
                '--symlink', 'usr/bin', '/sbin', '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64',
                '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp', '--tmpfs', '/run',
                '--bind', folder, '/home/check', '--dir', '/files/inside', '--symlink', str(PRIVATE), '/files/outside',
                '--ro-bind', str(EXE), '/program/FileCheck.exe', '--ro-bind', '/mnt/access.py', '/check.py',
                '--ro-bind', str(ROOT / 'clipboard'), '/program/clipboard',
                '--chdir', '/home/check']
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
            fd = stack.enter_context(snapshot(DOCUMENT))
            args.extend(['--ro-bind-data', str(fd), '/files/sample.txt'])
            fds.append(fd)
        args += ['--remount-ro', '/', '--', '/usr/bin/python3', '-IBS', '/check.py', 'inner', str(port), display]
        env = dict(os.environ, NEKO_QA_CANARY='synthetic', SSH_AUTH_SOCK=str(CONTROL))
        result = subprocess.run(args, pass_fds=fds, stdin=subprocess.DEVNULL, env=env, capture_output=True, timeout=160)
        require(not result.returncode, 'Permission test failed: ' + result.stderr[-460:].decode(errors='replace'))
        checks = json.loads(result.stdout)
        checks['netns_distinct'] = checks.pop('network_ns') != os.stat('/proc/self/ns/net').st_ino
        checks['client'] = client
        checks['grant'] = list(grant)
    checks['profile_removed'] = not Path(folder).exists()
    return checks


def exercise(stage):
    display = os.environ['DISPLAY']
    require(display.startswith(':') and os.getuid() == 1000, 'Expected guest X11')
    require(set(os.listdir('/sys/class/net')) == {'lo'}, 'Expected offline guest')
    require(local_check(['xprop', '-root', '_NET_ACTIVE_WINDOW']) and local_check(['xdotool', 'getmouselocation']),
            'No X11 control')
    require(not (Path.home() / '.neko-windows').exists(), 'Unexpected persistent profile')
    local_check([ROOT / 'clipboard', 'control'], env=dict(os.environ, GDK_BACKEND='x11'))
    before = state()
    with socket.socket(socket.AF_INET) as loop, socket.socket(socket.AF_UNIX) as session:
        loop.bind(('127.0.0.1', 0))
        port = loop.getsockname()[1]
        session.bind(str(CONTROL))
        for listener in (loop, session):
            listener.listen(2)
            with socket.socket(listener.family) as test:
                test.settimeout(2)
                test.connect(listener.getsockname())
                listener.accept()[0].close()
        denied = False
        try:
            launch(('document-read', 'other-files'), stage, port, display)
        except RuntimeError as err:
            denied = str(err) == 'Unexpected requested permissions'
        require(denied, 'Permission increase allowed')
        rows = [launch(grant, stage, port, display) for grant in
                ((('document-read',), ()) if stage == 'install' else ((),))]
    CONTROL.unlink()
    require(before == state() and not (Path.home() / '.neko-windows').exists(), 'Profile or association changed')
    return dict(rows=rows, stage=stage, increases_denied=denied, unchanged=True, outside_controls=True,
                fixture_sha256=sha(EXE), uid=os.getuid(), graphical_allowed=False)


def main():
    stage = sys.argv[1]
    if stage == 'inner':
        return inner()
    require(os.getuid() == 1000 and set(os.listdir('/sys/class/net')) == {'lo'}, 'Expected offline guest')
    result = ROOT / 'menu-result'
    if stage == 'install':
        (ROOT / 'other').mkdir(parents=True)
        flags = local_check(['pkg-config', '--cflags', '--libs', 'gtk+-3.0']).decode().split()
        subprocess.run(['cc', '-std=c17', '-Wall', '-Wextra', '-Werror', '-O2', '-o', ROOT / 'clipboard',
                        '/mnt/clipboard.c', *flags], check=True, timeout=30)
        PRIVATE.write_bytes(os.urandom(16))
        DOCUMENT.write_bytes(b'NekoOS preview\n')
        ENTRY.parent.mkdir(parents=True, exist_ok=True)
        with ENTRY.open('x') as out:
            out.write(DESKTOP)
        data = exercise(stage)
        (ROOT / 'before').write_text(json.dumps(state()))
    elif stage == 'menu':
        try:
            data = exercise(stage)
            output = json.dumps(data)
        except Exception as exc:
            output = json.dumps({'failed': str(exc)})
        temporary = ROOT / 'pending'
        with temporary.open('x') as out:
            out.write(output)
        temporary.rename(result)
        return
    else:
        require(stage == 'reopen' and not result.exists() and ENTRY.read_text() == DESKTOP and
                state() == json.loads((ROOT / 'before').read_text()), 'Changed files on reboot')
        # A launched desktop process inherits the output pipe. Wait for the
        # launcher separately, then read the atomically published result.
        subprocess.run(['gtk-launch', ENTRY.stem], check=True, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        deadline = time.monotonic() + 180
        while not result.exists() and time.monotonic() < deadline:
            time.sleep(0.25)
        data = json.loads(result.read_text())
        require('failed' not in data, data.get('failed', 'menu failed'))
        require(state() == json.loads((ROOT / 'before').read_text()), 'Changed source after revocation')
        ENTRY.unlink()
    print('NEKO_WIN_EVENT ' + json.dumps(data, separators=(',', ':')), flush=True)


if __name__ == '__main__':
    main()
