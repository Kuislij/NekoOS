"""Window presentation and explicit, one-way transfers for a single QA profile."""
import contextlib
import os
from pathlib import Path
import re
import secrets
import select
import stat
import subprocess
import sys
import tempfile


TRANSPORT = Path(__file__).with_name('transport')
INNER = ':117'
SOCKET = '/tmp/.X11-unix/X117'
LIMIT = 16 * 1024


def require(value, message):
    if not value:
        raise RuntimeError(message)


def private(folder):
    info = folder.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and info.st_mode & 0o077 == 0
            and folder.resolve(strict=True) == folder, 'Invalid private directory')
    return str(folder)


def auth(root, display):
    require(re.fullmatch(r':(?:0|[1-9][0-9]?)(?:\.0)?', display), 'Local X11 session required')
    inner = root / 'inner'
    inner.touch(mode=0o600, exist_ok=False)
    quiet = dict(check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6)
    subprocess.run(['/usr/bin/xauth', '-q', '-f', inner, 'source', '-'],
                   input=f'add {INNER} . {secrets.token_hex(16)}\n'.encode(), **quiet)
    # This file never appears in the application, the server, or the Xvfb namespace.
    subprocess.run(['/usr/bin/xauth', '-q', 'extract', root / 'outer', display],
                   stdin=subprocess.DEVNULL, **quiet)
    (root / 'outer').chmod(0o600)
    (root / 'sockets').mkdir(mode=0o700)
    (root / 'link').mkdir(mode=0o700)


def file_copy(source):
    """Snapshot one small regular text file approved by the desktop user."""
    require(source.is_absolute() and source.resolve(strict=True) == source and source.suffix == '.txt',
            'Select one ordinary text document')
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC), 'rb') as handle:
        before = os.fstat(handle.fileno())
        require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_uid == os.getuid()
                and 0 < before.st_size <= LIMIT, 'Unsupported document')
        data = handle.read(LIMIT + 1)
        after = os.fstat(handle.fileno())
        require(before.st_mtime_ns == after.st_mtime_ns and before.st_ctime_ns == after.st_ctime_ns
                and len(data) == before.st_size and os.path.samestat(after, source.lstat()), 'Document changed')
        require('\x00' not in data.decode('utf-8'), 'Binary file')
        return data


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


# This helper is run in the same private display context as the recipient,
# never in a process with a connection to the desktop clipboard.
OFFER = """
import gi, sys
gi.require_version('Gtk','3.0')
gi.require_version('Gdk','3.0')
from gi.repository import Gdk, Gtk
text = sys.stdin.buffer.read(16385)
if not 0 < len(text) <= 16384 or b'\\x00' in text:
    raise ValueError('invalid text')
clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
clipboard.set_text(text.decode('utf-8'), -1)
if clipboard.wait_for_text() != text.decode('utf-8'):
    raise RuntimeError('clipboard unavailable')
print('READY',flush=True)
Gtk.main()
"""


def ready(proc, timeout):
    require(select.select([proc.stdout], [], [], timeout)[0] and proc.stdout.readline(32) == b'READY\n'
            and proc.poll() is None, 'The private window transport is not available')


class Presentation:
    def __init__(self, base, scale='1', fallback=False):
        self.base = base
        self.scale = scale
        self.fallback = fallback
        self.clipboard = self.channel = None

    @contextlib.contextmanager
    def open(self):
        require(os.getuid() == os.geteuid() == 1000 and self.scale in ('1', '1.25')
                and (not self.fallback or self.scale == '1'), 'Expected the disposable desktop account')
        with tempfile.TemporaryDirectory(prefix='screen-', dir=private(self.base)) as directory:
            self.root = Path(directory)
            self.inbox = self.root / 'inbox'
            self.inbox.mkdir(mode=0o700)
            for name, value in (('passwd', 'check:x:1000:1000:Test:/home/check:/bin/sh\n'),
                                ('group', 'check:x:1000:\n')):
                with os.fdopen(os.open(self.root / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as stream:
                    stream.write(value)
            if self.fallback:
                # The explicit fallback reuses the known Xephyr boundary.
                # It never maps a failed transport onto the desktop display.
                sys.path.insert(0, str(Path(__file__).resolve().parent))
                import boundary
                with boundary.nested(self.root, size=(1280, 800)) as key:
                    self.display, self.sock, self.key = boundary.DISPLAY, boundary.SOCK, key
                    try:
                        yield self
                    finally:
                        self.revoke()
                return
            auth(self.root, os.environ['DISPLAY'])
            with subprocess.Popen([TRANSPORT, self.root, os.environ['DISPLAY'], self.scale],
                                  env={}, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, bufsize=0) as transport:
                self.channel = transport
                try:
                    ready(transport, 65)
                    self.display, self.sock, self.key = INNER, self.root / 'sockets/X117', self.root / 'inner'
                    yield self
                finally:
                    self.revoke()
                    transport.stdin.close()
                    try:
                        transport.wait(timeout=7)
                    except subprocess.TimeoutExpired:
                        stop(transport)
                        raise
                require(transport.returncode == 0, 'Private window transport stopped')

    def args(self, application=None):
        require(self.fallback or self.channel.poll() is None, 'No private display')
        cmd = ['/usr/bin/bwrap', '--unshare-all', '--unshare-user', '--disable-userns',
               '--assert-userns-disabled', '--new-session', '--die-with-parent', '--cap-drop', 'ALL',
               '--clearenv', '--setenv', 'HOME', '/home/check', '--setenv', 'PATH', '/usr/bin',
               '--setenv', 'LC_ALL', 'C.UTF-8', '--setenv', 'NO_AT_BRIDGE', '1', '--setenv', 'DISPLAY', self.display,
               '--setenv', 'XAUTHORITY', '/qa/authority', '--ro-bind', self.key, '/qa/authority',
               '--ro-bind', '/usr', '/usr', '--symlink', 'usr/bin', '/bin', '--symlink', 'usr/bin', '/sbin',
               '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64',
               '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp', '--tmpfs', '/run',
               '--ro-bind', self.sock, str(self.sock) if self.fallback else SOCKET,
               '--ro-bind', self.root / 'group', '/etc/group', '--ro-bind', self.root / 'passwd', '/etc/passwd']
        for name in ('/etc/ld.so.cache', '/etc/fonts', '/etc/nsswitch.conf'):
            cmd.extend(['--ro-bind', name, name])
        if application is not None:
            # The private document directory and Wine state belong to this
            # application only. Other programs cannot mount the inbox.
            for name in ('/etc/pacman.conf', '/etc/pacman.d/mirrorlist', '/var/lib/pacman/local'):
                cmd.extend(['--ro-bind', name, name])
            cmd += ['--bind', private(application / 'home'), '/home/check',
                    '--bind', private(application / 'work'), '/work', '--ro-bind', private(self.inbox), '/inbox']
        else:
            cmd += ['--tmpfs', '/home/check']
        return [*cmd, '--chdir', '/home/check', '--remount-ro', '/', '--']

    def offer_text(self, text):
        data = text.encode('utf-8')
        require(0 < len(data) <= LIMIT and b'\x00' not in data, 'Unsupported clipboard text')
        self.withdraw_text()
        proc = subprocess.Popen([*self.args(), '/usr/bin/python3', '-IB', '-c', OFFER],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        self.clipboard = proc
        try:
            with proc.stdin:
                require(proc.stdin.write(data) == len(data), 'Incomplete text')
            ready(proc, 10)
        except BaseException:
            self.withdraw_text()
            raise

    def offer_file(self, path, *, expected=None):
        data = file_copy(path)
        require(expected is None or expected == data, 'Selected contents changed after review')
        # No user-supplied path appears in the guest namespace.
        tmp = self.root / 'pending'
        try:
            with os.fdopen(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as output:
                output.write(data)
            os.replace(tmp, self.inbox / 'selected.txt')
        finally:
            tmp.unlink(missing_ok=True)

    def withdraw_text(self):
        if self.clipboard is not None:
            stop(self.clipboard)
            self.clipboard.stdout.close()
            self.clipboard = None

    def revoke(self):
        self.withdraw_text()
        (self.inbox / 'selected.txt').unlink(missing_ok=True)
