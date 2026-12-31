"""Observe the unmodified OpenTTD process in a disposable, offline Xfce session."""
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from exercise import focus_frame, package_view, wait_for, x
from open import BASE, EXE, RUNNER, command, digest, isolated, key, require, select

PLAN = 'Открыть программу'
WORK = BASE / 'stage/work'
ALLOWED = ['input-copy', 'private-data', 'private-window']
DENIED = ['host-home', 'host-displays', 'host-devices', 'host-clipboard', 'network', 'host-admin']


def private():
    sockets = [s for s in Path('/tmp/.X11-unix').glob('X2[0-9][0-9]')
               if s.is_socket() and not s.is_symlink() and s.stat().st_uid == os.getuid()]
    authority = list(BASE.glob('.session-*/authority'))
    if len(authority) == len(sockets) == 1:
        return dict(os.environ, DISPLAY=':' + sockets[0].name[1:], XAUTHORITY=str(authority[0]))


def active():
    return x('getactivewindow', 'getwindowname')


def closed():
    return (not list(BASE.glob('.session-*')) and not (BASE / 'stage').exists()
            and not (BASE / 'pending.json').exists()
            and not list(Path('/tmp/.X11-unix').glob('X2[0-9][0-9]')))


def review(opener=select):
    require(closed() and EXE.resolve(strict=True) == EXE, 'Expected one new selection')
    original = digest(EXE)
    if os.access(EXE, os.X_OK):
        EXE.chmod(0o600)
    require(not os.access(EXE, os.X_OK) and original == digest(EXE), 'Unsafe selection')
    info = json.loads(command(RUNNER, 'local', 'plan', 'launch', '', '--', EXE))
    require(info['unverified'] is True and info['file'] == str(EXE) and info['action'] == 'launch'
            and info['installed'] is False and info['sha256'] == original and info['enough'] is True
            and info['scope'] == 'folder' and info['machine'] == 'x64' and info['format'] == 'pe-gui'
            and info['runtime'] == 'wine-11.18-1' and info['origin'] == 'local'
            and info['permissions'] == ALLOWED and info['denied'] == DENIED, 'Wrong scope or launch plan')
    items = list(EXE.parent.rglob('*'))
    require(len(items) == info['entries'] == len(info['files'])
            and {r['path']: r.get('sha256') for r in info['files']} ==
                {str(p.relative_to(EXE.parent)): digest(p) if p.is_file() else None for p in items}
            and info['bytes'] == sum(p.stat().st_size for p in items if p.is_file()), 'Changed game folder')
    opener(EXE)
    wait_for(lambda: active() == PLAN, 'Missing application approval')
    require(closed(), 'Game started before confirmation')
    return {k: info[k] for k in ('profile', 'sha256', 'tree', 'machine', 'runtime', 'entries', 'bytes',
                                 'saved_bytes', 'save', 'permissions', 'denied')}


def game():
    """Match the actual mapped PE and its command line, never just a window caption."""
    matches = []
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():
            continue
        try:
            arg = (proc / 'cmdline').read_bytes().split(b'\0')[0].lower()
            if arg.endswith(EXE.name.encode()) and any(line.lower().endswith('/' + EXE.name)
                    for line in (proc / 'maps').read_text(errors='replace').splitlines()):
                matches.append(proc)
        except OSError:
            continue
    require(len(matches) <= 1, 'Multiple applications with the same image')
    return matches[0] if matches else None


def inspect(proc, env):
    root, image = proc / 'root', WORK / EXE.name
    require(os.path.samefile(root / 'work' / EXE.name, image) and not os.path.samefile(image, EXE)
            and digest(EXE) == digest(image), 'Different or non-private executable')
    package_view(root)
    require(all(os.readlink(proc / 'ns' / k) != os.readlink('/proc/self/ns/' + k)
                for k in ('net', 'mnt', 'pid', 'ipc', 'user')), 'Shared namespace')
    caps = next(row for row in (proc / 'status').read_text().splitlines() if row.startswith('CapEff:'))
    require(int(caps.split()[1], 16) == 0 and os.listdir(root / 'home') == ['check']
            and os.listdir(root / 'tmp/.X11-unix') == ['X' + env['DISPLAY'][1:]]
            and not any((root / p).exists() for p in ('mnt/center', 'mnt/packages', 'mnt/xaudio', 'run/user', 'home/neko'))
            and not any((root / 'dev' / d).exists() for d in ('vda', 'vdb', 'vdc', 'vdd', 'input', 'dri', 'snd', 'kvm'))
            and {s.split(':')[0].strip() for s in (proc / 'net/dev').read_text().splitlines()[2:]} <= {'lo'},
            'Unexpected privileges, devices, home, sockets or network')
    return {'private': True, 'sha256': digest(image), 'network': False, 'gpu_device': False, 'audio_device': False}


def accept():
    require(active() == PLAN and closed(), 'Confirmation out of sequence')
    key('ctrl+Return')
    wait_for(lambda: active() != PLAN, 'Confirmation did not close')
    return {'confirmed': True}


def running():
    def find():
        env = private()
        if not env:
            return None
        names = x('search', '--onlyvisible', '--name', '.+', 'getwindowname', '%@', env=env, optional=True)
        titles = names.splitlines() if names else []
        require('Fatal Application Failure' not in titles, 'OpenTTD reported a failure')
        if titles == ['OpenTTD 16.0']:
            proc = game()
            if proc:
                return proc, env

    proc, env = wait_for(find, 'Missing process or game window', 85)
    result = inspect(proc, env)
    focus_frame(packaged=True)
    time.sleep(.8)
    require(find() == (proc, env), 'Game did not keep its window')
    return result


if __name__ == '__main__':
    isolated()
    step, = sys.argv[1:]
    print(json.dumps({'review': review, 'accept': accept, 'running': running}[step](),
                     separators=(',', ':'), ensure_ascii=True))
