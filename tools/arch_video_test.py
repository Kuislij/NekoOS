#!/usr/bin/env python3
"""Compare local software and NVIDIA video paths, with no external media or user profiles."""
import argparse
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess as sp
import sys
import tempfile

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import arch_graphics_test as ui
from arch_report import object_fields, replay, require
import arch_update as update
import arch_video_report as report
import arch_vm as vm

ROOT = vm.ROOT


def lab(root, work, *, wsl_gpu):
    """Read-only built system with private scratch space and optional WSL GPU bridge."""
    require(type(wsl_gpu) is bool, 'Select WSL GPU access explicitly')
    bwrap = ['bwrap', '--unshare-all', '--die-with-parent', '--new-session', '--cap-drop', 'ALL']
    gpu = []
    device = []
    if wsl_gpu:
        require(stat.S_ISCHR(os.stat('/dev/dxg', follow_symlinks=False).st_mode)
                and 'microsoft' in os.uname().release.lower(), 'Expected a WSL2 GPU device')
        layer = work / 'mounts'
        for target in ('/usr/lib/wsl/lib', '/usr/lib/wsl/drivers'):
            vm.safe_directory(target)
            (layer / target[1:]).mkdir(parents=True)
            gpu.extend(('--ro-bind', target, target))
        bwrap.extend(('--overlay-src', str(root), '--overlay-src', str(layer), '--ro-overlay', '/'))
        gpu.extend(('--setenv', 'LD_LIBRARY_PATH', '/usr/lib/wsl/lib',
                    '--setenv', 'CUDA_CACHE_DISABLE', '1'))
        device = ['--dev-bind', '/dev/dxg', '/dev/dxg']
    else:
        bwrap.extend(('--ro-bind', str(root), '/'))
    return [*bwrap, '--dev', '/dev', '--proc', '/proc', *device,
            '--tmpfs', '/tmp', '--tmpfs', '/run',
            '--chdir', '/', '--clearenv', '--setenv', 'PATH', '/usr/bin', '--setenv', 'HOME', '/tmp',
            '--setenv', 'LC_ALL', 'C', *gpu]


def sandbox(root, work, mode):
    require(mode in ('cpu', 'wsl-rtx3050'), 'Unknown video mode')
    return [*lab(root, work, wsl_gpu=mode == 'wsl-rtx3050'),
            '--ro-bind', str(ROOT / report.BENCH), '/run/video-benchmark.py',
            '--', '/usr/bin/python3', '-IB', '/run/video-benchmark.py', mode]


def snapshot(folder, root):
    files = {path: vm.sha256_file(ROOT / path) for path in report.INPUTS}
    lock = ROOT / 'out/arch/images/packages.lock'
    vm.safe_regular(lock)
    require(vm.sha256_file(lock) == report.BASE, 'Build the reviewed desktop with mpv first')
    for path in ui.VIDEO_FILES:
        installed = root / path[1:]
        vm.safe_regular(installed)
        require(files[ui.OVERLAY + path] == vm.sha256_file(installed), 'Rebuild the desktop after ' + path)
    binary = root / ui.PROGRAM[1:] / 'probe'
    vm.safe_regular(binary)
    helper = vm.sha256_file(binary)
    require(helper == vm.sha256_file(folder / 'graphics-probe'), 'The installed probe differs from the build')
    return dict(schema=1, inputs=files, template=report.BASE, probe=helper)


def execute(folder, mode, timeout):
    root = vm.safe_directory(folder / 'rootfs')
    require(root.stat().st_uid == 0 and not root.stat().st_mode & 0o022, 'Expected a private system template')
    data = snapshot(folder, root)
    with tempfile.TemporaryDirectory(prefix='video-', dir=folder) as directory:
        work = Path(directory)
        command = sandbox(root, work, mode)
        raw = sp.check_output(command, cwd=work, stdin=sp.DEVNULL, timeout=timeout)
    require(snapshot(folder, root) == data, 'Sources or template changed during the video trial')
    data.update(suite='video-codecs', mode=mode, network=False, display=False, physical_linux=False,
                measurements=json.loads(raw, object_pairs_hook=object_fields))
    verified = report.validate(data)
    filename = ROOT / 'build/logs' / ('arch-video-' + mode + '.json')
    update.atomic_json(filename, data)
    return dict(verified, path=str(filename.relative_to(ROOT)), report_sha256=vm.sha256_file(filename))


def run(args):
    require(sys.platform == 'linux' and os.geteuid() and ROOT.resolve() == ROOT
            and not str(ROOT).startswith('/mnt/'), 'Run as an ordinary Linux user in the Linux workspace')
    folder = vm.safe_directory(ROOT / 'build/arch')
    with vm.file_lock(folder / '.test.lock'), vm.file_lock(folder / '.build.lock', shared=True):
        if args.mode == 'desktop':
            import arch_video_desktop
            return arch_video_desktop.exercise(args.timeout, quick=args.quick_replay, cpus=args.cpus or 2)
        require(shutil.which('bwrap'), 'Install bubblewrap on the Linux build host')
        if args.mode == 'wsl-rtx3050-window':
            import arch_video_window
            return arch_video_window.exercise(folder, sys.modules[__name__], args.timeout)
        return execute(folder, args.mode, args.timeout)


def verifier(data):
    if data.get('suite') == 'video-wsl-window':
        import arch_video_window_report
        return arch_video_window_report
    if data.get('suite') == 'video-desktop':
        import arch_video_desktop_report
        return arch_video_desktop_report
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--cpu', dest='mode', action='store_const', const='cpu',
                      help='Use only software video codecs in a private environment')
    mode.add_argument('--wsl-rtx3050', dest='mode', action='store_const', const='wsl-rtx3050',
                      help='Explicitly expose WSL GPU libraries and /dev/dxg for the RTX 3050 Laptop trial')
    mode.add_argument('--wsl-rtx3050-window', dest='mode', action='store_const', const='wsl-rtx3050-window',
                      help='Expose WSL GPU to private X11 playback on RTX 3050, including CPU fallback and return')
    mode.add_argument('--desktop', dest='mode', action='store_const', const='desktop',
                      help='Check Thunar, mpv, Firefox and virtual stereo output over two offline boots')
    parser.add_argument('--quick-replay', action='store_true',
                        help='With --desktop, resume Firefox within 600 ms of seeking to zero')
    parser.add_argument('--cpus', type=int, choices=(2, 4),
                        help='Virtual CPUs for both --desktop boots (default: 2)')
    mode.add_argument('--verify', type=Path, help='Recheck a saved report without running a codec or VM')
    parser.add_argument('--timeout', type=int, help='Timeout in seconds for the codec test or each VM boot')
    parser.add_argument('--commit', help='Verify the sources of a saved report against this full commit')
    args = parser.parse_args()
    if (args.quick_replay or args.cpus is not None) and args.mode != 'desktop':
        parser.error('--quick-replay and --cpus require --desktop')
    if args.verify:
        if args.timeout is not None:
            parser.error('--timeout requires a new run')
        result = replay(args.verify, lambda data: verifier(data).validate(data),
                        lambda data: verifier(data).sources(data, args.commit),
                        args.commit is not None)
    else:
        if args.timeout is None:
            args.timeout = 900
        if args.commit is not None or not 30 <= args.timeout <= 3600:
            parser.error('use --commit only for a saved report, timeout range 30..3600 seconds')
        result = run(args)
    print('NEKO_VIDEO_PASSED', json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, TypeError, KeyError, ValueError, sp.SubprocessError) as error:
        raise SystemExit('Video QA failed: ' + str(error))
