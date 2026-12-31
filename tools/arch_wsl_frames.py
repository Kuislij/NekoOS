#!/usr/bin/env python3
"""Measure the NekoOS OpenGL probe on Intel and NVIDIA via the WSL2 D3D12 bridge."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import tempfile
import time

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_render_test as render
from arch_report import replay, require
import arch_update as update
import arch_video_test as video
import arch_vm as vm
import arch_wsl_display as display
import arch_wsl_report as report
from windows_wind_pixels import png

ROOT = vm.ROOT
PATH = render.BASE + 'probe'
# Linux x86_64 WSL UAPI, d3dkmthk.h: LX_DXSUBMITCOMMAND / LX_DXSUBMITCOMMANDTOHWQUEUE.
# Only count completed successful ioctls from our own scene, not global GPU utilization.
SUBMIT = re.compile(rb'^(?:\[pid +[0-9]+\] )?ioctl\([0-9]+</dev/dxg>, (0xc180470f|0xc0384734), '
                    rb'0x[0-9a-f]+\) += 0$', re.M)


def counters(raw):
    hits = SUBMIT.findall(raw)
    return dict(submit=hits.count(b'0xc180470f'), hardware_queue=hits.count(b'0xc0384734'))


def snapshot(folder, root, *, suite='wsl-opengl', sources=report.SOURCES):
    files = {path: vm.sha256_file(ROOT / path) for path in sources}
    lock = ROOT / 'out/arch/images/packages.lock'
    vm.safe_regular(lock)
    require(vm.sha256_file(lock) == report.video.BASE, 'Expected the reviewed Arch package set')
    binary = root / PATH[1:]
    vm.safe_regular(binary)
    helper = vm.sha256_file(binary)
    require(helper == vm.sha256_file(folder / 'graphics-probe') == report.PROBE,
            'Use the same probe as the reviewed render-outputs trial')
    for name in ('frames.py', 'diagnostics.py', 'renderer.py'):
        path = render.BASE + name
        vm.safe_regular(root / path[1:])
        require(files[render.ui.OVERLAY + path] == vm.sha256_file(root / path[1:]), 'Rebuild after ' + path)
    tools = {}
    for key in report.TOOLS:
        path = shutil.which(key)
        require(path is not None, f'Missing {key} in PATH')
        tools[key] = vm.sha256_file(Path(path).resolve(strict=True))
    bridge = {key: vm.sha256_file(Path('/usr/lib/wsl/lib') / key) for key in report.BRIDGE}
    version = sp.check_output(['strace', '-V'], text=True, timeout=5).splitlines()[0]
    return dict(schema=1, suite=suite, packages=report.video.BASE, probe=helper, sources=files,
                platform=dict(kernel=os.uname().release, tools=tools, bridge=bridge, trace_version=version),
                network=False, physical_linux=False, host_display=False)


def visible(screen, process):
    for _ in range(260):
        require(process.poll() is None, 'Probe closed before the first frame')
        data = screen.screen()
        found = render.frame(data)
        if found:
            size, x, y = found
            require(size == display.SIZE, 'Unexpected Xvfb dimensions')
            return data, dict(origin=[x, y], sha256=hashlib.sha256(data).hexdigest(),
                              points=len(render.POINTS))
        time.sleep(.06)
    raise TimeoutError('No unscaled WSL frame with the expected nine colors')


def interactive(screen, base, controls, api, selectors, key, traced):
    require(api in ('vulkan', 'opengl'), 'Unexpected scene API')
    title = 'Vulkan' if api == 'vulkan' else 'OpenGL'
    cmd = []
    if traced:
        cmd.extend(['strace', '-qq', '-f', '-y', '-X', 'raw', '-e', 'trace=ioctl',
                    '-e', 'status=successful', '-P', '/dev/dxg', '--'])
    cmd.extend(base)
    for k, v in selectors.items():
        cmd.extend(['--setenv', k, v])
    cmd.extend(['--', PATH, '--render', api, '--interactive'])
    activity = None
    # Keep tracing output anonymous and short-lived. Persist only the two counts.
    with os.fdopen(os.memfd_create('wsl-frames', os.MFD_CLOEXEC), 'w+b') as trace:
        with sp.Popen(cmd, stdin=sp.DEVNULL, stderr=trace, stdout=sp.PIPE) as proc:
            try:
                frame, capture = visible(screen, proc)
                offset = os.fstat(trace.fileno()).st_size
                event = (['key', 'space'] if key == 'keyboard' else
                         ['mousemove', '--window', '%1', '80', '80', 'click', '1'])
                sp.run([*controls, '--', 'xdotool', 'search', '--onlyvisible', '--name', title,
                        'windowfocus', '--sync', *event], check=True, timeout=6, stdin=sp.DEVNULL)
                raw, _ = proc.communicate(timeout=40)
                require(proc.returncode == 0 and len(raw) <= 8192, 'Probe failed during rendering')
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
        if traced:
            trace.seek(offset)
            fragment = trace.read(4*2**20 + 1)
            require(len(fragment) <= 4*2**20, 'Too many ioctl records')
            activity = counters(fragment)
    output = raw.decode('ascii')
    return output, activity, capture, frame


def measure(screen, base, controls, index, previews):
    name = report.RUNS[index]
    traced = index < len(report.PROFILES)
    key = 'keyboard' if index % 2 == 0 else 'pointer'
    selectors = report.selection(name)
    output, activity, capture, frame = interactive(screen, base, controls, 'opengl', selectors, key, traced)
    vendor, row = report.scene(output, key)
    if traced:
        report.activity(activity, vendor)
    print('NEKO_WSL_GL', index+1, name, row['renderer'], key, activity if traced else 'untraced', flush=True)
    if index == 0:
        with (previews / 'wsl-opengl.png').open('xb') as out:
            out.write(png(frame))
    return dict(request=name, selectors=selectors, display=capture, raw=output, post_input=activity)


def preflight():
    require(sys.platform == 'linux' and os.geteuid() and os.uname().machine == 'x86_64'
            and 'microsoft-standard-WSL2' in os.uname().release
            and not str(ROOT).startswith('/mnt/'), 'Run as a user on WSL2 Linux storage')
    folder = vm.safe_directory(ROOT / 'build/arch')
    root = vm.safe_directory(folder / 'rootfs')
    require(root.stat().st_uid == 0 and not root.stat().st_mode & 0o022, 'Expected a private system template')
    logs = vm.safe_directory(ROOT / 'build/logs', create=True)
    previews = vm.safe_directory(ROOT / 'out/previews', create=True)
    return folder, root, logs, previews


def run():
    folder, root, logs, previews = preflight()
    with vm.file_lock(folder / '.test.lock'), vm.file_lock(folder / '.build.lock', shared=True), \
            tempfile.TemporaryDirectory(prefix='wsl-gl-', dir=folder) as temp:
        data = snapshot(folder, root)
        work = Path(temp)
        with display.private(work) as screen:
            access = screen.client()
            controls = [*video.lab(root, work, wsl_gpu=False), *access]
            base = [*video.lab(root, work, wsl_gpu=True), *access,
                    '--setenv', 'SDL_VIDEODRIVER', 'x11', '--setenv', 'MESA_SHADER_CACHE_DISABLE', 'true']
            sp.run([*controls, '--', 'xset', 'q'], check=True, stdout=sp.DEVNULL, timeout=5)
            runs = [measure(screen, base, controls, i, work) for i in range(len(report.RUNS))]
        require(snapshot(folder, root) == data, 'Sources, tools or runtime changed during measurement')
        data['runs'] = runs
        summary = report.validate(data)
        target = previews / 'wsl-opengl.png'
        if os.path.lexists(target):
            vm.safe_regular(target, writable=True)
        os.replace(work / target.name, target)
        output = logs / 'arch-wsl-opengl.json'
        update.atomic_json(output, data)
        return dict(report_sha256=vm.sha256_file(output), **summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--verify', type=Path, help='Read a saved report offline')
    mode.add_argument('--measure', action='store_true',
                      help='Expose /dev/dxg to the built probe on a private display and trace its GPU submissions')
    parser.add_argument('--commit', help='Check Git inputs in a saved measurement')
    args = parser.parse_args()
    if args.measure and args.commit is not None:
        parser.error('--commit only applies to --verify')
    if args.verify:
        result = replay(args.verify, report.validate, lambda d: report.source_check(d, args.commit),
                        args.commit is not None)
    else:
        result = run()
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, RuntimeError, sp.SubprocessError) as error:
        sys.exit(f'NEKO_WSL_GL_FAILED: {error}')
