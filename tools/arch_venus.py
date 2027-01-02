#!/usr/bin/env python3
"""Check 32/64-bit Vulkan rasterization via Venus under KVM/WSL2, without a swapchain."""
import base64
from contextlib import contextmanager
import gzip
import hashlib
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import tempfile
import textwrap
import time
import uuid

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_graphics_test as ui
import arch_render_test as render
from arch_report import require
import arch_venus_kit as kit
import arch_venus_report as report
import arch_virgl as vg
import arch_vm as vm
import arch_wsl_frames as lab

SERVER = Path('/usr/libexec/virgl_render_server')
SPIRV = vm.ROOT / 'build/arch/rootfs/usr/lib/libSPIRV-Tools.so'
# Only trace the nested test renderer and its children. The directory is private
# tmpfs, outside the guest and the disk overlay, and is destroyed on exit.
TRACE = """#!/bin/sh
umask 077
exec /run/strace -qq -f -y -X raw -e trace=ioctl -e status=successful -P /dev/dxg \
-o /run/observer/log -- /usr/libexec/virgl_render_server "$@"
"""


def tools(tracer):
    lib = Path('/usr/lib/x86_64-linux-gnu')
    files = dict(server=SERVER, strace=tracer, spirv=SPIRV,
                 renderer=lib / 'libvirglrenderer.so.1', loader=lib / 'libvulkan.so.1',
                 lavapipe=lib / 'libvulkan_lvp.so')
    return {key: vm.sha256_file(path.resolve(strict=True)) for key, path in files.items()}


def command(screen, name, disk, base, socket, token, medium, *, observer, tracer):
    # The desktop always uses software GL to keep it out of the D3D12 trace.
    # Only the Venus renderer needs the Windows bridge for the second boot.
    cmd = vg.command(screen, 'cpu', disk, base, socket, token, medium)
    require(cmd.count('q35') == cmd.count('virtio-vga-gl') == 1, 'Unexpected QEMU profile')
    cmd[cmd.index('q35')] = 'q35,memory-backend=mem1'
    cmd += ['-object', 'memory-backend-memfd,id=mem1,size=2G']
    cmd[cmd.index('virtio-vga-gl')] = report.PROFILE['device']
    opts = ['--perms', '0700', '--dir', '/run/xdg', '--setenv', 'XDG_RUNTIME_DIR', '/run/xdg']
    for key, value in report.backend(name).items():
        if key != 'GALLIUM_DRIVER':  # already fixed by vg.command(screen, 'cpu', ...)
            opts.extend(['--setenv', key, value])
    if name == 'dzn':
        driver = disk.parent.parent / 'driver/usr'
        # A private overlay can be rebooted with several DZN profiles.
        # vg.command has already validated this boot's nonce.
        wrapper = disk.parent.parent / f'trace-{token}.sh'
        with wrapper.open('x', encoding='ascii') as f:
            f.write(TRACE)
        wrapper.chmod(0o700)
        for src, dst in ((driver / 'lib', '/run/lib'), (driver / 'share/vulkan/icd.d/dzn_icd.json', '/run/dzn_icd.json'),
                         (SPIRV, '/run/spirv/libSPIRV-Tools.so'), (wrapper, '/run/trace'), (tracer, '/run/strace')):
            opts.extend(['--ro-bind', str(src), dst])
        opts.extend(['--dev-bind', '/dev/dxg', '/dev/dxg', '--bind', str(observer), '/run/observer'])
    index = cmd.index('--')
    cmd[index:index] = opts
    return cmd


@contextmanager
def boot(disk, name, log, timeout, sources, medium):
    path = shutil.which('strace')
    require(path is not None, 'Need strace in PATH to observe the test renderer')
    tracer = Path(path).resolve(strict=True)
    before = tools(tracer)
    with tempfile.TemporaryDirectory(prefix='neko-venus-', dir='/dev/shm') as temp:
        observer = Path(temp)

        def launch(*args):
            return command(*args, observer=observer, tracer=tracer)

        with vg.boot(disk, name, log, timeout, sources, medium, launcher=launch,
                     selectors=report.backend) as (guest, _, token, record):
            record['tools'] = before
            yield guest, observer / 'log' if name == 'dzn' else None, token, record
        require(before == tools(tracer), 'Renderer changed during the test')


def probe_script(binary, target, tag):
    """Only our reviewed helper runs, as uid 1000 in the verified test guest."""
    digest = hashlib.sha256(binary).hexdigest()
    require(digest in kit.PROGRAMS.values() and re.fullmatch('[a-f0-9]{32}', tag), 'Wrong Vulkan fixture')
    payload = '\n'.join(textwrap.wrap(base64.b64encode(gzip.compress(binary, mtime=0)).decode(), 1024))
    env = ' '.join(f'{key}={shlex.quote(value)}' for key, value in report.selection(target).items())
    return f"""set -euo pipefail
test "$(id -u)" = 1000
test "$(ls /sys/class/net)" = lo
export LC_ALL=C {env}
ulimit -c 0
dir=$(mktemp -d "$HOME/occ.XXXXXXXX")
trap 'rm -f -- "$dir/probe"; rmdir "$dir"' EXIT
base64 -d <<'DEMO' | gzip -dc > "$dir/probe"
{payload}
DEMO
chmod 700 "$dir/probe"
test "$(sha256sum < "$dir/probe" | cut -d' ' -f1)" = {digest}
timeout --foreground -k 2 80 "$dir/probe" {tag}
"""


def measure(guest, trace, work, target, bits):
    program = work / ('raster' + str(bits))
    binary = vm.read_regular(program)
    require(vm.sha256_file(program) == kit.PROGRAMS[str(bits)], 'Wrong helper bitness')
    tag = uuid.uuid4().hex
    script = probe_script(binary, target, tag)
    guest.send('bash -c ' + shlex.quote(script) + ' && ' + vm.marker_command(tag + '-done')
               + ' || ' + vm.marker_command('ARCH_GUEST_FAILED'))
    guest.wait(tag + '-ready-0')
    activity = [] if trace else None
    for i, count in enumerate(report.PHASES):
        # The guest waits at each boundary with a live device. Exclude setup,
        # allocation, shader compilation, and teardown from all four intervals.
        if trace:
            time.sleep(.08)
            before = vm.safe_regular(trace, writable=True)
        guest.send(str(count))
        guest.wait(f'{tag}-ready-{i+1}')
        if trace:
            time.sleep(.08)
            with os.fdopen(os.open(trace, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as f:
                end = os.fstat(f.fileno())
                require(os.path.samestat(before, end) and before.st_size <= end.st_size <= 16 * 1024**2,
                        'Unexpected renderer trace')
                f.seek(before.st_size)
                raw = f.read(end.st_size - before.st_size)
            activity.append(lab.counters(re.sub(rb'^\d+ +', b'', raw, flags=re.M)))
    guest.send('')
    guest.wait(tag + '-done')
    output = [line[len(tag)+1:] for line in guest.content().splitlines() if line.startswith(tag + ' ')]
    case = dict(target=target, bits=bits, selectors=report.selection(target), output=output,
                activity=activity, program=hashlib.sha256(binary).hexdigest())
    counts = report.verify_case(case, target, bits)
    print('NEKO_VENUS_RASTER', target, bits, counts if trace else 'no Windows device', flush=True)
    return case


def exercise(guest, trace, token, record, medium, work, previews):
    if record['kit']:
        render.install_packages(guest, medium, token, len(medium['plan']['packages']))
    require((trace is not None) == (record['gpu'] == 'dzn'), 'Unexpected renderer observer')
    record['runs'] = [measure(guest, trace, work, target, bits)
                      for target in report.TARGETS[record['gpu']] for bits in (32, 64)]


if __name__ == '__main__':
    vg.main(__doc__, 'venus', report.ORDER, report.SOURCES, kit.prepare, exercise, report.validate,
            boot_vm=boot, profile=report.PROFILE)
