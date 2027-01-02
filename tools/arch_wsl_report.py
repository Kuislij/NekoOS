"""Verify WSL OpenGL runs as data, without executing the report or accessing /dev/dxg."""
import re
from statistics import median

import arch_graphics_test as ui
from arch_gpu_report import frames, WINDOW_HELPERS, XE_HELPERS
from arch_report import require, same, verify_blob
import arch_video_report as video
import arch_vm as vm

# The same built helper and scanout as the reference for this fixed scene and Xvfb layout.
PROBE = WINDOW_HELPERS['64']
LEGACY_HELPERS = {'64': '6a314358aa7112e5286be1eacaf88cef0d86af66c9409946fc499706219987a6',
                  '32': '91fda2e58d4f2f55c6232f8c5c30e8e31618e81cc259deedb10b295fa7edfff5'}
SCANOUT = 'b6a05d28df81a5036ad655c6e773d3566868af401541f8bf01923ee77302c245'
TOOLS = ('bwrap', 'strace', 'xauth', 'Xvfb')
BRIDGE = ('libdxcore.so', 'libd3d12.so', 'libd3d12core.so')
SOURCES = tuple(dict.fromkeys((*ui.SOURCES, 'tools/arch_wsl_frames.py', 'tools/arch_wsl_report.py',
                               'tools/arch_wsl_display.py', 'tools/arch_gpu_report.py', 'tools/arch_video_test.py',
                               'tools/arch_video_report.py', 'tools/arch_render_test.py', 'tools/arch_update.py',
                               'tools/windows_wind_pixels.py')))
PROFILES = ('default', 'automatic', 'intel', 'nvidia', 'missing', 'cpu')
# Keep the instrumented run apart from timings. Each target gets each place once.
TIMED = ('cpu', 'intel', 'nvidia', 'nvidia', 'cpu', 'intel', 'intel', 'nvidia', 'cpu')
RUNS = PROFILES + TIMED + ('default',)
SELECTORS = {'intel': 'Intel', 'nvidia': 'NVIDIA', 'missing': 'NekoNoMatchingAdapter'}
GPU = ('intel', 'nvidia')


def selection(name):
    require(name in PROFILES, 'Unknown renderer selection')
    if name == 'default':
        return {}
    result = dict(GALLIUM_DRIVER='llvmpipe' if name == 'cpu' else 'd3d12')
    if name in SELECTORS:
        result['MESA_D3D12_DEFAULT_ADAPTER_NAME'] = SELECTORS[name]
    return result


def adapter(label):
    if re.fullmatch(r'llvmpipe \(LLVM 22\.1\.8, (?:128|256|512) bits\)', label):
        return 'cpu'
    for family in GPU:
        if re.fullmatch(r'D3D12 \(' + SELECTORS[family] + r'(?:\(R\))? [ -~]{1,100}\)', label):
            return family
    raise ValueError('Unexpected GL adapter for this hybrid WSL trial')


def scene(raw, key):
    row = frames.parse(raw, 0, 64, 'opengl', True, {'environment': 'wsl', 'cards': []})
    require(row['status'] == 'passed', 'No completed WSL scene')
    vendor = adapter(row['renderer'])
    cpu = vendor == 'cpu'
    require(row['sdl'] == 3004016 and row['video'] == 'x11' and row['input'] == key
            and re.fullmatch(r'4\.[1-6] \(Compatibility Profile\) Mesa 26\.2\.3-arch1\.1', row['version'])
            and row['class'] == ('cpu' if cpu else 'accelerated') and row['mode'] == ('software' if cpu else 'virtual')
            and row['engine_ns'] == 0 and row['driver'] is None and row['pci'] is None
            and row['vsync'] == 0 and 'nvml_sm_percent' not in row,
            'Wrong renderer, API, input or environment')
    return vendor, row


def activity(counters, vendor):
    require(set(counters) == {'submit', 'hardware_queue'} and
            all(type(n) is int and 0 <= n < 1000000 for n in counters.values()), 'Invalid submission counters')
    require((sum(counters.values()) > 0) == (vendor in GPU), 'Driver and process activity disagree')


def experiment(data, *, api='opengl', profiles=PROFILES, order=RUNS, scanout=SCANOUT,
               selectors=selection, parse=scene):
    require(isinstance(data['runs'], list) and len(data['runs']) == len(order), 'Incomplete trial')
    labels, times, counts, chosen = {}, {k: [] for k in ('cpu', *GPU)}, {}, {}
    samples, first = set(), data['runs'][0]['display']
    require(set(first) == {'origin', 'sha256', 'points'} and first['sha256'] == scanout
            and same(first['origin'], [416, 274]) and same(first['points'], 9), 'Wrong visible scene')
    for index, (name, case) in enumerate(zip(order, data['runs'])):
        traced = index < len(profiles)
        require(set(case) == {'request', 'selectors', 'display', 'raw', 'post_input'}
                and case['request'] == name and same(case['selectors'], selectors(name))
                and same(case['display'], first), 'Wrong order, selection or scanout')
        vendor, row = parse(case['raw'], 'keyboard' if index % 2 == 0 else 'pointer')
        identity = (row['renderer'], row['version'])
        require(identity == labels.setdefault(vendor, identity) and chosen.setdefault(name, vendor) == vendor,
                'Renderer changed between runs')
        require(case['raw'] not in samples, 'Repeated sample')
        samples.add(case['raw'])
        if name in times:
            require(vendor == name, 'Requested GPU unavailable, driver chose a different adapter')
        elif name == 'automatic':
            require(vendor in GPU, 'WSL driver did not select a GPU')
        elif name == 'missing':
            # Both D3D12 and Dozen may silently use another GPU on a failed selection.
            require(vendor in GPU and (api != 'opengl' or SELECTORS[name] not in row['renderer']),
                    'Unexpected result for an unavailable adapter')
        if traced:
            activity(case['post_input'], vendor)
            counts[name] = sum(case['post_input'].values())
        else:
            require(case['post_input'] is None, 'Tracing contaminates the timing sample')
            if name in times:
                times[name].append(row)

    def metrics(rows):
        require(len(rows) == 3, 'Expected three samples')
        return {key: median(r[key] for r in rows) for key in ('first_us', 'p50_ns', 'p95_ns', 'cpu_percent')}

    return dict(result='observed', environment='wsl', physical_linux=False, api=api, bits=64,
                runs=len(order), selected=chosen, submissions=counts, missing_matched=False,
                median={k: metrics(v) for k, v in times.items()})


def reviewed_helpers(sources):
    """Match both binaries to an exact revision, including when replaying old logs."""
    revision = (sources.get('arch/graphics/scene.rs'), sources.get('arch/graphics/scene/usage.rs'))
    if revision == ('6a0252ecc50120b8bd64a13417f02aa5fdc5f383016058f9e9c019fe38feb31b',
                    '6d9135f8b2f1c7f4d7f419e6513b213656c5c89c90d5bf6a9c5f3fe27f3e678f'):
        return LEGACY_HELPERS
    if revision == ('649c3d6b721bb54494c4f4b7d9cd1e93a9061bada704484811f7650e1399c242',
                    '2db38ad7e9536b94192eb49e0cce1fea499bab3508d6691a2a6ebd02adcf6f48'):
        paths = ('arch/graphics/probe.rs', ui.NVML, *ui.WINDOW_INPUTS)
        expected = ('e553b5871617957543a85d436eeb26561bf6e8ac08bc38f81c72ffb9a8d9d540',
                    'dc0ea61e3814db774af9f65103ab27ad0fd6655ad1be2f46a5e32286546274e5',
                    '396227b81d195c2508f845154f04f0917f0dcd79619115704e3703a78d626770',
                    'a95685758f8fd848292cc8a8899960eb079cb87fd8b08345dc99c3e89cb171ab',
                    'c71e782bcd007d9983cea93fce5b1375ad33b294f79170f8c138ccab9160e02d')
        require(tuple(sources.get(p) for p in paths) == expected, 'Unreviewed window observer')
        return WINDOW_HELPERS
    require(revision == ('c927a4e4f5644cd7b110cd0735b60d6464093e2455e83f56c41eb6d9899902ba',
                         '414c6ddad1b4952bfb5660364fe9ecf4c3d634e6d5ecf3cce3f5aa3fcdcf5664'),
            'Unreviewed probe revision')
    return XE_HELPERS


def check_platform(data, *, suite='wsl-opengl', sources=SOURCES, extra=()):
    require(set(data) == {'schema', 'suite', 'sources', 'platform', 'network', 'physical_linux',
                          'host_display', 'runs', 'probe', 'packages', *extra} and same(data['schema'], 1)
            and data['suite'] == suite and all(data[k] is False for k in
                ('network', 'physical_linux', 'host_display')) and data['packages'] == video.BASE
            and data['probe'] == reviewed_helpers(data['sources'])['64'], 'Wrong platform or template')
    platform = data['platform']
    require(set(platform) == {'kernel', 'tools', 'bridge', 'trace_version'}
            and re.fullmatch(r'[0-9.]+-microsoft-standard-WSL2', platform['kernel'])
            and re.fullmatch(r'strace -- version [0-9.]+', platform['trace_version']), 'Unknown kernel or tracer')
    sources = ui.window_inputs(data['sources'], sources)
    for paths, keys in ((data['sources'], sources), (platform['tools'], TOOLS), (platform['bridge'], BRIDGE)):
        require(set(paths) == set(keys) and all(vm.valid_digest(value) for value in paths.values()),
                'Missing build input or system library')


def validate(data):
    check_platform(data)
    return experiment(data)


def source_check(data, commit):
    for name in ui.window_inputs(data['sources'], SOURCES):
        verify_blob(commit, name, data['sources'][name])
