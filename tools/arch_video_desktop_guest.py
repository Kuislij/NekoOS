"""Observe a generated movie in a disposable, offline QEMU guest with playback-only virtual HDA."""
from array import array
import ctypes as ct
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import threading
import time

WORK = Path('/run/user/1000/neko-video')
MOVIES = Path('/home/neko/Videos')
CLIP = MOVIES / 'Маяк NekoOS.mp4'
PAGE = MOVIES / 'Маяк NekoOS.html'
PROGRAM = '/usr/local/lib/nekoos/graphics'
PROFILES = ('mpv', 'firefox', 'replay')
MONITOR = 'alsa_output.pci-0000_00_1b.0.analog-stereo.monitor'
MEDIA = ('video/mp4', 'video/webm', 'video/x-matroska', 'video/quicktime', 'video/x-msvideo', 'video/mpeg')


def check(ok, message):
    if not ok:
        raise ValueError(message)


def command(*args, optional=False, seconds=15):
    result = sp.run(args, text=True, stdin=sp.DEVNULL, capture_output=True, timeout=seconds)
    check(result.returncode == 0 or optional and result.returncode == 1, 'Failed command ' + args[0])
    return result.stdout.strip()


def wait_for(action, label, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        val = action()
        if val:
            return val
        time.sleep(.09)
    raise RuntimeError('No ' + label)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sounds():
    sources = json.loads(command('pactl', '-f', 'json', 'list', 'sources'))
    check(len(sources) == 1 and sources[0]['name'] == MONITOR, 'Need one virtual output monitor and no input')
    sink, = json.loads(command('pactl', '-f', 'json', 'list', 'sinks'))
    default = command('pactl', 'get-default-sink')
    check(default == sink['name'] and default + '.monitor' == MONITOR, 'Unexpected audio route')
    check(not sink['mute'] and min(v['value'] for v in sink['volume'].values()) > 0, 'Muted virtual output')
    return dict(monitor=MONITOR, volume=[v['value'] for v in sink['volume'].values()],
                server=next(row.split(': ', 1)[1] for row in command('pactl', 'info').splitlines()
                            if row.startswith('Server Name: ')))


def prepare(create):
    sys.path.insert(0, PROGRAM)
    import video
    from gi.repository import Gio
    check(Path.home() == Path('/home/neko'), 'Expected demo home')
    if create:
        MOVIES.mkdir(exist_ok=True)
        check(MOVIES.resolve() == MOVIES and not list(MOVIES.iterdir()), 'Not an empty video folder')
        folder = WORK / 'source'
        folder.mkdir()
        video.raw(folder, threading.Event())
        mp4 = video.encode(folder, 'h264', threading.Event())
        with CLIP.open('xb') as f:
            f.write(mp4.read_bytes())
        check(digest(CLIP) == digest(mp4), 'Generated clip changed')
        shutil.rmtree(folder)
    check(CLIP.is_file() and not CLIP.is_symlink() and CLIP.stat().st_nlink == 1, 'Wrong local movie')
    defaults = {kind: Gio.AppInfo.get_default_for_type(kind, False).get_id() for kind in MEDIA}
    check(set(defaults.values()) == {'mpv.desktop'}, 'Missing Thunar associations ' + str(defaults))
    return dict(clip=digest(CLIP), size=CLIP.stat().st_size, handlers=defaults, audio=sounds(),
                cpus=len(os.sched_getaffinity(0)),
                boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                versions=dict(line.split() for line in command('pacman', '-Q', 'mpv', 'firefox', 'ffmpeg',
                                                                'pipewire', 'wireplumber').splitlines()))


def geometry(window):
    rows = command('xdotool', 'getwindowgeometry', '--shell', window)
    values = dict(line.split('=', 1) for line in rows.splitlines())
    return [int(values[k]) for k in ('X', 'Y', 'WIDTH', 'HEIGHT')]


def find(pattern, seconds=25):
    def locate():
        ids = command('xdotool', 'search', '--onlyvisible', '--name', pattern, optional=True)
        active = command('xdotool', 'getactivewindow', optional=True)
        return active if active and active in ids.splitlines() else None
    return wait_for(locate, pattern, seconds)


def lamp_position(area):
    x, y, width, height = area
    scale = min(width / 320, height / 180)
    return (round(x + width / 2 + (244.5 - 160) * scale),
            round(y + height / 2 + (48.5 - 90) * scale))


class Lamp:
    """Read one green channel from the beacon in the virtual X11 display."""
    def __init__(self):
        self.x = ct.CDLL('libX11.so.6')
        ptr, ulong, num, uint = ct.c_void_p, ct.c_ulong, ct.c_int, ct.c_uint
        for name, result, args in (
                ('XOpenDisplay', ptr, [ct.c_char_p]), ('XDefaultRootWindow', ulong, [ptr]),
                ('XGetImage', ptr, [ptr, ulong, num, num, uint, uint, ulong, num]),
                ('XGetPixel', ulong, [ptr, num, num]), ('XDestroyImage', num, [ptr]),
                ('XCloseDisplay', num, [ptr])):
            function = getattr(self.x, name)
            function.argtypes, function.restype = args, result
        self.display = self.x.XOpenDisplay(None)
        check(self.display, 'No X11 display')
        self.root = self.x.XDefaultRootWindow(self.display)

    def green(self, x, y):
        image = self.x.XGetImage(self.display, self.root, x, y, 1, 1, 0xFFFFFF, 2)
        check(image, 'Cannot observe beacon')
        try:
            return (self.x.XGetPixel(image, 0, 0) >> 8) & 255
        finally:
            self.x.XDestroyImage(image)

    def close(self):
        self.x.XCloseDisplay(self.display)


def elapsed(started):
    return round((time.monotonic_ns() - started) / 1000000)


def listen(pipe, start, rows):
    # Discard each 10 ms block immediately. Only virtual playback
    # levels and arrival times are retained. Nothing goes to the host.
    while True:
        chunk = pipe.read(1920)
        if len(chunk) != 1920:
            return
        end = elapsed(start)
        values = array('h', chunk)
        left, right = (max(map(abs, values[i::2])) for i in (0, 1))
        rows.append((end, left, right))


def clusters(hits, gap):
    groups = []
    for end, channel, value in hits:
        if not groups or groups[-1][1] + gap < end or channel != groups[-1][2]:
            groups.append([end, end, channel, value])
        else:
            groups[-1][1] = end
            groups[-1][3] = max(groups[-1][3], value)
    return groups


def observe(player):
    check(player in PROFILES, 'Invalid output')
    sounds()
    lamp = Lamp()
    rows, lights = [], []
    first_block = 0
    start = time.monotonic_ns()
    proc = sp.Popen(['parec', '--device=' + MONITOR, '--raw', '--rate=48000', '--channels=2', '--format=s16le',
                     '--latency-msec=20', '--process-time-msec=10'], stdin=sp.DEVNULL, stdout=sp.PIPE)
    thread = threading.Thread(target=listen, args=(proc.stdout, start, rows), daemon=True)
    thread.start()
    try:
        time.sleep(.3)
        check(proc.poll() is None, 'Audio monitor unavailable')
        if player != 'mpv':
            area = geometry(find('^Маяк NekoOS .*H[.]264'))
            check(area == [0, 0, 1280, 800], 'Firefox is not fullscreen')
        (WORK / (player + '.ready')).touch(exist_ok=False)
        if player == 'replay':
            # Start the monitor before rewind. Never count the frame at the previous seek position.
            wait_for((WORK / 'replay.record').exists, 'replay start')
            first_block = len(rows)
        if player == 'mpv':
            window = find('^Маяк.*H[.]264 High$', 75)
            area = geometry(window)
        point = lamp_position(area)
        stripe = point[0], point[1] + round(20 * min(area[2] / 320, area[3] / 180))
        stop = WORK / (player + '.stop')
        while elapsed(start) < 95000 and not stop.exists():
            value = lamp.green(*point)
            # A white GTK background after mpv closes is not a flash.
            if 40 <= lamp.green(*stripe) <= 165:
                lights.append((elapsed(start), value))
            time.sleep(.012)
        check(stop.is_file(), 'Timed out waiting for end of playback')
    finally:
        lamp.close()
        proc.terminate()
        proc.wait(timeout=5)
        thread.join(timeout=3)
        proc.stdout.close()
    rows = rows[first_block:]
    check(rows and lights, 'No playback samples')
    threshold = max(10, max(max(l, r) for _, l, r in rows) // 5)
    # A busy VM can deliver two parts of one 100 ms pulse in separate bursts.
    # Preserve the span and always split on a channel change (1 s between pulses).
    pulses = clusters(((t, int(r > l), max(l, r)) for t, l, r in rows if max(l, r) >= threshold), 200)
    flashes = clusters(((t, 0, v) for t, v in lights if v >= 185), 120)
    data = dict(area=area, beacon=point, audio_blocks=len(rows), light_samples=len(lights),
                light_range=[min(v for t, v in lights), max(v for t, v in lights)],
                pulses=pulses, flashes=flashes)
    with (WORK / (player + '.json')).open('x') as out:
        json.dump(data, out)
    (WORK / (player + '.done')).touch(exist_ok=False)


def browser_open():
    with PAGE.open('xb') as out:
        out.write((WORK / 'firefox.html').read_bytes())
    profile = WORK / 'firefox'
    profile.mkdir()
    # Do not change any security or acceleration preferences.
    (profile / 'user.js').write_text('user_pref("browser.shell.checkDefaultBrowser",false);\n'
                                     'user_pref("browser.startup.homepage_override.mstone","ignore");\n'
                                     'user_pref("startup.homepage_welcome_url","");\n'
                                     'user_pref("startup.homepage_welcome_url.additional","");\n'
                                     'user_pref("browser.aboutwelcome.enabled",false);\n')
    env = dict(os.environ, MOZ_LOG='PlatformDecoderModule:5,FFmpegVideo:5,MediaFormatReader:4')
    with (WORK / 'decoder.log').open('xb') as log:
        sp.Popen(['firefox', '--no-remote', '--profile', profile, PAGE.as_uri()], env=env,
                 stdin=sp.DEVNULL, stdout=log, stderr=sp.STDOUT, start_new_session=True)
    return browser_state('ready')


def browser_state(stage):
    def poll():
        raw = command('xdotool', 'getactivewindow', 'getwindowname', optional=True)
        match = re.match(r'^Маяк NekoOS .*? [|] (\[[a-z0-9,\-]+\])', raw)
        if not match:
            return
        names = ('play pause seek reset full playing ready ended fullscreen time first last presented '
                 'width height error total dropped resume motion').split()
        report = dict(zip(names, json.loads(match[1]), strict=True))
        check(report.get('error') == 0, 'Media or fullscreen error in Firefox ' + str(report.get('error')))
        seen = {
            'ready': report['ready'] >= 2,
            'play': report['playing'] and report['time'] >= 500,
            'pause': not report['playing'] and report['pause'] and not report['ended'],
            'seek': report['seek'] >= 1 and not report['playing'],
            'full': report['fullscreen'] and report['full'] == 1,
            'reset': report['reset'] and report['time'] == 0 and report['ready'] >= 3 and not report['playing'],
            'end': report['ended'] and report['total'] > 0,
            'exit': not report['fullscreen'] and report['full'] == 2,
        }
        if seen[stage]:
            return report
    return wait_for(poll, 'Firefox ' + stage, 75 if stage == 'ready' else 28)


def firefox_backend(log):
    # A list of supported codecs also appears before opening a file. Require creation
    # and initialization of the actual decoder in one RDD process instead.
    decoders = {}
    for pid, row in re.findall(r'^\[RDD (\d+): [^\]]+\]: D/FFmpegVideo FFMPEG: (.+)$', log, re.M):
        decoders.setdefault(pid, []).append(row.strip())
    creation = 'FFmpegVideoDecoder::FFmpegVideoDecoder MIME video/avc Codec ID 27'
    init = 'FFmpegVideoDecoder, init, IsHardwareAccelerated=false'
    software = 'Using preferred software codec h264'
    check(not re.search(r'IsHardwareAccelerated=true|VA-API FFmpeg init successful|'
                        r'Vulkan.*init successful', log, re.I), 'Unexpected accelerated Firefox decoder')
    active = [lines for lines in decoders.values() if creation in lines]
    check(len(active) == 1, 'Expected one active Firefox H.264 decoder process')
    lines, = active
    index = lines.index(creation)
    evidence = [lines[index]]
    for expected in [init, 'Initialising FFmpeg decoder', software]:
        check(expected in lines[index + 1:], 'No Firefox decoder event: ' + expected)
        index = lines.index(expected, index + 1)
        evidence.append(lines[index])
    return dict(codec='h264', backend='FFmpeg', process='RDD', accelerated=False, events=evidence)


def browser_decoder():
    return firefox_backend((WORK / 'decoder.log').read_text(errors='replace'))


def mpv_info():
    window = wait_for(lambda: command('xdotool', 'search', '--onlyvisible', '--class', '^mpv$',
                                      optional=True).splitlines(), 'mpv')[0]
    pid = command('xdotool', 'getwindowpid', window)
    check(pid.isdigit() and (Path('/proc') / pid / 'exe').resolve() == Path('/usr/bin/mpv'),
          'Expected the packaged mpv')
    args = (Path('/proc') / pid / 'cmdline').read_bytes().split(b'\0')
    check(os.fsencode(CLIP) in args or CLIP.as_uri().encode() in args, 'Wrong movie')
    check(window == command('xdotool', 'getactivewindow'), 'mpv did not get focus')
    return dict(file=True, player='mpv', area=geometry(window), fullscreen='_NET_WM_STATE_FULLSCREEN' in
                command('xprop', '-id', window, '_NET_WM_STATE'))


def run(op):
    if op in ('prepare', 'again'):
        return prepare(op == 'prepare')
    if op == 'open':
        return browser_open()
    if op.startswith('browser-'):
        report = browser_state(op.split('-')[1])
        if op == 'browser-reset' and (WORK / 'replay.ready').exists():
            (WORK / 'replay.record').touch(exist_ok=False)
        return report
    if op == 'decoder':
        return browser_decoder()
    if op == 'player':
        return mpv_info()
    if op.startswith('start-'):
        player = op.split('-')[1]
        check(player in PROFILES, 'Invalid player')
        with (WORK / (player + '.log')).open('xb') as log:
            proc = sp.Popen(['/usr/bin/python3', '-IB', __file__, 'observe-' + player], stdin=sp.DEVNULL,
                            stdout=log, stderr=sp.STDOUT, start_new_session=True)
        wait_for(lambda: proc.poll() is not None or (WORK / (player + '.ready')).exists(), 'monitor start')
        check(proc.poll() is None, (WORK / (player + '.log')).read_text()[-800:])
        return dict(started=True)
    if op.startswith('stop-'):
        player = op.split('-')[1]
        check(player in PROFILES, 'Invalid player')
        (WORK / (player + '.stop')).touch(exist_ok=False)
        wait_for(lambda: (WORK / (player + '.done')).is_file() or
                 'Traceback' in (WORK / (player + '.log')).read_text(), 'monitor stop')
        if not (WORK / (player + '.done')).is_file():
            raise ValueError((WORK / (player + '.log')).read_text()[-800:])
        return json.loads((WORK / (player + '.json')).read_bytes())
    raise ValueError('Unknown observation')


if __name__ == '__main__':
    check(os.geteuid() == 1000 and Path('/sys/class/dmi/id/product_name').read_text().strip() == 'NekoVideoQA'
          and os.environ.get('XDG_RUNTIME_DIR') == '/run/user/1000' and os.environ.get('DISPLAY') in (':0', ':0.0')
          and os.listdir('/sys/class/net') == ['lo'] and WORK.resolve() == WORK and WORK.stat().st_mode & 0o777 == 0o700,
          'Expected an offline disposable desktop with a private runtime directory')
    if sys.argv[1].startswith('observe-'):
        observe(sys.argv[1].split('-')[1])
    else:
        print('NEKO_CLIP ' + sys.argv[2] + ' ' + json.dumps(run(sys.argv[1]), separators=(',', ':')))
