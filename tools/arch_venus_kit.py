"""Assemble the signed guest packages and offscreen Vulkan fixture in disposable storage."""
import json
from pathlib import Path
import subprocess as sp

import arch_graphics_audit as audit
import arch_render_kit as kit
from arch_report import require
import arch_video_test as video
import arch_vm as vm
import arch_wsl_vulkan as dzn

FIXTURES = 'tests/fixtures/venus/'
SOURCES = tuple(FIXTURES + f for f in ('probe.c', 'cover.frag', 'cover.vert'))
NAMES = ('vulkan-virtio', 'lib32-vulkan-virtio', 'lib32-vulkan-icd-loader')
PLAN = '2dc9dc403b9dd421d7858dca096435b135b8dea300656fd3139e81777d16e795'
HEADERS = '116b5898290b38ccad2c32aabd2e9dafd7b99cb0badea61cf85d22c6ea58fd86'
PROGRAMS = {'32': 'b63aa03f0085afa9e28c9a39ec9d42a35430e113c0126f214ceeec6ee62d669b',
            '64': 'df6d989127c6190e509ad6e15f209dfdc0cb80dfb4bb307ef30047c8b83ea7ec'}


def digest(data):
    return audit.digest(json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False).encode())


def check_plan(plan):
    require(digest(plan) == PLAN, 'Unexpected Venus dependencies or signers')


def parse(text):
    rows = kit.package_rows(text, 32 * 1024**2)
    require(set(NAMES) <= rows.keys() and len(rows) == 29 and sum(v[0]['download'] for v in rows.values()) == 31808237,
            'Unexpected Venus package closure')
    return rows


def headers(root, source, cache):
    config, _ = audit.pins(root)
    lines = audit.sandbox(root, source, 'pacman', '-Sp', '--noconfirm', '--needed', '--print-format',
                          audit.FORMAT, 'vulkan-headers')
    rows = kit.package_rows(lines.decode(), 2 * 1024**2)
    require(set(rows) == {'vulkan-headers'}, 'Unexpected SDK dependencies')
    _, entry = kit.review_package(root, source, cache, [config['PRIMARY'], config['SECONDARY']],
                                  config['REPOSITORY_SNAPSHOT'], next(iter(rows.items())))
    require(digest(entry) == HEADERS, 'Unexpected Vulkan headers')
    return entry


# Reuse the Arch compiler, shaderc and loader. The 32-bit link consumes only
# headers and libraries from the private sysroot and the signed guest loader.
COMPILE = r"""set -euo pipefail
cd /tmp
bsdtar -xf /run/files/vulkan-headers usr/include
for f in cover.vert cover.frag; do
    glslc --target-env=vulkan1.1 -O -mfmt=c /run/code/"$f" -o "$f.inc"
done
args=()
loader=libvulkan.so.1
if [[ $1 == 32 ]]; then
    loader=libvulkan.so.1.4.357
    bsdtar -xf /run/files/lib32-vulkan-icd-loader "usr/lib32/$loader"
    libc=/run/sysroot/usr/lib/i386-linux-gnu
    libgcc=/run/sysroot/usr/lib/gcc/i686-linux-gnu/15
    args=(-m32 --sysroot=/run/sysroot -isystem /run/sysroot/usr/include/i386-linux-gnu
          -B"$libc" -B"$libgcc" -L"$libc" -L"$libgcc" -L/tmp/usr/lib32)
fi
gcc -I/tmp -Wall -Wextra -Werror -O2 -std=c17 -I/tmp/usr/include "${args[@]}" /run/code/probe.c \
    -Wl,-z,now,-z,relro -o /tmp/buffer -l:"$loader"
cat /tmp/buffer
"""


def compile_programs(root, work, source, toolchain):
    base = video.lab(root, work, wsl_gpu=False)
    code = vm.safe_directory(vm.ROOT / FIXTURES)
    base += ['--ro-bind', source, '/run/files', '--ro-bind', code, '/run/code']
    for bits, expected in PROGRAMS.items():
        mounts = ['--ro-bind', toolchain, '/run/sysroot'] if bits == '32' else []
        binary = sp.run([*base, *mounts, '--', 'bash', '-ec', COMPILE, '--', bits], stdout=sp.PIPE,
                        stdin=sp.DEVNULL, check=True, timeout=90).stdout
        require(audit.digest(binary) == expected, 'Unexpected Vulkan QA executable for ' + bits)
        with (work / ('raster' + bits)).open('xb') as f:
            f.write(binary)


def prepare(work, root, args):
    source, output, root, cache = kit.directories(work, root, args.packages)
    default = vm.ROOT / 'build/host-tools/live-gpu-ubuntu-26.04/sysroot'
    toolchain = vm.safe_directory(args.toolchain32 or default)
    require(toolchain != Path('/') and toolchain.resolve() == toolchain and not str(toolchain).startswith('/mnt/'),
            'Use the private i386 toolchain on Linux storage')
    for rel in ('usr/lib/i386-linux-gnu/Scrt1.o', 'usr/lib/gcc/i686-linux-gnu/15/libgcc.a'):
        vm.safe_regular(toolchain / rel)
    plan = kit.multilib_packages(root, source, cache, NAMES, parse, check_plan)
    sdk = headers(root, source, cache)
    compile_programs(root, work, source, toolchain)
    medium, info = kit.pack(work, source, output, plan)

    # Keep the WSL driver out of the guest volume, even in the DZN trial.
    signed = work / 'bridge-packages'
    signed.mkdir(mode=0o700)
    bridge = dzn.packages(root, signed, cache)
    dzn.stage(root, signed, work / 'driver')
    return medium, dict(sha256=vm.sha256_file(medium), size=info.st_size, plan=plan, headers=sdk,
                        bridge=bridge, programs=PROGRAMS)
