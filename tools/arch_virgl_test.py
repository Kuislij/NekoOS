"""Verify the same 32/64-bit scenes on a KVM desktop using CPU, Intel and NVIDIA under WSL2."""
import os
from pathlib import Path
import re
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_graphics_test as ui
import arch_render_kit as kit
import arch_render_report as reference
import arch_render_test as render
from arch_report import require, same
import arch_virgl as lab
import arch_vm as vm
import arch_wsl_report as wsl

ROOT = vm.ROOT
SOURCES = lab.SOURCES + ('tools/arch_virgl_test.py',)
ORDER = ('cpu', 'intel', 'nvidia')
SLOTS = reference.SCREENS[1:-1]
FIELDS = {'gpu', 'selectors', 'boot_id', 'edges', 'before', 'after', 'poweroff', 'exit_code', 'shutdown_ms',
          'kit', 'measurement', 'screens', 'scanout', 'processes'}


def check_gl(row, bits, gpu):
    require(row.get('status') == 'passed', 'No VirGL scene')
    label = row['renderer']
    cpu = gpu == 'cpu'
    if cpu:
        require(re.fullmatch(r'virgl \(LLVMPIPE \(LLVM 21\.1\.8, (?:128|256|512) bits\)\)', label),
                'Unexpected software control on the QEMU host')
    else:
        match = re.fullmatch(r'virgl \((D3D12 \([ -~]{1,120}\))\)', label)
        require(match and wsl.adapter(match[1]) == gpu, 'Requested and actual VirGL adapters differ')
    gl = {'intel': '4.1', 'nvidia': '4.2', 'cpu': '4.3'}[gpu]
    reference.check_presentation(row, bits, 'opengl', True, gl + ' (Compatibility Profile) Mesa 26.2.3-arch1.1',
                                 'software' if cpu else 'virtual', 'cpu' if cpu else 'accelerated',
                                 None if cpu else '1af4:1010')


def check_desktop(record, system):
    m = record['measurement']
    require(set(m) == {'schema', 'interactive', 'system', 'cases', 'physical_verified'}
            and same(m['schema'], 1) and m['interactive'] is True and m['physical_verified'] is False
            and same(m['system'], system), 'Unexpected guest identity')
    ui.digests(record['screens'], reference.SCREENS)
    require(len(set(record['screens'].values())) == len(reference.SCREENS)
            and same(record['scanout'], {name: 9 for name in SLOTS})
            and set(record['processes']) == set(SLOTS), 'Missing visible guest frames or window process')
    labels = set()
    for (bits, api), slot, row in zip(reference.CASES, SLOTS, m['cases'], strict=True):
        exe = render.BASE + ('probe' if bits == 64 else 'probe32')
        lab.verify_process(record['processes'][slot], exe, api, bits)
        if api == 'opengl':
            check_gl(row, bits, record['gpu'])
            labels.add(row['renderer'])
        else:
            reference.check_case(row, bits, api, True)
    require(len(labels) == 1, '32-bit and 64-bit renderers differ')


def validate(data):
    require(set(data) == {'schema', 'suite', 'sources', 'profile', 'host', 'images', 'after', 'probe',
                          'kit', 'kit_after', 'boots', 'result'}
            and same(data['schema'], 1) and data['suite'] == 'virgl' and data['result'] == 'passed'
            and same(data['profile'], lab.PROFILE), 'Incomplete VirGL trial')
    lab.verify_host(data['host'])
    ui.digests(data['sources'], SOURCES)
    ui.digests(data['images'], vm.IMAGE_NAMES)
    helpers = wsl.reviewed_helpers(data['sources'])
    require(same(data['after'], data['images']) and data['images']['packages.lock'] == wsl.video.BASE
            and data['probe'] == helpers['64'], 'Changed template, package set or scene')
    medium = data['kit']
    require(set(medium) == {'plan', 'size', 'helper', 'sha256'} and type(medium['size']) is int
            and 105395850 < medium['size'] < 128 * 1024**2 and vm.valid_digest(medium['helper'])
            and medium['helper'] == helpers['32'] and medium['sha256'] == data['kit_after']
            and vm.valid_digest(medium['sha256']), 'Invalid read-only graphics kit')
    kit.verify_plan(medium['plan'])
    versions = {k: medium['plan']['packages'][k]['version'] for k in reference.ADDED}
    system = dict(kernel='7.2.7-arch1-1', nvidia_module='-', complete=True, environment='kvm',
                  cards=[dict(pci='1af4:1050', driver='virtio_gpu', module='virtio_gpu', branch='virtual')],
                  packages={**reference.BASE, **versions}, helpers={'64': data['probe'], '32': medium['helper']},
                  outputs=reference.VIRTIO_OUTPUTS)
    ids, installed = set(), None
    for gpu, record in zip(ORDER, data['boots'], strict=True):
        require(set(record) == FIELDS, 'Unexpected boot fields')
        lab.verify_boot(record, gpu, ids)
        if installed is None:
            installed = record['after']
            require(installed != record['before'] and record['kit'] == medium['sha256'],
                    'Missing package installation')
        else:
            require(record['kit'] is None and installed == record['before'] == record['after'],
                    'Packages, saved settings or test medium changed on reboot')
        check_desktop(record, system)
    return dict(result='passed', physical_linux=False, boots=len(ids), virtual_opengl=4, software_opengl=2,
                software_vulkan=6, timed_frames=1440, presented_pixels=108)


def prepare(work, root, args):
    return kit.prepare(work, root, args.packages, args.toolchain32)


def exercise(guest, screen, token, record, medium, work, previews):
    gpu = record['gpu']
    if record['kit']:
        render.install(guest, medium, token)
    folder = work / ('screens-' + gpu)
    folder.mkdir(mode=0o700)
    record['processes'] = {}

    def observe(current, name):
        record['processes'][name] = lab.process(current)

    record['measurement'], record['screens'], record['scanout'] = render.manual(
        guest, work, folder, read_display=screen.screen, observe=observe)
    for name, digest in record['screens'].items():
        src = folder / f'arch-render-{name}.png'
        target = previews / f'arch-virgl-{gpu}-{name}.png'
        require(vm.sha256_file(src) == digest, 'The monitor capture changed')
        if os.path.lexists(target):
            vm.safe_regular(target, writable=True)
        os.replace(src, target)


if __name__ == '__main__':
    lab.main(__doc__, 'virgl', ORDER, SOURCES, prepare, exercise, validate)
