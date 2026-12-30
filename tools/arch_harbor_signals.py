"""Reconstruct the timestamped flashes and stereo signals. Never offset or interpolate a missing event."""
import arch_vm as vm
from arch_report import require
from arch_video_desktop_guest import clusters
from windows_wind_report import fixed, integer

PRIMARY = 'alsa_output.pci-0000_00_1b.0.analog-stereo'
SECONDARY = 'alsa_output.pci-0000_00_1a.0.analog-stereo'


def trace(rows, audio, limit=9000):
    require(type(rows) is list and 2 <= len(rows) <= limit, 'Missing signal trace')
    end = 0
    worst = 0
    for row in rows:
        require(type(row) is list and len(row) == (3 if audio else 2) and integer(row[0], end, 78000)
                and all(integer(x, 0, 32768 if audio else 255) for x in row[1:]), 'Bad level or timestamp')
        if end:
            worst = max(worst, row[0] - end)
        end = row[0]
    return worst


def bursts(rows):
    return clusters(((t, int(r > l), max(l, r)) for t, l, r in rows if max(l, r) > 600), 200)


def ordered(rows):
    return len(rows) == 8 and all(channel == i % 2 for i, (_, _, channel, _) in enumerate(rows))


def analyze(data, area, step):
    x, y, w, h = area
    scale = min(w // 320, h // 180)
    point = [x + (w - scale*320)//2 + 244*scale + scale//2, y + (h - scale*180)//2 + 48*scale + scale//2]
    fixed(data, dict(area=area, beacon=point), ('audio', 'lights', 'change'), 'observation region')
    audio, lights, change = data['audio'], data['lights'], data['change']
    require(type(audio) is list and len(audio) == 2, 'Expected two isolated monitor channels')
    gaps = [trace(rows, True) for rows in audio]
    light_gap = trace(lights, False)
    flashes = clusters(((t, 0, v) for t, v in lights if v >= 185), 120)
    outs = [bursts(rows) for rows in audio]
    pulses = sorted(outs[0] + outs[1])
    peak = max(max(l, r) for rows in audio for _, l, r in rows)
    stats = dict(counts=list(map(len, outs)), flashes=len(flashes), max_audio_gap_ms=gaps,
                 max_screen_gap_ms=light_gap, peak=peak, offsets_ms=[], failures=[])
    if step != 'switch':
        require(change is None, 'Unexpected route change')
    if step == 'again':
        require(all(len(rows) >= 90 and rows[-1][0] - rows[0][0] >= 1000 for rows in (*audio, lights)),
                'Pause measurement too short')
        require(not pulses and peak == 0, 'Non-silent output during pause')
        return stats
    require(step in ('run', 'switch') and all(len(rows) >= 500 for rows in (*audio, lights)),
            'Incomplete playback observation')
    failures = stats['failures']
    if step == 'switch':
        fixed(change, dict(before=PRIMARY, after=SECONDARY), ('at', 'completed', 'stream'), 'sink change')
        require(integer(change['at'], 1) and integer(change['completed'], change['at'], 75000)
                and integer(change['stream'], 1, 0xffffffff), 'Wrong audio route timestamps')
        if not (len(outs[0]) == 3 and len(outs[1]) == 5 and outs[0][-1][1] < change['at']
                and change['completed'] < outs[1][0][0]):
            failures.append('switch')
        stats['route_ms'] = change['completed'] - change['at']
    elif outs[1]:
        failures.append('extra-output')
    if not ordered(pulses):
        failures.append('stereo')
    if len(flashes) != 8:
        failures.append('lights')
    if len(pulses) == len(flashes) == 8:
        offsets = [tone[0] - light[0] for tone, light in zip(pulses, flashes, strict=True)]
        stats['offsets_ms'] = offsets
        if any(abs(x) > 100 for x in offsets):
            failures.append('sync')
    return stats


def dedicated(data):
    require(set(data) == {'frames', 'sha256', 'before', 'after', 'peaks'} and vm.valid_digest(data['sha256'])
            and integer(data['frames'], 360000, 48000*90)
            and integer(data['before'], 0, data['frames']*4 + 44)
            and integer(data['after'], data['before'], data['frames']*4 + 44), 'Wrong virtual card recording')
    levels = data['peaks']
    trace(levels, True, 18000)
    require(all(t % 5 == 0 and t*48 < data['frames'] and l+r > 0 for t, l, r in levels)
            and all(b[0] > a[0] for a, b in zip(levels, levels[1:])), 'Invalid virtual card samples')
    require(levels[0][0]*192 + 44 >= data['after'], 'Secondary card active before grant')
    hits = bursts(levels)
    require(ordered(hits) and all(5 * min(l, r) <= max(l, r) for _, l, r in levels if max(l, r) > 600),
            'Missing or mixed private stereo output')
    return [p[0] for p in hits]
