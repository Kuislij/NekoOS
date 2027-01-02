"""Replay the private Venus renderer experiment without opening a VM or loading any binaries."""
import re

import arch_graphics_test as ui
from arch_gpu_report import frames
from arch_report import require, same
import arch_venus_build as build
import arch_venus_kit as kit
import arch_venus_report as venus
import arch_virgl as vg
import arch_vm as vm

SOURCES = tuple(dict.fromkeys((*venus.SOURCES, *build.SOURCES, 'tools/arch_wsl_frames.py',
                               'tools/arch_venus_window_report.py', 'tools/arch_venus_window.py')))
PROFILE = dict(venus.PROFILE, surface='x11', staging='memfd', queue_limit=1, host_visible_mib=128)
MODES = {'window': ('disabled', 'roundtrip', 'selective'), 'cube': ('selective',)}
TARGETS = ('intel', 'nvidia')
HELPER = vg.wsl.WINDOW_HELPERS['32']
KITS = {
    'window': (kit.NAMES + ('lib32-sdl3',), 64, 101573610,
               '7ed39a6b51de5ef91ae8670162510d04f27b6e9d42d6ab87e8567d79dfa99262'),
    'cube': (('vulkan-virtio', 'vulkan-tools'), 4, 1078122,
             '84e5d730853c5882dc59edfbba1997ada31cf69d5e8b021e38d6c6f4488b9778'),
}
CUBE_FRAMES = 300


def backend(mode):
    env = venus.backend('dzn')
    if mode != 'disabled':
        require(mode in ('roundtrip', 'selective'), 'Bad staging mode')
        env['NEKO_VKR_STAGING'] = mode
    return env


def selection(target):
    env = venus.selection(target)
    env['VN_DEBUG'] = 'no_second_queue'
    env['VN_PERF'] += ',no_multi_ring,no_event_feedback,no_semaphore_feedback'
    return env


def matrix(kind, mode):
    bits = (64, 32) if kind == 'window' and mode != 'disabled' else (64,)
    return [(target, size) for target in TARGETS for size in bits]


def check_kit(medium, kind, expected=HELPER):
    _, count, size, digest = KITS[kind]
    require(set(medium) == {'sha256', 'size', 'plan', 'bridge', 'helper', 'build'}
            and same(medium['build'], build.BUILD) and vm.valid_digest(medium['sha256'])
            and type(medium['size']) is int and size < medium['size'] < size + 5 * 1024**2
            and medium['helper'] == (expected if kind == 'window' else None)
            and len(medium['plan']['packages']) == count and kit.digest(medium['plan']) == digest,
            'Wrong guest package plan, helper or renderer build')
    venus.dzn.check_plan(medium['bridge'])


def executable(kind, bits):
    if kind == 'cube':
        return '/usr/bin/vkcube'
    return '/usr/local/lib/nekoos/graphics/probe' + ('32' if bits == 32 else '')


def process(value, kind, bits):
    root = '/usr/lib32/' if bits == 32 else '/usr/lib/'
    expected = dict(exe=executable(kind, bits), uid=1000, owner='XRes', render='/dev/dri/renderD128',
                    driver='/sys/bus/pci/drivers/virtio-pci', width=448, height=400 if kind == 'cube' else 252,
                    libraries=[root + 'libvulkan.so.1.4.357', root + 'libvulkan_virtio.so'])
    x, y = value['x'], value['y']
    require(type(x) is type(y) is int and 0 <= x <= 1280 - expected['width'] and 0 <= y <= 800 - expected['height']
            and same(value, dict(expected, x=x, y=y)), 'Wrong active window, GPU driver or Vulkan ABI')


def submissions(counts, target, cube):
    require(type(counts) is list and len(counts) == 3, 'Need two idle brackets and an active interval')
    for item in counts:
        require(set(item) == {'submit', 'hardware_queue'}
                and all(type(n) is int and 0 <= n < 10000 for n in item.values()), 'Invalid submission counters')
    idle, active, end = counts
    require(not any(idle.values()) and not any(end.values()), 'Renderer busy outside measurement')
    keys = ('submit', 'hardware_queue') if target == 'intel' else ('hardware_queue', 'submit')
    require(active[keys[0]] >= (CUBE_FRAMES if cube else 150) and active[keys[1]] <= 3,
            'Missing or mixed activity on the requested adapter')
    return active[keys[0]]


def transport(info, target, mode, cube):
    require(set(info) == {'mode', 'gpu', 'submits', 'up', 'down', 'skip', 'up_ns', 'down_ns'}
            and info['gpu'] == venus.dzn.PCI[target] and info['mode'] == mode
            and all(type(info[k]) is int and 0 < info[k] < 2**40
                    for k in ('submits', 'up', 'down', 'up_ns', 'down_ns'))
            and type(info['skip']) is int and info['skip'] == info['up'] - info['down']
            and (info['skip'] > 0 if mode == 'selective' else info['skip'] == 0)
            and info['submits'] == (2*CUBE_FRAMES + 1 if cube else 314)
            and info['up'] <= info['submits'] * 128 * 1024**2,
            'Invalid per-device transfer totals')


def name(target):
    return 'Virtio-GPU Venus (' + venus.LAYOUT[target][4] + ')'


def scene(text, target, bits):
    require(isinstance(text, str) and text.startswith('scene1\t') and len(text) <= 4096,
            'Unexpected probe output')
    row = frames.parse(text, 0, bits, 'vulkan', True, dict(cards=[], environment='kvm'))
    require(row['renderer'] == name(target) and row['pci'] == venus.dzn.PCI[target] and row['mode'] == 'virtual'
            and row['class'] == ('integrated' if target == 'intel' else 'discrete')
            and row['version'] == '1.2.354 (109060099)' and row['input'] == ('pointer' if bits == 64 else 'keyboard')
            and row['video'] == 'x11' and row['sdl'] == 3004016 and row['vsync'] == 0
            and row['driver'] is None and not row['engine_ns'], 'Unexpected Vulkan scene or local DRM claim')
    return row


def cube_device(target):
    gpu = 'IntegratedGpu' if target == 'intel' else 'DiscreteGpu'
    return (f'Selected GPU 0: {name(target)}, type: {gpu}, apiVersion: 4202850 (1.2.354), '
            'driverVersion: 109060099 (26.2.3)')


def cube_grid(rgb, x, y):
    """Classify a 112x100 grid inside the vkcube window. Ignore decorations, clocks and the pointer."""
    def sample(i, j):
        at = ((y + j) * 1280 + x + i) * 3
        r, g, b = rgb[at:at+3]
        if r == g == b == 51:
            return 0
        if r == g == b and 60 <= r <= 164:
            return 1
        if r < 21 and 50 < g < 113 and 55 < b < 120:
            return 2
        return 3

    return bytes(sum(sample(i + k*4, j) << (k*2) for k in range(4))
                 for j in range(2, 400, 4) for i in range(2, 448, 16)).hex()


def cube_sample(grid):
    require(type(grid) is str and re.fullmatch('[a-f0-9]{5600}', grid), 'Unexpected cube sample dimensions')
    values = bytes((n >> k) & 3 for n in bytes.fromhex(grid) for k in (0, 2, 4, 6))
    require(6500 <= values.count(0) <= 9700 and values.count(1) >= 800 and values.count(2) >= 150,
            'No shaded, textured cube in the active window')
    return values


def check_run(item, kind, target, bits, mode):
    base = {'target', 'bits', 'env', 'exit'}
    cube = kind == 'cube'
    require(item['target'] == target and same(item['bits'], bits) and same(item['env'], selection(target)),
            'Wrong guest selector')
    if mode == 'disabled':
        require(set(item) == base | {'error', 'allocation_failures'} and same(item['exit'], 1)
                and item['error'] == 'error1\t64\tvulkan\trenderer'
                and type(item['allocation_failures']) is int and 1 <= item['allocation_failures'] <= 1024,
                'Reference failure changed. Check whether upstream can now create the swapchain.')
        return None
    require(set(item) == base | {'process', 'output', 'activity', 'transport', 'display'}
            and same(item['exit'], 0), 'Incomplete window observation')
    process(item['process'], kind, bits)
    active = submissions(item['activity'], target, cube)
    transport(item['transport'], target, mode, cube)
    screen = item['display']
    if cube:
        require(item['output'] == cube_device(target) and type(screen) is list and len(screen) == 3,
                'Unexpected vkcube renderer or incomplete sample set')
        images, prior, changes = set(), [], []
        for shot in screen:
            require(set(shot) == {'sha256', 'grid'} and vm.valid_digest(shot['sha256'])
                    and shot['sha256'] not in images, 'Repeated cube screenshot')
            images.add(shot['sha256'])
            sample = cube_sample(shot['grid'])
            for prev in prior:
                changes.append(sum(a != b for a, b in zip(prev, sample, strict=True)))
            prior.append(sample)
        require(min(changes) >= 150, 'Cube did not visibly turn')
        return dict(active=active, minimum_changed=min(changes))
    require(set(screen) == {'sha256', 'points'} and vm.valid_digest(screen['sha256'])
            and same(screen['points'], len(vg.render.POINTS)), 'Missing desktop pixel check')
    row = scene(item['output'], target, bits)
    return dict(active=active, fps=round(120e9 / row['wall_ns'], 2), p95_ms=round(row['p95_ns']/1e6, 2))


def validate(data, kind):
    require(set(data) == {'schema', 'suite', 'sources', 'profile', 'host', 'images', 'after', 'kit',
                          'kit_after', 'boots', 'result'} and same(data['schema'], 1)
            and data['suite'] == 'venus-' + kind and data['result'] == 'passed' and same(data['profile'], PROFILE),
            'Wrong VM profile or incomplete window run')
    vg.verify_host(data['host'])
    ui.digests(data['sources'], SOURCES)
    ui.digests(data['images'], vm.IMAGE_NAMES)
    require(same(data['after'], data['images']) and data['images']['packages.lock'] == vg.wsl.video.BASE
            and data['kit_after'] == data['kit']['sha256'], 'Template, package set or test volume changed')
    check_kit(data['kit'], kind, vg.wsl.reviewed_helpers(data['sources'])['32'])
    boots = data['boots']
    require(type(boots) is list and len(boots) == len(MODES[kind]), 'Missing boot')
    ids, timings, results = set(), set(), {}
    for i, (mode, boot) in enumerate(zip(MODES[kind], boots, strict=True)):
        require(set(boot) == {'gpu', 'selectors', 'boot_id', 'edges', 'before', 'after', 'kit', 'tools',
                              'runs', 'poweroff', 'exit_code', 'shutdown_ms'}, 'Unexpected boot evidence')
        vg.verify_boot(boot, mode, ids, selectors=backend)
        ui.digests(boot['tools'], venus.TOOLS)
        require(same(boot['tools'], boots[0]['tools']) and boot['tools']['server'] == build.SERVER,
                'Changed renderer or host binaries')
        if not i:
            require(boot['kit'] == data['kit']['sha256'] and boot['before'] != boot['after'],
                    'Missing package installation')
        else:
            require(boot['kit'] is None and boot['before'] == boot['after'] == boots[0]['after'],
                    'Expected unchanged package state without a second package volume')
        runs, cases = boot['runs'], matrix(kind, mode)
        require(type(runs) is list and len(runs) == len(cases), 'Incomplete GPU / ABI matrix')
        for (target, bits), item in zip(cases, runs, strict=True):
            result = check_run(item, kind, target, bits, mode)
            if result is not None:
                if kind == 'window':
                    vector = item['output'].split('\t')[-1]
                    require(vector not in timings, 'Repeated timing vector')
                    timings.add(vector)
                results[f'{mode}-{target}-{bits}'] = result
    return dict(environment='kvm-wsl2', api='vulkan', application=kind, physical_linux=False,
                boots=len(boots), fresh_frames=len(timings)*120 if kind == 'window' else 2*CUBE_FRAMES,
                results=results)
