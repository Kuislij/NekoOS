"""A fresh, authenticated nested X server for each application session."""
import contextlib
import os
from pathlib import Path
import secrets
import select
import subprocess
import time

OPEN = '/usr/local/bin/neko-windows-open'


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


@contextlib.contextmanager
def process(args, **kw):
    with subprocess.Popen(args, **kw) as proc:
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(4)
                except subprocess.TimeoutExpired:
                    proc.kill()


def choose_display():
    # A busy display is never reused. The probe below also requires the
    # server started by this session and its own fresh cookie.
    start = secrets.randbelow(100)
    for offset in range(100):
        number = 200 + (start + offset) % 100
        address = ':' + str(number)
        sock = Path(f'/tmp/.X11-unix/X{number}')
        if (os.environ.get('DISPLAY', '').split('.')[0] != address
                and not os.path.lexists(sock) and not os.path.lexists(f'/tmp/.X{number}-lock')):
            return address, sock
    raise RuntimeError('Нет свободного экрана для отдельного сеанса.')


def reply(proc):
    # Bound the entire read, including the case of a truncated response.
    until = time.monotonic() + 10
    data = bytearray()
    while len(data) < 32:
        require(select.select([proc.stdout], [], [], max(0, until - time.monotonic()))[0],
                'Время ожидания окна истекло.')
        byte = proc.stdout.read(1)
        if byte == b'\n':
            return data.decode('ascii')
        if not byte:
            break
        data.extend(byte)
    raise RuntimeError('Не удалось создать окно программы.')


def probe(env):
    return subprocess.run(['/usr/bin/xprop', '-root', '_NET_ACTIVE_WINDOW'], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, timeout=4)


def canvas(reply, role):
    parts = reply.split(' ')
    count = 3 if role == 'local-app' else 1
    require(role in ('local-app', 'local-setup', 'local-msi') and len(parts) == count
            and all(s.isascii() and s.isdecimal() and len(s) <= 10 for s in parts)
            and 0 < int(parts[0]) < 2**32, 'Неверный номер окна.')
    width, height = (map(int, parts[1:]) if count == 3 else (800, 520))
    require(800 <= width <= 1920 and 520 <= height <= 1200, 'Недопустимый размер экрана.')
    return parts[0], f'{width}x{height}'


@contextlib.contextmanager
def display(folder, role):
    address, sock = choose_display()
    auth = folder / 'authority'
    auth.touch(mode=0o600, exist_ok=False)
    subprocess.run(['/usr/bin/xauth', '-q', '-f', auth, 'source', '-'],
                   input=f'add {address} . {secrets.token_hex(16)}\n'.encode(),
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6)
    require(auth.stat().st_size > 0, 'Нет ключа для отдельного экрана.')
    with process([OPEN, '--present', address, auth, role], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                 stderr=subprocess.DEVNULL, bufsize=0) as window:
        handle, geometry = canvas(reply(window), role)
        args = ['/usr/bin/Xephyr', address, '-nolisten', 'tcp', '-auth', auth, '-noreset', '-no-host-grab',
                '-parent', handle, '-screen', geometry, '-title', 'NekoOS', '-extension', 'MIT-SHM']
        with process(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as server:
            env = dict(os.environ, DISPLAY=address, XAUTHORITY=str(auth))
            until = time.monotonic() + 15
            while server.poll() is None and window.poll() is None and time.monotonic() < until:
                if sock.is_socket() and not sock.is_symlink() and sock.stat().st_uid == os.getuid():
                    if probe(env).returncode == 0:
                        break
                time.sleep(.15)
            else:
                raise RuntimeError('Не удалось запустить отдельный экран.')
            denied = probe(dict(env, XAUTHORITY='/dev/null'))
            require(denied.returncode != 0 and not denied.stdout and server.poll() is None,
                    'Нельзя подтвердить ограничение доступа к экрану.')
            window.stdin.write(b'Y')
            require(reply(window) == 'READY', 'Окно программы ещё не готово.')
            yield address, sock, auth, window, server
            require(window.poll() is None and server.poll() is None, 'Отдельное окно закрылось.')
