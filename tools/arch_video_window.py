"""Observe an mpv fallback and the following launch on a private Xvfb screen in WSL2."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import tempfile
import threading
import time

from arch_report import object_fields, require
import arch_update as update
import arch_video_report as video
import arch_video_window_report as report
import arch_vm as vm
import arch_wsl_display as display


def snapshot(folder, root, bench):
    state = bench.snapshot(folder, root)
    state['inputs'].update({name: vm.sha256_file(vm.ROOT / name) for name in report.SOURCES
                            if name not in state['inputs']})
    tools = {}
    for name in report.TOOLS:
        path = '/usr/bin/Xvfb' if name == 'Xvfb' else shutil.which(name)
        require(path is not None, 'Missing host tool ' + name)
        tools[name] = vm.sha256_file(Path(path).resolve(strict=True))
    bridge = {name: vm.sha256_file(Path('/usr/lib/wsl/lib') / name) for name in report.BRIDGE}
    return dict(**state, suite=report.SUITE, platform=report.PLATFORM, bridge=bridge, host_tools=tools)


def sandbox(root, work, screen, bench):
    return [*bench.lab(root, work, wsl_gpu=True), *screen.client(),
            '--ro-bind', vm.ROOT / video.BENCH, '/run/arch_video_bench.py',
            '--ro-bind', vm.ROOT / report.GUEST, '/run/video-window.py',
            '--', '/usr/bin/python3', '-IB', '/run/video-window.py']


def sample(file, offset):
    # The unscaled test clip is four device pixels per source pixel. Sample
    # only the numbered strip and the lighthouse. No capture of the host.
    width = display.SIZE[0]
    line = offset + 4 * (40 + 4 * 173 + 2) * width
    lamp = offset + 4 * ((40 + 4 * 48 + 2) * width + 4 * 244 + 2)
    strip = os.pread(file, 4 * 4 * 78, line)
    light = os.pread(file, 1, lamp + 1)
    require(len(strip) == 4 * 4 * 78 and len(light) == 1, 'Incomplete private framebuffer')
    caps = b''.join(strip[pos:pos + 3][::-1] for pos in (4 * 38, 4 * 310))
    reds = bytes(strip[(4 * (15 + 8 * n) + 2) * 4 + 2] for n in range(8))
    return caps + reds + light


def observe(screen, done):
    # Check XWD metadata once, then use bounded reads instead of copying
    # 4 MiB at every poll. Accept only pixels stable over two observations.
    screen.screen()
    offset = vm.safe_regular(screen.file).st_size - 4 * display.SIZE[0] * display.SIZE[1]
    require(100 <= offset <= 4096 + 256 * 12, 'Unexpected XWD data offset')
    rows = []
    previous = recorded = None
    with screen.file.open('rb') as f:
        while not done.wait(.005):
            raw = sample(f.fileno(), offset)
            reading = report.marker(raw)
            if reading is None:
                recorded = None
            elif raw == previous and reading[0] != recorded:
                require(len(rows) < 2048, 'Too many changes on the private display')
                recorded = reading[0]
                rows.append((time.monotonic_ns(), raw.hex()))
            previous = raw
    return rows


def match(record, rows, lower, upper):
    # The isolated player inherits the same monotonic clock. Strip absolute
    # timestamps and omit observations made outside that player's lifetime.
    for run in record['runs']:
        start, end = run.pop('interval')
        require(type(start) is type(end) is int and lower <= start < end <= upper
                and 0 <= run['cost']['wall_us'] - (end - start) // 1000 <= 100000,
                'Player interval differs from the measured operation')
        lower = end
        run['display'] = [[(stamp - start) // 1000000, raw] for stamp, raw in rows if start <= stamp <= end]
    return record


def exercise(folder, bench, timeout):
    root = vm.safe_directory(folder / 'rootfs')
    require(root.stat().st_uid == 0 and not root.stat().st_mode & 0o022 and
            'microsoft-standard-WSL2' in os.uname().release, 'Expected a private built template on WSL2')
    data = snapshot(folder, root, bench)
    with tempfile.TemporaryDirectory(prefix='video-window-', dir=folder) as directory:
        work = Path(directory)
        with display.private(work) as screen, ThreadPoolExecutor(max_workers=1) as pool:
            cmd = sandbox(root, work, screen, bench)
            done = threading.Event()
            pending = pool.submit(observe, screen, done)
            try:
                begin = time.monotonic_ns()
                raw = sp.check_output(cmd, cwd=work, stdin=sp.DEVNULL, timeout=timeout)
                end = time.monotonic_ns()
            finally:
                done.set()
            require(len(raw) < 2 * 1024**2, 'Unexpected video window output size')
            measurements = match(json.loads(raw, object_pairs_hook=object_fields), pending.result(), begin, end)
    require(data == snapshot(folder, root, bench), 'Program, input or driver changed during playback')
    data['measurements'] = measurements
    summary = report.validate(data)
    filename = vm.ROOT / 'build/logs/arch-video-wsl-window.json'
    update.atomic_json(filename, data)
    return dict(summary, path=str(filename.relative_to(vm.ROOT)), report_sha256=vm.sha256_file(filename))
