"""Observation helper confined to a disposable, offline NekoOS machine."""
import base64
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import threading
import time
import traceback
import zlib

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from arch_video_desktop_guest import Lamp, check, command, digest, elapsed, geometry, lamp_position, listen, wait_for
import arch_harbor_audio as cable

BASE = Path('/home/neko/harbor-qa')
MEDIA = BASE / 'media'
PRIMARY = 'alsa_output.pci-0000_00_1b.0.analog-stereo'
SECONDARY = 'alsa_output.pci-0000_00_1a.0.analog-stereo'
PREFIX = BASE / 'wine'
PROBES = ('wine', 'demux', 'codecs', 'bad')
STEPS = (*PROBES, 'run', 'again', 'switch', 'silent', 'private')
STATES = ('ready', 'playing', 'paused', 'resumed', 'seek', 'game', 'moved')


def isolated():
    check(os.getuid() == 1000 and Path.home() == BASE.parent and BASE.resolve() == BASE
          and MEDIA.resolve() == MEDIA and BASE.stat().st_uid == os.getuid()
          and not BASE.stat().st_mode & 0o077, 'Wrong working directory')
    check(Path('/sys/class/dmi/id/product_name').read_text().strip() == 'NekoWindQA'
          and [p.name for p in Path('/sys/class/net').iterdir()] == ['lo']
          and command('findmnt', '-rn', '-o', 'SOURCE', '/') == '/dev/vda3'
          and command('systemd-detect-virt') in ('kvm', 'qemu'), 'Wrong guest')


def environment():
    env = {k: os.environ[k] for k in ('DISPLAY', 'HOME', 'XAUTHORITY', 'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS')
           if k in os.environ}
    env.update(PATH='/usr/bin', LC_ALL='C.UTF-8', LANG='C.UTF-8', WINEPREFIX=str(PREFIX),
               WINEDEBUG='-all,+loaddll,err+all,warn+mfplat,warn+mfreadwrite,warn+mf,warn+winegstreamer',
               WINEDLLOVERRIDES='mscoree,mshtml,winemenubuilder.exe=', GST_DEBUG='2',
               GST_DEBUG_NO_COLOR='1')
    return env


def audio():
    sinks = json.loads(command('pactl', '-f', 'json', 'list', 'sinks'))
    sources = json.loads(command('pactl', '-f', 'json', 'list', 'sources'))
    names = sorted(entry['name'] for entry in sinks)
    check(names == sorted([PRIMARY, SECONDARY])
          and sorted(e['name'] for e in sources) == [name+'.monitor' for name in names],
          'Need exactly two virtual audio outputs and no input')
    check(all(not s['mute'] and min(v['value'] for v in s['volume'].values()) > 0 for s in sinks),
          'Muted guest output')
    return dict(sinks=names, default=command('pactl', 'get-default-sink'),
                sources=sorted(e['name'] for e in sources))


def settings():
    raw = command('pw-metadata', '-n', 'settings', '0')
    return {key: int(n) for key, n in re.findall(
        r"key:'clock\.(rate|force-quantum|min-quantum|quantum)' value:'([0-9]+)'", raw)}


def components():
    result = {}
    for plugin in ('qtdemux', 'avdec_h264', 'avdec_aac', 'h264parse'):
        status = sp.run(['gst-inspect-1.0', '--exists', plugin], stdin=sp.DEVNULL,
                        stdout=sp.DEVNULL, stderr=sp.DEVNULL, timeout=30)
        check(status.returncode in (0, 1), 'Cannot query GStreamer')
        result[plugin] = status.returncode == 0
    return result


def tracks(movie):
    # Query the container independently after the program exits. Do not feed FFmpeg's output to it.
    result = sp.run(['ffprobe', '-v', 'error', '-protocol_whitelist', 'file', '-show_entries',
                     'stream=codec_name', '-of', 'csv=p=0', movie], stdin=sp.DEVNULL,
                    capture_output=True, timeout=30)
    check(result.returncode in (0, 1), 'Cannot inspect MP4')
    return {'status': result.returncode, 'size': movie.stat().st_size,
            'codecs': sorted(result.stdout.decode('ascii').split())}


def move_output():
    sinks = json.loads(command('pactl', '-f', 'json', 'list', 'sinks'))
    devices = {s['name']: s for s in sinks}
    check(len(sinks) == 2 and set(devices) == {PRIMARY, SECONDARY}
          and devices[PRIMARY]['index'] != devices[SECONDARY]['index'], 'Wrong output pair')

    def identity(item, key):
        # A Pulse index, a PipeWire node ID and a serial are different namespaces.
        value = item.get('properties', {}).get(key)
        check(isinstance(value, str) and re.fullmatch('[1-9][0-9]{0,9}', value)
              and int(value) < 0xffffffff, 'Invalid PipeWire identity')
        return value

    def current(when):
        items = json.loads(command('pactl', '-f', 'json', 'list', 'sink-inputs'))
        check(items, 'No stream ' + when)
        check(len(items) == 1, 'Multiple streams ' + when)
        check(not items[0]['corked'], 'Corked stream ' + when)
        return items[0]

    src = current('before move')
    check(src['sink'] == devices[PRIMARY]['index'], 'Wrong initial output')
    node = identity(src, 'object.id')
    serial = identity(src, 'object.serial')
    target = identity(devices[SECONDARY], 'object.serial')
    # WirePlumber consumes target.object on this stream only. Unlike a
    # Pulse move acknowledgement, pw-metadata syncs before disconnecting.
    # Independently confirm routing and later check both monitor signals.
    command('pw-metadata', '-n', 'default', node, 'target.object', target, 'Spa:Id')

    def moved():
        dest = current('after move')
        check(src['index'] == dest['index'] and identity(dest, 'object.id') == node
              and identity(dest, 'object.serial') == serial, 'Audio stream was replaced')
        return dest['sink'] == devices[SECONDARY]['index']

    wait_for(moved, 'audio route change', 1.5)
    return dict(before=PRIMARY, after=SECONDARY, stream=src['index'])


def initialize():
    check(not PREFIX.exists(), 'Old prefix')
    start = time.monotonic_ns()
    env = environment()
    with (BASE / 'wine-init.log').open('xb') as log:
        for argv in (['wineboot', '--init'], ['wineserver', '-w']):
            sp.run(argv, check=True, stdin=sp.DEVNULL, stdout=log, stderr=sp.STDOUT, cwd=BASE, env=env, timeout=160)
    command('pactl', 'set-default-sink', PRIMARY)
    parts = {p: digest(Path('/usr/lib/wine') / p) for p in ('i386-windows/winegstreamer.dll',
             'x86_64-windows/winegstreamer.dll', 'x86_64-unix/winegstreamer.so',
             'i386-windows/winmm.dll', 'x86_64-windows/winmm.dll')}
    for folder, cpu in (('syswow64', 'i386'), ('system32', 'x86_64')):
        for dll in ('winegstreamer.dll', 'winmm.dll'):
            check(digest(PREFIX / 'drive_c/windows' / folder / dll)
                  == parts[cpu + '-windows/' + dll], 'Stale Wine DLL in prefix')
    return dict(boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip(), parts=parts, cpus=os.cpu_count(),
                init_ms=elapsed(start), audio=audio(), clip=digest(MEDIA / 'Lighthouse.mp4'))


def libraries(text):
    return sorted({name.lower() for name in re.findall(
        r'loaddll:.*?Loaded L".*?\\((?:mfplat|mfreadwrite|mf|winegstreamer|winepulse|winealsa|winmm)\.dll)".*?: builtin',
        text, re.I)})


def clock():
    env = environment()
    result = {}
    for arch in ('x86', 'x64'):
        work = BASE / ('clock-' + arch)
        work.mkdir(mode=0o700)
        exe = work / 'Tide.exe'
        shutil.copyfile(MEDIA / arch / exe.name, exe)
        trials = []
        for trial in range(2):
            with (work / f'wine-{trial}.log').open('x+b') as log:
                proc = sp.run(['wine', exe.name], cwd=work, env=env, stdin=sp.DEVNULL,
                              stdout=sp.PIPE, stderr=log, check=True, timeout=60)
                sp.run(['wineserver', '-w'], cwd=work, env=env, check=True, stdin=sp.DEVNULL,
                       stdout=log, stderr=sp.STDOUT, timeout=60)
                check(0 < len(proc.stdout) <= 64 * 1024 and log.tell() < 8 * 1024**2, 'Clock output size')
                log.seek(0)
                trials.append(dict(program=digest(exe), data=json.loads(proc.stdout),
                                   libraries=libraries(log.read().decode(errors='replace'))))
        result[arch] = trials
    return result


def route(key, step):
    match = re.fullmatch('(x86|x64)-(Harbor|Beacon)', key)
    check(match and step in STEPS, 'Unexpected game')
    return match.groups()


def trial(key, step):
    arch, name = route(key, step)
    case = BASE / key
    case.mkdir(mode=0o700, exist_ok=True)
    label = 'run' if step == 'again' else step
    app = case / label
    out = case / ('logs-' + step)
    out.mkdir()
    exe = name + '.exe'
    if step != 'again':
        app.mkdir()
        shutil.copyfile(MEDIA / arch / exe, app / exe)
        movie = (MEDIA / 'Lighthouse.mp4').read_bytes()
        (app / 'Lighthouse.mp4').write_bytes(movie[:128] if step == 'bad' else movie)
    check(digest(app / exe) == digest(MEDIA / arch / exe)
          and (step == 'bad' or digest(app / 'Lighthouse.mp4') == digest(MEDIA / 'Lighthouse.mp4'))
          and not (app / 'harbor.jsonl').exists(), 'Changed fixture or stale result')
    return app, out, exe


def spawn(argv, out):
    with (out / (argv[0]+'.log')).open('xb') as log:
        sp.Popen([sys.executable, '-IB', __file__, *argv], stdin=sp.DEVNULL,
                 stdout=log, stderr=sp.STDOUT, cwd=BASE, start_new_session=True)


def write(target, obj):
    tmp = target.with_suffix('.tmp')
    with tmp.open('x') as out:
        json.dump(obj, out, ensure_ascii=True, separators=(',', ':'))
    os.replace(tmp, target)


def folders(key, step):
    case = BASE / key
    return case / ('run' if step == 'again' else step), case / ('logs-' + step)


def run(key, step):
    _, name = route(key, step)
    app, logs = folders(key, step)
    env = environment()
    mode = '--probe' if step in PROBES else '--guest'
    private = step in ('silent', 'private')
    argv = (cable.command_line(app, logs, name+'.exe', step == 'private') if private
            else ['wine', name+'.exe', mode])
    start = time.monotonic_ns()
    with (logs / 'wine.log').open('xb') as log:
        proc = sp.Popen(argv, env=env, cwd=app, stdin=sp.DEVNULL, stdout=log, stderr=sp.STDOUT)
        (logs / 'pid').write_text(str(proc.pid))
        try:
            code = proc.wait(timeout=310)
        except sp.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
            raise
        end = elapsed(start)
        if not private:
            sp.run(['wineserver', '-w'], cwd=app, env=env, check=True, timeout=90, stdin=sp.DEVNULL,
                   stdout=log, stderr=sp.STDOUT)
    write(logs / 'done.json', dict(code=code, time_ms=end))


def launch(key, step):
    app, logs, name = trial(key, step)
    files = {path.name: digest(path) for path in app.iterdir()}
    check(set(files) == {name, 'Lighthouse.mp4'} | ({'pier.sav'} if step == 'again' else set()),
          'Unexpected input files')
    spawn(['child', key, step], logs)
    wait_for(lambda: (logs / 'pid').exists(), 'Wine child', 18)
    return files


def finish(key, step):
    _, name = route(key, step)
    app, logs = folders(key, step)
    wait_for(lambda: (logs / 'done.json').exists() or (logs / 'child.log').stat().st_size,
             'Wine shutdown', 160)
    record = json.loads((logs / 'done.json').read_text())
    path = app / 'harbor.jsonl'
    check(0 < path.stat().st_size <= 256 * 1024, 'Invalid source reader log')
    path.rename(logs / 'harbor.jsonl')
    info = logs / 'wine.log'
    check(info.stat().st_size < 8 * 1024**2, 'Oversized Wine log')
    text = info.read_text(errors='replace')
    files = {path.name: digest(path) for path in app.iterdir()}
    flags = sorted(re.findall(r'^HARBOR_([A-Z_]+)$', text, re.M))
    return dict(**record, files=files, log=(logs / 'harbor.jsonl').read_text('ascii'),
                access=flags, libraries=libraries(text), tracks=tracks(app / 'Lighthouse.mp4'))


def active(key, step, state):
    arch, name = route(key, step)
    check(state in STATES, 'Unknown view')
    app, logs = folders(key, step)
    title = f"Neko{name} x{32 if arch == 'x86' else 64} {state}"

    def poll():
        if (logs / 'done.json').exists():
            return dict(early=json.loads((logs / 'done.json').read_text()))
        if command('xdotool', 'getactivewindow', 'getwindowname', optional=True) != title:
            return
        window = command('xdotool', 'getactivewindow')
        pid = int(command('xdotool', 'getwindowpid', window))
        if step in ('private', 'silent'):
            proc = cable.owner(pid, app / (name+'.exe'))
        else:
            proc = Path('/proc') / str(pid)
        check(proc.stat().st_uid == os.getuid(), 'Expected a user-owned process')
        paths = {r.split()[-1] for r in (proc / 'maps').read_text().splitlines() if '/' in r}
        mount = Path('/game') if step in ('private', 'silent') else app
        check(str(mount / (name+'.exe')) in paths, 'Missing game in X11 window owner')
        modules = sorted({Path(f).name for f in paths if re.fullmatch(
            r'((?:Harbor|Beacon)\.exe|(?:winegstreamer|winepulse|winealsa|winmm|mfplat|mfreadwrite|mf)\.(?:dll|so)|'
            r'lib(?:gstisomp4|gstlibav|gstvideoparsersbad|gstfaad|gstopenh264|avcodec|nvcuvid|va)\.so[0-9.]*)',
            Path(f).name, re.I)})
        return dict(title=title, area=geometry(window), modules=modules)
    return wait_for(poll, title, 120)


def listen_output(key, step):
    audio()
    _, logs = folders(key, step)
    lamp = Lamp()
    start = time.monotonic_ns()
    rows, lights, listeners = [[], []], [], []
    change = None
    tones = []
    cursor = 0
    broken = threading.Event()

    def levels(pipe, target):
        try:
            listen(pipe, start, target)
        except Exception:
            broken.set()
            traceback.print_exc()

    try:
        for index, name in enumerate((PRIMARY, SECONDARY)):
            proc = sp.Popen(['parec', '--device='+name+'.monitor', '--raw', '--rate=48000', '--channels=2',
                             '--format=s16le', '--latency-msec=20', '--process-time-msec=10'],
                            stdin=sp.DEVNULL, stdout=sp.PIPE)
            thread = threading.Thread(target=levels, args=(proc.stdout, rows[index]), daemon=True)
            thread.start()
            listeners.append((proc, thread))
        stop = logs / 'stop'
        time.sleep(.45)
        check(all(p.poll() is None for p, _ in listeners), 'Missing virtual output monitor')
        window = command('xdotool', 'getactivewindow')
        area = geometry(window)
        point = lamp_position(area)
        stripe = point[0], point[1] + round(20 * min(area[2]/320, area[3]/180))
        (logs / 'ready').touch(exist_ok=False)
        while elapsed(start) < 75000 and not stop.exists():
            if 40 <= lamp.green(*stripe) <= 165:
                lights.append((elapsed(start), lamp.green(*point)))
            if step == 'switch' and change is None:
                # Count the actual bursts. Do not sleep through the third light.
                for stamp, left, right in rows[0][cursor:]:
                    cursor += 1
                    if max(left, right) > 600 and (not tones or stamp - tones[-1] > 350):
                        tones.append(stamp)
                if len(tones) == 3 and elapsed(start) - tones[2] >= 300:
                    change = dict(at=elapsed(start), **move_output(), completed=elapsed(start))
            time.sleep(.009)
        check(stop.is_file(), 'Timeout recording Harbor')
        check(all(p.poll() is None for p, _ in listeners), 'Virtual output stopped')
    finally:
        lamp.close()
        for proc, thread in listeners:
            proc.terminate()
            proc.wait(timeout=5)
            thread.join(timeout=3)
            proc.stdout.close()
    check(not broken.is_set() and not any(t.is_alive() for _, t in listeners), 'Listener thread failed')
    check(all(rows) and lights, 'Missing audio or video samples')
    # Keep timestamped levels for independent replay. No sample waveform or microphone data.
    write(logs / 'signals.json', dict(area=area, beacon=point, change=change, audio=rows, lights=lights))


def record_output(key, step):
    _, logs = folders(key, step)
    try:
        listen_output(key, step)
    except Exception:
        # spawn() redirects stderr to listen.log. Publish failure only when
        # the traceback has reached the file. A warning alone is not terminal.
        traceback.print_exc()
        sys.stderr.flush()
        (logs / 'listen.failed').touch(exist_ok=False)
        raise SystemExit(1) from None


def failure(logs, fallback):
    # Keep raw stderr inside the disposable VM. Extract a terminal reason
    # from the tail only, even when a playback tool is very noisy.
    path = logs / 'listen.log'
    try:
        with path.open('rb') as raw:
            raw.seek(max(0, os.fstat(raw.fileno()).st_size - 8192))
            lines = raw.read(8192).decode('utf-8', 'replace').splitlines()
    except OSError:
        lines = []
    for line in reversed(lines):
        kind, _, message = line.partition(': ')
        if kind in ('ValueError', 'RuntimeError') and message in cable.MONITOR_FAILURES:
            return {'monitor_failure': message}
    return {'monitor_failure': fallback}


def monitor(key, step, start):
    _, logs = folders(key, step)
    if start:
        spawn(['listen', key, step], logs)
    else:
        (logs / 'stop').touch(exist_ok=False)
    done = logs / ('ready' if start else 'signals.json')
    failed = logs / 'listen.failed'
    try:
        wait_for(lambda: failed.is_file() or done.is_file(), 'recorder', 15 if start else 14)
    except RuntimeError:
        return failure(logs, 'Recorder did not start' if start else 'Recorder did not finish')
    if failed.is_file():
        return failure(logs, 'Recorder failed')
    return {'ready': True} if start else json.loads(done.read_text())


def main():
    isolated()
    task = sys.argv[1]
    if task == 'initialize':
        result = initialize()
    elif task == 'clock':
        result = clock()
    elif task == 'components':
        result = components()
    elif task == 'reserve':
        result = cable.reserve()
    elif task == 'settings':
        result = settings()
    else:
        key, step = sys.argv[2:4]
        route(key, step)
        if task == 'child':
            return run(key, step)
        if task == 'listen':
            return record_output(key, step)
        if task == 'play':
            result = launch(key, step)
        elif task == 'finish':
            result = finish(key, step)
        elif task == 'active':
            result = active(key, step, sys.argv[4])
        elif task in ('record', 'stop'):
            result = monitor(key, step, task == 'record')
        else:
            raise ValueError('Unknown Harbor task')
    raw = json.dumps(result, ensure_ascii=True, separators=(',', ':')).encode()
    print(base64.b64encode(zlib.compress(raw)).decode())


if __name__ == '__main__':
    main()
