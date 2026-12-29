#!/usr/bin/env python3
"""Guest measurement probe. Installed only in a disposable benchmark disk."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

HOME = Path.home()
WORK = HOME / 'Documents/Neko-perf'
CHANNEL = Path('/dev/neko-bench')
CLOCK = time.CLOCK_BOOTTIME


def elapsed():
    return time.clock_gettime_ns(CLOCK) // 1_000_000


def wait(condition, label, timeout=30):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = condition()
        if value:
            return value
        time.sleep(0.04)
    raise RuntimeError(f'Timeout: {label}')


def output(*args, optional=False):
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=15, text=True,
                          check=not optional).stdout.strip()


def launch(*args):
    return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def windows():
    for line in output('wmctrl', '-lx', optional=True).splitlines():
        parts = line.split(None, 4)
        if len(parts) >= 4:
            yield parts[0], parts[2].casefold(), parts[4] if len(parts) == 5 else ''


def find_window(kind, title=''):
    for identifier, name, label in windows():
        if kind in name and title in label:
            return identifier
    return None


def show(kind, title):
    window = wait(lambda: find_window(kind, title), f'{kind} {title}', 65)
    output('xdotool', 'windowactivate', '--sync', window)
    return window


def keys(*names):
    output('xdotool', 'key', '--clearmodifiers', '--delay', '25', *names)


def stop_window(window):
    output('wmctrl', '-ic', window)
    wait(lambda: all(item[0] != window for item in windows()), 'window close')


def cpu():
    row = list(map(int, Path('/proc/stat').read_text().splitlines()[0].split()[1:9]))
    return sum(row), row[3] + row[4]


def process_ticks():
    ticks = {}
    for entry in Path('/proc').glob('[0-9]*/stat'):
        try:
            raw = entry.read_text()
            rest = raw.rsplit(')', 1)[1].split()
            # Compare only the same PID and start tick. Do not collect argument lists.
            ticks[entry.parent.name, rest[19]] = (raw.split('(', 1)[1].rsplit(')', 1)[0], int(rest[11]) + int(rest[12]))
        except (OSError, ValueError, IndexError):
            continue
    return ticks


def disk():
    fields = Path('/sys/block/vda/stat').read_text().split()
    return int(fields[2]) * 512, int(fields[6]) * 512


def idle(period, emit):
    services = output('systemctl', 'list-units', '--type=service', '--state=running', '--no-legend', '--plain')
    emit('idle_begin')
    start = elapsed()
    t0, i0 = cpu()
    r0, w0 = disk()
    proc = process_ticks()
    time.sleep(period)
    t1, i1 = cpu()
    r1, w1 = disk()
    duration = elapsed() - start
    emit('idle_end')
    top = {}
    for key, (name, ticks) in process_ticks().items():
        if key in proc and ticks > proc[key][1]:
            top[name] = top.get(name, 0) + ticks - proc[key][1]
    memory = {line.split(':')[0]: int(line.split()[1]) * 1024
              for line in Path('/proc/meminfo').read_text().splitlines()
              if line.startswith(('MemTotal:', 'MemAvailable:', 'SwapFree:', 'SwapTotal:'))}
    return {'interval_ms': duration, 'cpu_busy_pct': round(100 * (1 - (i1 - i0) / (t1 - t0)), 3),
            'memory_used_bytes': memory['MemTotal'] - memory['MemAvailable'],
            'memory_available_bytes': memory['MemAvailable'], 'swap_used_bytes': memory['SwapTotal'] - memory['SwapFree'],
            'disk_read_bytes': r1 - r0, 'disk_written_bytes': w1 - w0,
            'active_services': sorted(line.split()[0] for line in services.splitlines() if line.strip()),
            'active_cpu_ticks': dict(sorted(top.items(), key=lambda row: -row[1])[:10]),
            'ticks_per_second': os.sysconf('SC_CLK_TCK')}


def application(name, number):
    # All three tests need a real window and a visible or persisted result.
    before = elapsed()
    if name == 'thunar':
        process = launch('thunar', str(WORK / 'test-folder'))
        window = show('thunar', 'test-folder')
        visible = elapsed()
        keys('alt+Up')
        wait(lambda: find_window('thunar', 'Neko-perf'), 'Thunar parent folder')
    elif name == 'mousepad':
        text = WORK / 'Neko-notes.txt'
        process = launch('mousepad', str(text))
        window = show('mousepad', 'Neko-notes.txt')
        visible = elapsed()
        keys('ctrl+a', '7', 'ctrl+s')
        wait(lambda: text.read_text().strip() == '7', 'Mousepad save')
    else:
        process = launch('firefox', '--no-remote', '--profile', str(WORK / 'profile'), (WORK / 'index.html').as_uri())
        window = show('firefox', 'Neko-start')
        visible = elapsed()
        keys('7')
        wait(lambda: find_window('firefox', 'Neko-key-received'), 'Firefox keyboard input')
    usable = elapsed()
    stop_window(window)
    if name == 'thunar':
        output('thunar', '--quit', optional=True)
    process.wait(timeout=30)
    wait(lambda: not output('pgrep', '-u', '1000', '-ix', name, optional=True), f'exit {name}', 20)
    if name == 'mousepad':
        text.write_text('initial\n')
    return {'application': name, 'launch': number, 'window_ms': visible - before, 'action_ms': usable - before}


def start_session(emit, profile, stall):
    config = Path('/etc/os-release').read_text().splitlines()
    if ('ID=arch' if profile == 'arch-xfce' else 'ID=nekoos') not in config:
        raise RuntimeError('Unexpected guest profile')
    ready = {}
    start = elapsed()
    while elapsed() - start < 60000:
        rows = list(windows())
        now = elapsed()
        if any('thunar' in row[1] for row in rows):
            ready.setdefault('autostart_thunar_ms', now)
        if all(any(kind in row[1] for row in rows) for kind in ('xfce4-panel', 'xfdesktop')):
            if ('shell_ms' not in ready and 'Xfwm4' in output('wmctrl', '-m', optional=True)
                    and all(output('xdotool', 'search', '--onlyvisible', '--class', name, optional=True)
                            for name in ('[Xx]fce4-panel', '[Xx]fdesktop'))):
                ready['shell_ms'] = elapsed()
                emit('shell')
            if 'shell_ms' in ready:
                break
        time.sleep(0.05)
    if 'shell_ms' not in ready:
        raise RuntimeError('Desktop did not map')
    if stall:
        time.sleep(stall / 1000)
    # The host injects a digit through the emulated keyboard once an actual
    # terminal has focus. Only a file written by that terminal acknowledges it.
    key = Path('/run/user/1000/neko-key')
    listening = key.with_suffix('.ready')
    command = ('bash -c \'stty -echo -icanon min 1; echo ready > /run/user/1000/neko-key.ready; '
               'read -rsn1 -t 25 digit; test "$digit" = 7 && echo yes > /run/user/1000/neko-key\'')
    terminal = launch('xfce4-terminal', '--disable-server', '--title=Neko-input', '--command=' + command)
    # A mapped window may not yet have a listening PTY, and the login
    # file manager can still take focus. Never resend a lost key.
    if profile != 'arch-xfce' and 'autostart_thunar_ms' not in ready:
        wait(lambda: find_window('thunar'), 'autostart Thunar')
        ready['autostart_thunar_ms'] = elapsed()
    wait(listening.exists, 'terminal reader')
    window = show('xfce4-terminal', 'Neko-input')
    time.sleep(0.1)
    if int(output('xdotool', 'getactivewindow')) != int(window, 16):
        raise RuntimeError('Focus lost before keyboard input')
    emit('keyboard')
    wait(lambda: key.exists() and key.read_text().strip() == 'yes', 'keyboard input')
    ready['input_ms'] = elapsed()
    emit('input')
    terminal.wait(timeout=20)
    return ready


def measure(emit, profile, stall):
    ready = start_session(emit, profile, stall)
    time.sleep(3)
    emit('settled')
    at_rest = idle(6, emit)
    output('thunar', '--quit', optional=True)
    wait(lambda: not find_window('thunar'), 'close startup window')
    (WORK / 'test-folder').mkdir(parents=True, exist_ok=True)
    (WORK / 'Neko-notes.txt').write_text('initial\n')
    (WORK / 'profile').mkdir(exist_ok=True)
    (WORK / 'index.html').write_text('<!doctype html><title>Neko-start</title><h1>NekoOS</h1>'
                                     '<script>onkeydown=e=>{if(e.key==="7") document.title="Neko-key-received"}</script>')
    (WORK / 'profile/user.js').write_text('user_pref("browser.shell.checkDefaultBrowser",false);\n'
                                         'user_pref("browser.startup.homepage_override.mstone","ignore");\n'
                                         'user_pref("browser.aboutwelcome.enabled",false);\n')
    times = []
    for name in ('thunar', 'mousepad', 'firefox'):
        for number in (1, 2):
            emit(name + str(number))
            times.append(application(name, number))
    packages = subprocess.check_output(['pacman', '-Q'], env={'LC_ALL': 'C', 'PATH': '/usr/bin'})
    versions = {k: v for k, v in (line.split() for line in packages.decode().splitlines())
                if k in ('xfce4-session', 'xfce4-panel', 'thunar', 'mousepad', 'firefox', 'linux', 'systemd', 'grub')}
    return {'desktop': ready, 'idle': at_rest, 'applications': times,
            'packages_sha256': hashlib.sha256(packages).hexdigest(), 'versions': versions,
            'kernel': os.uname().release, 'display': output('xdotool', 'getdisplaygeometry'),
            'interfaces': sorted(path.name for path in Path('/sys/class/net').iterdir())}


def main():
    if os.getuid() != 1000 or len(sys.argv) != 3:
        raise RuntimeError('Requires a benchmark guest')
    wait(CHANNEL.exists, 'measurement serial device')
    with CHANNEL.open('wb', buffering=0) as channel:
        def emit(event, **fields):
            message = json.dumps({'event': event, 'boot_ms': elapsed(), **fields}) + '\n'
            channel.write(message.encode())
        try:
            emit('start')
            result = measure(emit, sys.argv[1], int(sys.argv[2]))
            emit('done', metrics=result)
        except Exception as error:
            emit('failed', error=str(error)[:250], visible=[row[1] for row in windows()][:20])
            raise


if __name__ == '__main__':
    main()
