"""Independent Xvfb screen, socket and cookie for the WSL graphics experiments only."""
from contextlib import contextmanager
import os
import secrets
import struct
import subprocess as sp
import time

from arch_report import require
import arch_vm as vm

SIZE = (1280, 800)
DISPLAY = ':99'
SOCKET = '/tmp/.X11-unix/X99'


class Display:
    def __init__(self, work):
        self.socket = work / 'sockets' / 'X99'
        self.file = work / 'scanout' / 'Xvfb_screen0'
        self.auth = work / '.Xauthority'
        for path in (self.socket.parent, self.file.parent):
            path.mkdir(mode=0o700)
        # Xvfb requires a sticky socket directory. The private parent is mode 0700.
        self.socket.parent.chmod(0o1777)
        self.auth.touch(mode=0o600, exist_ok=False)
        sp.run(['xauth', '-f', self.auth, '-q'], check=True, timeout=10,
               input=f'add {DISPLAY} . {secrets.token_hex(16)}\n', text=True,
               env=dict(PATH='/usr/bin', HOME=str(work)))
        require(0 < vm.safe_regular(self.auth).st_size < 4096, 'No private X cookie')

    def server(self):
        # The host X/Wayland and audio sockets, home, network and GPU are absent.
        return ['bwrap', '--unshare-all', '--die-with-parent', '--new-session', '--cap-drop', 'ALL',
                '--ro-bind', '/usr', '/usr', '--ro-bind', '/etc/fonts', '/etc/fonts',
                '--symlink', 'usr/bin', '/bin', '--symlink', 'usr/lib', '/lib',
                '--symlink', 'usr/lib64', '/lib64', '--dev', '/dev', '--proc', '/proc',
                '--tmpfs', '/tmp', '--bind', self.socket.parent, '/tmp/.X11-unix',
                '--ro-bind', self.auth, '/run/auth', '--bind', self.file.parent, '/run/scan',
                '--chdir', '/', '--clearenv', '--setenv', 'PATH', '/usr/bin', '--setenv', 'HOME', '/tmp',
                '--', '/usr/bin/Xvfb', DISPLAY, '-fbdir', '/run/scan', '-nocursor', '-noreset',
                '-nolisten', 'tcp', '-screen', '0', '1280x800x24', '-auth', '/run/auth']

    def client(self):
        require(self.socket.is_socket() and not self.socket.is_symlink() and self.socket.stat().st_uid == os.getuid(),
                'Invalid X socket')
        return ['--ro-bind', self.socket, SOCKET, '--ro-bind', self.auth, '/run/auth',
                '--setenv', 'DISPLAY', DISPLAY, '--setenv', 'XAUTHORITY', '/run/auth']

    def screen(self):
        """Read an unscaled RGB snapshot from Xvfb's XWD, not from GL readback."""
        require(vm.safe_regular(self.file).st_size <= 5 * 2**20, 'Xvfb framebuffer size')
        return decode(vm.read_regular(self.file))


def decode(data):
    require(len(data) >= 100, 'Truncated XWD header')
    head = struct.unpack_from('>25I', data)
    width, height = SIZE
    require(100 <= head[0] <= 4096 and head[1:14] == (7, 2, 24, width, height, 0, 0, 32, 0,
                                                       32, 32, width * 4, 4)
            and head[14:18] == (0xff0000, 0xff00, 0xff, 8) and head[19] <= 256, 'Unexpected XWD format')
    offset = head[0] + head[19]*12
    require(len(data) == offset + width*height*4, 'Truncated or oversized XWD screen')
    rgb = bytearray(width*height*3)
    for channel, pos in enumerate((2, 1, 0)):
        rgb[channel::3] = data[offset+pos::4]
    return b'P6\n1280 800\n255\n' + rgb


@contextmanager
def private(work):
    display = Display(work)
    with sp.Popen(display.server(), stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE) as server:
        try:
            for _ in range(100):
                require(server.poll() is None, 'Xvfb failed to open the private display')
                if display.socket.is_socket() and display.file.is_file():
                    break
                time.sleep(.05)
            else:
                raise TimeoutError('No private Xvfb screen')
            yield display
            require(server.poll() is None, 'Private display exited before the scene')
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except sp.TimeoutExpired:
                server.kill()
                server.wait()
