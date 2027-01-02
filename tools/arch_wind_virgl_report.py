"""Replay Wind-via-OpenGL results separately from #33's software-rendered controls."""
import re

from arch_report import require, same, verify_blob
import arch_virgl as vg
import arch_vm as vm
import arch_wind_report as wind
import arch_wsl_report as wsl
import windows_wind_pixels as colors
import windows_wind_report as ref
from windows_wind_report import fixed, integer

SUITE = 'wind-virgl'
PROFILE = dict(vg.PROFILE, audio='hda-output', host_audio=False, engine='WineD3D', vulkan='software')
GPUS = ('intel', 'nvidia')
CASES = tuple(f'wine-{arch}-{api}' for api in (9, 11) for arch in ('x64', 'x86'))
SOURCES = tuple(dict.fromkeys((*vg.SOURCES, *wind.SOURCES, 'tools/arch_wind_virgl.py',
                               'tools/arch_virgl_game.py', 'tools/arch_wind_virgl_report.py')))
LINEAR = '-GL_EXT_texture_sRGB_decode'


def decode(value):
    v = value / 255
    return round(255 * (v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4))


def linearized(frame, original):
    """Recognize a redundant sRGB decode, never correct or loosen comparison of captured pixels."""
    raw = colors.pixels(frame, 640, 360, True)
    expected = colors.pixels(original, 640, 360, False)
    return (any(abs(a-b) > 12 for a, b in zip(raw, expected, strict=True))
            and all(abs(a-decode(b)) <= 2 for a, b in zip(raw, expected, strict=True)))


def renderer(name, gpu):
    label = re.fullmatch(r'virgl \((D3D12 \([ -~]{1,120}\))\)', name)
    require(label and wsl.adapter(label[1]) == gpu, 'Wrong physical adapter behind VirGL')
    return dict(renderer=name, mode='accelerated', pci='1af4:1010')


def gl_device(driver, gpu, api, *, blocked=False):
    version = ('4.1' if gpu == 'intel' else '4.2') + ' (Core Profile) Mesa 26.2.3-arch1.1'
    fixed(driver, dict(vendor='Mesa', version=version, maximum='0xa100' if gpu == 'intel' else '0xb100',
                       selected=None if blocked else ('9_3' if api == '9' else '11')), ('renderer',), 'GL context')
    return renderer(driver['renderer'], gpu)


def check_control(control, gpu, key, baseline, media):
    _, arch, api = key.split('-')
    entry = control['entry']
    stopped = control['stopped']
    view = control['view']
    exe = f'Wind{api}.exe'
    require(set(control) == {'entry', 'stopped', 'view'} and gpu == 'intel', 'Unexpected control')
    fixed(entry, dict(launched=True, status='opengl', files={exe: media['binaries'][arch][exe]}),
          ('preserved',), 'control launch')
    wind.registry(entry['preserved'])
    fixed(stopped, dict(preserved=entry['preserved'], override=None), ('driver', 'error', 'exit', 'buffer'),
          'control driver environment or other registry')
    termination = stopped['exit']
    fixed(termination, dict(code=1), ('time_ms', 'wait_ms'), 'control termination')
    require(integer(termination['time_ms'], 1, 420000) and integer(termination['wait_ms'], 0, 90000),
            'Wrong control time')
    gl_device(stopped['driver'], gpu, api, blocked=view is None)
    if view is None:
        require(api == '11' and stopped['error'] == 'D3D11CreateDevice 0x80004005' and stopped['buffer'] is None,
                'Unexpected failure or missing first frame')
        return
    require(api == '9' and stopped['error'] == 'input timeout', 'Expected ESC before input in the color control')
    wind.display(view, arch, 9, 'window', {'d3d9.dll', 'wined3d.dll', 'opengl32.dll'})
    original = wind.original(baseline, key, 'window')
    colors.compare(stopped['buffer'], [640, 360], False, reference=original)
    require(linearized(view['screen'], original) and linearized(view['screen'], stopped['buffer']),
            'Color mismatch does not follow the sRGB transfer curve')


def owner(row):
    # Both WoW64 and 64-bit Wine use the 64-bit Unix side. The Vulkan loader can enumerate
    # lavapipe while WineD3D actually submits via OpenGL. Check the DLLs and WGL trace too.
    fixed(row, dict(exe='/usr/lib/wine/x86_64-unix/wine-preloader', drivers=['/sys/bus/pci/drivers/virtio-pci']),
          ('nodes', 'libraries'), 'VirGL process')
    libs = ['/usr/lib/libgallium-26.2.3-arch1.1.so']
    require(type(row['nodes']) is list and len(row['nodes']) == 1
            and re.fullmatch(r'/dev/dri/card[0-9]{1,2}', row['nodes'][0])
            and row['libraries'] in (libs, libs + ['/usr/lib/libvulkan_lvp.so']),
            'Missing DRM node or Mesa in Wind process')


def check_case(row, gpu, key, baseline, media, system):
    fixed(row, dict(key=key), ('control', 'owners', 'png', 'runs'), 'Wind case')
    control, owners, runs = row['control'], row['owners'], row['runs']
    require(type(runs) is list and type(owners) is dict, 'Missing launches or owners')
    api = key.split('-')[2]
    if control is not None:
        check_control(control, gpu, key, baseline, media)
        require(control['entry']['preserved'] == system['initial']
                and control['stopped']['driver']['renderer'] == system['opengl']['renderer'],
                'Other prefix changed or control ran on another adapter')
        if control['view'] is None:
            require(not runs and owners == {} and row['png'] == {}, 'Blocked device cannot count as a run')
            return []
    require(len(runs) == 2 and (gpu != 'intel' or api == '9'), 'Need two launches per supported case')
    frames = {'window', 'full'} | ({'control'} if control else set())
    require(set(owners) == frames | {'again'} and wind.digests(row['png'], frames), 'Missing evidence')
    for process in owners.values():
        owner(process)
        require(same(process['nodes'], owners['window']['nodes']), 'Changed DRM device')
    measurements = []
    for n, run in enumerate(runs, 1):
        require(set(run) == {'trial', 'graphics'} and set(run['graphics']) == {'driver', 'override'},
                'Incomplete driver data')
        graphics = run['graphics']
        require(graphics['override'] == (LINEAR if control else None)
                and same(gl_device(graphics['driver'], gpu, api), system['opengl'])
                and run['trial']['launch']['preserved'] == system['initial'],
                'Unexpected override, Wine process renderer or registry changes')
        measurements.append(wind.launch(baseline, media, key, n, run['trial']))
    require(ref.same_device(*(s['start'] for s in measurements))
            and runs[0]['trial']['exit']['frames']['input'] == runs[1]['trial']['exit']['frames']['again'],
            'Changed Windows device or failed to restore the saved scene')
    return measurements

def validate(data):
    fixed(data, dict(schema=1, suite=SUITE, result='passed', profile=PROFILE),
          ('host', 'images', 'sources', 'kit', 'boots', 'after', 'kit_after'), 'Wind VirGL report')
    vg.verify_host(data['host'])
    baseline = wind.windows()
    require(wind.digests(data['sources'], vg.ui.window_inputs(data['sources'], SOURCES)) and data['sources'][wind.WINDOWS_PATH] == wind.WINDOWS
            and wind.digests(data['images'], vm.IMAGE_NAMES) and same(data['after'], data['images'])
            and data['images']['boot-mode.txt'] == ref.sha(b'grub\n') and data['images']['packages.lock'] == wind.BASE,
            'Invalid source, disk or package inventory')
    media = data['kit']
    wind.medium(media, data['sources'], baseline)
    require(data['kit_after'] == media['sha256'] and type(data['boots']) is list and len(data['boots']) == 2,
            'Need two independent boots and one unchanged kit')
    ids, measurements, limits, retries = set(), [], [], []
    for boot, gpu in zip(data['boots'], GPUS, strict=True):
        require(set(boot) == {'gpu', 'selectors', 'boot_id', 'edges', 'before', 'after', 'installed', 'guest',
                              'initial_system', 'system', 'seat_stopped', 'kit', 'poweroff', 'exit_code',
                              'shutdown_ms', 'cases'}, 'Wrong boot fields')
        vg.verify_boot(boot, gpu, ids)
        guest = boot['guest']
        for field in ('initial_system', 'system'):
            fixed(boot[field], dict(kernel='7.2.7-arch1-1'), ('packages',), 'Wind kernel')
            require(vm.valid_digest(boot[field]['packages']), 'Missing package inventory')
        require(boot['seat_stopped'] is True and not same(boot['initial_system'], boot['system']),
                'Unconfirmed session shutdown or installation')
        require(boot['before'] != boot['installed'] == boot['after'] and boot['kit'] == media['sha256']
                and guest['boot'] == boot['boot_id'] and type(boot['cases']) is list, 'System changed during Wind')
        wind.system(guest, media['plan'], gl=renderer(guest['opengl']['renderer'], gpu))
        for row, key in zip(boot['cases'], CASES, strict=True):
            pair = check_case(row, gpu, key, baseline, media, guest)
            if not pair:
                limits.append([gpu, key])
            elif row['control'] is not None:
                retries.append([gpu, key])
            measurements.extend(pair)
    # Xfce's per-user first-login marker includes an inode and timestamp, different on independent disks.
    require(all(same(data['boots'][0][field], data['boots'][1][field]) for field in ('initial_system', 'system')),
            'Different kernels or installed packages')
    pairs = len(measurements) // 2
    frames = pairs * len(ref.FIRST + ref.NEXT)
    return dict(mode=SUITE, boots=len(ids), completed_pairs=pairs, blocked=limits, color_retries=retries,
                launches=len(measurements), frames=frames, pixels=2*frames*colors.COUNT,
                max_buffer_error=max(r['max_error'][0] for r in measurements),
                max_screen_error=max(r['max_error'][1] for r in measurements),
                outliers=sum(r['outliers'] for r in measurements), stereo=pairs, alt_tab=pairs, restored=pairs,
                intervals=sum(len(r['durations']) for r in measurements), physical_linux=False)


def sources(data, commit):
    for path in vg.ui.window_inputs(data['sources'], SOURCES):
        verify_blob(commit, path, data['sources'][path])
