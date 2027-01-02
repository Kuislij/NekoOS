"""Exercise one pinned Windows game under UMU-Proton inside the offline #66 gaming VM."""

from array import array
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import select
import stat
import subprocess as sp
import sys
import tempfile
import time
import zipfile

from arch_steam_guest import (DATA, HOME, Failure, active, call, check, confirm_focus, observe_focus,
                              plan, running, save, wait)

GAME = HOME / 'openttd-16.0-windows-win64'
EXE = GAME / 'openttd.exe'
LAUNCHER = HOME / 'umu/umu-run'
RUNTIME = HOME / '.local/share/umu/steamrt4'
PREFIX = HOME / 'Transport'
FILES = PREFIX / 'drive_c/users/steamuser/Documents/OpenTTD'
SLOTS = ('hillroad', 'seaside', 'returntrip')


def digest(path, size=None):
    info = path.lstat()
    check(stat.S_ISREG(info.st_mode) and path == path.resolve() and 0 < info.st_size <= 507503745
          and (size is None or info.st_size == size), 'file')
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def unpack(root, expected):
    for folder in (GAME, PREFIX, LAUNCHER.parent, RUNTIME.parent, root):
        check(not os.path.lexists(folder), 'profile')
    RUNTIME.mkdir(mode=0o700, parents=True)
    for name, folder, extra in (('launcher', HOME, []), ('proton', HOME, []),
                                ('runtime', RUNTIME, ['--strip-components=1'])):
        call('/usr/bin/tar', '--no-same-owner', '--no-same-permissions', *extra,
             '-xf', HOME.parent / name, '-C', folder, timeout=160)
    (RUNTIME / 'umu').symlink_to('_v2-entry-point')
    with zipfile.ZipFile(HOME.parent / 'game') as archive:
        check(sum(item.file_size for item in archive.infolist()) < 60 * 1024**2, 'archive')
        for item in archive.infolist():
            parts = Path(item.filename).parts
            check(parts and parts[0] == GAME.name and '..' not in parts, 'archive')
            archive.extract(item, HOME)
    for key in ('graphics', 'sound'):
        with zipfile.ZipFile(HOME.parent / key) as archive:
            item, = archive.infolist()
            check(Path(item.filename).name == item.filename and item.filename in expected['bases']
                  and item.file_size == expected['bases'][item.filename]['size'], 'bases')
            with (GAME / 'baseset' / item.filename).open('xb') as stream:
                stream.write(archive.read(item))


def verify(root, expected):
    check(digest(EXE) == expected['program'], 'game')
    for name, item in expected['bases'].items():
        check(digest(GAME / 'baseset' / name, item['size']) == item['sha256'], 'bases')
    check(digest(LAUNCHER) == expected['launcher'], 'launcher')
    for folder, table in ((root, 'runner'), (RUNTIME, 'valve')):
        for name, value in expected[table].items():
            check(digest(folder / name) == value, 'proton' if folder == root else 'valve')
    check((RUNTIME / 'umu').readlink() == Path('_v2-entry-point') and
          '"4183110"' in (root / 'toolmanifest.vdf').read_text(), 'version')


def prepare(root, expected, first):
    # All archive hashes must match before the first extraction or launch.
    for name, item in expected['inputs'].items():
        check(digest(HOME.parent / name, item['size']) == item['sha256'], 'archive')
    if first:
        unpack(root, expected)
    verify(root, expected)
    call(RUNTIME / 'pressure-vessel/bin/pv-verify', '--quiet', '--minimized-runtime',
         RUNTIME / ('steamrt4_platform_' + expected['version']) / 'files', timeout=110)


def saves(count):
    result = {}
    if count:
        check(FILES.resolve(strict=True) == FILES and (FILES / 'save').resolve(strict=True) == FILES / 'save',
              'save')
    for name in SLOTS[:count]:
        path = FILES / 'save' / (name + '.sav')
        size = path.lstat().st_size
        check(1024 < size < 16 * 1024**2, 'save')
        result[name] = dict(size=size, sha256=digest(path, size))
    check({f.stem for f in (FILES / 'save').glob('*.sav')} == set(result), 'save')
    return result


def identity(root, translated):
    pid = call('xdotool', 'getactivewindow', 'getwindowpid')
    check(pid.isdecimal() and len(pid) <= 8, 'focus')
    proc = Path('/proc') / pid
    lib = root / 'files/lib/wine'
    check(proc.stat().st_uid == 1000 and os.readlink(proc / 'exe') == str(lib / 'x86_64-unix/wine64-preloader'),
          'task')
    release = (proc / 'root/etc/os-release').read_text().splitlines()
    check(os.readlink(proc / 'ns/mnt') != os.readlink('/proc/self/ns/mnt')
          and 'ID=steamrt' in release and 'VERSION_ID="4"' in release, 'namespace')
    # A launcher, the desktop renderer and the foreground game may all use different drivers.
    paths = {Path(row.split()[-1]) for row in (proc / 'maps').read_text().splitlines() if '/' in row}
    check(EXE in paths and lib / 'x86_64-windows/xaudio2_8.dll' in paths
          and lib / 'x86_64-windows/winepulse.drv' in paths, 'task')
    libs = sorted(p.name for p in paths if p.name.startswith(('libgallium-', 'libGLX_mesa.', 'libvulkan_lvp.')))
    nodes = sorted({name for link in (proc / 'fd').iterdir()
                    if (name := os.path.realpath(link)).startswith('/dev/dri/')})
    folder = lib / 'x86_64-windows' if translated else PREFIX / 'drive_c/windows/system32'
    hashes = {}
    for name in ('d3d11.dll', 'dxgi.dll'):
        check({p for p in paths if p.name == name} == {folder / name}, 'driver')
        hashes[name] = digest(folder / name)
    check((lib / 'x86_64-windows/winevulkan.dll' in paths) != translated, 'driver')
    return pid, dict(dll=hashes, libraries=libs, nodes=nodes, steamrt=4, isolated_mount=True, win64=True)


def audio_stream(pid):
    items = json.loads(call('pactl', '-f', 'json', 'list', 'sink-inputs'))
    available = [item for item in items if str(item['properties'].get('application.process.id')) == pid
                 and item['properties'].get('application.process.binary') == 'wine64-preloader']
    if not available:
        return None
    check(len(available) == len(items) == 1, 'audio')
    stream, = available
    check(not stream['mute'] and not stream['corked'] and type(stream['index']) is int
          and stream['sample_specification'] == 'float32le 2ch 48000Hz', 'audio')
    return stream


def stop_audio(reader):
    # A full stdout pipe can prevent parec from flushing and handling SIGTERM.
    # Discard the tail. It must not count towards the in-game samples.
    if reader.poll() is None:
        reader.terminate()
    try:
        reader.communicate(timeout=5)
    except sp.TimeoutExpired:
        reader.kill()
        reader.wait(timeout=5)
        raise Failure('audio-close') from None


def play(game, pid):
    stream = wait(lambda: audio_stream(pid), 10, 'audio')
    # Capture only the identified stream on a disposable VM's *output*. Never select a microphone.
    args = ['parec', '--device=@DEFAULT_MONITOR@', '--monitor-stream=' + str(stream['index']),
            '--raw', '--rate=48000', '--channels=2', '--format=s16le', '--latency-msec=100']
    peaks, active_frames = [0, 0], [0, 0]
    samples, switch, remaining = 0, 0, b''
    end = time.monotonic() + 230
    with sp.Popen(args, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL) as reader:
        try:
            next_poll = 0
            while game.poll() is None:
                now = time.monotonic()
                check(now < end, 'close')
                if now >= next_poll:
                    title = active()
                    if switch == 0 and title == 'frost - Thunar':
                        switch = 1
                    elif switch == 1 and title == 'OpenTTD 16.0':
                        switch = 2
                    next_poll = now + .15
                if select.select([reader.stdout], [], [], .08)[0]:
                    raw = os.read(reader.stdout.fileno(), 32768)
                    if not raw:
                        break
                    data = remaining + raw
                    aligned = len(data) // 4 * 4
                    remaining = data[aligned:]
                    values = array('h', data[:aligned])
                    samples += aligned // 4
                    for i in range(2):
                        if values:
                            channel = values[i::2]
                            if any(channel):
                                peaks[i] = max(peaks[i], max(channel), -min(channel))
                                active_frames[i] += sum(abs(n) >= 100 for n in channel)
        finally:
            stop_audio(reader)
    check(game.wait(timeout=25) == 0 and not running('openttd.exe'), 'close')
    check(min(peaks) >= 100 and min(active_frames) >= 50, 'audio')
    check(switch == 2, 'focus')
    return dict(peak=peaks, audible=active_frames, samples=samples, rate=48000, channels=2,
                source='game-output', music=False)


def driver(raw):
    """Only keep bounded properties reported by the Wine process that loaded this game."""
    check(0 < len(raw) < 1024**2, 'driver')
    lines = re.findall(r'^([0-9a-f]{4,8}):[0-9a-f]{4,8}:trace:(.*)$', raw, re.M)
    owners = {pid for pid, row in lines if row.startswith('loaddll:') and 'Loaded L"' in row
              and '\\openttd.exe"' in row and row.endswith(': native')}
    check(len(owners) == 1, 'driver')
    results = {}
    for prop in ('RENDERER', 'VERSION'):
        values = {found[1] for pid, row in lines if pid in owners
                  and (found := re.fullmatch('d3d:[^ ]+ GL_' + prop + r': "([ -~]{1,140})"\.', row))}
        check(len(values) == 1, 'driver')
        results[prop.lower()] = values.pop()
    return results


def observe_game(pid):
    # UMU runs outside Steam. A real foreground window does not satisfy a SteamAppId check.
    confirm_focus(pid)
    check(observe_focus('620') == (1, dict(status='unavailable', reason='appid')), 'gpu-mismatch')
    code, sample = observe_focus()
    confirm_focus(pid)
    check(code == 0 and sample['scope'] == 'window' and sample['request'] == 'unset', 'gpu-probe')
    check(sample['local'] is False and sample['activity'] == dict(source='none'), 'gpu-guest')
    check(sample['presentations'] or sample['updates'], 'gpu-motion')
    return dict(sample=sample, xres_owner=True, steam_request='refused')


def run_game(root, phase):
    variant = phase == 'opengl'
    env = dict(os.environ, PROTONPATH=str(root), UMU_RUNTIME_UPDATE='0', GAMEID='umu-0',
               WINEPREFIX=str(PREFIX), PROTONFIXES_DISABLE='1', WINEDEBUG='-all')
    check('PROTON_USE_WINED3D' not in env and 'PROTON_USE_WINED3D11' not in env, 'driver')
    command = ['/usr/bin/python3', '-IB', LAUNCHER, EXE, '-m', 'null']
    if phase == 'default':
        command += ['-r', '960x600']
    with ExitStack() as stack:
        output = sp.DEVNULL
        if variant:
            # One process only. Do not retain the full Wine trace, command lines or paths.
            env.update(PROTON_USE_WINED3D='1', WINEDEBUG='-all,+pid,+d3d,+loaddll')
            trace = stack.enter_context(tempfile.TemporaryFile())
            filters = r'GL_(RENDERER|VERSION):|:loaddll:.*openttd\.exe'
            pipe = stack.enter_context(sp.Popen(['/usr/bin/grep', '-aE', filters], stdin=sp.PIPE, stdout=trace,
                                                env={'LC_ALL': 'C'}))
            output = pipe.stdin
        started = time.monotonic_ns()
        with sp.Popen(command, cwd=GAME, stdin=sp.DEVNULL, stdout=output, stderr=sp.STDOUT, env=env) as game:
            try:
                if variant:
                    pipe.stdin.close()
                wait(lambda: active() == 'OpenTTD 16.0' or game.poll() is not None, 130, 'launch', .12)
                elapsed = (time.monotonic_ns() - started) // 1_000_000
                check(game.poll() is None, 'launch')
                # X11 announces the window before Proton finishes device and audio setup.
                time.sleep(1.6)
                check(active() == 'OpenTTD 16.0' and game.poll() is None, 'focus')
                pid, source = identity(root, variant)
                save('observer')
                observer = observe_game(pid)
                check((pid, source) == identity(root, variant), 'gpu-owner')
                save('playing')
                audio = play(game, pid)
            finally:
                if game.poll() is None:
                    game.terminate()
                    try:
                        game.wait(timeout=5)
                    except sp.TimeoutExpired:
                        game.kill()
        if variant:
            check(pipe.wait(timeout=10) == 0, 'driver')
            trace.seek(0)
            source['gl'] = driver(trace.read(1024**2).decode('utf-8', 'replace'))
    return dict(process=source, window_ms=elapsed, code=0, audio=audio, switched=True, observer=observer)


def exercise(phase):
    phases = ('default', 'opengl', 'rollback')
    check(phase in phases and os.getuid() == os.geteuid() == 1000 and not os.path.lexists(DATA)
          and Path('/usr/share/nekoos/steam-profile').is_file() and os.listdir('/sys/class/net') == ['lo']
          and not running('steam') and not running('steamwebhelper'), 'identity')
    check(call('xdotool', 'getdisplaygeometry') == '1280 800', 'geometry')
    with zipfile.ZipFile('/home/qa.py') as bundle:
        expected = json.loads(bundle.read('expected.json'))
    index = phases.index(phase)
    state = plan()
    check(state['cpu'] and state['writable'] and state['launcher'] and not state['client'], 'client')
    boot = hashlib.sha256(Path('/proc/sys/kernel/random/boot_id').read_bytes()).hexdigest()
    save('install', phase=phase, libraries=state['libraries'], boot=boot)
    root = HOME / (expected['name'] + '-x86_64')
    prepare(root, expected, index == 0)
    previous = saves(index)
    save('verified', before=previous)
    game = run_game(root, phase)
    current = saves(index + 1)
    check(all(current[k] == item for k, item in previous.items()), 'changed')
    verify(root, expected)
    check(not os.path.lexists(DATA) and not running('steam') and not running('steamwebhelper')
          and os.listdir('/sys/class/net') == ['lo'], 'client')
    save('done', game=game, files=current)


def main():
    os.umask(0o077)
    try:
        exercise(sys.argv[1])
    except Failure as err:
        save('failed', error=str(err))
    except Exception:
        spot = sys.exc_info()[2]
        while spot.tb_next and spot.tb_next.tb_frame.f_code.co_filename == __file__:
            spot = spot.tb_next
        save('failed', error='unexpected', line=spot.tb_lineno)
    finally:
        call('sync', timeout=45)
        call('xfce4-session-logout', '--halt', optional=True)


if __name__ == '__main__' and Path(sys.argv[0]) == Path('/home/qa.py') and Path.home() == HOME:
    main()
