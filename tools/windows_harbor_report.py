"""Verify the original EXEs, decoded H.264 frames, AAC channels and timestamps for #87."""
import re
import struct

import arch_vm as vm
from arch_report import require, same, verify_blob
from windows_wind_report import ARCH, decode, fixed, integer, read, sha

FIXTURES = 'compat/windows/probes/harbor/'
PARTS = ('source.hpp', 'player.hpp', 'harbor.cpp')
PROGRAMS = ('Harbor', 'Beacon')
MANIFEST = '8facdde53f0d15276c3fddbabcd7ed7b54ad16c5735b749e48aaced67c5a78dd'
MOVIE = 'ae8a60cd624479fdfab516c234398650e39eb24e65b575e83b2f2154f83e1a45'
SOURCES = (*(FIXTURES + p for p in PARTS), 'tools/Build-WindowsHarbor.ps1', 'tools/Test-WindowsHarbor.ps1',
           'tools/arch_harbor.py', 'tools/windows_harbor_report.py', 'tools/windows_wind_report.py',
           'tools/arch_report.py', 'docs/windows-intro.md', 'arch/video/lighthouse.rs',
           'arch/airootfs/usr/local/lib/nekoos/graphics/video.py')


def saved(position):
    return sha(struct.pack('<II', 0x314b454e, position))


def cases():
    for arch in ARCH:
        for name in PROGRAMS:
            yield f'{arch}-{name}', arch, name


def manifest(raw):
    require(sha(raw) == MANIFEST, 'Wrong Harbor build, toolchain or source hashes')
    return decode(raw)


def verify_kit(base):
    data = manifest(read(base / 'manifest.json'))
    for part in PARTS:
        require(vm.sha256_file(vm.ROOT / FIXTURES / part) == data['sources'][part], 'Changed ' + part)
    for arch, targets in data['binaries'].items():
        folder = vm.safe_directory(base / arch / 'kit')
        require({p.name for p in folder.iterdir()} == set(targets), 'Unexpected Harbor kit contents')
        for name, digest in targets.items():
            raw = read(folder / name, 1048576)
            pe = int.from_bytes(raw[60:64], 'little')
            machine = b'\x4c\x01' if arch == 'x86' else b'\x64\x86'
            require(sha(raw) == digest and raw[:2] == b'MZ' and raw[pe:pe+6] == b'PE\0\0' + machine,
                    'Program or architecture mismatch')
    return data


def video(frames):
    require(type(frames) is list and len(frames) == 240, 'Expected exactly 240 decoded frames')
    first = frames[0][0]
    flashes = []
    for i, row in enumerate(frames):
        require(type(row) is list and len(row) == 12 and all(integer(x, 0, 255) for x in row[2:]),
                'Missing frame measurements')
        pts, duration, number, lamp, *cells = row
        require(integer(pts, -400000, 81000000) and integer(duration, 323333, 343334)
                and abs((pts-first)*3 - i*1000000) <= 30000 and abs(first) <= 400000,
                'Wrong video timestamp or duration')
        require(i == number == sum((v > 150) << bit for bit, v in enumerate(cells)),
                'Missing, repeated or altered frame number')
        require((lamp > 180) == (15 <= i % 30 <= 17), 'Missing or misplaced light')
        if i % 30 == 15:
            flashes.append(pts/10000)
    return flashes


def audio(chunks, peaks):
    require(type(chunks) is list and 1 <= len(chunks) <= 1200, 'Missing PCM timeline')
    first = chunks[0][0]
    samples = 0
    for pts, duration, count in chunks:
        require(integer(pts, -400000, 81000000) and integer(duration, 1, 10000000)
                and integer(count, 1, 48000) and abs(first) <= 400000
                and abs((pts-first)*48 - samples*10000) <= 480000
                and abs(duration*48-count*10000) <= 480000, 'Discontinuous audio clock')
        samples += count
    require(382080 <= samples <= 385920 and type(peaks) is list and 1 <= len(peaks) <= 8040,
            'Wrong decoded length')
    groups = []
    previous = -1
    for index, left, right in peaks:
        require(integer(index, previous+1, (samples-1)//48) and integer(left, 0, 32768)
                and integer(right, 0, 32768) and left+right > 0, 'Invalid or repeated PCM point')
        previous = index
        if max(left, right) <= 600:
            continue
        if not groups or index > groups[-1][1] + 3:
            groups.append([index, index, left, right])
        item = groups[-1]
        item[1] = index
        item[2] = max(left, item[2])
        item[3] = max(right, item[3])
    require(len(groups) == 8, 'Wrong number of stereo impulses')
    for i, (start, end, left, right) in enumerate(groups):
        primary, other = (right, left) if i % 2 else (left, right)
        require(75 <= end-start+1 <= 125 and primary > 600 and 5*other <= primary,
                'Wrong stereo channel, duration or crosstalk')
    return [first/10000 + g[0] for g in groups]


def decoded(row):
    fixed(row, dict(kind='clip'), ('first_us', 'decode_us', 'seek_us', 'frames', 'audio', 'peaks', 'seek'),
          'decoded output')
    require(integer(row['first_us'], 1) and integer(row['decode_us'], row['first_us'], 120000000)
            and integer(row['seek_us'], 1, 60000000), 'Invalid decode time')
    flashes = video(row['frames'])
    tones = audio(row['audio'], row['peaks'])
    offsets = [round(t-l, 4) for t, l in zip(tones, flashes, strict=True)]
    require(all(abs(n) <= 40 for n in offsets), 'Decoded audio/video drift exceeds 40 ms')
    first, final, pts = row['seek']
    require(integer(first, 0, 135) and integer(final, 135, 135) and integer(pts, 44990000, 45010000),
            'Wrong seek target')
    return offsets


def start(row, arch, title):
    require(same(row, dict(kind='start', bits=ARCH[arch], stream=PROGRAMS.index(title))),
            'Wrong program, architecture or source method')


def validate(data):
    fixed(data, dict(schema=1, suite='harbor-reference'), ('sources', 'kit', 'host', 'logs'), 'reference')
    require(set(data['sources']) == set(SOURCES) and all(vm.valid_digest(h) for h in data['sources'].values()),
            'Missing Harbor source hashes')
    kit = manifest(data['kit'].encode('ascii'))
    require(all(data['sources'][FIXTURES + p] == kit['sources'][p] for p in PARTS),
            'Wrong probe sources')
    host = data['host']
    fixed(host, dict(schema=1, suite='neko-harbor-windows-1', manifest=MANIFEST, clip=MOVIE),
          ('windows', 'samples'), 'Windows environment or MP4')
    require(re.fullmatch(r'10\.0\.\d{5}\.\d+', host['windows'])
            and set(host['samples']) == set(data['logs']) == {k for k, _, _ in cases()},
            'Missing original Windows trial')
    offsets = []
    for key, arch, title in cases():
        record = host['samples'][key]
        raw = data['logs'][key]
        require(type(raw) is str and raw.endswith('\n') and 0 < len(raw) <= 256 * 1024, 'Invalid Harbor log')
        fixed(record, dict(log=sha(raw.encode('ascii')), save=saved(1), exe=kit['binaries'][arch][title+'.exe']),
              ('time_ms',), 'original executable, save or log')
        header, row, reference, finish = map(decode, raw.splitlines())
        start(header, arch, title)
        offsets.extend(decoded(row))
        require(same(reference, dict(kind='reference', query=0, before=0x39517c, after=0x53e3ad, position=1))
                and same(finish, dict(kind='done', position=1)), 'Wrong transition or output capability')
        require(integer(record['time_ms'], 1, 90000)
                and (record['time_ms']+2)*1000 >= row['decode_us']+row['seek_us'], 'Wrong trial duration')
    return dict(mode='windows', programs=4, frames=960, impulses=len(offsets), seeks=4, saved=4,
                max_offset_ms=max(map(abs, offsets)), physical_output=False, input='internal')


def sources(data, commit):
    for path in SOURCES:
        verify_blob(commit, path, data['sources'][path])
