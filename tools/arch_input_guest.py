"""Observe a disposable Xfce session. All test input arrives through the hypervisor."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

HOME = Path('/home/neko')
NOTE = HOME / 'input.txt'
ROWS = [f'Line {i:03d}     NekoOS' for i in range(1, 141)]
MIXED = 'neko привет'


def require(value, message):
    if not value:
        raise RuntimeError(message)


def command(*args):
    return subprocess.check_output(args, timeout=10, encoding='utf-8').strip()


def connect():
    require(os.getuid() == 1000 and Path.home() == HOME and HOME.resolve() == HOME, 'Wrong test session')
    pid = command('pgrep', '-u', '1000', '-x', 'xfce4-session')
    require(pid.isdecimal(), 'No unique Xfce session')
    for row in Path('/proc', pid, 'environ').read_bytes().split(b'\0'):
        key, _, value = row.partition(b'=')
        if key in (b'DISPLAY', b'XAUTHORITY', b'XDG_RUNTIME_DIR', b'DBUS_SESSION_BUS_ADDRESS'):
            os.environ[key.decode()] = value.decode()


def x(*args):
    return command('xdotool', *args)


def windows():
    result = {}
    for line in command('wmctrl', '-lx').splitlines():
        wid, desktop, cls, _ = line.split(None, 3)
        kind = cls.split('.')[-1].lower()
        if desktop == '-1' or kind not in ('thunar', 'mousepad'):
            continue
        require(kind not in result, 'Expected one ' + kind + ' window')
        result[kind] = str(int(wid, 16))
    return result


def display():
    return [int(n) for n in x('getdisplaygeometry').split()]


def rectangle(wid):
    pairs = dict(s.split('=', 1) for s in x('getwindowgeometry', '--shell', wid).splitlines())
    return [int(pairs[k]) for k in ('X', 'Y', 'WIDTH', 'HEIGHT')]


def snapshot():
    controls = windows()
    focus = x('getactivewindow')
    pointer = dict(s.split('=', 1) for s in x('getmouselocation', '--shell').splitlines())
    return dict(screen=display(), active=next((k for k, v in controls.items() if v == focus), 'other'),
                pointer=[int(pointer[k]) for k in ('X', 'Y')],
                windows={k: rectangle(v) for k, v in controls.items()})


def position(kind):
    wid = windows()[kind]
    command('wmctrl', '-i', '-r', wid, '-b', 'remove,maximized_vert,maximized_horz')
    time.sleep(.25)
    command('wmctrl', '-i', '-r', wid, '-e', '0,42,65,600,410' if kind == 'thunar' else '0,315,120,680,510')
    command('wmctrl', '-i', '-a', wid)
    time.sleep(.7)
    result = snapshot()
    require(result['active'] == kind, 'Could not position ' + kind)
    return result


def prepare():
    require(set(windows()) == {'thunar'}, 'Expected a clean desktop with Thunar')
    require(not NOTE.exists() and not NOTE.is_symlink(), 'Refusing to overwrite an existing note')
    with NOTE.open('x') as out:
        out.write('\n'.join(ROWS))
    result = position('thunar')
    layout = command('setxkbmap', '-query')
    require('us,ru' in layout and 'grp:alt_shift_toggle' in layout, 'Keyboard configuration missing')
    result.update(layout='us,ru', toggle='Alt+Shift', kernel=command('uname', '-r'),
                  apps=command('pacman', '-Q', 'thunar', 'mousepad', 'xfce4-session').splitlines(),
                  boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip())
    return result


def document(step):
    require(NOTE.is_file() and NOTE.resolve() == NOTE and NOTE.stat().st_nlink == 1, 'Expected test note')
    raw = NOTE.read_bytes()
    lines = raw.decode().rstrip('\n').splitlines()
    require(len(lines) >= len(ROWS), 'Lost text')
    marks = {}
    for idx, (before, after) in enumerate(zip(ROWS, lines)):
        if before == after:
            continue
        require(after[1:] == before and after[0] in ('q', 'w') and after[0] not in marks, 'Unexpected edit')
        marks[after[0]] = idx + 1
    require(set(marks) == ({'q'} if step == 'first' else {'q', 'w'}), 'Missing mouse-selected text')
    if 'w' in marks:
        require(marks['w'] > marks['q'], 'Wheel did not advance to another line')
    extra = [s for s in lines[len(ROWS):] if s]
    require(extra == ([MIXED] if step in ('saved', 'reopened') else []), 'Mixed layout text lost')
    result = snapshot()
    result.update(marks=marks, sha256=hashlib.sha256(raw).hexdigest(),
                  mixed=bool(extra), boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip())
    if step != 'reopened':
        require(result['active'] == 'mousepad', 'Lost editor focus')
    return result


def virtual_graphics(data):
    """Only for the offline, unaccelerated VMSVGA profile in Test-NekoLiveInput."""
    card, = data['cards']
    require(data['live'] is True and data['complete'] is True and data['firmware'] == 'bios'
            and data['secure_boot'] == 'na' and data['default_route'] is False
            and data['physical_nvidia_tested'] is False and data['can_install'] is False
            and data['mode'] == 'diagnostic' and data['options'] == []
            and data['reasons'] == ['live', 'virtual', 'offline'], 'Unsafe Live graphics plan')
    require((card['pci'], card['family'], card['branch'], card['driver'], card['module'])
            == ('15ad:0405', 'vmware', 'virtual', 'vmwgfx', 'vmwgfx'), 'Expected VMSVGA and vmwgfx')
    gl = data['gl']
    require(gl['mode'] == 'software' and gl['pci'] is None and gl['matched'] is False
            and gl['renderer'].startswith(('llvmpipe', 'softpipe')), 'Expected software OpenGL')
    return dict(pci=card['pci'], driver=card['driver'], gl=gl['mode'], renderer=gl['renderer'],
                reasons=data['reasons'], physical_nvidia_tested=False, can_install=False)


def primary_button(color, right, top):
    """The X11 window includes transparent GTK shadows. Locate the visible blue action itself."""
    points = []
    for y in range(90):
        for x in range(148):
            red, green, blue = color(x, y)
            if red < 100 and blue > 165 and blue > green + 45 and green > red + 30:
                points.append((x, y))
    require(len(points) >= 1600, 'No visible Save button')
    xs, ys = zip(*points)
    require(75 <= max(xs)-min(xs) <= 140 and 23 <= max(ys)-min(ys) <= 54, 'Ambiguous Save target')
    return [right-148+(min(xs)+max(xs))//2, top+(min(ys)+max(ys))//2]


def save_target(right, top):
    import gi
    gi.require_version('Gdk', '3.0')
    from gi.repository import Gdk
    area = Gdk.pixbuf_get_from_window(Gdk.get_default_root_window(), right-148, top, 148, 90)
    pixels = area.get_pixels()
    stride, channels = area.get_rowstride(), area.get_n_channels()

    def color(x, y):
        start = y*stride + x*channels
        return pixels[start:start+3]

    return primary_button(color, right, top)


def graphics_window():
    active = x('getactivewindow')
    title = x('getwindowname', active)
    if title == 'Поиск приложений':
        return dict(page='finder')
    pages = {'Видеокарта окна': 'observer', 'Графика NekoOS': 'overview', 'Графика NekoOS — Драйверы': 'drivers',
             'Графика NekoOS — Кадры': 'frames', 'Графика NekoOS — Результаты': 'results',
             'Графика NekoOS — Сравнение': 'comparison', 'Сохранить отчёт о графике': 'save',
             'Графика NekoOS — Видео': 'video', 'Графика NekoOS — Результаты видео': 'video-results'}
    require(title in pages, 'Graphics does not have focus')
    w, h = display()
    left, top, width, height = rectangle(active)
    require(left >= 0 and top >= 0 and width >= 480 and height >= 300
            and left + width <= w and top + height <= h, 'Clipped graphics window')
    result = dict(page=pages[title], screen=[w, h], window=[left, top, width, height])
    if result['page'] == 'save':
        result['button'] = save_target(left+width, top)
    return result


FRAME_CASES = [(64, 'opengl'), (64, 'vulkan'), (32, 'opengl'), (32, 'vulkan')]


def visible_frame():
    import gi
    gi.require_version('Gdk', '3.0')
    gi.require_version('GdkX11', '3.0')
    from gi.repository import Gdk, GdkX11
    active = x('getactivewindow')
    title = x('getwindowname', active)
    labels = {'opengl': 'OpenGL', 'vulkan': 'Vulkan'}
    titles = {f'Пробел или щелчок   ·   {labels[api]} {bits} бит': (bits, api) for bits, api in FRAME_CASES}
    titles['NekoOS   ·   OpenGL   ·   64 бит   ·   Нажмите пробел или щёлкните в окне'] = FRAME_CASES[0]
    require(title in titles, 'Unexpected rendering window')
    bits, api = titles[title]
    win = GdkX11.X11Window.foreign_new_for_display(Gdk.Display.get_default(), int(active))
    left, top = win.get_origin()[-2:]
    require(display() == [800, 600] and (win.get_width(), win.get_height()) == (448, 252)
            and 0 <= left <= 352 and 0 <= top <= 348, 'Clipped rendering window')
    # Capture the monitor. A foreign GLX window can have a different visual.
    screen = Gdk.pixbuf_get_from_window(Gdk.get_default_root_window(), left, top, 448, 252)
    pixels = screen.get_pixels()
    checks = [(0, 0, (26, 29, 71)), (22, 234, (255, 150, 106)), (38, 234, (184, 165, 255)),
              (54, 234, (100, 233, 200)), (138, 158, (250, 245, 217))]
    for px, py, rgb in checks:
        offset = py * screen.get_rowstride() + px * screen.get_n_channels()
        require(bytes(pixels[offset:offset+3]) == bytes(rgb), 'Unexpected scene color')
    return dict(screen=[800, 600], window=[left, top, 448, 252], colors=len(checks), bits=bits, api=api)


def frame_system(data):
    require(type(data['schema']) is int and data['schema'] == 1
            and data['physical_verified'] is False and data['interactive'] is True,
            'Expected an interactive software control')
    card, = data['system']['cards']
    require((card['pci'], card['driver'], card['branch']) == ('15ad:0405', 'vmwgfx', 'virtual'),
            'Wrong virtual device')


def software_scene(good, bits, api, source):
    require((good['bits'], good['api'], good['status'], good['mode'], good['input']) ==
            (bits, api, 'passed', 'software', source) and good['pci'] is None
            and 'nvml_sm_percent' not in good
            and good['engine_ns'] == 0 and good['class'] == 'cpu' and good['driver'] is None
            and good['renderer'].startswith(('llvmpipe', 'softpipe'))
            and good['before'] == [448, 252] and good['after'] == [576, 324] and good['points'] == 27
            and good['warmup'] == 30, 'Invalid software control')
    times = good['frame_ns']
    require(len(times) == 120 and all(type(t) is int and t > 0 for t in times)
            and sum(times) == good['wall_ns'] and sorted(times)[113] == good['p95_ns']
            and sorted(times)[59] == good['p50_ns'] and max(times) == good['max_ns']
            and type(good['cpu_us']) is type(good['first_us']) is int
            and good['cpu_us'] > 0 and good['first_us'] > 0
            and good['cpu_percent'] == round(good['cpu_us'] * 100000 / sum(times), 2), 'Invalid frame times')


def software_frames(data):
    frame_system(data)
    good, vk, x86, vk86 = data['cases']
    software_scene(good, 64, 'opengl', 'pointer')
    for row, bits, api, reason in ((vk, 64, 'vulkan', 'window'), (x86, 32, 'opengl', 'loader32'),
                                   (vk86, 32, 'vulkan', 'loader32')):
        require(row == dict(status='unavailable', reason=reason, bits=bits, api=api),
                'Unexpected software fallback')
    return data


def software_pair(data):
    """The GPU profile must draw all four scenes and refuse PRIME under VMSVGA."""
    require(set(data) in ({'auto', 'nvidia-prime'}, {'auto', 'nvidia-prime', 'return'}),
            'Automatic, PRIME and optional fresh automatic run required')
    auto = data['auto']
    frame_system(auto)
    system = auto['system']
    require(set(auto) == {'schema', 'system', 'cases', 'interactive', 'physical_verified'}
            and system['complete'] is True and system['environment'] not in ('unknown', 'none')
            and system['nvidia_module'] == '-' and set(system['helpers']) == {'32', '64'}
            and len(set(system['helpers'].values())) == 2, 'Expected both software controls')
    packages = system['packages']
    for name in ('sdl3', 'nvidia-utils', 'vulkan-intel', 'vulkan-icd-loader', 'vulkan-swrast', 'mesa'):
        require(packages[name] == packages['lib32-' + name], 'Different versions for 32/64 bits')
    blocked = []
    for row, (bits, api) in zip(auto['cases'], FRAME_CASES, strict=True):
        software_scene(row, bits, api, 'pointer' if api == 'opengl' else 'keyboard')
        blocked.append(dict(bits=bits, api=api, status='unavailable', reason='prime-guest'))
    require(data['nvidia-prime'] == dict(auto, requested='nvidia-prime', cases=blocked),
            'PRIME must not be silently replaced with a second automatic run')
    if 'return' in data:
        repeat = data['return']
        frame_system(repeat)
        require(repeat == dict(auto, cases=repeat['cases']), 'Changed display or host after PRIME')
        for (bits, api), original, row in zip(FRAME_CASES, auto['cases'], repeat['cases'], strict=True):
            software_scene(row, bits, api, 'pointer' if api == 'opengl' else 'keyboard')
            require(row['frame_ns'] != original['frame_ns'], 'Stale frame timings after PRIME')
    return data


def quiet_movie():
    # Only for the newly created diskless VM provisioned by Test-NekoLiveInput.
    stamp = json.loads(Path('/usr/share/nekoos/live-build.json').read_bytes())
    require(stamp['live_persistence'] is False and command('systemd-detect-virt') == 'oracle'
            and Path(__file__).parent == Path('/tmp') and Path(__file__).name.startswith('neko-input-'),
            'Expected the disposable VirtualBox Live session')
    sink, = json.loads(command('pactl', '-f', 'json', 'list', 'sinks'))
    name = command('pactl', 'get-default-sink')
    require(sink['name'] == name and name.startswith('alsa_output.pci-'), 'Unexpected audio route')
    command('pactl', 'set-sink-mute', name, '1')
    muted, = json.loads(command('pactl', '-f', 'json', 'list', 'sinks'))
    require(muted['mute'] is True and muted['name'] == name, 'Could not mute the test guest')
    driver = Path('/sys/class/sound/card0/device/driver').resolve(strict=True).name.replace('-', '_')
    return dict(muted=True, sink=name, driver=driver)


def movie_frame(color):
    # Read the eight-bit identifier in the pixels the display actually received.
    for x0 in (8.5, 76.5):
        require(color(x0, 172.5)[1] > 170, 'Missing video marker')
    number = 0
    for bit in range(8):
        red = color(14.5 + 8 * bit, 172.5)[0]
        require(red < 110 or red > 170, 'Ambiguous frame number')
        number |= int(red > 170) << bit
    require(number < 240, 'Invalid video frame')
    return number


def visible_movie():
    active = x('getactivewindow')
    require(display() == [800, 600] and x('getwindowname', active) == 'Маяк   ·   H.264 High',
            'Expected the player on the small screen')
    pid = x('getwindowpid', active)
    require(pid.isdecimal() and (Path('/proc') / pid / 'exe').resolve() == Path('/usr/bin/mpv'),
            'Expected the packaged mpv')
    left, top, width, height = rectangle(active)
    require(width >= 320 and height >= 180 and 0 <= left <= 800 - width and 0 <= top <= 600 - height,
            'Clipped movie')
    state = json.loads(command('pactl', '-f', 'json', 'list', 'sinks'))
    require(len(state) == 1 and state[0]['mute'] is True, 'Guest audio changed')
    # Observe the root pixels only. Never wrap or retain mpv's X11 window.
    import gi
    gi.require_version('Gdk', '3.0')
    from gi.repository import Gdk
    screen = Gdk.pixbuf_get_from_window(Gdk.get_default_root_window(), left, top, width, height)
    pixels = screen.get_pixels()
    scale = min(width / 320, height / 180)
    # Check the sky, distant hills, tower, house and cat, away from the player controls.
    points = [(300, 8, (26, 36, 84)), (24, 38, (85, 86, 148)), (243, 68, (225, 100, 75)),
              (278, 85, (13, 21, 44)), (63, 144, (43, 42, 82))]
    def color(px, py):
        x0 = int(width / 2 + (px + .5 - 160) * scale)
        y0 = int(height / 2 + (py + .5 - 90) * scale)
        offset = y0 * screen.get_rowstride() + x0 * screen.get_n_channels()
        return pixels[offset:offset + 3]

    for px, py, rgb in points:
        require(max(abs(c - ref) for c, ref in zip(color(px, py), rgb)) <= 40, 'Unexpected movie color')
    pointers = {}
    for path in Path('/proc/asound').glob('card[0-9]*/pcm*p/sub*/status'):
        values = {row.partition(':')[0].strip(): row.partition(':')[2].strip()
                  for row in path.read_text().splitlines() if ':' in row}
        if values.get('state') == 'RUNNING':
            pointers[str(path.relative_to('/proc/asound'))] = {
                name: int(values[name]) for name in ('hw_ptr', 'appl_ptr') if name in values}
    return dict(screen=[800, 600], window=[left, top, width, height], colors=len(points),
                frame=movie_frame(color), sinks=[s['state'] for s in state], pointers=pointers)


def software_video(data):
    require(data['schema'] == 2 and data['profile'] == 'h264' and data['requested'] == 'auto'
            and data['status'] == 'played' and data['physical_verified'] is False
            and data['hardware_encoding_tested'] is False and data['encoder'] == 'libx264'
            and data['size'] == [1280, 720] and data['frames'] == 240 and data['seconds'] == 8,
            'Expected an ordinary software video test')
    row = data['player']
    require(row['decoders'] == ['no'] and row['audio'] == 'aac' and row['codec'] == 'h264'
            and row['vo'] in ('x11', 'gpu', 'gpu-next') and row['ao'] in ('pipewire', 'pulse', 'alsa')
            and row['fullscreen'] is True and row['paused'] is True and row['end'] == 'eof'
            and 7500 <= row['movie_ms'] <= 8100 and 7000 <= row['sound_ms'] <= 8100
            and row['sync_samples'] > 0 and all(type(row[k]) is int and 0 <= row[k] < 240
                                                for k in ('frame_drops', 'decoder_drops')),
            'Wrong player state, decoder, audio or drops')
    return data


def observer_summary(text):
    """Recognize only the expected virtual VM result. Never return clipboard content."""
    prefix = ('В этом окружении нельзя подтвердить физическую видеокарту. '
              'Параметров NVIDIA PRIME в процессе нет. ')
    require(isinstance(text, str) and text.startswith(prefix), 'Expected a virtual window observation')
    evidence = text[len(prefix):]
    if evidence == 'Окно обновлялось. Подтверждений показа кадра от X11 нет.':
        return dict(physical=False, request='unset', signal='updates')
    match = re.fullmatch(r'X11 подтвердил показы кадров за 2 с — ([1-9][0-9]{0,5})\.', evidence)
    require(match and int(match[1]) <= 100000, 'No visible changes on the observed window')
    return dict(physical=False, request='unset', signal='present', count=int(match[1]))


def editor_sample():
    """Only sample the disposable editor window, with a second check of its owner."""
    def editor():
        wid = windows()['mousepad']
        pid = x('getwindowpid', wid)
        require(pid.isdecimal() and x('getactivewindow') == wid and
                Path('/proc', pid, 'exe').resolve() == Path('/usr/bin/mousepad'), 'Wrong editor')
        return wid, pid

    target = editor()
    value = json.loads(command('/usr/local/bin/neko-graphics', '--window-gpu'))
    require(editor() == target, 'Editor focus changed')
    ticks = value.get('updates')
    frames = value.get('presentations')
    require(type(ticks) is int and 0 <= ticks <= 1000 and type(frames) is int and 0 <= frames <= 100000
            and value.get('local') is False and value == dict(status='sampled', scope='window', request='unset',
            local=False, updates=ticks, presentations=frames, activity=dict(source='none')), 'Unexpected editor result')
    return dict(editor='mousepad', request='unset', updates=ticks, presentations=frames, physical=False)


def copied_frames(page='results'):
    import gi
    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    from gi.repository import Gdk, Gtk
    require(graphics_window()['page'] == page, 'Expected results')
    text = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).wait_for_text()
    require(text and len(text) <= (40000 if page == 'comparison' else 30000), 'No copied frame report')
    if page == 'observer':
        return observer_summary(text)
    check = {'video-results': software_video, 'results': software_frames, 'comparison': software_pair}
    return check[page](json.loads(text))


def saved_comparison():
    # The disposable Live session starts with an empty HOME. Do not follow links.
    path, = HOME.glob('NekoOS-GPU-*.json')
    require(path.is_file() and not path.is_symlink() and path.stat().st_mode & 0o777 == 0o600
            and path.stat().st_size <= 65536, 'Missing private export')
    raw = Path('/usr/share/nekoos/live-build.json').read_bytes()
    meta = json.loads(raw)
    require(meta['profile'] == 'live-gpu' and meta['source_dirty'] is False, 'Unexpected Live profile')
    stamp = dict(commit=meta['git_commit'], sha256=hashlib.sha256(raw).hexdigest())
    runs = copied_frames('comparison')
    expected = dict(schema=2 if 'return' in runs else 1, kind='neko-gpu', physical_verified=False,
                    build=stamp, runs=runs)
    payload = path.read_bytes()
    require(payload == (json.dumps(expected, ensure_ascii=False, sort_keys=True, indent=2,
                                   allow_nan=False) + '\n').encode(), 'Different saved results')
    return dict(sha256=hashlib.sha256(payload).hexdigest(), bytes=len(payload), build=stamp)


def build_window(stamp, copied=False):
    info = json.loads(stamp)
    commit = info['git_commit']
    require(info['source_dirty'] is False and info['live_persistence'] is False
            and len(commit) in (40, 64) and all(ch in '0123456789abcdef' for ch in commit),
            'Expected an unmodified Live build')
    active = x('getactivewindow')
    require(x('getwindowname', active) == 'О сборке NekoOS · ' + commit[:10], 'Incorrect build title')
    w, h = display()
    left, top, width, height = rectangle(active)
    require(left >= 0 and top >= 0 and width >= 320 and height >= 200
            and left + width <= w and top + height <= h, 'Clipped Live build window')
    if copied:
        import gi
        gi.require_version('Gtk', '3.0')
        gi.require_version('Gdk', '3.0')
        from gi.repository import Gdk, Gtk
        require(Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).wait_for_text() == commit, 'Wrong copied build')
    return dict(commit=commit, stamp=hashlib.sha256(stamp).hexdigest(), copied=copied,
                screen=[w, h], window=[left, top, width, height])


def observe(action):
    if action in ('build-window', 'build-copied'):
        stamp = subprocess.check_output(['/usr/local/bin/neko-live-info', '--json'], timeout=10)
        require(stamp == Path('/usr/share/nekoos/live-build.json').read_bytes(), 'Inconsistent Live stamp')
        return build_window(stamp, copied=action == 'build-copied')
    if action == 'gpu':
        return virtual_graphics(json.loads(command('/usr/local/bin/neko-graphics', '--json')))
    if action == 'gpu-window':
        return graphics_window()
    if action == 'gpu-editor':
        return editor_sample()
    if action == 'gpu-observer':
        return copied_frames('observer')
    if action == 'gpu-frame':
        return visible_frame()
    if action == 'gpu-copied':
        return copied_frames()
    if action == 'gpu-saved':
        return saved_comparison()
    if action == 'gpu-comparison':
        return copied_frames('comparison')
    if action == 'video-quiet':
        return quiet_movie()
    if action == 'video-playing':
        return visible_movie()
    if action == 'video-copied':
        return copied_frames('video-results')
    if action == 'ready':
        require('thunar' in windows() and command('pgrep', '-u', '1000', '-x', 'xfce4-panel'), 'No desktop')
        return snapshot()
    if action == 'begin':
        return prepare()
    if action == 'editor':
        require('input.txt' in x('getwindowname', windows()['mousepad']), 'Unexpected document')
        return position('mousepad')
    if action == 'view':
        return snapshot()
    if action in ('first', 'second', 'saved', 'reopened'):
        return document(action)
    raise RuntimeError('Unknown input observation')


if __name__ == '__main__':
    connect()
    step, = sys.argv[1:]
    print('NEKO_INPUT_OBSERVED', step, json.dumps(observe(step), separators=(',', ':')), flush=True)
