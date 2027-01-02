"""Replay Vulkan observations on the private WSL bridge. Never open a GPU during replay."""
import hashlib
import json
import re

from arch_report import require, same, verify_blob
import arch_wsl_report as wsl

SOURCES = tuple(dict.fromkeys((*wsl.SOURCES, 'tools/arch_wsl_vulkan.py', 'tools/arch_wsl_vulkan_report.py',
                               'tools/arch_graphics_audit.py', 'tools/arch_render_kit.py', 'tools/arch_snapshot.py')))
SUITE = 'wsl-vulkan'
PLAN = '62b26b63d79e5f9ad005928f1a4dfa823d6e6331a9763fb071444321cc543649'
SCANOUT = 'd57db4746b673846a6695deebc88d863838143bee8e156afd28eba1f03c0e13c'
PROFILES = ('automatic', 'intel', 'nvidia', 'missing', 'cpu')
RUNS = PROFILES + wsl.TIMED + ('automatic',)
PCI = {'intel': '8086:9a68', 'nvidia': '10de:25a2', 'missing': 'ffff:ffff'}
TYPES = {'intel': 'integrated', 'nvidia': 'discrete', 'cpu': 'cpu'}
# Driver IDs, PCI IDs and API releases for this specific laptop and snapshot.
DRIVERS = {'cpu': ('MESA_LLVMPIPE', 'llvmpipe', '1.4.354'), 'gpu': ('MESA_DOZEN', 'Dozen', '1.2.354')}
EXTENSIONS = ('VK_KHR_external_memory_fd', 'VK_KHR_external_semaphore_fd', 'VK_KHR_external_fence_fd',
              'VK_EXT_external_memory_dma_buf', 'VK_EXT_image_drm_format_modifier', 'VK_EXT_queue_family_foreign',
              'VK_KHR_swapchain')
WARNING = 'WARNING: dzn is not a conformant Vulkan implementation, testing use only.'


def check_plan(plan):
    data = json.dumps(plan, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    require(hashlib.sha256(data).hexdigest() == PLAN, 'Unexpected DZN packages, versions, databases or signers')


def selection(name):
    require(name in PROFILES, 'Unknown Vulkan selection')
    driver = 'lvp' if name == 'cpu' else 'dzn'
    env = dict(VK_DRIVER_FILES=f'/usr/share/vulkan/icd.d/{driver}_icd.json')
    if name in PCI:
        env['MESA_VK_DEVICE_SELECT'] = PCI[name] + '!'
    if name == 'cpu':
        env['NODEVICE_SELECT'] = '1'
    return env


def inventory(stdout, stderr):
    """Project vulkaninfo output onto a fixed allowlist. Discard paths, IDs and UUIDs."""
    require(0 < len(stdout) <= 2**21 and len(stderr) <= 4096, 'Unexpected vulkaninfo output')
    errors = set(stderr.decode('ascii').splitlines())
    require(errors <= {WARNING}, 'Unexpected Vulkan diagnostics')
    text = stdout.decode('utf-8')
    parts = re.split(r'^GPU([0-9]+):\s*$', text, flags=re.M)
    require(parts[1::2] in (['0'], ['0', '1']) and
            re.search(r'^\s*VK_KHR_xcb_surface\s+: extension revision [0-9]+$', parts[0], re.M),
            'Missing GPU properties or XCB surface')
    devices = []
    for block in parts[2::2]:
        def value(field):
            matches = re.findall(r'^[ \t]*' + field + r'[ \t]*=[ \t]*(.+)$', block, re.M)
            require(len(matches) == 1, 'Missing or repeated Vulkan property ' + field)
            return matches[0].strip()

        available = set(re.findall(r'^[ \t]*(VK_\w+)\s+: extension revision [0-9]+$', block, re.M))
        devices.append(dict(vendor=value('vendorID'), device=value('deviceID'), renderer=value('deviceName'),
                            kind=value('deviceType'), version=value('apiVersion').split()[0],
                            driver_id=value('driverID'), driver=value('driverName'),
                            extensions={k: k in available for k in EXTENSIONS}))
    return dict(testing_only=WARNING in errors, devices=devices)


def check_device(device):
    require(set(device) == {'vendor', 'device', 'renderer', 'kind', 'version', 'driver_id', 'driver', 'extensions'},
            'Unexpected device fields')
    vendor, number, renderer = device['vendor'], device['device'], device['renderer']
    if vendor == '0x10005' and number == '0x0000':
        target = wsl.adapter(renderer)
        require(target == 'cpu', 'Unexpected software adapter')
    else:
        matches = [k for k in wsl.GPU if (vendor, number) == tuple('0x' + x for x in PCI[k].split(':'))]
        require(len(matches) == 1, 'Unknown device on this laptop')
        target = matches[0]
        require(re.fullmatch(r'Microsoft Direct3D12 \(' + wsl.SELECTORS[target] + r'(?:\(R\))? [ -~]{1,100}\)',
                             renderer), 'Device and Vulkan renderer disagree')
    cpu = target == 'cpu'
    driver_id, driver, version = DRIVERS['cpu' if cpu else 'gpu']
    flags = device['extensions']
    require(set(flags) == set(EXTENSIONS) and all(type(v) is bool for v in flags.values())
            and flags['VK_KHR_swapchain'] and flags['VK_KHR_external_memory_fd']
            and device['driver_id'] == 'DRIVER_ID_' + driver_id and device['driver'] == driver
            and device['version'] == version
            and device['kind'] == 'PHYSICAL_DEVICE_TYPE_' + TYPES[target].upper() + ('' if cpu else '_GPU'),
            'Unexpected Vulkan driver, version, type or extension set')
    return target


def check_inventory(profiles):
    require(set(profiles) == set(PROFILES), 'Missing Vulkan inventory')
    seen = {}
    for key in PROFILES:
        group = profiles[key]
        require(set(group) == {'testing_only', 'devices'} and group['testing_only'] is (key != 'cpu')
                and isinstance(group['devices'], list), 'Missing DZN warning or wrong driver')
        expected = set(wsl.GPU) if key in ('automatic', 'missing') else {key}
        found = set()
        for device in group['devices']:
            target = check_device(device)
            require(target not in found and same(device, seen.setdefault(target, device)), 'Inconsistent Vulkan GPU')
            found.add(target)
        require(found == expected, 'Unexpected device list for ' + key)
    return seen


def validate(data):
    wsl.check_platform(data, suite=SUITE, sources=SOURCES, extra=('overlay', 'inventory'))
    check_plan(data['overlay'])
    devices = check_inventory(data['inventory'])

    def scene(raw, key):
        row = wsl.frames.parse(raw, 0, 64, 'vulkan', True, {'environment': 'wsl', 'cards': []})
        require(row['status'] == 'passed', 'No completed WSL Vulkan scene')
        matches = [k for k in devices if PCI.get(k) == row['pci']]
        require(len(matches) == 1, 'Unknown Vulkan PCI ID')
        target = matches[0]
        gpu = target in wsl.GPU
        device = devices[target]
        require(row['renderer'] == device['renderer'] and row['class'] == TYPES[target]
                and row['version'] == device['version'] + ' (109060099)'
                and row['mode'] == ('virtual' if gpu else 'software') and row['sdl'] == 3004016
                and row['video'] == 'x11' and row['input'] == key and row['vsync'] == 0
                and row['engine_ns'] == 0 and row['driver'] is None and 'nvml_sm_percent' not in row,
                'Probe and Vulkan driver, device, input or environment disagree')
        return target, row

    result = wsl.experiment(data, api='vulkan', profiles=PROFILES, order=RUNS, scanout=SCANOUT,
                            selectors=selection, parse=scene)
    return dict(**result, testing_only=True, guest_vulkan_tested=False)


def source_check(data, commit):
    for name in wsl.ui.window_inputs(data['sources'], SOURCES):
        verify_blob(commit, name, data['sources'][name])
