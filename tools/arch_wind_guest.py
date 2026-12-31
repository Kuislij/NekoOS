"""Wind observer. Only copied to an offline, disposable NekoOS test guest."""
from array import array
import base64
import json
import os
from pathlib import Path
import re
import select
import shutil
import subprocess as sp
import sys
import time

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import windows_wind_pixels as colors
from arch_video_desktop_guest import MONITOR, check, command, digest, geometry, sounds, wait_for

BASE = Path('/home/neko/wind-qa')
MEDIA = BASE / 'media'
PACKAGES = ('wine', 'ntsync-autoload', 'vkd3d', 'vulkan-swrast', 'vulkan-tools', 'vulkan-icd-loader',
            'vulkan-mesa-implicit-layers', 'mesa', 'xcb-util-keysyms', 'pipewire')
DLLS = {'9': ('d3d9',), '11': ('d3d11', 'dxgi'), '12': ('d3d12', 'd3d12core', 'dxgi')}
TITLES = ('window', 'input', 'size', 'full', 'back', 'again')


def millis(start):
    return round((time.monotonic_ns() - start) / 1000000)


def isolated():
    check(os.getuid() == 1000 and Path.home() == BASE.parent and BASE.resolve() == BASE
          and MEDIA.resolve() == MEDIA and BASE.stat().st_uid == os.getuid()
          and not BASE.stat().st_mode & 0o077, 'Wrong working directory')
    check(Path('/sys/class/dmi/id/product_name').read_text().strip() == 'NekoWindQA'
          and [p.name for p in Path('/sys/class/net').iterdir()] == ['lo']
          and command('findmnt', '-rn', '-o', 'SOURCE', '/') == '/dev/vda3'
          and command('systemd-detect-virt') in ('kvm', 'qemu'), 'Wrong guest')


def environment(mode, api=None, out=None):
    env = {k: os.environ[k] for k in ('DISPLAY', 'HOME', 'XAUTHORITY', 'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS')
           if k in os.environ}
    env.update(PATH='/usr/bin', LC_ALL='C.UTF-8', LANG='C.UTF-8', WINEPREFIX=str(BASE / mode),
               WINEDEBUG='-all', WINEDLLOVERRIDES='mscoree,mshtml,winemenubuilder.exe=')
    if api:
        env['WINEDEBUG'] = '-all,+loaddll'
        if mode == 'translated':
            env['WINEDLLOVERRIDES'] += ';' + ','.join(DLLS[api]) + '=n'
            env.update(DXVK_LOG_PATH=str(out), DXVK_LOG_LEVEL='info', VKD3D_DEBUG='info')
            if api == '9':
                env['DXVK_CONFIG'] = 'dxvk.numCompilerThreads = 1'
    return env


def registry(mode):
    p = BASE / mode
    return {f: digest(p / f) for f in ('user.reg', 'system.reg', 'userdef.reg')}


def vulkan(env=None):
    info = sp.run(['vulkaninfo', '--summary'], env=env, stdin=sp.DEVNULL, capture_output=True,
                  text=True, timeout=45)
    if info.returncode:
        return None
    summary = info.stdout
    fields = {}
    check(summary.count('deviceName') == 1, 'Expected one software Vulkan device')
    for line in summary.splitlines():
        key, sep, value = line.strip().partition('=')
        if sep and key.strip() in ('deviceName', 'deviceType', 'apiVersion', 'driverName',
                                   'driverInfo', 'driverVersion', 'vendorID', 'deviceID'):
            fields[key.strip()] = value.strip()
    return fields


def status(mode, api, env=None):
    if mode == 'wine' and api != '12':
        return 'opengl'
    device = vulkan(env)
    if not device:
        return 'no-vulkan'
    if mode == 'translated' and tuple(map(int, device['apiVersion'].split('.')[:2])) < (1, 4):
        return 'old-vulkan'
    return 'software-vulkan' if device['deviceType'] == 'PHYSICAL_DEVICE_TYPE_CPU' else 'vulkan'


def notice(reason):
    import gi
    gi.require_version('Gtk', '3.0')
    from gi.repository import Gtk
    title = 'Vulkan недоступен' if reason == 'no-vulkan' else 'Нужен Vulkan 1.4'
    dialog = Gtk.MessageDialog(message_type=Gtk.MessageType.WARNING, text=title,
                               title='Графика Windows — NekoOS', modal=True)
    dialog.format_secondary_text(
        'Запустить этот вариант Direct3D не удалось. Проверьте драйвер в «Графике NekoOS».\n\n'
        'Ваше сохранение и предыдущий профиль остались на месте.')
    dialog.add_button('Понятно', Gtk.ResponseType.CLOSE)
    dialog.set_default_response(Gtk.ResponseType.CLOSE)
    dialog.set_position(Gtk.WindowPosition.CENTER)
    dialog.run()
    dialog.destroy()
    (BASE / 'acknowledged').touch(exist_ok=False)


def control(key):
    # No settings changed. Hide all ICDs from just the capability check of a new launch.
    mode, arch, api = route(key)
    check(mode == 'translated' and api == '9', 'Wrong negative control')
    prior = BASE / f'wine-{arch}-{api}' / 'app'
    files = [prior / 'wind-flight.dat', prior / 'Wind9.exe']

    def retained():
        return dict(wine=registry('wine'), translated=registry('translated'),
                    save=digest(files[0]), exe=digest(files[1]))
    before = retained()
    empty = BASE / 'absent-icd.json'
    check(not empty.exists(), 'Unexpected ICD configuration')
    blocked = play(key, 1, env=dict(os.environ, VK_DRIVER_FILES=str(empty)))
    check(blocked == {'status': 'no-vulkan', 'launched': False}, 'Expected failed Vulkan initialization')
    return dict(**blocked, before=before, after=retained())


def initialize():
    check(not (BASE / 'wine').exists() and not (BASE / 'translated').exists(), 'Unexpected prior prefix')
    versions = dict(line.split(' ', 1) for line in command('pacman', '-Q', *PACKAGES).splitlines())
    fields = vulkan()
    gl = json.loads(command('/usr/bin/python3', '-IB', '/usr/local/lib/nekoos/graphics/renderer.py'))
    start = time.monotonic_ns()
    env = environment('wine')
    with (BASE / 'wine-init.log').open('xb') as log:
        for cmd in (['wineboot', '--init'], ['wineserver', '-w']):
            sp.run(cmd, check=True, stdin=sp.DEVNULL, stdout=log, stderr=sp.STDOUT, cwd=BASE, env=env, timeout=160)
    elapsed = millis(start)
    start = time.monotonic_ns()
    sp.run(['cp', '-a', '--reflink=auto', BASE / 'wine', BASE / 'translated'], check=True, timeout=100)
    check(registry('wine') == registry('translated'), 'Initial copies differ')
    return dict(versions=versions, vulkan=fields, opengl=gl, init_ms=elapsed, copy_ms=millis(start),
                boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                initial=registry('wine'), audio=sounds())


def route(key):
    match = re.fullmatch(r'(wine|translated)-(x86|x64)-(9|11|12)', key)
    check(match, 'Unknown Wind trial')
    return match.groups()


def make_case(key, n):
    mode, arch, api = route(key)
    folder = BASE / key
    case = folder / 'app'
    exe = f'Wind{api}.exe'
    if n == 1:
        folder.mkdir(mode=0o700)
        case.mkdir()
        shutil.copyfile(MEDIA / arch / exe, case / exe)
        if mode == 'translated':
            for name in DLLS[api]:
                dll = name + '.dll'
                shutil.copyfile(MEDIA / 'translations' / arch / dll, case / dll)
    expected = {exe: digest(MEDIA / arch / exe)}
    if mode == 'translated':
        for name in DLLS[api]:
            dll = name + '.dll'
            expected[dll] = digest(MEDIA / 'translations' / arch / dll)
    check({f.name: digest(f) for f in case.iterdir() if f.suffix.lower() in ('.dll', '.exe')} == expected,
          'Unexpected or modified executable')
    check((case / 'wind-flight.dat').exists() == (n > 1), 'Wrong saved state')
    logs = folder / f'logs-{n}'
    logs.mkdir()
    return folder, case, logs, expected


# Scope changes to the observed Wine child on the disposable graphics bench.
# The ordinary Wind run still sees the unmodified Wine configuration.
def child(key, n, trial='child'):
    mode, _, api = route(key)
    folder = BASE / key
    case = folder / 'app'
    logs = folder / f'logs-{n}'
    env = environment(mode, api, logs)
    if trial != 'child':
        check(mode == 'wine' and api in ('9', '11') and trial in ('child-gl', 'child-linear'), 'Wrong GL probe')
        env['WINEDEBUG'] = '-all,+pid,+loaddll,+d3d'
        if trial == 'child-linear':
            env['MESA_EXTENSION_OVERRIDE'] = '-GL_EXT_texture_sRGB_decode'
    start = time.monotonic_ns()
    with (logs / 'wine.log').open('xb') as log:
        # Do not keep a frame-by-frame D3D trace. Retain the loader and device creation events only.
        sink = None
        if trial != 'child':
            sink = sp.Popen(['/usr/bin/grep', '-aE', ':loaddll:|GL_(RENDERER|VERSION|VENDOR):|'
                             'GPU maximum feature level|Selected feature level|Shader model [0-9]+[.]|'
                             'VK_ERROR_DEVICE_LOST|DxvkSubmissionQueue: Timeout'], stdin=sp.PIPE, stdout=log,
                            stderr=sp.DEVNULL, env={'LC_ALL': 'C'})
        try:
            output = log if sink is None else sink.stdin
            process = sp.Popen(['wine', f'Wind{api}.exe', '--guest'], stdin=sp.DEVNULL, stdout=output,
                               stderr=sp.STDOUT, cwd=case, env=env)
            (logs / 'pid').write_text(str(process.pid))
            code = process.wait(timeout=420)
            end = millis(start)
            sp.run(['wineserver', '-w'], cwd=case, env=env, stdin=sp.DEVNULL, stdout=output, stderr=sp.STDOUT,
                   check=True, timeout=90)
        finally:
            if sink is not None:
                sink.stdin.close()
                try:
                    check(sink.wait(timeout=10) == 0, 'Missing filtered D3D evidence')
                except sp.TimeoutExpired:
                    sink.kill()
                    sink.wait()
                    raise
    if trial != 'child':
        write_result(logs / 'driver.json', dict(driver=gl_driver((logs / 'wine.log').read_text(errors='replace'), api),
                                                override=env.get('MESA_EXTENSION_OVERRIDE')))
    write_result(logs / 'done.json', dict(code=code, time_ms=end, wait_ms=millis(start)-end))


def write_result(target, obj):
    tmp = target.with_suffix('.tmp')
    with tmp.open('x') as out:
        json.dump(obj, out, ensure_ascii=True, separators=(',', ':'))
    os.replace(tmp, target)


def background(key, n, action, logs):
    with (logs / (action + '.log')).open('xb') as log:
        sp.Popen([sys.executable, '-IB', __file__, action, key, str(n)], stdin=sp.DEVNULL,
                 stdout=log, stderr=sp.STDOUT, cwd=BASE, start_new_session=True)


def play(key, n, env=None, *, trial='play'):
    mode, _, api = route(key)
    capability = status(mode, api, env)
    if capability in ('no-vulkan', 'old-vulkan'):
        with (BASE / 'notice.log').open('xb') as log:
            sp.Popen([sys.executable, '-IB', __file__, 'notice', key, str(n), capability], stdin=sp.DEVNULL,
                     stdout=log, stderr=sp.STDOUT, cwd=BASE, start_new_session=True)
        return dict(status=capability, launched=False)
    _, _, logs, expected = make_case(key, n)
    before = registry('wine' if mode == 'translated' else 'translated')
    background(key, n, {'play': 'child', 'play-gl': 'child-gl', 'play-linear': 'child-linear'}[trial], logs)
    wait_for(lambda: (logs / 'pid').exists(), 'Wine child', 10)
    return dict(status=capability, launched=True, files=expected, preserved=before)


def process(pid, case, api):
    # WoW64 can start a different process than the original wine launcher.
    # Require the mapped fixture in the process owning the active X window.
    path = Path('/proc') / str(pid)
    check(path.stat().st_uid == os.getuid(), 'Expected a user-owned process')
    files = {r.split()[-1] for r in (path / 'maps').read_text().splitlines() if '/' in r}
    check(str(case / f'Wind{api}.exe') in files, 'Missing Wind image in the window owner')
    names = {f.rsplit('/', 1)[-1] for f in files}
    modules = sorted(n for n in names if re.fullmatch(
        r'(?:Wind(?:9|11|12)\.exe|(?:d3d9|d3d11|d3d12|d3d12core|dxgi|wined3d|winevulkan|opengl32)\.dll|'
        r'(?:libvkd3d|libvulkan|libgallium|libGLX|libEGL|swrast|winevulkan)[-_.a-zA-Z0-9]+)', n, re.I))
    memory = {k: int(v) for k, v in re.findall(r'^(Rss|Pss|Private_Clean|Private_Dirty):\s+(\d+) kB$',
                                               (path / 'smaps_rollup').read_text(), re.M)}
    return dict(modules=modules, memory_kib=memory)


def active(key, n, stage):
    _, arch, api = route(key)
    check(stage in TITLES, 'Unknown stage')
    logs = BASE / key / f'logs-{n}'
    title = f"NekoWind {api} x{32 if arch == 'x86' else 64} {stage}"

    def poll():
        for path in logs.glob('Wind*_*.log'):
            check(path.stat().st_size <= 8 * 1024**2, 'Unexpected DXVK log size')
            if 'VK_ERROR_DEVICE_LOST' in path.read_text(errors='replace'):
                return dict(early='VK_ERROR_DEVICE_LOST')
        if (logs / 'done.json').exists():
            return dict(early=json.loads((logs / 'done.json').read_text()))
        if command('xdotool', 'getactivewindow', 'getwindowname', optional=True) != title:
            return
        window = command('xdotool', 'getactivewindow')
        pid = int(command('xdotool', 'getwindowpid', window))
        return dict(title=title, area=geometry(window), launcher=pid == int((logs / 'pid').read_text()),
                    **process(pid, BASE / key / 'app', api))
    return wait_for(poll, title, 95)


def signals(samples):
    """Measure two opposite-channel bursts in the guest-only sink buffer. Discard its samples."""
    channels = [samples[channel::2] for channel in (0, 1)]
    check(48000 <= len(channels[0]) <= 48000*45, 'Incomplete output buffer')
    result = []
    for channel, values in enumerate(channels):
        peak = max(map(abs, values))
        threshold = max(100, peak//4)
        indices = [i for i, v in enumerate(values) if abs(v) > threshold]
        check(indices, 'No stereo signal')
        start, end = indices[0], indices[-1]
        check(end > start, 'Invalid output')
        cycles = sum(values[i] <= 0 < values[i+1] for i in range(start, end))
        other = max(map(abs, channels[1-channel][start:end+1]))
        result.append(dict(start=start, end=end, peak=peak, opposite=other, cycles=cycles))
    return dict(monitor=MONITOR, rate=48000, samples=len(channels[0]), channels=result)


def listen(key, n):
    sounds()
    logs = BASE / key / f'logs-{n}'
    args = ['parec', '--device=' + MONITOR, '--raw', '--rate=48000', '--channels=2', '--format=s16le',
            '--latency-msec=20', '--process-time-msec=10']
    data = bytearray()
    stop = logs / 'stop'
    started = time.monotonic_ns()
    proc = sp.Popen(args, stdin=sp.DEVNULL, stdout=sp.PIPE)
    try:
        while millis(started) < 45000 and not stop.exists():
            if select.select([proc.stdout], [], [], .08)[0]:
                buf = os.read(proc.stdout.fileno(), 16384)
                check(buf, 'No data from output monitor')
                data.extend(buf)
                if len(data) >= 48000 and not (logs / 'ready').exists():
                    (logs / 'ready').touch(exist_ok=False)
                check(len(data) <= 48000*4*45, 'Oversized capture')
    finally:
        proc.terminate()
        proc.wait(timeout=3)
        proc.stdout.close()
    check(stop.exists() and len(data) % 4 == 0, 'No end of stereo trial')
    write_result(logs / 'signals.json', signals(array('h', data)))


def monitor(key, n, start):
    check(n == 1, 'Unexpected sound test')
    logs = BASE / key / 'logs-1'
    if start:
        background(key, n, 'listen', logs)
        wait_for(lambda: (logs / 'ready').exists(), 'monitor readiness', 7)
        return {'ready': True}
    (logs / 'stop').touch(exist_ok=False)
    wait_for(lambda: (logs / 'signals.json').exists() or (logs / 'listen.log').stat().st_size,
             'monitor results', 10)
    return json.loads((logs / 'signals.json').read_text())


def decoder(logs):
    # Compare Wine's loader events with the API's own diagnostics.
    modules_seen = set()
    traces = []
    for file in sorted(logs.glob('*.log')):
        check(file.stat().st_size < 8 * 1024**2, 'Unexpected log size')
        for line in file.read_text(errors='replace').splitlines():
            check('VK_ERROR_DEVICE_LOST' not in line and 'DxvkSubmissionQueue: Timeout' not in line,
                  'Lost the Vulkan device')
            match = re.search(r'loaddll:.*?Loaded L".*?\\([a-z0-9]+\.dll)".*?: (builtin|native)$', line, re.I)
            if match and match[1].lower() in ('d3d9.dll', 'd3d11.dll', 'd3d12.dll', 'd3d12core.dll', 'dxgi.dll',
                                               'wined3d.dll', 'winevulkan.dll', 'opengl32.dll'):
                modules_seen.add(match[1].lower() + ':' + match[2])
            if re.search(r'DXVK: v?\d|DXVK: Using \d+ compiler threads?|vkd3d-proton -|Device name:|'
                         r'Found device:.*llvmpipe|Device [0-9]+: llvmpipe|Driver\s*:.*(?:Mesa|llvmpipe)', line, re.I):
                text = line.strip()[:190]
                if text not in traces and len(traces) < 16:
                    traces.append(text)
    return dict(loader=sorted(modules_seen), traces=traces)


def finish(key, n):
    mode, arch, api = route(key)
    folder = BASE / key
    case = folder / 'app'
    logs = folder / f'logs-{n}'
    wait_for(lambda: (logs / 'done.json').exists(), 'Wine shutdown', 98)
    result = json.loads((logs / 'done.json').read_text())
    check(result['code'] == 0, 'Wind failed')
    frames = {}
    for stage in TITLES[:5] if n == 1 else ('again',):
        path = case / f'wind-{n}-{stage}.ppm'
        check(not path.is_symlink() and 0 < path.stat().st_size <= 4*1024**2, 'Bad frame')
        frames[stage] = colors.sample(path.read_bytes())
    protected = registry('wine' if mode == 'translated' else 'translated')
    exe = f'Wind{api}.exe'
    check(digest(case / exe) == digest(MEDIA / arch / exe), 'Changed program')
    if mode == 'translated':
        for name in DLLS[api]:
            f = name + '.dll'
            check(digest(case / f) == digest(MEDIA / 'translations' / arch / f), 'Changed library')
    return dict(**result, frames=frames, preserved=protected, save=digest(case / 'wind-flight.dat'),
                log=(case / f'wind-{n}.jsonl').read_text('ascii'), implementation=decoder(logs))


def gl_driver(raw, api):
    """Use only the Wine PID that loaded the fixture, including under WoW64."""
    check(0 < len(raw) < 8 * 1024**2, 'Unexpected D3D trace size')
    lines = re.findall(r'^([0-9a-f]{4,8}):[0-9a-f]{4,8}:trace:(.*)$', raw, re.M)
    owners = {pid for pid, row in lines if row.startswith('loaddll:') and 'Loaded L"' in row
              and f'\\Wind{api}.exe"' in row and row.endswith(': native')}
    check(len(owners) == 1, 'Expected one Windows process loading the fixture')
    events = '\n'.join(row for pid, row in lines if pid in owners)
    for name in ('wined3d.dll', 'opengl32.dll'):
        check(re.search(r'^loaddll:.*\\' + re.escape(name) + r'".*: builtin$', events, re.M | re.I),
              'Missing GL library in the Windows process')

    def one(pattern, *, optional=False):
        values = set(re.findall('^d3d:[^ ]+ ' + pattern + r'\.$', events, re.M))
        if not values and optional:
            return None
        check(len(values) == 1, 'Missing or conflicting GL property ' + pattern[:22])
        return values.pop()
    return dict(renderer=one(r'GL_RENDERER: "([ -~]{1,160})"'), vendor=one(r'GL_VENDOR: "([ -~]{1,64})"'),
                version=one(r'GL_VERSION: "([ -~]{1,110})"'), maximum=one(r'GPU maximum feature level (0x[0-9a-f]+)'),
                selected=one(r'Selected feature level WINED3D_FEATURE_LEVEL_([0-9_]+)', optional=True))


def diagnostics(key, n, action):
    folder = BASE / key
    case = folder / 'app'
    logs = folder / f'logs-{n}'
    wait_for(lambda: (logs / 'done.json').exists(), 'End of GL trial', 98)
    record = json.loads((logs / 'driver.json').read_text())
    if action == 'driver':
        return record
    mode, arch, api = route(key)
    exe = f'Wind{api}.exe'
    check(n == 1 and mode == 'wine' and digest(case / exe) == digest(MEDIA / arch / exe)
          and not (case / 'wind-flight.dat').exists(), 'The failed probe must not overwrite progress')
    error = (case / 'wind-error.txt').read_text('ascii').strip()
    check(error in ('input timeout', 'D3D11CreateDevice 0x80004005'), 'Unexpected stop')
    frame = case / 'wind-1-window.ppm'
    record.update(error=error, exit=json.loads((logs / 'done.json').read_text()), preserved=registry('translated'),
                  buffer=colors.sample(frame.read_bytes()) if frame.exists() else None)
    # Keep the failing run intact until the temporary disk is discarded.
    target = BASE / (key + '-control')
    check(not os.path.lexists(target), 'Repeated control')
    folder.rename(target)
    return record


def main():
    isolated()
    action = sys.argv[1]
    if action == 'initialize':
        result = initialize()
    else:
        key, n = sys.argv[2], int(sys.argv[3])
        route(key)
        check(n in (1, 2), 'Unknown run')
        if action in ('child', 'child-gl', 'child-linear'):
            return child(key, n, action)
        if action == 'listen':
            return listen(key, n)
        if action == 'notice':
            return notice(sys.argv[4])
        if action == 'control':
            result = control(key)
        elif action in ('play', 'play-gl', 'play-linear'):
            result = play(key, n, trial=action)
        elif action in ('driver', 'interrupted'):
            result = diagnostics(key, n, action)
        elif action == 'active':
            result = active(key, n, sys.argv[4])
        elif action in ('record', 'stop'):
            result = monitor(key, n, action == 'record')
        elif action == 'finish':
            result = finish(key, n)
        else:
            raise ValueError('Unknown action')
    print(base64.b64encode(json.dumps(result, ensure_ascii=True, separators=(',', ':')).encode()).decode())


if __name__ == '__main__':
    main()
