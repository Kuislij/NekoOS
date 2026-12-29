"""Run one stage of the NekoOS QA installation on an isolated guest display.

The parent verifies every input and holds the per-application lock. The
session sees one transaction, never the active release during installation.
"""
import contextlib
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import boundary


def checked(folder):
    boundary.require(folder.resolve(strict=True) == folder and folder.is_dir()
                     and folder.stat().st_uid == os.getuid(), 'Expected a private application directory')
    return str(folder)


def reply(proc):
    boundary.require(select.select([proc.stdout], [], [], 10)[0], 'No reply from the application window')
    return proc.stdout.readline(32).strip().decode('ascii')


@contextlib.contextmanager
def presentation(temp, phase):
    host = ['/usr/local/bin/neko-windows-open', '--present', boundary.DISPLAY, temp / 'authority', phase]
    with subprocess.Popen(host, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, bufsize=0) as window:
        try:
            handle = reply(window)
            size = (800, 520)
            if phase == 'game':
                handle, width, height = handle.split()
                size = int(width), int(height)
            with boundary.nested(temp, parent=handle, size=size) as auth:
                window.stdin.write(b'Y')
                boundary.require(reply(window) == 'READY', 'No private application window')
                yield auth, window
                boundary.require(window.poll() is None, 'Application window closed early')
        finally:
            window.stdin.close()
            if window.poll() is None:
                try:
                    window.wait(3)
                except subprocess.TimeoutExpired:
                    window.kill()


def run(phase, app, version, supervisor, guard):
    boundary.require(os.getuid() == os.geteuid() != 0, 'Expected a desktop user')
    game = phase in ('installer', 'game')
    local = phase in ('local-app', 'local-setup', 'local-msi')
    if local:
        flag = Path(__file__).with_name('local-enabled')
        extension = '.msi' if phase == 'local-msi' else '.exe'
        boundary.require(flag.is_file() and not flag.is_symlink() and flag.stat().st_uid == 0
                         and not flag.stat().st_mode & 0o022
                         and flag.read_bytes() == b'NekoOS offline local application test 1\n'
                         and version == '1' and Path(app).name == app and app.lower().endswith(extension)
                         and '\\' not in app and ':' not in app, 'Unknown offline application session')
        folder = Path.home() / '.local/share/nekoos/qa-local'
    elif game:
        flag = Path(__file__).with_name('games-enabled')
        boundary.require(flag.is_file() and not flag.is_symlink() and flag.stat().st_uid == 0
                         and flag.read_bytes() == b'NekoOS offline game test 1\n'
                         and version == '1' and Path(app).name == app and app.lower().endswith('.exe')
                         and '\\' not in app and ':' not in app, 'Unknown offline game session')
        folder = Path.home() / '.local/share/nekoos/qa-games'
    else:
        boundary.require(app in ('neko-pad-x86', 'neko-pad-x64') and phase in ('exe', 'msi', 'verify', 'open')
                         and version in ('1.0', '1.1') and (app.endswith('64') or version == '1.0' and phase != 'exe'),
                         'Unknown setup step')
        folder = Path.home() / '.local/share/nekoos/qa-apps' / app
    checked(folder)
    parent = int(supervisor)
    guard = int(guard)
    boundary.require(guard > 2 and os.path.samefile(guard, folder / 'lock') and os.getppid() == parent,
                     'Missing installation lock or controller')
    os.set_inheritable(guard, False)
    boundary.DISPLAY = ':104' if local else ':103' if game else ':101' if app.endswith('64') else ':102'
    boundary.SOCK = Path('/tmp/.X11-unix/X' + boundary.DISPLAY[1:])
    installing = phase in ('exe', 'msi')
    testing = phase == 'verify'
    with tempfile.TemporaryDirectory(prefix='.session-', dir=folder) as temp, contextlib.ExitStack() as stack:
        private = Path(temp)
        monitor = os.pidfd_open(parent)
        stack.callback(os.close, monitor)
        boundary.require(os.getppid() == parent, 'Controller stopped')
        home = private / 'home'
        home.mkdir()
        authority, window = stack.enter_context(presentation(private, phase))
        flags = ['/usr/bin/bwrap', '--unshare-all', '--unshare-user', '--disable-userns',
                 '--assert-userns-disabled', '--new-session', '--die-with-parent', '--cap-drop', 'ALL',
                 '--clearenv', '--setenv', 'HOME', '/home/check', '--setenv', 'PATH', '/usr/bin',
                 '--setenv', 'LC_ALL', 'C.UTF-8', '--setenv', 'DISPLAY', boundary.DISPLAY,
                 '--setenv', 'XAUTHORITY', '/qa/authority', '--ro-bind', str(authority), '/qa/authority',
                 '--ro-bind', '/usr', '/usr', '--symlink', 'usr/bin', '/bin', '--symlink', 'usr/bin', '/sbin',
                 '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64',
                 '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp', '--tmpfs', '/run',
                 # Mount only this nested socket after replacing /tmp.
                 '--ro-bind', str(boundary.SOCK), str(boundary.SOCK),
                 '--bind', checked(home), '/home/check', '--chdir', '/home/check']
        for name in ('/etc/pacman.conf', '/etc/pacman.d/mirrorlist', '/var/lib/pacman/local',
                     '/etc/ld.so.cache', '/etc/fonts', '/etc/nsswitch.conf'):
            flags.extend(['--ro-bind', name, name])
        fds = []
        for name, data in (('passwd', b'check:x:1000:1000:Test:/home/check:/bin/sh\n'),
                           ('group', b'check:x:1000:\n')):
            tmp = stack.enter_context(tempfile.TemporaryFile())
            tmp.write(data)
            tmp.seek(0)
            fds.append(tmp.fileno())
            flags += ['--ro-bind-data', str(tmp.fileno()), '/etc/' + name]
        stage = folder / 'stage'
        args = []
        if game or local:
            work = stage / 'work'
            program = '/work/' + app
            if phase in ('installer', 'local-setup', 'local-msi'):
                flags += ['--ro-bind', checked(work), '/work',
                          '--bind', checked(work / 'Install'), '/work/Install']
                if phase == 'local-msi':
                    # The Wine package supplies the host. A same-named EXE
                    # in the reviewed folder cannot replace this path.
                    program = '/usr/lib/wine/x86_64-windows/msiexec.exe'
                    host = Path(program)
                    boundary.require(host.is_file() and not host.is_symlink() and host.stat().st_uid == 0
                                     and not host.stat().st_mode & 0o022, 'MSI host unavailable')
                    args = ['/i', 'Z:\\work\\' + app, '/qn', '/norestart',
                            r'INSTALLDIR=Z:\work\Install', r'TARGETDIR=Z:\work\Install']
            else:
                # This is an expendable copy. The original, profile and
                # installed tree are never mounted in the Windows session.
                flags += ['--bind', checked(work), '/work']
        elif installing:
            flags += ['--ro-bind', checked(stage / 'media'), '/media',
                      '--bind', checked(stage / 'output'), '/output', '--dir', '/work']
            program = '/media/Setup.exe' if phase == 'exe' else '/usr/local/share/nekoos/windows-qa/MsiHost.exe'
        else:
            source = stage / 'output' if testing else folder / 'versions' / version
            flags += ['--ro-bind', checked(source), '/program']
            if testing:
                flags += ['--ro-bind', checked(stage / 'check'), '/work']
            else:
                flags += ['--bind', checked(folder / 'documents'), '/work']
            if app.endswith('64'):
                program = '/program/Start.exe'
                args = ['--check' if testing else '--open']
            else:
                program = '/program/NekoPad.exe'
                args = ['--verify'] if testing else []
        flags += ['--remount-ro', '/', '--', '/usr/local/bin/neko', 'run', '--profile', 'application',
                  '--runtime', 'wine-11.18-1', '--cwd', '/work', '--status', '/home/check/status.json']
        interactive = phase in ('open', 'game', 'local-app')
        if not interactive:
            flags += ['--timeout', '220']
        flags += ['--', program, *args]
        with boundary.process(flags, pass_fds=fds, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
            limit = time.monotonic() + 245
            while proc.poll() is None:
                boundary.require(not select.select([monitor], [], [], .15)[0], 'Controller stopped')
                boundary.require(window.poll() is None, 'Private window stopped')
                boundary.require(interactive or time.monotonic() < limit, 'Stage timed out')
            rc = proc.returncode
        receipt = home / 'status.json'
        boundary.require(receipt.resolve(strict=True) == receipt and receipt.is_file() and receipt.stat().st_size < 200,
                         'No installer receipt')
        result = json.loads(receipt.read_bytes())
        accepted = (0, 1223, 3010) if installing else (0,)
        boundary.require(type(result.get('win32')) is int and 0 <= result['win32'] <= 0xffffffff
                         and (game or local or result['win32'] in accepted)
                         and result == dict(schema=1, kind='program', win32=result['win32'], shell=rc)
                         and rc == result['win32'] % 256, 'Unexpected Win32 outcome ' + str(result.get('win32')))
    print(result['win32'], flush=True)


if __name__ == '__main__':
    try:
        run(*sys.argv[1:])
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f'Операция в отдельном сеансе не завершена. {exc}')
