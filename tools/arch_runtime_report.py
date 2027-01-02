"""Replay both Steam Linux Runtime boots using only the published, bounded data."""
import re

import arch_graphics_test as ui
import arch_live_gpu as live
import arch_personal as personal
import arch_render_report as scenes
from arch_report import require, same
import arch_runtime_kit as kit
import arch_runtime_screen as view
import arch_steam_test as steam
import arch_virgl as vg
import arch_virgl_game as game
import arch_vm as vm

SCHEMA = 'neko-steam-runtime-1'
ORDER = ('intel', 'nvidia')
SOURCES = tuple(sorted(set((*vg.SOURCES, *steam.FILES, 'tools/arch_runtime_test.py',
                           'tools/arch_runtime_guest.py', 'tools/arch_runtime_report.py',
                           'tools/arch_runtime_screen.py', 'tools/arch_runtime_kit.py',
                           'tools/arch_virgl_game.py', 'tools/arch_openttd_kit.py', 'tools/arch_input.py',
                           'tools/arch_live_gpu.py', 'tools/arch_driver_kit.py', 'tools/arch_driver_report.py'))))
PROFILE = dict(vg.PROFILE, vcpus=4, memory_mb=4096, firmware='uefi', runtime='sniper',
               steam_client=False, steam_library=False, proton=False)
DEVICES = {'intel': ('Intel(R) UHD Graphics', '4.1'), 'nvidia': ('NVIDIA GeForce RTX 3050 Laptop GPU', '4.2')}


def check_render(guest, gpu, helpers):
    """The driver at the VM boundary comes from NekoOS, SDL in the process comes from Valve."""
    system = dict(kernel=live.KERNEL, nvidia_module='-', complete=True, environment='kvm',
                  cards=[dict(branch='virtual', pci='1af4:1050', module='virtio_gpu', driver='virtio_gpu')],
                  outputs=scenes.VIRTIO_OUTPUTS, packages=live.versions(),
                  helpers={'32': helpers['probe32'], '64': helpers['probe']})
    require(same(guest['system'], system), 'Unexpected virtual adapter or multilib packages')
    name, level = DEVICES[gpu]
    renderer = 'virgl (D3D12 (' + name + '))'
    version = level + ' (Compatibility Profile) Mesa 26.2.3-arch1.1'
    observed = {}
    require(type(guest['cases']) is list and len(guest['cases']) == len(scenes.CASES), 'Missing ABI or API')
    for row, (bits, api) in zip(guest['cases'], scenes.CASES, strict=True):
        if api == 'opengl':
            require(row['renderer'] == renderer, 'Unexpected adapter for guest OpenGL')
            scenes.check_presentation(row, bits, api, True, version, 'virtual', 'accelerated', '1af4:1010',
                                      sdl=3004020)
            details = dict(renderer=renderer, version=version, issues=[])
        else:
            require(re.fullmatch(r'llvmpipe \(LLVM 22\.1\.8, (?:128|256|512) bits\)', row['renderer']),
                    'Expected the software Vulkan control')
            scenes.check_presentation(row, bits, api, True, '1.4.354 (109060099)', 'software', 'cpu', None,
                                      sdl=3004020)
            details = dict(renderer=row['renderer'], version='Mesa 26.2.3-arch1.1 (LLVM 22.1.8)',
                           issues=['software-rendering'])
        observed[api + str(bits)] = details
    require(same(guest['direct'], dict(checks=observed, context='none', version=None))
            and same(guest['inside'], dict(checks=observed, context='pressure-vessel', version=kit.VERSION)),
            'Valve tools and the running probes disagree')


def check_guest(guest, gpu, helpers):
    require(set(guest) == {'phase', 'step', 'libraries', 'system', 'cases', 'direct', 'inside', 'game'}
            and guest['step'] == 'done' and guest['phase'] == gpu and same(guest['libraries'], steam.LIBS),
            'Missing bootstrap libraries, wrong boot or extra information')
    check_render(guest, gpu, helpers)
    session = guest['game']
    files = session['files']
    require(set(files) == ({'northroad'} if gpu == 'intel' else {'northroad', 'onward'}),
            'Wrong save slots')
    for slot in files.values():
        game.verify_save(slot)
    require(same(session, dict(files=files, code=0, container=True, nodes=['/dev/dri/card1'],
                               libraries=['libGLX_mesa.so.0.0.0', 'libgallium-26.2.3-arch1.1.so'])),
            'Wrong runtime, process driver, device or exit')


def validate(data):
    require(set(data) == {'schema', 'profile', 'inputs', 'template', 'inventory', 'result', 'host', 'sources',
                          'boots', 'document_unchanged', 'template_unchanged'}
            and data['schema'] == SCHEMA and same(data['profile'], PROFILE) and same(data['inputs'], kit.expected(data['sources']))
            and vm.valid_digest(data['template']) and data['inventory'] == personal.GAMES_PACKAGES
            and data['result'] == 'passed' and data['document_unchanged'] is data['template_unchanged'] is True
            and type(data['boots']) is list and len(data['boots']) == 2, 'Unexpected runtime test')
    ui.digests(data['sources'], SOURCES)
    vg.verify_host(data['host'])
    for row, gpu in zip(data['boots'], ORDER, strict=True):
        require(set(row) == {'gpu', 'selectors', 'guest', 'scanout', 'frames', 'exit_code', 'poweroff'}
                and row['gpu'] == gpu and same(row['selectors'], vg.selection(gpu))
                and row['poweroff'] is True and same(row['exit_code'], 0)
                and same(row['scanout'], {a + str(b): 9 for b, a in scenes.CASES}),
                'Wrong GPU, interactive pattern or shutdown')
        check_guest(row['guest'], gpu, data['inputs']['helpers'])
        view.verify(row['frames'], gpu)
    a, b = data['boots']
    before, after = a['guest']['game']['files'], b['guest']['game']['files']
    require(same(before['northroad'], after['northroad'])
            and before['northroad']['sha256'] != after['onward']['sha256'], 'Missing, changed or reused save')
    dates = [record['frames'][key]['areas']['date'] for record, key in
             ((a, 'built'), (a, 'saved'), (b, 'restored'), (b, 'continued'))]
    require(dates[0] == dates[1] == dates[2] != dates[3], 'Game did not resume and advance')
    return dict(result='passed', boots=2, runtime='sniper', version=kit.VERSION, valve_checks=16,
                virtual_opengl=4, software_vulkan=4, timed_frames=960, game='OpenTTD 15.3', saves=2,
                continued=True, steam_library=False, proton=False, physical_linux=False, audio_tested=False)
