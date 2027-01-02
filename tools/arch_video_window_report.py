"""Replay the private X11 mpv experiment as data, without opening a display or GPU."""
import re

import arch_graphics_test as ui
from arch_report import require, same, verify_blob
import arch_video_report as video
from arch_video_window_guest import ORDER
import arch_vm as vm
import arch_wsl_report as wsl

GUEST = 'tools/arch_video_window_guest.py'
SOURCES = tuple(dict.fromkeys((*video.INPUTS, GUEST, 'tools/arch_video_window.py',
                              'tools/arch_video_window_report.py', 'tools/arch_wsl_display.py',
                              'tools/arch_wsl_report.py', 'tools/arch_gpu_report.py')))
TOOLS = ('bwrap', 'xauth', 'Xvfb')
BRIDGE = ('libcuda.so.1', 'libnvcuvid.so.1', 'libnvidia-ml.so.1', 'nvidia-smi')
SUITE = 'video-wsl-window'
PLATFORM = dict(environment='wsl2', screen=[1280, 800], video=[0, 40, 1280, 720],
                output='x11', audio='null', network=False, host_display=False, physical_linux=False,
                idle_cuda_context=True)


def sources(data, commit):
    for name in ui.window_inputs(data['inputs'], SOURCES):
        verify_blob(commit, name, data['inputs'][name])


def marker(raw):
    """Two mint caps, eight red levels for the frame number and the lamp's green channel."""
    if len(raw) != 15:
        return None
    for red, green, blue in (raw[:3], raw[3:6]):
        if not (45 <= red <= 135 and green >= 185 and 150 <= blue <= 250):
            return None
    if any(100 < red < 190 for red in raw[6:14]):
        return None
    number = sum((red >= 190) << i for i, red in enumerate(raw[6:14]))
    if number >= 240:
        return None
    return number, raw[14] > 200


def scanout(rows, duration):
    require(type(rows) is list and 200 <= len(rows) <= 240, 'Too few or too many observed frame changes')
    previous, first, stamp = -1, None, -1
    flashes = set()
    for row in rows:
        require(type(row) is list and len(row) == 2 and video.integer(row[0], stamp + 1, duration)
                and isinstance(row[1], str) and re.fullmatch('[a-f0-9]{30}', row[1]),
                'Invalid window sample')
        seen = marker(bytes.fromhex(row[1]))
        require(seen is not None, 'Invalid frame marker')
        number, on = seen
        require(previous < number <= previous + 12 and on == (15 <= number % 30 <= 17),
                'Unexpected frame order or beacon state')
        if on:
            flashes.add(number // 30)
        if first is None:
            require(number <= 5, 'Missing the start of playback')
            first = row[0]
        previous, stamp = number, row[0]
    require(previous >= 234 and 7300 <= stamp - first <= 10000 and flashes == set(range(8)),
            'Missing playback interval, last frame or flash')
    return len(rows)


def playback(run, key, method, digest):
    require(set(run) == {'clip', 'sha256', 'method', 'player', 'cost', 'display'}
            and run['clip'] == key and run['sha256'] == digest, 'Wrong playback source')
    item = {k: run[k] for k in ('method', 'player', 'cost')}
    drops = video.played(item, key, True, method, vo='x11')
    cost = item['cost']
    duration = cost['wall_us'] // 1000
    count = scanout(run['display'], duration)
    # nvidia-smi is adapter-wide. Do not assign other activity to this player.
    # Require coverage of the playback and two quiet software controls.
    samples = cost['samples']
    require(len(samples) >= 20 and samples[0][0] <= 750 and samples[-1][0] >= duration - 750
            and all(b[0] - a[0] <= 750 for a, b in zip(samples, samples[1:]))
            and all(row[1] == 0 and row[2] is not None for row in samples),
            'Missing video engine data, encoder activity or sensor gap')
    peak = video.peak(cost, 2)
    hardware = method == 'auto' and key == 'h264'
    if hardware:
        begin, end = run['display'][0][0], run['display'][-1][0]
        active = [t for t, _, dec, *_ in samples if begin <= t <= end and dec > 0]
        require(len(active) >= 3 and active[-1] - active[0] >= 4000,
                'No sustained decoder activity during visible playback')
    else:
        require(peak == 0, 'Decoder activity in a software control')
    return dict(clip=key, requested=method, decoder=item['player']['decoders'][0], peak_decode=peak,
                observed_frames=count, drops=drops, cpu_ms=round(cost['cpu_us'] / 1000), power=video.power(cost))


def validate(data):
    require(set(data) == {'schema', 'suite', 'platform', 'inputs', 'template', 'probe',
                          'host_tools', 'bridge', 'measurements'}
            and same(data['schema'], 1) and data['suite'] == SUITE and same(data['platform'], PLATFORM)
            and data['template'] == video.BASE and data['probe'] == wsl.reviewed_helpers(data['inputs'])['64'],
            'Wrong video window profile, probe or platform')
    ui.digests(data['inputs'], SOURCES)
    ui.digests(data['host_tools'], TOOLS)
    ui.digests(data['bridge'], BRIDGE)
    result = data['measurements']
    require(set(result) == {'versions', 'device', 'sources', 'clips', 'runs'}
            and result['versions'] == video.VERSIONS and result['sources'] == video.RAW
            and set(result['clips']) == {'h264', 'high10'} and type(result['runs']) is list
            and len(result['runs']) == len(ORDER), 'Wrong clips or player versions')
    card = result['device']
    require(set(card) == {'name', 'driver', 'pci'} and card['name'] == 'NVIDIA GeForce RTX 3050 Laptop GPU'
            and card['pci'] == '0x25a210de' and re.fullmatch(r'[0-9]{3}\.[0-9]{1,3}(?:\.[0-9]+)?', card['driver']),
            'Unexpected GPU or driver')
    hashes = {}
    for key, clip in result['clips'].items():
        require(set(clip) == {'encoder', 'streams', 'cost', 'bytes', 'sha256',
                              'frame_numbers', 'flashes', 'pulses'}
                and clip['encoder'] == 'libx264' and vm.valid_digest(clip['sha256'])
                and video.integer(clip['bytes'], 1001, 16 * 1024**2 - 1)
                and same(clip['streams'], video.stream(key)), 'Unexpected window test file')
        video.cost(clip['cost'], True)
        video.markers(clip)
        hashes[key] = clip['sha256']
    require(hashes['h264'] != hashes['high10'], 'Expected two distinct profiles')
    rows = [playback(row, key, method, hashes[key])
            for row, (key, method) in zip(result['runs'], ORDER, strict=True)]
    first, last = result['runs'][1], result['runs'][-1]
    require(not same(first['display'], last['display']) and not same(first['cost'], last['cost']),
            'Copied result instead of a separate return to NVDEC')
    return dict(result='observed', suite=SUITE, driver=card['driver'], runs=rows,
                fallback=True, resumed_nvdec=True, physical_linux=False, host_display=False, audio_output=False)
