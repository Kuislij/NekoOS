"""Replay the two independent desktop boots and the video/audio observations without launching a VM."""
import math
import uuid

import arch_graphics_test as ui
from arch_report import require, same, verify_blob
from arch_video_report import BASE, VERSIONS, integer
import arch_vm as vm

FILES = {'guest.py': 'tools/arch_video_desktop_guest.py', 'firefox.html': 'tools/arch_video_firefox.html'}
SOURCES = (*ui.SOURCES, *FILES.values(), 'tools/arch_video_desktop.py', 'tools/arch_video_desktop_report.py',
           'tools/arch_video_test.py', 'tools/arch_video_report.py', 'tools/arch_render_test.py', 'tools/arch_update.py')
SCREEN = (1280, 800)
LEGACY_PAGE = '08cd5351f1d5aa7a9ef0cfec2cbe36561b13893bcb9062f10fb8688ac8b3721d'
IMAGES = {'system-template.img', 'initramfs-linux.img', 'vmlinuz-linux', 'packages.lock', 'boot-mode.txt', 'snapshot.txt'}
MEDIA = ('mp4', 'webm', 'x-matroska', 'quicktime', 'x-msvideo', 'mpeg')
MONITOR = 'alsa_output.pci-0000_00_1b.0.analog-stereo.monitor'
SYSTEM = dict(firefox='156.0.1-1', wireplumber='0.5.17-2', pipewire='1:1.6.9-1',
              ffmpeg=VERSIONS['ffmpeg'], mpv=VERSIONS['mpv'])


def sources(data, commit):
    for name in ui.scene_sources(data['inputs'], SOURCES):
        verify_blob(commit, name, data['inputs'][name])


def digests(values, keys):
    return set(values) == set(keys) and all(vm.valid_digest(v) for v in values.values())


def geometry(area, full):
    x, y, w, h = area
    require(all(integer(i, 0, 1280) for i in area) and x + w <= SCREEN[0] and y + h <= SCREEN[1]
            and (area == [0, 0, *SCREEN] if full else 640 <= w < SCREEN[0] and abs(16 * h - 9 * w) <= 16),
            'Wrong video geometry')


def boot(item, fw, cpus=None, *, extended=None, versions=SYSTEM):
    if extended is None:
        extended = fw == 'bios'
    base = {'firmware', 'system', 'before', 'after', 'shots', 'thunar', 'shutdown'}
    shots = {'folder', 'file', 'fullscreen'}
    if extended:
        base.update(('graphics', 'firefox'))
        shots.update(('video', 'summary', 'paused', 'fallback', 'browser', 'web'))
    require(set(item) == base and item['firmware'] == fw and item['shutdown'] is True
            and vm.valid_digest(item['before']) and item['before'] == item['after']
            and digests(item['shots'], shots) and len(set(item['shots'].values())) == len(shots),
            'Missing screens, boot or settings changed')
    system = item['system']
    keys = {'clip', 'size', 'boot', 'versions', 'audio', 'handlers'}
    if cpus is not None:
        keys.add('cpus')
        require(same(system.get('cpus'), cpus), 'Unexpected CPU allocation in ' + fw)
    require(set(system) == keys
            and str(uuid.UUID(system['boot'], version=4)) == system['boot']
            and system['versions'] == versions and vm.valid_digest(system['clip'])
            and integer(system['size'], 1001, 16 * 1024**2 - 1)
            and system['handlers'] == {'video/' + x: 'mpv.desktop' for x in MEDIA},
            'Wrong installed desktop, media or associations')
    sound = system['audio']
    require(set(sound) == {'monitor', 'server', 'volume'} and sound['monitor'] == MONITOR
            and sound['server'] == 'PulseAudio (on PipeWire 1.6.9)' and len(sound['volume']) == 2
            and all(integer(v, 1, 65536) for v in sound['volume']), 'Unexpected virtual output')
    require(set(item['thunar']) == {'window', 'full'}, 'Missing Thunar result')
    for key in ('window', 'full'):
        proof = item['thunar'][key]
        require(set(proof) == {'area', 'file', 'player', 'fullscreen'} and proof['file'] is True
                and proof['player'] == 'mpv' and proof['fullscreen'] is (key == 'full'), 'Wrong file or player')
        geometry(proof['area'], proof['fullscreen'])


def marker_times(groups, audio):
    require(len(groups) == 8, 'Expected eight distinct stereo pulses or visible flashes')
    starts = []
    for index, (start, end, channel, peak) in enumerate(groups):
        require(integer(start, 0, 95000) and integer(end, start, start + 350)
                and (not starts or 500 <= start - starts[-1] <= 1800)
                and same(channel, index % 2 if audio else 0)
                and (integer(peak, 10, 32768) if audio else integer(peak, 185, 255)),
                'Unexpected marker time, channel or amplitude')
        starts.append(start)
    require(6400 <= starts[-1] - starts[0] <= 8500, 'Unrepresentative playback duration')
    return starts


def monitor(item, browser):
    require(set(item) == {'area', 'beacon', 'audio_blocks', 'light_samples', 'light_range', 'pulses', 'flashes'}
            and integer(item['light_samples'], 160, 9000) and integer(item['audio_blocks'], 350, 12000),
            'Insufficient audio or screen samples')
    geometry(item['area'], browser)
    x, y, w, h = item['area']
    scale = min(w / 320, h / 180)
    levels = item['light_range']
    require(same(item['beacon'], [round(x + w / 2 + 84.5 * scale), round(y + h / 2 - 41.5 * scale)])
            and len(levels) == 2 and integer(levels[0], 0, 155) and integer(levels[1], 185, 255),
            'Wrong beacon position or contrast')
    pulse = marker_times(item['pulses'], True)
    flashes = marker_times(item['flashes'], False)
    require(levels[1] == max(v[3] for v in item['flashes']), 'Inconsistent beacon peak')
    offsets = [a - v for a, v in zip(pulse, flashes, strict=True)]
    require(max(map(abs, offsets)) <= 200, 'Monitor and screen markers more than 200 ms apart')
    return offsets


def player(item, clip, mode):
    seek = mode == 'high10'
    expected = dict(schema=2, profile='high10' if seek else 'h264', size=[1280, 720], seconds=8, frames=240,
                    audio_hz=48000, encoder='libx264', requested='no' if mode == 'cpu' else 'auto',
                    hardware_encoding_tested=False, physical_verified=False, status='played')
    require(set(item) == set(expected) | {'sha256', 'player'} and same({k: item[k] for k in expected}, expected)
            and vm.valid_digest(item['sha256']) and (item['sha256'] != clip) == seek, 'Mismatched clip or mode')
    row = item['player']
    output = dict(decoders=['no'], vo='x11', ao='pipewire', codec='h264', pixel='yuv420p10' if seek else 'yuv420p',
                  audio='aac', paused=seek, fullscreen=seek, seeks=int(seek), end='eof')
    metrics = {'movie_ms', 'sound_ms', 'sync_p95_ms', 'sync_samples', 'frame_drops', 'decoder_drops'}
    require(set(row) == set(output) | metrics and same({k: row[k] for k in output}, output),
            'Wrong mpv outputs, software fallback or controls')
    sync = row['sync_p95_ms']
    require(integer(row['movie_ms'], 7800, 8100) and integer(row['sound_ms'], 7100, 8100)
            and integer(row['sync_samples'], 10 if seek else 100, 4000)
            and type(sync) in (float, int) and math.isfinite(sync) and 0 <= sync <= 200
            and integer(row['frame_drops'], 0, 239) and integer(row['decoder_drops'], 0, 239)
            and row['frame_drops'] + row['decoder_drops'] < 240, 'Incomplete mpv playback or excessive drift')
    return row['frame_drops'] + row['decoder_drops']


DECODER = dict(codec='h264', backend='FFmpeg', process='RDD', accelerated=False, events=[
    'FFmpegVideoDecoder::FFmpegVideoDecoder MIME video/avc Codec ID 27',
    'FFmpegVideoDecoder, init, IsHardwareAccelerated=false',
    'Initialising FFmpeg decoder',
    'Using preferred software codec h264',
])

STATES = {
    # play, pause, seek, reset, fullscreen changes, playing, ended, fullscreen
    'ready': (0, 0, 0, 0, 0, False, False, False),
    'play': (1, 0, 0, 0, 0, True, False, False),
    'pause': (1, 1, 0, 0, 0, False, False, False),
    'seek': (1, 1, 1, 0, 0, False, False, False),
    'full': (1, 1, 1, 0, 1, False, False, True),
    'reset': (1, 1, 1, 1, 1, False, False, True),
    'settled': (1, 1, 1, 1, 1, False, False, True),
    'end': (2, 2, 1, 1, 1, False, True, True),
    'exit': (2, 2, 1, 1, 2, False, True, False),
}


def firefox(item, restart=None):
    quick = restart == 'quick'
    expected = set(STATES) - ({'settled'} if quick else set())
    require(set(item) == {'states', 'decoder', 'monitor', 'idle_ms'}
            and (item['idle_ms'] is None if quick else integer(item['idle_ms'], 8000, 15000))
            and same(item['decoder'], DECODER) and set(item['states']) == expected,
            'Incomplete Firefox decoder trace or test')
    stages = item['states']
    for name, state in stages.items():
        events = 'play pause seek reset full playing ended fullscreen'.split()
        fixed = dict(zip(events, STATES[name], strict=True), width=1280, height=720, error=0)
        metrics = {'time', 'ready', 'first', 'last', 'presented', 'total', 'dropped'}
        if restart is not None:
            metrics.update(('resume', 'motion'))
            if name in ('end', 'exit'):
                require(integer(state.get('resume'), 1 if quick else 8000, 600 if quick else 20000)
                        and integer(state.get('motion'), 0, 8000),
                        'Firefox restart time outside the requested window')
            else:
                require(state.get('resume') is state.get('motion') is None, 'Unexpected early playback')
        require(set(state) == set(fixed) | metrics and same({k: state[k] for k in fixed}, fixed)
                and integer(state['time'], 0, 8000) and integer(state['ready'], 2, 4)
                and integer(state['total'], 0, 240) and integer(state['dropped'], 0, state['total'])
                and integer(state['presented'], 0, 240), 'Invalid Firefox state: ' + name)
        if state['presented']:
            require(integer(state['first'], 0, 8000) and integer(state['last'], state['first'], 8000),
                    'Wrong media timestamp')
        else:
            require(state['first'] is state['last'] is None, 'Unexpected frame at start')
    times = {stage: data['time'] for stage, data in stages.items()}
    require(times['ready'] == times['reset'] == 0 and (quick or times['settled'] == 0)
            and 500 <= times['play'] <= times['pause'] < 6000
            and abs(times['seek'] - times['pause'] - 2000) <= 5 and times['full'] == times['seek']
            and times['exit'] == times['end'] == 8000, 'Firefox did not pause, seek and restart')
    require(stages['play']['presented'] > 0 and stages['reset' if quick else 'settled']['ready'] >= 3
            and all(stages[name]['total'] <= 1 and stages[name]['presented'] <= 1
                    for name in ('reset', 'settled') if name in expected),
            'Expected a separate complete playback after seeking')
    end = stages['end']
    if restart is not None:
        require(all(stages['exit'][k] == end[k] for k in ('resume', 'motion')),
                'Firefox restart timestamps changed on fullscreen exit')
    require(239 <= end['total'] <= 240 and end['total'] - end['dropped'] >= 120
            and 100 <= end['presented'] <= 240 and end['first'] < 500 and end['last'] >= 7500
            and all(stages['exit'][k] == end[k] for k in ('total', 'dropped')), 'Incomplete Firefox playback')
    return end


def validate(data):
    fields = {'schema', 'suite', 'inputs', 'template', 'after', 'probe', 'boots', 'display', 'network', 'physical_linux'}
    cpus = restart = None
    if same(data['schema'], 2):
        fields.update(('cpus', 'restart'))
        cpus, restart = data.get('cpus'), data.get('restart')
        require(type(cpus) is int and cpus in (2, 4) and restart in ('quick', 'paused')
                and data['inputs'].get(FILES['firefox.html']) != LEGACY_PAGE,
                'Unknown CPU or replay mode')
    else:
        require(same(data['schema'], 1) and data['inputs'].get(FILES['firefox.html']) == LEGACY_PAGE,
                'Expected a historical page without restart timestamps')
    require(set(data) == fields and data['suite'] == 'video-desktop'
            and data['network'] is data['physical_linux'] is False and same(data['display'], list(SCREEN))
            and digests(data['inputs'], ui.scene_sources(data['inputs'], SOURCES)) and vm.valid_digest(data['probe'])
            and digests(data['template'], IMAGES) and data['template']['packages.lock'] == BASE
            and data['template'] == data['after'], 'Invalid trial, sources or changed system template')
    bios, uefi = data['boots']
    boot(bios, 'bios', cpus)
    boot(uefi, 'uefi', cpus)
    system, repeated = bios['system'], uefi['system']
    require(system['boot'] != repeated['boot'] and bios['after'] == uefi['before']
            and same(dict(system, boot=repeated['boot']), repeated), 'Expected two boots of the same desktop')
    return dict(mode='desktop', boots=2, thunar=2, physical_linux=False, display=data['display'],
                **playback(bios, cpus, restart))


def playback(session, cpus, restart):
    window = session['graphics']
    require(set(window) == {'auto', 'cpu', 'high10', 'monitor'}, 'Incomplete desktop video comparison')
    drops = {mode: player(window[mode], session['system']['clip'], mode) for mode in ('auto', 'cpu', 'high10')}
    end = firefox(session['firefox'], restart)
    timing = {} if restart is None else dict(cpus=cpus, restart=restart, resume_ms=end['resume'],
                                             first_motion_callback_ms=end['motion'])
    return dict(mpv_drops=drops, firefox_total=end['total'], firefox_dropped=end['dropped'],
                firefox_callbacks=end['presented'], audio_minus_screen_ms={
                    'mpv': monitor(window['monitor'], False),
                    'firefox': monitor(session['firefox']['monitor'], True),
                }, **timing)
