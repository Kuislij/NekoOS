"""Replay both orders of the Wind graphics trials against the pinned Windows observation."""
import math
import re
import statistics

from arch_report import require, same, verify_blob
import arch_vm as vm
import arch_wind_kit as kit
import windows_wind_pixels as colors
import windows_wind_report as ref
from windows_wind_report import fixed, integer

BASE = 'f534ab0320643eb1310e8745f5be0d6ef570c80032705152d0860c4e086a24b4'
WINDOWS_PATH = 'docs/validation/wind-windows-2026-12-30.json'
WINDOWS = '6801806b45e2e5f3ed15ad7a18e44444583aa664e5305db423fc6d709cd22104'
SOURCES = ref.SOURCES + (WINDOWS_PATH, 'tools/arch_wind_guest.py', 'tools/arch_wind_kit.py',
                         'tools/arch_wind_report.py', 'tools/arch_wind_vm.py', 'tools/arch_video_desktop_guest.py',
                         'tools/arch_vm.py', 'tools/arch_render_test.py', 'tools/arch_render_kit.py',
                         'tools/arch_graphics_audit.py', 'tools/arch_graphics_test.py', 'tools/arch_input.py',
                         'tools/arch_snapshot.py', 'tools/arch_report.py',
                         'arch/airootfs/usr/local/lib/nekoos/graphics/renderer.py')
PLATFORM = dict(machine='q35', gpu='virtio-vga', physical=False, network='none', memory_mb=2048, vcpus=2,
                display=[1280, 800], accelerator='kvm', audio='hda-output', host_audio=False)
ORDERS = ('wine-first', 'translated-first')
PREVIEWS = ('translated-x86-9-input', 'translated-x64-11-full', 'translated-x64-12-size',
            'translated-x64-12-back', 'thunar', 'no-vulkan')
NOTICE = 'Графика Windows — NekoOS'
OTHER = 'neko - Thunar'
MONITOR = 'alsa_output.pci-0000_00_1b.0.analog-stereo.monitor'
DLLS = {9: ('d3d9',), 11: ('d3d11', 'dxgi'), 12: ('d3d12', 'd3d12core', 'dxgi')}


def windows():
    raw = ref.read(vm.ROOT / WINDOWS_PATH, 512 * 1024)
    require(ref.sha(raw) == WINDOWS, 'Wrong Windows baseline')
    data = ref.decode(raw)
    ref.validate(data)
    return data


def original(baseline, key, stage):
    _, arch, api = key.split('-')
    return baseline['runs'][f'{arch}-{api}-reference']['frames'][stage]


def cases(order):
    require(order in ORDERS, 'Unknown trial order')
    modes = ['wine', 'translated']
    if order == ORDERS[1]:
        modes.reverse()
    return [f'{mode}-{arch}-{api}' for mode in modes for api in ref.APIS for arch in ref.ARCH]


def digests(actual, names):
    return type(actual) is dict and set(actual) == set(names) and all(
        type(d) is str and vm.valid_digest(d) for d in actual.values())


def registry(data):
    require(digests(data, ['user.reg', 'system.reg', 'userdef.reg']), 'Missing Wine registry')


def medium(data, sources, baseline):
    kit.verify_plan(data['plan'])
    builds = ref.manifest(baseline['kit'].encode('ascii'))['binaries']
    assets = {name: digest for name, _, _, digest in kit.RELEASES + kit.NOTICES}
    names = ('windows_wind_pixels.py', 'arch_wind_guest.py', 'arch_video_desktop_guest.py')
    fixed(data, dict(assets=assets, modules=kit.LIBRARIES, binaries=builds,
                     inputs={name: sources['tools/' + name] for name in names}),
          ('plan', 'size', 'checksums', 'sha256'), 'Wind packages, DLLs, programs or observers')
    require(integer(data['size'], 84_871_951, 240*1024**2) and vm.valid_digest(data['sha256'])
            and vm.valid_digest(data['checksums']), 'Missing Wind medium')


def system(guest, plan, *, gl=None):
    versions = {k: v['version'] for k, v in plan['packages'].items()}
    versions.update(mesa='1:26.2.3-1', pipewire='1:1.6.9-1', **{'vulkan-icd-loader': '1.4.357.0-1'})
    fixed(guest, dict(versions=versions, audio=dict(monitor=MONITOR, volume=[26214, 26214],
                                                    server='PulseAudio (on PipeWire 1.6.9)')),
          ('initial', 'boot', 'init_ms', 'copy_ms', 'opengl', 'vulkan'), 'Arch packages or audio device')
    require(re.fullmatch(r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}', guest['boot'])
            and integer(guest['init_ms'], 1, 320000) and integer(guest['copy_ms'], 1, 100000),
            'Missing Wine initialization or kernel boot')
    registry(guest['initial'])
    vk = guest['vulkan']
    fixed(vk, dict(vendorID='0x10005', deviceID='0x0000', deviceType='PHYSICAL_DEVICE_TYPE_CPU',
                   driverName='llvmpipe', driverVersion='26.2.3', apiVersion='1.4.354'),
          ('deviceName', 'driverInfo'), 'software Vulkan device')
    require(re.fullmatch(r'llvmpipe \(LLVM \d+\.\d+\.\d+, \d+ bits\)', vk['deviceName'])
            and vk['driverInfo'].startswith('Mesa 26.2.3-arch1.1 (LLVM ')
            and same(guest['opengl'], dict(renderer=vk['deviceName'], mode='software', pci=None) if gl is None else gl),
            'Wrong OpenGL control or software Vulkan device')


def sound(data):
    fixed(data, dict(rate=48000, monitor=MONITOR), ('channels', 'samples'), 'output-only monitor')
    require(integer(data['samples'], 48000, 48000*45) and type(data['channels']) is list
            and len(data['channels']) == 2, 'Truncated stereo capture')
    durations = []
    for channel, (low, high) in zip(data['channels'], [(40, 68), (84, 124)], strict=True):
        require(set(channel) == {'start', 'end', 'peak', 'opposite', 'cycles'}
                and integer(channel['start'], 0, data['samples'] - 1)
                and integer(channel['end'], channel['start'] + 1, data['samples'] - 1)
                and integer(channel['cycles'], low, high) and integer(channel['peak'], 500, 32767)
                and integer(channel['opposite'], 0, channel['peak'] // 20),
                'Unexpected tone, swapped channels, clipping or crosstalk')
        duration = (channel['end'] - channel['start'] + 1) / 48
        require(80 <= duration <= 220, 'Wrong tone duration')
        durations.append(duration)
    delta = (data['channels'][1]['start'] - data['channels'][0]['start']) / 48
    require(240 <= delta <= 660, 'Wrong tone order or timing')
    return max(abs(delta - 400), *(abs(v - 120) for v in durations))


def implementation(observed, mode, api):
    native = mode == 'translated'
    if native:
        loader = [name + '.dll:native' for name in DLLS[api]]
    else:
        loader = [name + '.dll:builtin' for name in DLLS[api] if name != 'd3d12core']
        loader += ['wined3d.dll:builtin', 'opengl32.dll:builtin']
    if native or api == 12:
        loader.append('winevulkan.dll:builtin')
    fixed(observed, dict(loader=sorted(loader)), ('traces',), 'loaded Direct3D implementation')
    traces = observed['traces']
    require(type(traces) is list and len(traces) <= 16
            and all(type(line) is str and 0 < len(line) <= 190
                    and 'VK_ERROR' not in line and '\n' not in line for line in traces),
            'Invalid library diagnostics')
    if native:
        # With vkd3d-proton only DXGI is from DXVK, so there is no DXVK D3D device/driver line.
        require('info:  DXVK: 3.2.1' in traces
                and 'info:  Found device: modesetting (llvmpipe 26.2.3)' in traces
                and (api == 12 or any(re.search(r'Driver\s*:\s*llvmpipe 26\.2\.3$', line) for line in traces)),
                'Missing DXVK driver and version')
        if api == 9:
            require('info:  DXVK: Using 1 compiler threads' in traces, 'Wrong software DXVK compiler trial')
        if api == 12:
            require(any('vkd3d-proton - build: 16ff748bd71a866.' in line for line in traces)
                    and any('vkd3d-proton - applicationVersion: 3.2.0.' in line for line in traces),
                    'Missing vkd3d-proton version')
    else:
        require(not any('DXVK' in line or 'vkd3d-proton' in line for line in traces), 'Changed Wine control')
    return {lib.split(':')[0] for lib in loader}


def display(row, arch, api, stage, expected):
    fixed(row, dict(title=f'NekoWind {api} x{ref.ARCH[arch]} {stage}'),
          ('area', 'launcher', 'modules', 'memory_kib', 'screen'), 'active X window')
    area = row['area']
    require(type(row['launcher']) is bool and type(area) is list and len(area) == 4
            and all(integer(x, 0, 1280) for x in area) and same(area, row['screen']['area'])
            and area[2:] == ref.size(stage, PLATFORM['display']), 'Window and compositor geometry differ')
    modules = row['modules']
    require(type(modules) is list and 1 <= len(modules) <= 32 and sorted(set(modules)) == modules
            and all(re.fullmatch(r'[-.a-zA-Z0-9_]{1,120}', name) for name in modules)
            and {n for n in modules if n.endswith(('.dll', '.exe'))} == expected | {f'Wind{api}.exe'}
            and ('winevulkan.dll' not in expected or {'libvulkan_lvp.so', 'winevulkan.so'} <= set(modules))
            and ('wined3d.dll' not in expected or 'libgallium-26.2.3-arch1.1.so' in modules),
            'Unexpected Direct3D modules in the window owner')
    mem = row['memory_kib']
    require(set(mem) == {'Rss', 'Pss', 'Private_Clean', 'Private_Dirty'}
            and all(integer(k, 0, 2048*1024) for k in mem.values())
            and 0 < mem['Private_Clean'] + mem['Private_Dirty'] <= mem['Pss'] <= mem['Rss'],
            'Missing memory counters in the Linux window owner')


def launch(baseline, media, key, n, data):
    mode, arch, api = key.split('-')
    api = int(api)
    stages = ref.FIRST if n == 1 else ref.NEXT
    require(set(data) == {'launch', 'exit', 'views'} | ({'sound', 'switched'} if n == 1 else set())
            and set(data['views']) == set(stages), 'Missing run stage')
    entry, exit_info = data['launch'], data['exit']
    exe = f'Wind{api}.exe'
    files = {exe: media['binaries'][arch][exe]}
    if mode == 'translated':
        for name in DLLS[api]:
            f = name + '.dll'
            files[f] = kit.LIBRARIES[arch + '/' + f]
    status = 'software-vulkan' if mode == 'translated' or api == 12 else 'opengl'
    fixed(entry, dict(launched=True, status=status, files=files), ('preserved',), 'capability or executable')
    registry(entry['preserved'])
    fixed(exit_info, dict(code=0, save=ref.SAVE, preserved=entry['preserved']),
          ('frames', 'log', 'time_ms', 'wait_ms', 'implementation'), 'exit status, save or other registry')
    start, times, _ = ref.trace(exit_info['log'], arch, api, 'guest', n == 2, PLATFORM['display'])
    require(integer(exit_info['time_ms'], 1, 420000) and integer(exit_info['wait_ms'], 0, 90000)
            and (exit_info['time_ms'] + 2)*1000 >= start['first_us'] + sum(times['interval_us']),
            'Impossible trial duration')
    loaded = implementation(exit_info['implementation'], mode, api)
    frames = exit_info['frames']
    require(set(frames) == set(stages), 'Missing Wind buffer')
    worst = [0, 0]
    exceptions = 0
    for stage in stages:
        view = data['views'][stage]
        display(view, arch, api, stage, loaded)
        for screen, evidence in enumerate((frames[stage], view['screen'])):
            diff = colors.compare(evidence, ref.size(stage, PLATFORM['display']), stage != 'window',
                                  reference=original(baseline, key, stage), screen=bool(screen))
            worst[screen] = max(worst[screen], diff['max_channel_error'])
            exceptions += diff['outliers']
    audio_error = 0
    if n == 1:
        require(data['switched'] == OTHER and frames['full'] == frames['back']
                and frames['window']['sha256'] != frames['input']['sha256'],
                'Missing focus change, input or redraw')
        audio_error = sound(data['sound'])
    memory = data['views'][stages[0]]['memory_kib']
    return dict(start=start, durations=times['interval_us'], memory=memory, max_error=worst,
                outliers=exceptions, sound_error=audio_error)


def control(data, media, runs):
    fixed(data, dict(acknowledged=True, launched=False, status='no-vulkan', title=NOTICE),
          ('before', 'after'), 'missing-driver notification')
    before = data['before']
    fixed(before, dict(save=ref.SAVE, exe=media['binaries']['x64']['Wind9.exe']),
          ('wine', 'translated'), 'previous saved game or executable')
    for key in ('wine', 'translated'):
        registry(before[key])
    require(same(before, data['after']) and runs[0]['exit']['preserved'] == before['translated']
            and runs[1]['launch']['preserved'] == before['translated'], 'Blocked attempt changed saved data')


def check_boot(boot, order, media, baseline):
    fixed(boot, dict(order=order, shutdown=True), ('before', 'installed', 'after', 'guest', 'runs', 'control'),
          'boot order or shutdown')
    require(vm.valid_digest(boot['before']) and vm.valid_digest(boot['installed'])
            and boot['before'] != boot['installed'] == boot['after'], 'Unexpected system changes')
    system(boot['guest'], media['plan'])
    require(type(boot['runs']) is list and [row['key'] for row in boot['runs']] == cases(order),
            'Missing run, API, bitness, method or order')
    result = {}
    retained, previous = boot['guest']['initial'], None
    for case in boot['runs']:
        key, rows = case['key'], case['launches']
        require(set(case) == {'key', 'launches'} and type(rows) is list and len(rows) == 2, 'Missing repeat')
        runs = [launch(baseline, media, key, n, data) for n, data in enumerate(rows, 1)]
        mode = key.split('-')[0]
        if previous is not None and previous != mode:
            retained = rows[0]['launch']['preserved']
        require(all(row['launch']['preserved'] == retained for row in rows), 'Other registry changed between runs')
        previous = mode
        require(ref.same_device(*(s['start'] for s in runs))
                and rows[0]['exit']['frames']['input'] == rows[1]['exit']['frames']['again'],
                'Changed device or failed to restore the saved scene')
        if key == 'wine-x64-9':
            control(boot['control'], media, rows)
        result[key] = runs
    return result


def summarize(boots):
    rows = [r for boot in boots for pair in boot.values() for r in pair]
    delays = [d for row in rows for d in row['durations']]
    total = sum(len(ref.FIRST + ref.NEXT)*len(boot) for boot in boots)
    return dict(mode='guest', boots=len(boots), programs=6, launches=len(rows),
                frames=total, screen_frames=total, pixels=2*total*colors.COUNT,
                max_buffer_error=max(r['max_error'][0] for r in rows),
                max_screen_error=max(r['max_error'][1] for r in rows),
                screen_outliers=sum(r['outliers'] for r in rows),
                stereo=len(rows)//2, stereo_over_20ms=sum(r['sound_error'] > 20 for r in rows),
                intervals=len(delays), intervals_over_100ms=sum(d > 100000 for d in delays),
                longest_us=max(delays), alt_tab=len(rows)//2, restored=len(rows)//2,
                stopped_without_vulkan=len(boots), renderer='llvmpipe', physical=False)


def screenshots(digests_png, runs):
    require(digests(digests_png, PREVIEWS), 'Missing screenshots')
    # Distinct captures of the same pixels may be byte-identical. D3D11 full-screen
    # and D3D12 after Alt+Tab show the same unoccluded scene.
    views = {row['key']: row['launches'][0]['views'] for row in runs}
    seen = {}
    for name in PREVIEWS:
        if name.startswith('translated-'):
            key, stage = name.rsplit('-', 1)
            original_hash = views[key][stage]['screen']['sha256']
        else:
            original_hash = name  # two non-game dialogs must each have their own image
        image = digests_png[name]
        require(seen.setdefault(original_hash, image) == image, 'Two encodings of the same screen')
    require(len(set(seen.values())) == len(seen), 'Unrelated screens have the same PNG')


def checked(data):
    fixed(data, dict(schema=1, suite='wind-guest', windows=WINDOWS, result='passed'),
          ('platform', 'sources', 'kit', 'kit_after', 'images', 'after', 'boots', 'png'), 'Wind guest report')
    fixed(data['platform'], PLATFORM, ('qemu',), 'VM platform')
    require(re.fullmatch(r'\d+\.\d+\.\d+', data['platform']['qemu'])
            and digests(data['sources'], SOURCES) and data['sources'][WINDOWS_PATH] == WINDOWS
            and digests(data['images'], vm.IMAGE_NAMES) and same(data['after'], data['images'])
            and data['images']['boot-mode.txt'] == ref.sha(b'grub\n') and data['images']['packages.lock'] == BASE,
            'Invalid source, machine, disk or package inventory')
    baseline = windows()
    media = data['kit']
    medium(media, data['sources'], baseline)
    require(data['kit_after'] == media['sha256'] and type(data['boots']) is list and len(data['boots']) == 2,
            'Expected two isolated boots from the same medium')
    trials = [check_boot(boot, case, media, baseline) for boot, case in zip(data['boots'], ORDERS, strict=True)]
    left, right = data['boots']
    screenshots(data['png'], left['runs'])
    require(left['guest']['boot'] != right['guest']['boot']
            and left['guest']['vulkan'] == right['guest']['vulkan']
            and left['guest']['opengl'] == right['guest']['opengl'], 'Different driver or repeated boot')
    for key in cases(ORDERS[0]):
        require(ref.same_device(trials[0][key][0]['start'], trials[1][key][0]['start']),
                'Reported adapter changed across boots')
    return trials


def validate(data):
    return summarize(checked(data))


def sources(data, commit):
    for path in SOURCES:
        verify_blob(commit, path, data['sources'][path])


def measurements(data):
    """Report each API, bitness, implementation and saved-state step separately."""
    trials = checked(data)
    for key in cases(ORDERS[0]):
        for n in (0, 1):
            pair = [boot[key][n] for boot in trials]
            intervals = sorted(t for s in pair for t in s['durations'])
            yield dict(case=key, launch=n+1, first_us=[s['start']['first_us'] for s in pair],
                       median_us=statistics.median(intervals), p95_us=intervals[math.ceil(.95*len(intervals))-1],
                       max_us=max(intervals), over_100ms=sum(t > 100000 for t in intervals),
                       pss_kib=[s['memory']['Pss'] for s in pair])
