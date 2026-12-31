"""Replay a four-boot software-rendering control without trusting paths from a report."""
import hashlib
import re

import arch_graphics_test as ui
import arch_render_kit as kit
from arch_report import require, same, verify_blob
import arch_vm as vm

INPUTS = ('tools/arch_render_kit.py', 'tools/arch_render_test.py', 'tools/arch_render_report.py',
          'tools/arch_graphics_audit.py', 'tools/arch_snapshot.py', 'tools/arch_update.py', 'arch/sources.sh')
SOURCES = ui.SOURCES + INPUTS
BOOTS = ('baseline', 'trial', 'reopen', 'return')
CASES = ((64, 'opengl'), (64, 'vulkan'), (32, 'opengl'), (32, 'vulkan'))
SCREENS = ('intro', 'opengl64', 'vulkan64', 'opengl32', 'vulkan32', 'results')
BASE = {'glibc': '2.44+r50+g1848099f063e-1', 'libdrm': '2.4.134-1', 'libglvnd': '1.7.0-3',
        'linux': '7.2.7.arch1-1', 'llvm-libs': '22.1.8-2', 'mesa': '1:26.2.3-1',
        'sdl3': '3.4.16-1', 'vulkan-icd-loader': '1.4.357.0-1'}
ADDED = ('lib32-glibc', 'lib32-libdrm', 'lib32-libglvnd', 'lib32-llvm-libs', 'lib32-mesa',
         'lib32-sdl3', 'lib32-vulkan-icd-loader', 'lib32-vulkan-swrast', 'vulkan-swrast')
NOTE = 'NekoOS · Графика · Проверка сохранения №69\n'
NOTE_HASH = hashlib.sha256(NOTE.encode()).hexdigest()


def source_check(data, commit):
    for name in ui.sources(data['sources']) + INPUTS:
        verify_blob(commit, name, data['sources'][name])


def check_case(row, bits, api, external):
    require(isinstance(row, dict) and row.get('status') == 'passed' and 'frame_ns' in row,
            'Incomplete rendering trial')
    require(re.fullmatch(r'llvmpipe \(LLVM 22\.1\.8, (?:128|256|512) bits\)', row['renderer']),
            'Expected the QEMU software control')
    version = ('4.6 (Compatibility Profile) Mesa 26.2.3-arch1.1' if api == 'opengl' else '1.4.354 (109060099)')
    check_presentation(row, bits, api, external, version, 'software', 'cpu', None)


def check_presentation(row, bits, api, external, version, mode, kind, pci, *, sdl=3004016):
    """Check all scene fields after the suite has identified its expected renderer."""
    values = row['frame_ns']
    require(isinstance(values, list) and len(values) == 120
            and all(type(t) is int and 0 < t <= 90 * 10**9 for t in values)
            and sum(values) <= 90 * 10**9, 'Invalid presentation times')
    cpu, first = row['cpu_us'], row['first_us']
    require(type(cpu) is type(first) is int and 0 < cpu <= 90 * 10**6 * 2 and 0 < first < 90 * 10**6,
            'Invalid process time or first frame')
    ordered = sorted(values)
    key = ('keyboard' if api == 'opengl' else 'pointer') if external else 'synthetic'
    expected = dict(status='passed', api=api, bits=bits, sdl=sdl, video='x11', renderer=row['renderer'],
                    version=version, mode=mode, pci=pci, driver=None, engine_ns=0, input=key,
                    vsync=0, first_us=first, before=[448, 252], after=[576, 324], points=27,
                    warmup=30, frame_ns=values, wall_ns=sum(values), cpu_us=cpu,
                    cpu_percent=round(cpu * 100000 / sum(values), 2), p50_ns=ordered[59], p95_ns=ordered[113],
                    max_ns=ordered[-1])
    expected['class'] = kind
    require(same(row, expected), 'Inconsistent frame result')


VIRTIO_OUTPUTS = dict(complete=True, ports=[
    dict(pci='1af4:1050', driver='virtio_gpu', kind='virtual', state='active')])


def check_measurement(value, system, expanded, external):
    require(set(value) == {'schema', 'interactive', 'system', 'cases', 'physical_verified'}
            and same(value['schema'], 1) and value['physical_verified'] is False
            and value['interactive'] is external and same(value['system'], system), 'Unexpected graphics environment')
    count = 0
    for row, (bits, api) in zip(value['cases'], CASES, strict=True):
        if expanded or (bits, api) == CASES[0]:
            check_case(row, bits, api, external)
            count += 1
        else:
            require(same(row, dict(bits=bits, api=api, status='unavailable',
                                   reason='loader32' if bits == 32 else 'window')),
                    'Expected absent 32-bit loader and unavailable Vulkan before and after the trial')
    return count


def validate(data):
    require(set(data) == {'schema', 'result', 'sources', 'images', 'after', 'kit', 'probe', 'platform',
                          'boots', 'frozen', 'preserved', 'kit_after'}
            and same(data['schema'], 1) and data['result'] == 'passed', 'Incomplete GPU experiment')
    paths = ui.sources(data['sources'])
    require(paths != ui.PRE_SCENE, 'Missing the scene sources')
    ui.digests(data['sources'], paths + INPUTS)
    ui.digests(data['images'], vm.IMAGE_NAMES)
    require(same(data['after'], data['images']) and vm.valid_digest(data['probe'])
            and data['preserved'] == data['frozen'] and vm.valid_digest(data['frozen']),
            'Changed system image or baseline')
    profile = data['platform']
    require(same(profile, dict(machine='q35', gpu='virtio-vga', physical=False, network='none',
                               memory_mb=2048, vcpus=2, accelerator=profile['accelerator'], qemu=profile['qemu']))
            and profile['accelerator'] in ('kvm', 'tcg') and re.fullmatch(r'\d+\.\d+\.\d+', profile['qemu']),
            'Unexpected QEMU profile')
    medium = data['kit']
    require(set(medium) == {'plan', 'size', 'helper', 'sha256'} and type(medium['size']) is int
            and 105395850 < medium['size'] < 128 * 1024**2 and vm.valid_digest(medium['helper'])
            and medium['helper'] != data['probe'] and medium['sha256'] == data['kit_after']
            and vm.valid_digest(medium['sha256']), 'Invalid read-only graphics kit')
    kit.verify_plan(medium['plan'])
    versions = {k: medium['plan']['packages'][k]['version'] for k in ADDED}
    known, boot_ids = {}, set()
    scenes = 0
    for case, boot in zip(BOOTS, data['boots'], strict=True):
        expanded = case in ('trial', 'reopen')
        external = case == 'trial'
        firmware = 'uefi' if case == 'reopen' else 'bios'
        require(set(boot) == {'case', 'boot_id', 'firmware', 'kit', 'marker', 'measurement',
                              'before', 'after', 'screens', 'scanout', 'poweroff'}
                and boot['case'] == case and boot['firmware'] == firmware and boot['poweroff'] is True
                and boot['marker'] == NOTE_HASH and (boot['kit'] == medium['sha256'] if external else boot['kit'] is None)
                and re.fullmatch(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}', boot['boot_id'])
                and boot['boot_id'] not in boot_ids, 'Missing session, kit or test document')
        boot_ids.add(boot['boot_id'])
        for field in ('before', 'after'):
            identity = boot[field]
            installed = expanded and (not external or field == 'after')
            require(vm.valid_digest(identity) and known.setdefault(installed, identity) == identity,
                    'Package or configuration fingerprint changed')
        if external:
            ui.digests(boot['screens'], SCREENS)
            require(len(set(boot['screens'].values())) == len(SCREENS)
                    and same(boot['scanout'], {k: 9 for k in SCREENS[1:-1]}), 'Missing visible frame pixels')
        else:
            require(boot['screens'] == boot['scanout'] == {}, 'Unexpected screens')
        system = dict(kernel='7.2.7-arch1-1', nvidia_module='-', complete=True,
                      environment='kvm' if profile['accelerator'] == 'kvm' else 'qemu',
                      cards=[dict(pci='1af4:1050', driver='virtio_gpu', module='virtio_gpu', branch='virtual')],
                      packages={**BASE, **(versions if expanded else {})},
                      helpers={'64': data['probe'], **({'32': medium['helper']} if expanded else {})})
        if ui.OUTPUTS in data['sources']:
            system['outputs'] = VIRTIO_OUTPUTS
        scenes += check_measurement(boot['measurement'], system, expanded, external)
    require(len(boot_ids) == 4 and len(set(known.values())) == 2, 'Expected install, reboot and return')
    return dict(result='passed', boots=len(boot_ids), software_scenes=scenes, timed_frames=120 * scenes,
                presented_pixels=4 * 9, packages=64, restored=True, physical=False, gpu_verified=False)
