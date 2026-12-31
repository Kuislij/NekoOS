"""Supervise a single approved folder without sharing the user's desktop."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import select
import stat
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import boundary
from boundary import require

ROOT = Path('/usr/local/share/nekoos/windows')
MARKER = ROOT / 'local-enabled'
WORKER = '/usr/local/lib/nekoos/windows/neko'
RUNTIME = 'wine-11.18-1'
DATABASE = '/var/lib/pacman/local'
RECORDS = ('ALPM_DB_VERSION', RUNTIME, 'ntsync-autoload-1-1')
MSI = '/usr/lib/wine/x86_64-windows/msiexec.exe'
BASE = Path('.local/share/nekoos/windows')


def checked(folder):
    require(folder.resolve(strict=True) == folder and folder.is_dir() and folder.stat().st_uid == os.getuid()
            and not folder.stat().st_mode & 0o022, 'Проверьте владельца и права папки.')
    return str(folder)


def validate(phase, app, version):
    suffix = '.msi' if phase == 'local-msi' else '.exe'
    require(phase in ('local-app', 'local-setup', 'local-msi') and version == '1'
            and Path(app).name == app and app.lower().endswith(suffix) and len(app) > len(suffix)
            and '\\' not in app and ':' not in app and not any(ord(ch) < 32 for ch in app),
            'Недопустимый файл или действие.')


def identity_files(uid, gid):
    return {'passwd': f'check:x:{uid}:{gid}:Windows:/home/check:/bin/sh\n'.encode('ascii'),
            'group': f'check:x:{gid}:\n'.encode('ascii'),
            'pacman.conf': b'[options]\nArchitecture = auto\n'}


def command(work, home, phase, app, address, sock, auth, stack):
    flags = ['/usr/bin/bwrap', '--unshare-all', '--unshare-user', '--disable-userns',
             '--assert-userns-disabled', '--new-session', '--die-with-parent', '--cap-drop', 'ALL',
             '--clearenv', '--setenv', 'HOME', '/home/check', '--setenv', 'PATH', '/usr/bin',
             '--setenv', 'LC_ALL', 'C.UTF-8', '--setenv', 'DISPLAY', address,
             '--setenv', 'XAUTHORITY', '/run/authority', '--ro-bind', '/usr', '/usr',
             '--symlink', 'usr/bin', '/bin', '--symlink', 'usr/bin', '/sbin',
             '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64',
             '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp', '--tmpfs', '/run',
             '--ro-bind', str(auth), '/run/authority', '--ro-bind', str(MARKER), '/run/neko-windows-session',
             '--ro-bind', str(sock), str(sock), '--bind', checked(home), '/home/check', '--chdir', '/home/check']
    # The worker queries the actual installed Wine and ntsync versions.
    # Do not expose configured mirrors or unrelated pacman records to the
    # Windows application. Missing pinned records must stop the launch.
    for name in (*[f'{DATABASE}/{entry}' for entry in RECORDS],
                 '/etc/ld.so.cache', '/etc/fonts', '/etc/nsswitch.conf'):
        flags.extend(['--ro-bind', name, name])
    fds = []
    for name, data in identity_files(os.getuid(), os.getgid()).items():
        file = stack.enter_context(tempfile.TemporaryFile(dir=home.parent))
        file.write(data)
        file.seek(0)
        fds.append(file.fileno())
        flags += ['--ro-bind-data', str(file.fileno()), '/etc/' + name]
    program = '/work/' + app
    args = []
    if phase == 'local-app':
        # This private X11 display has no GPU device. Use Wine's GLX path for
        # resizable Direct3D surfaces only in this ephemeral prefix.
        flags += ['--setenv', 'NEKO_PRIVATE_GLX', '1', '--bind', checked(work), '/work']
    else:
        flags += ['--ro-bind', checked(work), '/work', '--bind', checked(work / 'Install'), '/work/Install']
        if phase == 'local-msi':
            host = Path(MSI).lstat()
            require(stat.S_ISREG(host.st_mode) and host.st_uid == 0 and not host.st_mode & 0o022,
                    'Системная программа установки MSI недоступна.')
            program = MSI
            args = ['/i', 'Z:\\work\\' + app, '/qn', '/norestart',
                    r'INSTALLDIR=Z:\work\Install', r'TARGETDIR=Z:\work\Install']
    flags += ['--remount-ro', '/', '--', '/usr/bin/setpriv', '--no-new-privs', WORKER,
              'run', '--profile', 'application', '--runtime', RUNTIME, '--cwd', '/work',
              '--status', '/home/check/status.json']
    if phase != 'local-app':
        flags += ['--timeout', '220']
    return [*flags, '--', program, *args], fds


def receipt(file, rc):
    require(file.resolve(strict=True) == file, 'Неверный путь к результату.')
    with os.fdopen(os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        meta = os.fstat(stream.fileno())
        require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and meta.st_uid == os.getuid()
                and meta.st_size < 200, 'Не удалось прочитать результат программы.')
        value = json.loads(stream.read(200))
    code = value.get('win32') if isinstance(value, dict) else None
    require(type(code) is int and 0 <= code <= 0xffffffff and rc == code % 256
            and json.dumps(value, sort_keys=True) == json.dumps(
                dict(schema=1, kind='program', win32=code, shell=rc), sort_keys=True),
            'Нет согласованного результата программы.')
    return code


# Only a checked copy under stage/work ever enters or leaves this session.
# Keep the marker outside both the application directory and its Documents.
DOCUMENTS = '.neko-private-v1'
FORMAT = b'NekoOS private Documents 1\n'


def open_documents(work, home, stack):
    checked(home)
    checked(work)
    target = home / 'Documents'
    saved = work / DOCUMENTS
    if os.path.lexists(saved):
        checked(saved)
        checked(saved / 'Documents')
        require({f.name for f in saved.iterdir()} == {'format', 'Documents'},
                'Неизвестный формат личных данных программы.')
        marker = saved / 'format'
        with os.fdopen(os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            meta = os.fstat(stream.fileno())
            require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and meta.st_uid == os.getuid()
                    and stream.read(len(FORMAT) + 1) == FORMAT, 'Неизвестная версия данных программы.')
        saved.rename(home.parent / 'previous')
        (home.parent / 'previous/Documents').rename(target)
    else:
        target.mkdir(mode=0o700)
    descriptor = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    stack.callback(os.close, descriptor)
    return descriptor


def collect_documents(work, home, descriptor):
    # The worker has exited. The Rust publisher will validate every new file,
    # combined size, tree depth and original input again before committing.
    checked(work)
    checked(home)
    source = home / 'Documents'
    require(os.path.samestat(os.fstat(descriptor), source.lstat()),
            'Подменена папка документов программы.')
    checked(source)
    with os.scandir(work) as files:
        require(not any(f.name.casefold() == DOCUMENTS for f in files),
                'Папка документов конфликтует с данными программы.')
    with os.scandir(descriptor) as entries:
        if next(entries, None) is None:
            return
    saved = work / DOCUMENTS
    saved.mkdir(mode=0o700)
    with (saved / 'format').open('xb') as f:
        f.write(FORMAT)
    source.rename(saved / 'Documents')


def run(phase, app, version, supervisor, guard):
    require(os.getuid() == os.geteuid() != 0 and os.getgid() == os.getegid(), 'Нужен обычный профиль.')
    validate(phase, app, version)
    folder = Path.home() / BASE
    checked(folder)
    parent = int(supervisor)
    guard = int(guard)
    require(guard > 2 and os.path.samefile(guard, folder / 'lock') and os.getppid() == parent,
            'Сеанс прерван или уже завершён.')
    os.set_inheritable(guard, False)
    with contextlib.ExitStack() as stack:
        marker = stack.enter_context(MARKER.open('rb'))
        fcntl.flock(marker, fcntl.LOCK_SH | fcntl.LOCK_NB)
        meta = os.fstat(marker.fileno())
        require(MARKER.resolve(strict=True) == MARKER and stat.S_ISREG(meta.st_mode) and not meta.st_mode & 0o022
                and meta.st_uid == 0 and meta.st_nlink == 1 and os.path.samefile(marker.fileno(), MARKER)
                and marker.read(64) == b'NekoOS Windows desktop 1\n', 'Компонент выключен или повреждён.')
        monitor = os.pidfd_open(parent)
        stack.callback(os.close, monitor)
        require(os.getppid() == parent, 'Открытие программы прервано.')
        private = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='.session-', dir=folder)))
        home = private / 'home'
        home.mkdir(mode=0o700)
        work = folder / 'stage/work'
        documents = open_documents(work, home, stack) if phase == 'local-app' else None
        display = stack.enter_context(boundary.display(private, phase))
        address, sock, auth, window, server = display
        flags, fds = command(work, home, phase, app, address, sock, auth, stack)
        with boundary.process(flags, pass_fds=fds, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
            limit = time.monotonic() + 245
            while proc.poll() is None:
                require(not select.select([monitor], [], [], .15)[0], 'Сеанс прерван.')
                require(window.poll() is None and server.poll() is None, 'Отдельное окно закрыто.')
                require(phase == 'local-app' or time.monotonic() < limit, 'Время установки истекло.')
            rc = proc.returncode
        code = receipt(home / 'status.json', rc)
        if code == 0 and documents is not None:
            collect_documents(work, home, documents)
    print(code, flush=True)


if __name__ == '__main__':
    try:
        run(*sys.argv[1:])
    except (OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError) as err:
        sys.exit(f'Операция в отдельном сеансе не завершена. {err}')
