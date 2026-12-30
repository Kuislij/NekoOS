"""Verify the original Wind executables, Windows reference and graphics observations for #33."""
import hashlib
import json
import re

import arch_vm as vm
from arch_report import object_fields, require, same, verify_blob
import windows_wind_pixels as colors

FIXTURES = 'compat/windows/probes/wind/'
PARTS = ('scene.hpp', 'device.hpp', 'nine.hpp', 'eleven.hpp', 'twelve.hpp', 'wind.hlsl', 'wind.cpp')
SOURCES = (*(FIXTURES + p for p in PARTS), 'tools/Build-WindowsWind.ps1', 'tools/Test-WindowsWind.ps1',
           'tools/windows_wind_pixels.py', 'tools/windows_wind_report.py', 'tools/arch_wind.py')
ARCH = {'x86': 32, 'x64': 64}
APIS = (9, 11, 12)
FIRST = ('window', 'input', 'size', 'full', 'back')
NEXT = ('again',)
SAVE = hashlib.sha256(b'Wind1:lamp=1;right=1\n').hexdigest()
MANIFEST = 'e0c442a860ac5720b229b85e7e87d4d8946fedc4cec9cf69ea184cfe31fd9151'
OCCLUDED = 0x087A0001


def integer(n, low=0, high=2**63-1):
    return type(n) is int and low <= n <= high


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def read(path, limit=65536):
    require(vm.safe_regular(path).st_size <= limit, 'Oversized input ' + path.name)
    raw = vm.read_regular(path)
    require(0 < len(raw) <= limit, 'Invalid file size ' + path.name)
    return raw


def decode(raw):
    return json.loads(raw, object_pairs_hook=object_fields)


def manifest(raw):
    require(sha(raw) == MANIFEST, 'Wrong Wind build or toolchain')
    data = decode(raw)
    require(data['suite'] == 'neko-wind-1' and integer(data['schema'], 1, 1)
            and set(data['sources']) == set(PARTS) and set(data['binaries']) == set(ARCH)
            and all(set(v) == {f'Wind{api}.exe' for api in APIS} for v in data['binaries'].values()),
            'Wrong set of original Windows binaries')
    return data


def verify_kit(base):
    data = manifest(read(base / 'manifest.json'))
    for part in PARTS:
        require(vm.sha256_file(vm.ROOT / FIXTURES / part) == data['sources'][part], 'Changed ' + part)
    for arch, targets in data['binaries'].items():
        folder = vm.safe_directory(base / arch / 'kit')
        require({p.name for p in folder.iterdir()} == set(targets), 'Unexpected Wind kit contents')
        for name, digest in targets.items():
            raw = read(folder / name, 1048576)
            pe = int.from_bytes(raw[60:64], 'little')
            machine = b'\x4c\x01' if arch == 'x86' else b'\x64\x86'
            require(sha(raw) == digest and raw[:2] == b'MZ' and raw[pe:pe+6] == b'PE\0\0' + machine,
                    'Changed Wind program or architecture')
    return data


def selectors(nvidia):
    for arch in ARCH:
        for api in APIS:
            yield f'{arch}-{api}-reference', arch, api, 'reference'
            if api != 9:
                for mode in ('warp', 'nvidia') if nvidia else ('warp',):
                    yield f'{arch}-{api}-reference-{mode}', arch, api, mode


def size(stage, display):
    return display if stage in ('full', 'back') else [800, 450] if stage == 'size' else [640, 360]


def fixed(row, expected, other, what):
    require(set(row) == set(expected) | set(other)
            and same({k: row[k] for k in expected}, expected), 'Wrong ' + what)


def startup(row, arch, api, mode, again):
    focus = 'desktop' if mode == 'guest' else 'messages' if api == 9 else 'private'
    fixed(row, dict(kind='startup', api=api, bits=ARCH[arch], mode=mode, focus_test=focus,
                    load=int(again), feature=0 if api == 9 else 0xb000),
          ('vendor', 'device', 'name', 'driver', 'software_flag', 'init_us', 'device_us', 'first_us', 'present'),
          'API, feature level, bitness, focus method or restart')
    require(integer(row['first_us'], 1, 120_000_000) and integer(row['init_us'], 1)
            and integer(row['device_us'], 1) and row['init_us'] + row['device_us'] < row['first_us']
            and type(row['name']) is str and 0 < len(row['name']) <= 256
            and integer(row['vendor'], 0, 0xffffffff) and integer(row['device'], 0, 0xffffffff)
            and integer(row['driver'], -2**63) and integer(row['software_flag'], 0, 1),
            'Wrong adapter or time to first Present')
    require(integer(row['present']) and row['present'] in (0, OCCLUDED)
            and (not row['present'] or focus == 'private'), 'Failed or unexpected occluded presentation')


def sequence(row, allow_occluded, *, guest=False):
    fixed(row, dict(kind='sequence'), ('interval_us', 'occluded', 'working_set', 'private', 'peak'), 'sample fields')
    require(type(row['interval_us']) is list and len(row['interval_us']) == 120
            and all(integer(v, 1, 25_000_000) for v in row['interval_us'])
            and integer(row['occluded'], 0, 120 if allow_occluded else 0)
            and integer(row['working_set'], 1) and integer(row['peak'], row['working_set'])
            # Wine can return zero for PrivateUsage. Require smaps_rollup in the VM verifier.
            and integer(row['private'], 0 if guest else 1), 'Missing frames or memory counters')


def trace(text, arch, api, mode, again, display):
    require(type(text) is str and text.endswith('\n') and len(text) <= 32768, 'Invalid Wind log')
    start, times, *body, last = map(decode, text.splitlines())
    startup(start, arch, api, mode, again)
    sequence(times, start['focus_test'] == 'private', guest=mode == 'guest')
    require(last == {'kind': 'done'}, 'Incomplete Wind log')
    if not again:
        require(same(body.pop(1), dict(kind='audio', operation='write' if mode == 'guest' else 'query', result=0)),
                'WaveOut failed')
    frames = {}
    for step, row in zip(NEXT if again else FIRST, body, strict=True):
        w, h = size(step, display)
        sent = step not in ('window', 'again')
        fields = dict(kind='frame', stage=step, width=w, height=h, right=int(step != 'window'),
                      clicks=int(sent), lamp=int(step != 'window'), text='aф' if sent else '',
                      active=1, present=start['present'])
        fixed(row, fields, ('readback_us', 'save_us', 'losses', 'gains'), 'window, input or presentation ' + step)
        require(integer(row['readback_us'], 1) and integer(row['save_us'], 1)
                and integer(row['losses']) and integer(row['gains'], 1)
                and row['losses'] + 1 == row['gains'], 'Missing focus or timing event')
        frames[step] = row
    if not again:
        require(frames['back']['losses'] > frames['full']['losses'], 'No loss and recovery of focus')
    return start, times, frames


def same_device(a, b):
    return all(a[k] == b[k] for k in ('vendor', 'device', 'name', 'driver', 'software_flag', 'feature'))


def driver_version(value):
    return '.'.join(str((value >> shift) & 65535) for shift in (48, 32, 16, 0))


def windows_adapter(start, devices):
    if start['mode'] == 'warp':
        require(start['software_flag'] and (start['vendor'], start['device']) == (0x1414, 0x8c)
                and start['name'] == 'Microsoft Basic Render Driver', 'Expected WARP')
    else:
        matches = [d for d in devices if (d['vendor'], d['device']) == (start['vendor'], start['device'])]
        require(len(matches) == 1 and not start['software_flag']
                and (start['mode'] != 'nvidia' or start['vendor'] == 0x10de)
                and driver_version(start['driver']) == matches[0]['driver']
                and start['name'] == matches[0]['name'], 'Windows adapter does not match the recorded driver')


def sources(data, commit):
    for path in SOURCES:
        verify_blob(commit, path, data['sources'][path])


def validate(data):
    require(set(data) == {'schema', 'suite', 'sources', 'host', 'kit', 'display', 'runs', 'png'}
            and same(data['schema'], 1) and data['suite'] == 'wind-reference'
            and set(data['sources']) == set(SOURCES) and all(vm.valid_digest(v) for v in data['sources'].values()),
            'Wrong Wind report or source list')
    kit = manifest(data['kit'].encode('utf-8'))
    require(all(data['sources'][FIXTURES + p] == kit['sources'][p] for p in PARTS),
            'Fixture sources do not match approved build')
    host = data['host']
    fixed(host, dict(schema=1, suite='neko-wind-windows-1', manifest=MANIFEST),
          ('devices', 'windows', 'samples'), 'Windows measurements')
    require(re.fullmatch(r'10\.0\.\d{5}\.\d+', host['windows'])
            and type(host['devices']) is list and 1 <= len(host['devices']) <= 16, 'Missing host version or GPU')
    for gpu in host['devices']:
        require(set(gpu) == {'name', 'driver', 'vendor', 'device'} and type(gpu['name']) is str
                and 0 < len(gpu['name']) < 256 and re.fullmatch(r'\d+\.\d+\.\d+\.\d+', gpu['driver'])
                and integer(gpu['vendor'], 1, 65535) and integer(gpu['device'], 1, 65535), 'Invalid PCI device')
    display = data['display']
    require(type(display) is list and len(display) == 2 and integer(display[0], 1024, 8192)
            and integer(display[1], 600, 8192), 'Unknown desktop size')
    nvidia = any(k.endswith('-nvidia') for k in data['runs'])
    require(set(host['samples']) == set(data['runs']) == {k for k, *_ in selectors(nvidia)},
            'Missing Windows adapter, API or architecture')
    require(set(data['png']) == {'window', 'size', 'back'} and all(vm.valid_digest(v) for v in data['png'].values()),
            'Missing original preview hashes')
    worst, hidden, total = 0, 0, 0
    devices = set()
    for key, arch, api, mode in selectors(nvidia):
        samples = host['samples'][key]
        track = data['runs'][key]
        require(type(samples) is list and len(samples) == 2
                and set(track) == {'frames', 'logs'} and type(track['logs']) is list and len(track['logs']) == 2
                and set(track['frames']) == set(FIRST + NEXT), 'Two Windows launches are required')
        exe = kit['binaries'][arch][f'Wind{api}.exe']
        starts = []
        for again, (log, record) in enumerate(zip(track['logs'], samples, strict=True)):
            fixed(record, dict(exe=exe, save=SAVE, log=sha(log.encode('ascii'))), ('time_ms',), 'reference files')
            start, timing, _ = trace(log, arch, api, mode, bool(again), display)
            windows_adapter(start, host['devices'])
            require(integer(record['time_ms'], 1, 90000)
                    and (record['time_ms'] + 2) * 1000 >= start['first_us'] + sum(timing['interval_us']),
                    'Inconsistent run duration')
            hidden += timing['occluded']
            devices.add(start['name'])
            starts.append(start)
        require(same_device(*starts), 'Adapter changed between launches')
        buffers = track['frames']
        for stage, evidence in buffers.items():
            baseline = data['runs'][f'{arch}-{api}-reference']['frames'][stage]
            diff = colors.compare(evidence, size(stage, display), stage != 'window', reference=baseline)
            worst = max(worst, diff['max_channel_error'])
            total += 1
        require(buffers['full'] == buffers['back'] and buffers['input'] == buffers['again']
                and buffers['window']['sha256'] != buffers['again']['sha256'],
                'Frame changed on focus recovery or did not reflect the saved input')
    return dict(mode='windows', programs=6, adapters=sorted(devices), launches=2*len(data['runs']),
                frames=total, pixels=total*colors.COUNT, max_channel_error=worst,
                intervals=240*len(data['runs']), occluded=hidden, hardware_output=False,
                real_alt_tab=False, played_audio=False)
