#!/usr/bin/env python3
"""Profile the first useful desktop action, then a short, repeatable pressure cycle."""
from collections import Counter
import hashlib
import json
import mmap
import os
from pathlib import Path
import runpy
import subprocess
import time

LIB = Path('/usr/local/lib/nekoos')
HOLD = 384 * 1024**2
OBSERVE_SECONDS = 5


def task_wakeups(proc=Path('/proc')):
    """Count wakeups for surviving threads only. No command lines, environment or paths."""
    values = {}
    for stat in proc.glob('[0-9]*/task/[0-9]*/stat'):
        pid = stat.parents[2].name
        if pid == str(os.getpid()):
            continue
        try:
            raw = stat.read_text()
            start = int(raw.rsplit(')', 1)[1].split()[19])
            name = raw.split('(', 1)[1].rsplit(')', 1)[0]
            for line in (stat.parent / 'sched').read_text().splitlines():
                field, _, value = line.partition(':')
                if field.strip().split('.')[-1] == 'nr_wakeups':
                    values[pid, stat.parent.name, start] = (name, int(value))
                    break
        except (OSError, ValueError, IndexError):
            continue  # Exited or inaccessible task.
    if not values:
        raise RuntimeError('No scheduler wakeup counters')
    return values


def changes(before, after, duration):
    common = before.keys() & after.keys()
    counts = Counter()
    for task in sorted(common):
        name, end = after[task]
        change = end - before[task][1]
        if change < 0:
            raise RuntimeError('Scheduler counters went backwards')
        if change:
            counts[name] += change
    if not common or not counts or duration <= 0:
        raise RuntimeError('No matched scheduler activity')
    return dict(wakeups=sum(counts.values()), matched_tasks=len(common),
                seen_before=len(before), seen_after=len(after),
                wakeup_interval_ms=duration, wakeup_top=dict(counts.most_common(10)))


def observe(h):
    before = task_wakeups()
    start = h['elapsed']()
    data = h['idle'](OBSERVE_SECONDS, lambda _: None)
    after = task_wakeups()
    data.update(changes(before, after, h['elapsed']() - start))
    return data


def startup():
    """Kernel start ticks of the first surviving process of each relevant kind."""
    names = ('lightdm', 'xorg', 'xfce4-session', 'xfwm4', 'xfsettingsd', 'xfce4-panel', 'thunar',
             'xfdesktop', 'pipewire', 'wireplumber', 'nm-applet', 'xfce4-screensav', 'networkmanager')
    marks = {}
    ticks = os.sysconf('SC_CLK_TCK')
    for path in Path('/proc').glob('[0-9]*/stat'):
        try:
            raw = path.read_text()
            name = raw.split('(', 1)[1].rsplit(')', 1)[0].lower()
            if name in names:
                ms = round(int(raw.rsplit(')', 1)[1].split()[19]) * 1000 / ticks)
                marks[name] = min(ms, marks.get(name, ms))
        except (OSError, ValueError, IndexError):
            continue
    return dict(sorted(marks.items(), key=lambda item: item[1]))


def boot_markers(output):
    """Monotonic microseconds from PID 1 on this boot. Exclude firmware wall time."""
    fields = ('InitRDTimestampMonotonic', 'UserspaceTimestampMonotonic')
    raw = output('systemctl', 'show', '-p', fields[0], '-p', fields[1])
    values = dict(line.split('=', 1) for line in raw.splitlines())
    initrd, system = (int(values[key]) for key in fields)
    if not 0 < initrd < system:
        raise RuntimeError('No supervised initramfs or invalid boot timestamps')
    return dict(kernel_us=initrd, initrd_us=system - initrd, userspace_start_us=system)


def pressure(h, load, emit):
    stages = []
    turns = []

    def step(stage):
        time.sleep(3)
        stages.append(dict(stage=stage, **observe(h)))
        turns.append(load['test_turn'](h, emit, stage))

    step('idle')
    # Touch every page, then hold the allocation only for the loaded stage.
    with mmap.mmap(-1, HOLD, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS) as held:
        for i in range(0, HOLD, mmap.PAGESIZE):
            held[i] = 1
        with open('/dev/zero', 'rb') as zeros:
            worker = subprocess.Popen(['gzip', '-1', '-c'], stdin=zeros,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            step('loaded')
            if worker.poll() is not None:
                raise RuntimeError('Background compression stopped early')
        finally:
            worker.terminate()
            worker.wait(timeout=5)
    step('recovered')
    return stages, turns


def session(h, load, emit):
    emit('start')
    ready = h['start_session'](emit, 'nekoos', 0)
    # Use the first file manager instance. Time navigation from input to the
    # actual folder name, keeping keyboard readiness distinct from folder readiness.
    dest = h['WORK'] / 'test-folder'
    dest.mkdir(parents=True, exist_ok=True)
    original = h['show']('thunar', '')
    before = h['elapsed']()
    h['keys']('ctrl+l')
    h['output']('xdotool', 'type', '--clearmodifiers', '--delay', '1', str(dest))
    h['keys']('Return')
    h['wait'](lambda: h['find_window']('thunar', 'test-folder') == original, 'open test folder')
    ready['folder_ms'] = h['elapsed']()
    ready['navigation_ms'] = ready['folder_ms'] - before
    emit('folder')
    marks = startup()
    env = dict(os.environ, LC_ALL='C', SYSTEMD_COLORS='0', SYSTEMD_URLIFY='0', SYSTEMD_PAGER='cat')
    chain = subprocess.check_output(['systemd-analyze', 'critical-chain', 'graphical.target', 'lightdm.service'],
                                    env=env, text=True, timeout=15).splitlines()
    stages, turns = pressure(h, load, emit)
    # A quiet CPU can still be waking up frequently just after freeing memory
    # and closing Mousepad. Sample again without opening another application.
    before_idle = h['elapsed']()
    time.sleep(15)
    settled = dict(stage='settled', waited_ms=h['elapsed']() - before_idle, **observe(h))
    packages = subprocess.check_output(['pacman', '-Q'], env=env)
    versions = {k: v for k, v in (line.split() for line in packages.decode().splitlines())
                if k in ('xfce4-session', 'xfce4-panel', 'thunar', 'linux', 'mousepad',
                         'systemd', 'xfwm4', 'gzip', 'xfce4-terminal', 'lightdm')}
    return dict(desktop=ready, processes_ms=marks, kernel=os.uname().release, chain=chain, observations=stages,
                boot_markers=boot_markers(h['output']),
                versions=versions, packages_sha256=hashlib.sha256(packages).hexdigest(),
                display=h['output']('xdotool', 'getdisplaygeometry'),
                network_manager=h['output']('systemctl', 'is-active', 'NetworkManager'),
                default_route=bool(h['output']('ip', '-4', 'route', 'show', 'default')),
                interfaces=sorted(p.name for p in Path('/sys/class/net').iterdir()),
                turns=turns, settled=settled, pressure_bytes=HOLD, window_s=OBSERVE_SECONDS)


def main():
    if os.getuid() != 1000 or not Path('/dev/neko-bench').exists():
        raise RuntimeError('Requires a benchmark guest')
    h = runpy.run_path(str(LIB / 'bench.py'))
    load = runpy.run_path(str(LIB / 'latency.py'))
    with h['CHANNEL'].open('wb', buffering=0) as channel:
        def emit(event, **fields):
            channel.write((json.dumps(dict(event=event, **fields)) + '\n').encode())
        try:
            emit('done', metrics=session(h, load, emit))
        except Exception as error:
            emit('failed', error=str(error)[:200])
            raise


if __name__ == '__main__':
    main()
