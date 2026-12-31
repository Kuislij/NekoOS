"""Observe an original game with an output-only channel on an offline NekoGameQA machine."""
import array
from contextlib import contextmanager, ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import operate
import play
import playback
from play import BASE, EXE, WORK, RUNNER, closed, command, digest, isolated, key, require, wait_for

sys.path.insert(0, '/usr/local/share/nekoos/windows')
import boundary
import session

EXE_HASH = '90c82ddd0136088cd705c95cbe3e249dd9455a5a2fc142693286e23b118e0af7'
TREE = '8a55fd9591c3ed59497f94b466454d9f94ad60fd02b92a7a81105ec693e7471d'
LIMIT = 48 * 1024**2
PROBE = r"""
import ctypes as c
import errno
from pathlib import Path
import sys
# No input device or sound server exists inside this sandbox. Never read a sample.
if any(Path(p).exists() for p in ('/dev/snd', '/run/user', '/run/pipewire-0', '/home/neko')):
    sys.exit(22)
alsa = c.CDLL("libasound.so.2")
handle = c.c_void_p()
opened = alsa.snd_pcm_open(c.byref(handle), b"default", 1, 1)
if opened != -errno.EINVAL or handle.value:
    sys.exit(23)
"""


def no_input(flags, fds):
    pos = flags.index('--remount-ro') + 3
    # Keep the no-new-privileges wrapper and replace only the program under test.
    require(flags[pos:pos+3] == ['/usr/bin/setpriv', '--no-new-privs', session.WORKER], 'Wrong guest worker')
    subprocess.run(flags[:pos+2] + ['/usr/bin/python3', '-IB', '-c', PROBE], pass_fds=fds,
                   stdin=subprocess.DEVNULL, capture_output=True, timeout=8, check=True)
    for fd in fds:
        os.lseek(fd, 0, os.SEEK_SET)


@contextmanager
def meter(private, reader):
    # This file only sees the application's output, never the desktop mix. It lives in
    # the disposable VM, outside the sandbox. Retain 10 ms peak levels, not the PCM.
    path = private / 'tap.raw'
    args = ['/usr/bin/prlimit', f'--fsize={LIMIT}', '--', '/usr/bin/tee', str(path)]
    with boundary.process(args, stdin=reader, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
        yield child.stdout
        require(child.wait(timeout=2) == 0, 'Audio meter did not finish')


def peaks(path):
    intervals = []
    sha = hashlib.sha256()
    with path.open('rb') as stream:
        i = 0
        while raw := stream.read(1920):
            require(len(raw) % 4 == 0 and stream.tell() < LIMIT, 'Outside the QA audio budget')
            sha.update(raw)
            samples = array.array('h', raw)
            left, right = (max(map(abs, samples[n::2])) for n in (0, 1))
            if left or right:
                intervals.append([i*10, left, right])
            i += 1
        return dict(frames=stream.tell()//4, sha256=sha.hexdigest(), peaks=intervals)


def streams():
    return command('pactl', 'list', 'short', 'sink-inputs').splitlines()


def inspect_stream(private, player):
    proc = play.game()
    require(proc and player.poll() is None, 'Program exited')
    root = proc / 'root'
    pcm = root / 'run/output'
    props = pcm.stat()
    require(stat.S_ISFIFO(props.st_mode) and stat.S_IMODE(props.st_mode) == 0o200
            and os.path.samefile(pcm, private / 'playback') and not (root / 'dev/snd').exists()
            and not (root / 'run/user').exists() and (root / 'etc/asound.conf').read_bytes() == playback.ALSA,
            'Invalid playback channel')
    libs = (proc / 'maps').read_text()
    require('winealsa.so' in libs and 'xaudio2_8.dll' in libs, 'Unexpected game sound driver')
    audio, = streams()
    require(audio.endswith('\tPipeWire\ts16le 2ch 48000Hz'), 'Wrong PCM stream')
    details, = json.loads(command('pactl', '-f', 'json', 'list', 'sink-inputs'))
    require(str(details['properties']['application.process.id']) == str(player.pid)
            and details['properties']['application.name'] == 'NekoSoundQA'
            and not details['mute'] and not details['corked'], 'Unexpected playback owner or state')
    volume = [int(x) for x in re.findall(r'(\d+)%', command('pactl', 'get-sink-volume', '@DEFAULT_SINK@'))]
    return dict(pcm=True, direct_device=False, input=False, server=False, rate=48000, channels=2,
                bits=16, active=True, volume=volume, winealsa=True, xaudio=True)


def fixture():
    BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
    session.checked(BASE)
    plan = json.loads(command(RUNNER, 'local', 'plan', 'launch', '', '--', EXE))
    require(plan['sha256'] == digest(EXE) == EXE_HASH and plan['tree'] == TREE and not plan['saved_bytes']
            and plan['bytes'] == 53380031 and plan['entries'] == 154 and not plan['installed']
            and plan['unverified'] is True and plan['enough'] is True and plan['file'] == str(EXE),
            'Only the reviewed clean game directory is permitted')
    WORK.parent.mkdir(mode=0o700)
    shutil.copytree(EXE.parent, WORK, symlinks=True)
    WORK.chmod(0o700)
    entries = {}
    for path in WORK.rglob('*'):
        require(not path.is_symlink() and (path.is_dir() or path.is_file()), 'Unexpected file in test copy')
        entries[str(path.relative_to(WORK))] = digest(path) if path.is_file() else None
    require(len(entries) == len(plan['files']) == 154
            and entries == {row['path']: row.get('sha256') for row in plan['files']}, 'Game copy changed')


def test():
    require(closed() and not streams() and os.statvfs(__file__).f_flag & os.ST_RDONLY,
            'Expected clean offline desktop and read-only QA media')
    fixture()
    result = {}
    with ExitStack() as stack:
        private = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='.session-', dir=BASE)))
        home = private / 'home'
        home.mkdir(mode=0o700)
        session.open_documents(WORK, home, stack)
        display = stack.enter_context(boundary.display(private, 'local-app'))
        address, sock, auth, window, server = display
        base, fds = session.command(WORK, home, 'local-app', EXE.name, address, sock, auth, stack)
        with playback.playback(base, private, boundary.process, meter=lambda fd: meter(private, fd)) as pair:
            flags, player = pair
            no_input(flags, fds)
            with boundary.process(flags, pass_fds=fds, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
                result['running'] = play.running()
                time.sleep(2)
                result['first'] = inspect_stream(private, player)
                result['scenario'] = operate.start()
                result['second'] = inspect_stream(private, player)
                result['drive'] = operate.drive()
                require(window.poll() is None and server.poll() is None, 'Private display exited')
                key('ctrl+q')
                time.sleep(.6)
                operate.point(710, 434)
                result['exit'] = session.receipt(home / 'status.json', proc.wait(timeout=45))
        result['pcm'] = peaks(private/'tap.raw')
    wait_for(lambda: not streams(), 'Playback retained after exit')
    result['released'] = True
    return result


if __name__ == '__main__':
    isolated()
    require(sys.argv[1:] == ['--playback'], 'Must explicitly enable QA playback')
    print(json.dumps(test(), separators=(',', ':')))
