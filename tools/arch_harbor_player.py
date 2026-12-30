"""Verify the program, QMP, X11, save-file and audio observations for one Harbor launch."""
from bisect import bisect_right

import arch_harbor_plan as plan
import arch_harbor_signals as signals
from arch_report import require, same
import arch_vm as vm
import windows_harbor_report as ref
from windows_wind_report import fixed, integer

LIBRARIES = ['mf.dll', 'mfplat.dll', 'mfreadwrite.dll', 'winegstreamer.dll', 'winmm.dll']
DECODERS = ['libavcodec.so.63.1.102', 'libgstisomp4.so', 'libgstlibav.so', 'libgstvideoparsersbad.so',
            'libva.so.2.2400.0', 'winegstreamer.so']
ACCESS = {'silent': ['CAPTURE_DENIED', 'NO_DEVICE'], 'private': ['CAPTURE_DENIED', 'ONLY_VIRTUAL_OUTPUT']}
VIEWS = ('ready', 'game', 'moved')
HELD = ('paused', 'still', 'full', 'back', 'window')
CONTROL = ('ready', *HELD, 'later', 'game', 'moved')


def application(record, binaries, key, step, code):
    arch, name = key.split('-')
    exe = name + '.exe'
    original = {exe: binaries[arch][exe], 'Lighthouse.mp4': plan.DAMAGED if step == 'bad' else ref.MOVIE}
    start = int(step == 'again')
    if start:
        original['pier.sav'] = ref.saved(start)
    require(same(record['inputs'], original), 'Wrong game, movie or prior save')
    final = dict(original)
    if step in ('run', 'again', 'switch', 'private'):
        final['pier.sav'] = ref.saved(start + 1)
    tracks = dict(status=0, size=128, codecs=[]) if step == 'bad' else dict(
        status=0, size=1134388, codecs=['aac', 'h264'])
    # Byte-stream failures before decoder negotiation never reach mf.dll.
    libraries = LIBRARIES[1:] if code and name == 'Beacon' and step not in ACCESS else LIBRARIES
    output = record['output']
    fixed(output, dict(code=code, files=final, tracks=tracks, libraries=libraries, access=ACCESS.get(step, [])),
          ('log', 'time_ms'), f'{key}/{step} files, permissions, libraries or status')
    raw = output['log']
    require(type(raw) is str and raw.isascii() and raw.endswith('\n') and 0 < len(raw) <= 256 * 1024
            and integer(output['time_ms'], 1, 310000), 'Missing game log or elapsed time')
    first, *rows = map(ref.decode, raw.splitlines())
    ref.start(first, arch, name)
    require(rows, 'Program exited without result')
    return rows


def probe(record, binaries, pair, variant):
    step, key = pair.split('/')
    require(set(record) == {'inputs', 'output'}, 'Unexpected probe fields')
    url = key.endswith('-Harbor')
    old = variant in ('stock', 'control')
    if step in ('wine', 'bad') or (step == 'demux' and old):
        failure = ('open-url' if url else 'open-stream', 'c00d36bb')
    elif step == 'demux':
        failure = ('video-decoder' if url else 'audio-decoder', 'c00d5212')
    elif old:
        failure = ('h264' if url else 'aac', '8000ffff')
    else:
        failure = None
    rows = application(record, binaries, key, step, int(bool(failure)))
    if failure:
        require(same(rows, [dict(kind='error', stage=failure[0], hr=failure[1])]),
                f'Wrong negative result for {variant}/{pair}')
        return failure[0]
    clip, last = rows
    ref.decoded(clip)
    require(same(last, dict(kind='done', position=0)), 'Probe changed the game state')
    return 'decoded'


def timeline(rows, clip, step, duration):
    again = step == 'again'
    expected = ['focus', 'ready']
    if step == 'silent':
        require(same(rows[-1], dict(kind='error', stage='audio-device', hr='8000ffff')),
                'No-device case failed outside output initialization')
    else:
        expected.append('playing')
        if again:
            expected += ['paused', 'full', 'blur', 'focus', 'window', 'resumed', 'paused', 'seek', 'skip']
        else:
            expected.append('end')
        expected += ['game', 'moved', 'quit', 'blur']
        require(same(rows[-1], dict(kind='done', position=int(again)+1)), 'Wrong final position')
    times = [frame[0] for frame in clip['frames']]
    active = paused = full = losses = gains = paints = 0
    now = frame = gap = missed = presented = 0
    position = int(again)
    seen, pauses = [], []
    playing = False
    last = None
    for row in rows[:-1]:
        require(integer(row['us'], now, duration*1000), 'Game clock went backwards or exceeded elapsed time')
        now = row['us']
        if row['kind'] == 'present':
            require(set(row) == {'kind', 'frame', 'us', 'audio'} and playing and not paused and active
                    and integer(row['frame'], frame + 1, 239) and integer(row['audio'], 0, 81000000)
                    and bisect_right(times, row['audio']) - 1 == row['frame'],
                    'Missing audio cursor, repeated frame or wrong image for current time')
            missed += row['frame'] - frame - 1
            if last is not None:
                gap = max(gap, now-last)
            last, frame = now, row['frame']
            presented += 1
            continue
        name = row['name']
        require(row['kind'] == 'event' and len(seen) < len(expected) and name == expected[len(seen)],
                'Changed pause, focus, seek, skip or input sequence')
        seen.append(name)
        if name == 'focus':
            gains += 1
            active = 1
        elif name == 'blur':
            losses += 1
            active = 0
        elif name in ('full', 'window'):
            full = int(name == 'full')
        elif name == 'playing':
            playing = True
        elif name == 'paused':
            require(0 < frame < 135 and (not pauses or frame > pauses[-1]), 'No progress either side of pause')
            pauses.append(frame)
            paused = 1
            last = None
        elif name == 'resumed':
            paused = 0
        elif name == 'seek':
            frame = 135
            paused = 0
        elif name in ('end', 'skip'):
            require((135 <= frame < 239) if again else frame == 239, 'Wrong final frame before game')
            playing = False
        elif name == 'moved':
            position += 1
        fixed(row, dict(kind='event', name=name, frame=frame, position=position, losses=losses,
                        gains=gains, active=active, paused=paused, full=full), ('paints', 'us'), 'game state')
        require(integer(row['paints'], paints, 100000), 'Invalid paint counter')
        paints = row['paints']
    require(seen == expected, 'Truncated game log')
    return dict(presented=presented, skipped=missed, longest_us=gap, pauses=pauses)


def window(view, name, arch, state, step, pixels=True):
    label = f'Neko{name} x{ref.ARCH[arch]} {state}'
    fixed(view, dict(title=label), ('area', 'modules', 'pixels') if pixels else ('area', 'modules'), 'focused window')
    modules = view['modules']
    expected = {name+'.exe', *LIBRARIES, *DECODERS}
    sound = set(modules) - expected
    require(type(modules) is list and modules == sorted(set(modules)) and expected <= set(modules)
            and sound <= {'winealsa.so', 'winepulse.so'}, 'Wrong X11 owner or decoder modules')
    if step in ACCESS:
        require('winepulse.so' not in sound, 'Private client used a shared audio server')
        if state != 'ready':
            require(sound == {'winealsa.so'}, 'No dedicated sound driver')
    elif state != 'ready':
        require('winepulse.so' in sound, 'No Pulse driver in playback window')
    x, y, w, h = view['area']
    require(integer(x, 0, 1280) and integer(y, 0, 800) and integer(w, 640, 1280)
            and integer(h, 360, 800) and x+w <= 1280 and y+h <= 800, 'Window outside display')


def inspect(row, frame, position):
    require(set(row) == {'screen_sha256', 'image_sha256', 'bits', 'lamps', 'sky'}
            and all(vm.valid_digest(row[k]) for k in ('screen_sha256', 'image_sha256')),
            'Missing rendered image')
    for key, count in (('bits', 8), ('lamps', 9), ('sky', 3)):
        require(type(row[key]) is list and len(row[key]) == count
                and all(integer(v, 0, 0xffffff) for v in row[key]), 'Invalid screen samples')
    if frame is not None:
        greens = [(v >> 8) & 255 for v in row['bits']]
        require(all(g < 115 or g > 180 for g in greens)
                and sum((g > 150) << i for i, g in enumerate(greens)) == frame, 'Wrong visible frame')
        if frame == 0:
            require(row['sky'] == [16774088, 3028321, 3494268], 'Wrong first picture')
    else:
        require(row['sky'] == [13407668, 3028321, 3494268]
                and row['lamps'] == [0x53e3ad]*position + [0x39517c]*(9-position), 'Wrong visible game state')
    return row['image_sha256']


def screens(record, key, step, stats):
    arch, name = key.split('-')
    views = record['views']
    stages = CONTROL if step == 'again' else (('ready',) if step == 'silent' else VIEWS)
    require(set(views) == set(stages), 'Missing game screens')
    standard = views['ready']['area']
    require(same(standard[2:], [640, 360]), 'Unexpected window size')
    hashes = {}
    for stage in stages:
        view = views[stage]
        state = 'paused' if stage in (*HELD, 'later') else stage
        window(view, name, arch, state, step)
        target = [0, 0, 1280, 800] if stage in ('full', 'back') else standard
        require(same(view['area'], target), 'Wrong full screen or restored size')
        frame = None
        if stage == 'ready':
            frame = 0
        if state == 'paused':
            frame = stats['pauses'][int(stage == 'later')]
        position = int(step == 'again') + int(stage == 'moved')
        hashes[stage] = inspect(view['pixels'], frame, position)
    if step == 'again':
        require(hashes['paused'] == hashes['still'] == hashes['window'] != hashes['later']
                and hashes['full'] == hashes['back'] != hashes['window']
                and record['other'] == 'neko - Thunar', 'Changed paused frame or missing Alt+Tab')
        window(record['seek'], name, arch, 'seek', step, pixels=False)
        require(same(record['seek']['area'], standard), 'Changed window after seek')
    if step != 'silent':
        require(hashes['game'] != hashes['moved'], 'No visible input')
    return hashes


def play(record, binaries, pair):
    key, step = pair.split('/')
    extras = {'again': {'other', 'seek', 'signals'}, 'run': {'signals'}, 'switch': {'signals'}}
    require(set(record) == {'inputs', 'views', 'output'} | extras.get(step, set()), 'Unexpected launch fields')
    clip, *rows = application(record, binaries, key, step, int(step == 'silent'))
    offsets = ref.decoded(clip)
    stats = timeline(rows, clip, step, record['output']['time_ms'])
    stats['decoded_ms'] = max(map(abs, offsets))
    stats['views'] = screens(record, key, step, stats)
    if 'signals' in record:
        stats['signals'] = signals.analyze(record['signals'], record['views']['ready']['area'], step)
    return stats
