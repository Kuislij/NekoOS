"""Run via xvfb-run on a private display. Only send keys to this process's GTK dialog."""
import os
from pathlib import Path
import subprocess
import sys
import time


def run(program, mode, keys, answer):
    env = dict(os.environ, GSETTINGS_BACKEND='memory', GDK_BACKEND='x11', NO_AT_BRIDGE='1')
    with subprocess.Popen([*program, mode, '/home/neko/Письмо 1.TxT'], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, env=env) as proc:
        try:
            for _ in range(80):
                ids = subprocess.run(['xdotool', 'search', '--onlyvisible', '--all', '--pid', str(proc.pid),
                                      '--name', '.'], capture_output=True, timeout=5).stdout.split()
                if len(ids) == 1:
                    break
                time.sleep(.1)
            else:
                raise RuntimeError('No unique document dialog')
            window = ids[0].decode('ascii')
            subprocess.run(['xdotool', 'windowfocus', '--sync', window], timeout=5, check=True)
            time.sleep(.2)
            if subprocess.check_output(['xdotool', 'getwindowfocus', '-f'], timeout=5).decode().strip() != window:
                raise RuntimeError('Unexpected keyboard focus')
            subprocess.run(['xdotool', 'key', '--delay', '90', *keys], timeout=5, check=True)
            raw = proc.communicate(timeout=6)[0]
            if proc.returncode != 0 or raw != answer:
                raise RuntimeError(f'Unexpected answer from {mode} with {keys}')
        finally:
            if proc.poll() is None:
                proc.kill()


if __name__ == '__main__':
    parent = Path('/proc', str(os.getppid()), 'cmdline').read_bytes().split(b'\0')
    if not any(item.endswith(b'/xvfb-run') for item in parent):
        sys.exit('Use xvfb-run -a -s "-screen 0 1024x768x24 -nolisten tcp" before this script')
    for test in (('access', ['Escape'], b''), ('access', ['1', 'space'], b'1 0\n'),
                 ('access', ['5', '2', 'space'], b'2 1\n'), ('access', ['3', 'space'], b'3 0\n'),
                 ('access', ['4', 'space'], b'4 0\n'), ('access', ['2', 'Escape'], b''),
                 ('copy', ['c', 'period', 't', 'x', 't', 'Return'], b'copy c.txt\n'),
                 ('conflict', ['Escape'], b'')):
        run(sys.argv[1:], *test)
    print('NEKO_DOCUMENT_PROMPT_PASSED')
