#!/usr/bin/env python3
"""Measure a focused terminal and real file saves on a disposable two-vCPU VM."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time
import tty

STATE = Path('/run/user/1000/neko-input-load')
KEYS = b'12345678901234567890'


def reader():
    # Acknowledge actual input. No synthetic XTest events are accepted as
    # substitutes by the host protocol. The output lives in guest tmpfs.
    tty.setraw(sys.stdin.fileno())
    with STATE.open('xb', buffering=0) as stream:
        for _ in range(len(KEYS)):
            stream.write(os.read(sys.stdin.fileno(), 1))


def test_turn(helpers, emit, name):
    state = STATE
    state.unlink(missing_ok=True)
    start_cpu = helpers['cpu']()
    start_disk = helpers['disk']()
    terminal = helpers['launch']('xfce4-terminal', '--disable-server', '--title=Neko-load',
                                  '--command=/usr/bin/python3 -IB /usr/local/lib/nekoos/latency.py reader')
    try:
        helpers['wait'](state.exists, 'terminal tty')
        window = helpers['show']('xfce4-terminal', 'Neko-load')
        time.sleep(0.15)
        if int(helpers['output']('xdotool', 'getactivewindow')) != int(window, 16):
            raise RuntimeError('No focus')
        for n in range(len(KEYS)):
            emit('ready', stage=name, index=n)
            end = time.monotonic() + 3
            while state.stat().st_size <= n:
                if time.monotonic() >= end:
                    raise RuntimeError('Input timeout')
                time.sleep(0.001)
            emit('ack', stage=name, index=n)
            if state.read_bytes() != KEYS[:n+1]:
                raise RuntimeError('Missing, duplicate or wrong digit')
            time.sleep(0.08)
        terminal.wait(timeout=5)
    finally:
        if terminal.poll() is None:
            terminal.terminate()
            terminal.wait(timeout=5)
    note = helpers['WORK'] / 'Neko-notes.txt'
    note.write_text(name + '\n')
    doc = helpers['application']('mousepad', 1)
    end_cpu = helpers['cpu']()
    end_disk = helpers['disk']()
    memory = next(int(line.split()[1]) * 1024 for line in Path('/proc/meminfo').read_text().splitlines()
                  if line.startswith('MemAvailable:'))
    busy = 1 - (end_cpu[1] - start_cpu[1]) / (end_cpu[0] - start_cpu[0])
    return {'stage': name, 'document_ms': doc['action_ms'], 'window_ms': doc['window_ms'],
            'cpu_busy_pct': round(100 * busy, 3), 'memory_available_bytes': memory,
            'disk_read_bytes': end_disk[0] - start_disk[0], 'disk_written_bytes': end_disk[1] - start_disk[1]}


def measure(h, emit):
    h['wait'](lambda: h['find_window']('xfce4-panel') and h['find_window']('xfdesktop')
              and h['find_window']('thunar'), 'desktop')
    h['WORK'].mkdir(parents=True, exist_ok=True)
    time.sleep(3)
    turns = [test_turn(h, emit, 'idle')]
    # One single-threaded compressor; no temporary archive or network.
    with open('/dev/zero', 'rb') as zeros:
        worker = subprocess.Popen(['gzip', '-1', '-c'], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, stdin=zeros)
    try:
        time.sleep(1)
        turns.append(test_turn(h, emit, 'loaded'))
        if worker.poll() is not None:
            raise RuntimeError('CPU load stopped early')
    finally:
        worker.terminate()
        worker.wait(timeout=4)
    time.sleep(3)
    turns.append(test_turn(h, emit, 'recovered'))
    packages = subprocess.check_output(['pacman', '-Q'], env={'LC_ALL': 'C', 'PATH': '/usr/bin'})
    versions = {k: v for k, v in (line.split() for line in packages.decode().splitlines())
                if k in ('xfce4-session', 'xfce4-terminal', 'linux', 'mousepad', 'gzip', 'xfwm4')}
    return {'turns': turns, 'packages_sha256': hashlib.sha256(packages).hexdigest(),
            'versions': versions, 'kernel': os.uname().release, 'display': h['output']('xdotool', 'getdisplaygeometry'),
            'interfaces': sorted(path.name for path in Path('/sys/class/net').iterdir())}


def main():
    if os.getuid() != 1000 or not Path('/dev/neko-bench').exists():
        raise RuntimeError('Requires a benchmark guest')
    if sys.argv[1:] == ['reader']:
        return reader()
    if sys.argv[1:] != ['nekoos', '0']:
        raise RuntimeError('Unexpected workload')
    h = runpy.run_path('/usr/local/lib/nekoos/bench.py')
    with h['CHANNEL'].open('wb', buffering=0) as channel:
        def emit(event, **fields):
            channel.write((json.dumps({'event': event, **fields}) + '\n').encode())
        try:
            emit('done', metrics=measure(h, emit))
        except Exception as error:
            emit('failed', error=str(error)[:200])
            raise


if __name__ == '__main__':
    main()
