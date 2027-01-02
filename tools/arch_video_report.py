"""Verify the codec comparison as data only, including every frame and every playback path."""
import math
import re

import arch_graphics_test as ui
from arch_report import require, same, verify_blob
import arch_vm as vm

BENCH = 'tools/arch_video_bench.py'
INPUTS = (BENCH, 'tools/arch_video_test.py', 'tools/arch_video_report.py', 'tools/arch_report.py',
          'tools/arch_vm.py', 'tools/arch_update.py', 'tools/arch_graphics_test.py',
          'scripts/arch.sh', 'scripts/arch-build-root.sh', 'arch/packages.x86_64',
          'arch/video/lighthouse.rs', 'arch/graphics/probe.rs', 'arch/graphics/build.sh', ui.NVML, ui.OUTPUTS, *ui.WINDOW_INPUTS,
          'arch/graphics/scene.rs', *('arch/graphics/scene/' + name + '.rs'
                                      for name in ('draw', 'gpu', 'sdl', 'usage')),
          *(ui.OVERLAY + path for path in ui.VIDEO_FILES))
BASE = 'f534ab0320643eb1310e8745f5be0d6ef570c80032705152d0860c4e086a24b4'
RAW = dict(rgb='33d26f79c611667529859d64b2b85e9f867cd5e75c5ea2eb0d089ff46c52b3dd',
           pcm='325faa0b858900a65d6699d8078de92f4d246dd85dde1f1ee0f35b70887e01e6')
VERSIONS = dict(ffmpeg='2:9.0.2-1', mpv='1:0.41.0-6', x264='3:0.165.r3222.b35605a-2',
                x265='4.3-1', **{'svt-av1': '4.2.0-1'})
FORMATS = {
    # bitstream, profile, stored pixel format, comparison format, software encoder
    'h264': ('h264', 'High', 'yuv420p', 'nv12', 'libx264'),
    'high10': ('h264', 'High 10', 'yuv420p10le', 'p010le', 'libx264'),
    'hevc': ('hevc', 'Main 10', 'yuv420p10le', 'p010le', 'libx265'),
    'av1': ('av1', 'Main', 'yuv420p', 'nv12', 'libsvtav1'),
}
REFUSED = 'Bit depth 10 with this chroma format is not supported.'


def sources(data, commit):
    for name in ui.scene_sources(data['inputs'], INPUTS):
        verify_blob(commit, name, data['inputs'][name])


def integer(value, low, high):
    return type(value) is int and low <= value <= high


def peak(cost, index):
    readings = [row[index] for row in cost['samples'] if row[index] is not None]
    return max(readings) if readings else None


def cost(entry, hardware):
    require(set(entry) == {'wall_us', 'cpu_us', 'samples'} and integer(entry['wall_us'], 1, 180000000)
            and integer(entry['cpu_us'], 1, 3600000000), 'Invalid elapsed or child CPU time')
    rows = entry['samples']
    require(isinstance(rows, list) and len(rows) <= 2000 and (hardware or not rows), 'Unexpected sensor data')
    previous = -1
    for row in rows:
        require(isinstance(row, list) and len(row) == 5 and integer(row[0], previous + 1, entry['wall_us'] // 1000),
                'Invalid or repeated sensor time')
        require(all(v is None or integer(v, 0, limit) for v, limit in zip(row[1:], (100, 100, 1000000, 150000))),
                'Invalid sensor sample')
        previous = row[0]


def power(entry):
    """Trapezoids on observed intervals only. Never extrapolate gaps or missing endpoints."""
    microjoules = 0
    covered = 0
    for left, right in zip(entry['samples'], entry['samples'][1:]):
        dt = right[0] - left[0]
        if 0 < dt <= 500 and left[3] is not None and right[3] is not None:
            microjoules += dt * (left[3] + right[3]) / 2
            covered += dt
    return dict(observed_j=round(microjoules / 1000000, 3) if covered else None, covered_ms=covered)


def stream(key):
    codec, name, stored, _, _ = FORMATS[key]
    return [dict(codec_name=codec, profile=name, width=1280, height=720, sample_aspect_ratio='1:1',
                 pix_fmt=stored, color_space='bt709', r_frame_rate='30/1', start_time='0.000000',
                 duration='8.000000', nb_frames='240'),
            dict(codec_name='aac', profile='LC', sample_rate='48000', channels=2, r_frame_rate='0/0',
                 start_time='0.000000', duration='8.000000', nb_frames='376')]


def markers(item):
    require(item['frame_numbers'] == bytes(range(240)).hex() and
            same(item['flashes'], [i for i in range(240) if 15 <= i % 30 <= 17]), 'Missing frame code or beacon')
    pulses = item['pulses']
    require(isinstance(pulses, list) and len(pulses) == 8, 'Expected eight distinct stereo pulses')
    for n, pulse in enumerate(pulses):
        require(isinstance(pulse, list) and len(pulse) == 5 and same(pulse[:2], [n, n % 2])
                and integer(pulse[2], 23904, 24096) and integer(pulse[3], 28704, 28896)
                and integer(pulse[4], 3000, 4800), 'Stereo pulse displaced, missing or in wrong channel')


def decoded(data, key, hardware, cuda=False):
    codec, _, _, pixel, _ = FORMATS[key]
    name = codec + '_cuvid' if cuda else 'libdav1d' if codec == 'av1' else codec
    require(set(data) == {'decoder', 'pixel', 'timebase', 'cost', 'hashes'} and data['decoder'] == name
            and data['pixel'] == pixel and data['timebase'] == '1/30', 'Unexpected decoding path')
    cost(data['cost'], hardware)
    hashes = data['hashes']
    require(isinstance(hashes, list) and len(hashes) == 240 and all(vm.valid_digest(h) for h in hashes)
            and len(set(hashes)) == 240, 'Repeated or absent video frames')


def played(item, key, hardware, requested, *, vo='null'):
    require(set(item) == {'method', 'player', 'cost'} and item['method'] == requested, 'Wrong comparison order')
    cost(item['cost'], hardware)
    row = item['player']
    gpu = requested in ('auto', 'nvdec-copy') and key != 'high10'
    pixel = FORMATS[key][3 if gpu else 2].removesuffix('le')
    expected = dict(decoders=['nvdec-copy' if gpu else 'no'], vo=vo, ao='null', codec=FORMATS[key][0],
                    pixel=pixel, audio='aac', paused=False, fullscreen=False, seeks=0, end='eof')
    metrics = {'movie_ms', 'sound_ms', 'sync_p95_ms', 'sync_samples', 'frame_drops', 'decoder_drops'}
    require(set(row) == set(expected) | metrics and same({k: row[k] for k in expected}, expected),
            'Wrong player decoder, output or fallback')
    require(integer(row['movie_ms'], 7800, 8100) and integer(row['sound_ms'], 7100, 8100)
            and integer(row['frame_drops'], 0, 239) and integer(row['decoder_drops'], 0, 239)
            and integer(row['sync_samples'], 1, 4000) and type(row['sync_p95_ms']) in (int, float)
            and math.isfinite(row['sync_p95_ms']) and 0 <= row['sync_p95_ms'] <= 8000
            and 7400000 <= item['cost']['wall_us'] <= 120000000, 'Incomplete playback observation')
    return row['frame_drops'] + row['decoder_drops']


def clip(item, key, hardware, encoded):
    fields = {'encoder', 'streams', 'cost', 'bytes', 'sha256', 'frame_numbers', 'flashes', 'pulses', 'cpu'}
    if hardware:
        fields.add('cuda')
    if not encoded:
        fields.add('playbacks')
    encoder = key + '_nvenc' if encoded else FORMATS[key][4]
    require(set(item) == fields and item['encoder'] == encoder and vm.valid_digest(item['sha256'])
            and integer(item['bytes'], 1001, 16 * 1024**2 - 1) and same(item['streams'], stream(key)),
            'Wrong codec, dimensions, colour format or duration for ' + key)
    cost(item['cost'], hardware)
    markers(item)
    decoded(item['cpu'], key, hardware)
    if hardware:
        if key == 'high10':
            require(item['cuda'] == REFUSED, 'Missing the H.264 High 10 negative control')
        else:
            decoded(item['cuda'], key, True, True)
            require(item['cpu']['hashes'] == item['cuda']['hashes'], 'Different decoder output')
    if encoded:
        require((peak(item['cost'], 1) or 0) > 0, 'No encoder engine activity during ' + key)
        return 0
    methods = ['auto', 'no', 'nvdec-copy', 'nvdec-copy', 'no'] if hardware else ['no']
    plays = item['playbacks']
    require(isinstance(plays, list) and len(plays) == len(methods), 'Missing paired playback')
    drops = sum(played(row, key, hardware, method) for row, method in zip(plays, methods))
    if hardware and key != 'high10':
        require(all((peak(row['cost'], 2) or 0) > 0 for row in plays if row['method'] != 'no'),
                'No decoder engine activity during playback of ' + key)
    return drops


def validate(data):
    require(set(data) == {'schema', 'suite', 'mode', 'network', 'display', 'physical_linux',
                          'probe', 'inputs', 'template', 'measurements'}
            and same(data['schema'], 1) and data['suite'] == 'video-codecs' and data['mode'] in ('cpu', 'wsl-rtx3050')
            and data['network'] is data['display'] is data['physical_linux'] is False,
            'Invalid video trial or exaggerated hardware claim')
    hardware = data['mode'] == 'wsl-rtx3050'
    require(vm.valid_digest(data['probe']) and data['template'] == BASE
            and set(data['inputs']) == set(ui.scene_sources(data['inputs'], INPUTS))
            and all(vm.valid_digest(h) for h in data['inputs'].values()), 'Changed video trial inputs')
    record = data['measurements']
    require(set(record) == {'versions', 'sources', 'software', 'hardware', 'device', 'av1_nvenc'}
            and record['versions'] == VERSIONS and record['sources'] == RAW
            and set(record['software']) == set(FORMATS), 'Unexpected clip sources or versions')
    card = record['device']
    if hardware:
        require(set(card) == {'name', 'driver', 'pci'} and card['name'] == 'NVIDIA GeForce RTX 3050 Laptop GPU'
                and card['pci'] == '0x25a210de' and re.fullmatch(r'[0-9]{3}\.[0-9]{1,3}(?:\.[0-9]+)?', card['driver'])
                and set(record['hardware']) == {'h264', 'hevc'}
                and record['av1_nvenc'] == 'Codec not supported', 'Unexpected GPU or codec support')
    else:
        require(card is None and record['av1_nvenc'] is None and record['hardware'] == {},
                'Unexpected GPU data on software control')
    identifiers = set()
    drops = 0
    for source in ('software', 'hardware'):
        for key, item in record[source].items():
            drops += clip(item, key, hardware, source == 'hardware')
            require(item['sha256'] not in identifiers, 'Clips must be distinct')
            identifiers.add(item['sha256'])
    return dict(mode=data['mode'], clips=len(identifiers), playbacks=20 if hardware else 4,
                matched_frames=1200 if hardware else 0, checked_frames=240 * len(identifiers),
                encoding=sorted(record['hardware']), playback_drops=drops, physical_linux=False, display=False)
