"""Verify the Venus trial without opening a display or executing any part of the recording."""
import re

import arch_graphics_test as ui
from arch_report import require, same
import arch_venus_kit as kit
import arch_virgl as vg
import arch_vm as vm
import arch_wsl_vulkan_report as dzn

SOURCES = tuple(dict.fromkeys((*vg.SOURCES, *dzn.SOURCES, *kit.SOURCES,
                               'tools/arch_venus_kit.py', 'tools/arch_venus_report.py', 'tools/arch_venus.py')))
PROFILE = dict(vg.PROFILE, device='virtio-vga-gl,hostmem=4G,blob=true,venus=true',
               desktop='llvmpipe', memory='memfd', surface=False)
ORDER = ('cpu', 'dzn')
TARGETS = {'cpu': ('cpu',), 'dzn': ('intel', 'nvidia')}
LAYOUT = {
    'cpu': ('10005:0000', 4, 4210995, 15, 'llvmpipe (LLVM 21.1.8, 256 bits)'),
    'intel': (dzn.PCI['intel'], 1, 4202850, 1, 'Microsoft Direct3D12 (Intel(R) UHD Graphics)'),
    'nvidia': (dzn.PCI['nvidia'], 2, 4202850, 1, 'Microsoft Direct3D12 (NVIDIA GeForce RTX 3050 Laptop GPU)'),
}
PHASES = (0, 1, 7, 0)
TOOLS = ('server', 'renderer', 'strace', 'loader', 'lavapipe', 'spirv')
PERF = 'no_async_mem_alloc,no_async_buffer_create,no_async_image_create,no_async_queue_submit,no_query_feedback'


def backend(name):
    require(name in ORDER, 'Unexpected Venus backend')
    env = dict(GALLIUM_DRIVER='llvmpipe')
    if name == 'cpu':
        env.update(VK_DRIVER_FILES='/usr/share/vulkan/icd.d/lvp_icd.json', NODEVICE_SELECT='1')
    else:
        # Keep both physical devices visible to the renderer. Filter the guest instead.
        env.update(VK_DRIVER_FILES='/run/dzn_icd.json', RENDER_SERVER_EXEC_PATH='/run/trace',
                   GALLIUM_THREAD='0', LD_LIBRARY_PATH='/usr/lib/wsl/lib:/run/lib:/run/spirv')
    return env


def selection(target):
    require(target in LAYOUT, 'Unknown guest Vulkan device')
    env = dict(VK_DRIVER_FILES='/usr/share/vulkan/icd.d/virtio_icd.json', VN_PERF=PERF,
               MESA_SHADER_CACHE_DISABLE='true')
    if target != 'cpu':
        env['MESA_VK_DEVICE_SELECT'] = dzn.PCI[target] + '!'
    return env


def verify_case(row, target, bits):
    require(set(row) == {'target', 'bits', 'program', 'selectors', 'output', 'activity'}
            and row['target'] == target and same(row['bits'], bits)
            and row['program'] == kit.PROGRAMS[str(bits)] and same(row['selectors'], selection(target)),
            'Unexpected probe, bitness, GPU request or environment')
    pci, kind, api, memory, label = LAYOUT[target]
    # VK_DRIVER_ID_MESA_VENUS=22. The driver version refers to Mesa in the guest.
    expected = [f'adapter\t{bits}\t{pci}\t{kind}\t{api}\t109060099\t{memory}\t22\tvenus\tVirtio-GPU Venus ({label})']
    # The shader discards even columns. The three rectangles cover 32*64,
    # 9*31 and 0*59 surviving samples, including one zero-area result.
    for index, n in enumerate(PHASES):
        expected.append(f'samples\t{index}\t{n}\t{32*64*n}\t{9*31*n}\t0')
    require(same(row['output'], expected), 'Wrong adapter or fragment coverage')
    activity = row['activity']
    if target == 'cpu':
        require(activity is None, 'CPU control must not have a WSL device or trace')
        return None
    require(type(activity) is list and len(activity) == len(PHASES), 'Missing process activity')
    counts = []
    field = 'submit' if target == 'intel' else 'hardware_queue'
    for n, value in zip(PHASES, activity):
        require(set(value) == {'submit', 'hardware_queue'} and all(type(v) is int and v >= 0 for v in value.values())
                and value[field] == sum(value.values()), 'Unexpected queue on this WSL driver')
        # The first RTX dispatch can initialize another queue. No driver setup
        # or shutdown is inside the two zero controls or the steady batch.
        require(value[field] in ((1, 2) if n == 1 else (n,)), 'Draws and renderer activity differ')
        counts.append(value[field])
    return counts


def validate(data):
    require(set(data) == {'schema', 'suite', 'sources', 'profile', 'host', 'images', 'after', 'kit',
                          'kit_after', 'boots', 'result'} and same(data['schema'], 1)
            and data['suite'] == 'venus' and data['result'] == 'passed' and same(data['profile'], PROFILE),
            'Wrong VM profile or incomplete Venus run')
    vg.verify_host(data['host'])
    ui.digests(data['sources'], SOURCES)
    ui.digests(data['images'], vm.IMAGE_NAMES)
    require(same(data['after'], data['images']) and data['images']['packages.lock'] == vg.wsl.video.BASE,
            'Template or package list changed')
    medium = data['kit']
    require(set(medium) == {'plan', 'bridge', 'headers', 'programs', 'size', 'sha256'}
            and same(medium['programs'], kit.PROGRAMS) and kit.digest(medium['headers']) == kit.HEADERS
            and type(medium['size']) is int and 31808237 < medium['size'] < 34 * 1024**2
            and vm.valid_digest(medium['sha256']) and data['kit_after'] == medium['sha256'],
            'Unexpected Vulkan kit, headers or probe')
    kit.check_plan(medium['plan'])
    dzn.check_plan(medium['bridge'])
    boots = data['boots']
    require(type(boots) is list and len(boots) == len(ORDER), 'Need CPU and DZN boots')
    ids, results = set(), {}
    for i, (name, boot) in enumerate(zip(ORDER, boots)):
        require(set(boot) == {'gpu', 'selectors', 'boot_id', 'edges', 'before', 'after', 'kit',
                              'tools', 'runs', 'poweroff', 'exit_code', 'shutdown_ms'},
                'Unexpected boot evidence')
        vg.verify_boot(boot, name, ids, selectors=backend)
        ui.digests(boot['tools'], TOOLS)
        require(same(boot['tools'], boots[0]['tools']), 'Renderer or tool changed across boots')
        if i == 0:
            require(boot['kit'] == medium['sha256'] and boot['before'] != boot['after'],
                    'Missing package installation in the CPU control')
        else:
            require(boot['kit'] is None and boot['before'] == boot['after'] == boots[0]['after'],
                    'Expected unchanged package state without a second package volume')
        pairs = [(target, bits) for target in TARGETS[name] for bits in (32, 64)]
        require(type(boot['runs']) is list and len(boot['runs']) == len(pairs), 'Incomplete matrix')
        for (target, bits), case in zip(pairs, boot['runs']):
            results[f'{target}{bits}'] = verify_case(case, target, bits)
    return dict(result='observed', environment='kvm-wsl2', api='vulkan', offscreen=True,
                physical_linux=False, window_tested=False, submissions=results, batches=list(PHASES))
