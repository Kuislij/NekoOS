#!/usr/bin/env python3
"""Compare isolated Xfce sessions on the same verified Arch package set."""
import json
import os
from pathlib import Path
import platform
import re
import socket
import statistics
import subprocess
import tempfile
import time

import arch_measure as measure
import arch_latency as latency
import arch_vm as vm

PROFILES = ('nekoos', 'arch-xfce')
PROBE = 'tools/arch_benchmark_guest.py'
INPUTS = (PROBE, 'tools/arch_benchmark.py', 'tools/arch_measure.py', 'tools/arch_vm.py')
PORT = 'org.nekoos.bench'
APPLICATIONS = tuple((name, turn) for name in ('thunar', 'mousepad', 'firefox') for turn in (1, 2))
EVENTS = ('start', 'shell', 'keyboard', 'input', 'settled', 'idle_begin', 'idle_end',
          *(name + str(turn) for name, turn in APPLICATIONS), 'done')
PREPARE = r'''
test "$(id -u)" = 1000
test "$(findmnt -rn -o SOURCE /)" = /dev/vda3
test "$(systemctl is-active lightdm.service || true)" = inactive
test "$(ls -1 /sys/class/net)" = lo
printf 'neko\n' | sudo -S -p '' mount -o ro,nosuid,nodev,noexec /dev/vdb /mnt
sudo -n install -Dm644 /mnt/probe.py /usr/local/lib/nekoos/bench.py
sudo -n install -Dm644 /mnt/bench.rules /etc/udev/rules.d/91-neko-bench.rules
sudo -n install -Dm644 /mnt/bench.desktop /etc/xdg/autostart/neko-bench.desktop
sha256sum -c /mnt/inputs
sudo -n umount /mnt
sudo -n grep -E 'timeout|menuentry ' /boot/grub/grub.cfg | sed -n '1,8p'
'''
REFERENCE = r'''
# Stock panel and backdrop. Keep Xorg, locale, kernel, LightDM autologin
# and the serial QA account identical. This is a package-matched control.
mv "$HOME/.config/autostart/neko-home.desktop" "$HOME/.config/autostart/neko-home.desktop.disabled"
mv "$HOME/.config/autostart/neko-desktop-defaults.desktop" "$HOME/.config/autostart/neko-desktop-defaults.desktop.disabled"
cp /etc/xdg/xfce4/panel/default.xml "$HOME/.config/xfce4/xfconf/xfce-perchannel-xml/xfce4-panel.xml"
sudo -n mv /etc/os-release /etc/os-release.neko-reference
sudo -n ln -s ../usr/lib/os-release /etc/os-release
grep -Fx ID=arch /etc/os-release
'''
COUNTDOWN = r'''
# Only this temporary overlay gets the prior countdown. Verify all other
# bytes by converting the two assignments back in an unprivileged pipe.
cfg=/boot/grub/grub.cfg
test "$(sudo -n grep -c '^  set timeout=1$' "$cfg")" = 2
test "$(sudo -n grep -c '^  set timeout=3$' "$cfg" || true)" = 0
before=$(sudo -n cat "$cfg" | sha256sum)
sudo -n sed -i 's/^  set timeout=1$/  set timeout=3/' "$cfg"
test "$(sudo -n grep -c '^  set timeout=3$' "$cfg")" = 2
test "$before" = "$(sudo -n sed 's/^  set timeout=3$/  set timeout=1/' "$cfg" | sha256sum)"
'''


def prepare(root, work, verified, profile, stall, *, load_test=False, session_test=False, session_images=None):
    if session_images is not None and (not session_test or profile not in ('baseline', 'vm-initrd')):
        raise ValueError('The alternate initramfs is only for a paired session experiment')
    images, _, mode = verified
    disk = work / (profile + '.qcow2')
    vm.create_qcow(disk, images / 'system-template.img')
    files = work / (profile + '-files')
    files.mkdir()
    (files / 'probe.py').write_bytes(vm.read_regular(root / PROBE))
    entry = 'session.py' if session_test else ('latency.py' if load_test else 'bench.py')
    client_profile = 'nekoos' if profile == 'nekoos-3s' else profile
    if load_test or session_test:
        (files / 'latency.py').write_bytes(vm.read_regular(root / latency.PROBE))
    (files / 'bench.rules').write_text(f'SUBSYSTEM=="virtio-ports", ATTR{{name}}=="{PORT}", '
                                       'OWNER="neko", MODE="0600", SYMLINK+="neko-bench"\n')
    (files / 'bench.desktop').write_text(
        '[Desktop Entry]\nType=Application\nName=Session test\nOnlyShowIn=XFCE;\nTerminal=false\n'
        f'Exec=/usr/bin/python3 -IB /usr/local/lib/nekoos/{entry} {client_profile} {stall}\n')
    expected = [('probe.py', '/usr/local/lib/nekoos/bench.py'),
                ('bench.rules', '/etc/udev/rules.d/91-neko-bench.rules'),
                ('bench.desktop', '/etc/xdg/autostart/neko-bench.desktop')]
    script = PREPARE
    if profile == 'nekoos-3s':
        script += COUNTDOWN
    if load_test or session_test:
        dest = '/usr/local/lib/nekoos/latency.py'
        expected.append(('latency.py', dest))
        script = script.replace('sha256sum -c', f'sudo -n install -Dm644 /mnt/latency.py {dest}\nsha256sum -c')
    if session_test:
        import arch_session
        dest = '/usr/local/lib/nekoos/session.py'
        (files / 'session.py').write_bytes(vm.read_regular(root / arch_session.PROBE))
        expected.append(('session.py', dest))
        script = script.replace('sha256sum -c', f'sudo -n install -Dm644 /mnt/session.py {dest}\nsha256sum -c')
        script += arch_session.configure(profile)
        if session_images is not None:
            target = '/run/neko-session-image.sh'
            (files / 'image.sh').write_bytes(vm.read_regular(root / arch_session.IMAGE_PROBE))
            expected.append(('image.sh', target))
            script = script.replace('sha256sum -c', f'sudo -n install -m644 /mnt/image.sh {target}\nsha256sum -c')
            script += f'sudo -n /usr/bin/bash {target} {profile}\n'
    (files / 'inputs').write_text(''.join(f'{vm.sha256_file(files / name)}  {target}\n' for name, target in expected))
    media = work / (profile + '.img')
    subprocess.run(['mkfs.ext4', '-q', '-F', '-d', str(files), str(media), '16M'], check=True)
    # Provision before the first graphical login. Timed boots use GRUB as shipped.
    cmd = vm.qemu_command(disk, mode, headless=True, offline=True, no_reboot=True)
    cmd += ['-kernel', str(images / 'vmlinuz-linux'), '-initrd', str(images / 'initramfs-linux.img'),
            '-append', 'root=/dev/vda3 rw console=tty0 console=ttyS0,115200 systemd.unit=multi-user.target',
            '-drive', f'file={str(media).replace(",", ",,")},format=raw,if=virtio,readonly=on']
    with vm.Guest(cmd, root / f'build/logs/arch-bench-{profile}-prepare.log', timeout=180) as guest:
        guest.wait_for_shell()
        guest.check(script + (REFERENCE if profile == 'arch-xfce' else ''), 'NEKO_BENCH_PREPARED')
        if session_images is not None:
            session_images[profile] = arch_session.image_result(guest.content(), profile,
                                                               verified[1]['initramfs-linux.img'])
        guest.poweroff()
    return disk


def host_stats(pid):
    process = Path('/proc') / str(pid)
    stat = (process / 'stat').read_text().rsplit(')', 1)[1].split()
    io = dict(line.split(': ', 1) for line in (process / 'io').read_text().splitlines())
    return {'at': time.monotonic_ns(), 'ticks': int(stat[11]) + int(stat[12]),
            'rss': int(stat[21]) * os.sysconf('SC_PAGE_SIZE'),
            'read': int(io['read_bytes']), 'write': int(io['write_bytes'])}


def host_interval(before, after):
    seconds = (after['at'] - before['at']) / 1e9
    return {'interval_ms': round(seconds * 1000),
            'cpu_core_pct': round(100 * (after['ticks'] - before['ticks']) / os.sysconf('SC_CLK_TCK') / seconds, 3),
            'rss_bytes': after['rss'], 'disk_read_bytes': after['read'] - before['read'],
            'disk_written_bytes': after['write'] - before['write']}


def await_channel(path, guest):
    while time.monotonic() < guest.deadline and guest.process.poll() is None:
        if path.exists():
            return
        time.sleep(0.03)
    raise RuntimeError(f'Missing QEMU socket. See {guest.log.name}')


def receive(guest, pipe, started):
    events = {}
    idle = None
    samples = None
    while time.monotonic() < guest.deadline:
        payload = pipe.readline(65537)
        if not payload or len(payload) > 65536:
            raise RuntimeError('Invalid measurement frame')
        data = json.loads(payload)
        event = data['event']
        if event not in (EVENTS[len(events)], 'failed'):
            raise RuntimeError('Unexpected benchmark event')
        events[event] = round((time.monotonic() - started) * 1000)
        if event == 'keyboard':
            guest.qmp.execute('human-monitor-command', {'command-line': 'sendkey 7 60'})
        elif event == 'idle_begin':
            idle = host_stats(guest.process.pid)
        elif event == 'idle_end':
            if not idle:
                raise RuntimeError('Missing idle marker')
            samples = host_interval(idle, host_stats(guest.process.pid))
        elif event == 'failed':
            raise RuntimeError(f"Guest probe: {data['error']}. Windows: {data.get('visible')}")
        elif event == 'done':
            if not samples or not all(item in events for item in ('keyboard', 'shell', 'input')):
                raise RuntimeError('Missing desktop, input or idle observations')
            metrics = data['metrics']
            order = tuple((app['application'], app['launch']) for app in metrics['applications'])
            if (metrics['interfaces'] != ['lo'] or order != APPLICATIONS or
                    any(not 0 < app['window_ms'] <= app['action_ms'] for app in metrics['applications'])):
                raise RuntimeError('Incomplete measurements or unexpected network')
            return {'host_events_ms': events, 'qemu_idle': samples, 'guest': metrics}
    raise RuntimeError('Measurement timed out')


def boot(root, work, disk, profile, number, phase, *, reader=receive, online=False, memory_mib=None):
    qmp = work / 'q.sock'
    channel = work / 'm.sock'
    for path in (qmp, channel):
        if path.exists():
            if not path.is_socket():
                raise RuntimeError('Unexpected benchmark socket path')
            path.unlink()
    log = root / 'build/logs' / f'arch-bench-{profile}-{phase}-{number}.log'
    cmd = vm.qemu_command(disk, 'grub', headless=True, offline=not online, no_reboot=True, qmp_path=qmp)
    if memory_mib is not None:
        if type(memory_mib) is not int or not 1024 <= memory_mib <= 2048:
            raise ValueError('Unexpected benchmark memory size')
        cmd[cmd.index('-m') + 1] = f'{memory_mib}M'
    cmd.extend(['-device', 'virtio-serial-pci',
                '-chardev', f'socket,id=benchbus,path={vm.unix_socket(channel)},server=on,wait=off',
                '-device', f'virtserialport,chardev=benchbus,name={PORT}'])
    started = time.monotonic()
    with vm.Guest(cmd, log, timeout=220) as guest:
        await_channel(qmp, guest)
        guest.qmp = vm.QMP(qmp)
        await_channel(channel, guest)
        try:
            with socket.socket(socket.AF_UNIX) as control:
                control.settimeout(95)
                control.connect(vm.unix_socket(channel))
                with control.makefile('rb') as pipe:
                    result = reader(guest, pipe, started)
            guest.wait_for_shell()
            guest.poweroff()
        except Exception as error:
            if guest.process.poll() is None:
                try:
                    guest.qmp.screenshot(root / 'out/previews/arch-bench-failed.png')
                except (RuntimeError, ValueError, OSError):
                    pass
            raise RuntimeError(f'{profile} {phase} {number}: {error}. See {log.name}') from error
    return {'profile': profile, 'pair': number, 'phase': phase, **result}


def flatten(row):
    if row['phase'] == 'latency':
        return latency.flatten(row)
    guest = row['guest']
    result = {'vm_to_desktop_ms': row['host_events_ms']['shell'], 'vm_to_input_ms': row['host_events_ms']['input'],
              'guest_desktop_ms': guest['desktop']['shell_ms'], 'guest_input_ms': guest['desktop']['input_ms']}
    # Difference of elapsed intervals ending at the same event. Includes
    # emulator startup, firmware, GRUB and delivery of the marker to the host.
    result['before_guest_estimate_ms'] = result['vm_to_desktop_ms'] - result['guest_desktop_ms']
    if 'autostart_thunar_ms' in guest['desktop']:
        result['autostart_thunar_ms'] = guest['desktop']['autostart_thunar_ms']
    for name in ('cpu_busy_pct', 'memory_used_bytes', 'disk_read_bytes', 'disk_written_bytes'):
        result['guest_idle_' + name] = guest['idle'][name]
    for name in ('cpu_core_pct', 'rss_bytes', 'disk_read_bytes', 'disk_written_bytes'):
        result['host_qemu_idle_' + name] = row['qemu_idle'][name]
    for item in guest['applications']:
        prefix = item['application'] + ('_first_' if item['launch'] == 1 else '_repeat_')
        for metric in ('window_ms', 'action_ms'):
            result[prefix + metric] = item[metric]
    return result


def summarize(rows):
    groups = {}
    for row in rows:
        group = groups.setdefault(row['profile'] + '/' + row['phase'], {})
        for key, value in flatten(row).items():
            group.setdefault(key, []).append(value)
    for metrics in groups.values():
        for key, values in metrics.items():
            midpoint = statistics.median(values)
            metrics[key] = {'n': len(values), 'median': midpoint, 'min': min(values), 'max': max(values),
                            'mad': statistics.median(abs(value - midpoint) for value in values)}
    return groups


def machine(verified):
    cpu_model = next((line.split(':', 1)[1].strip() for line in Path('/proc/cpuinfo').read_text().splitlines()
                      if line.startswith('model name')), None)
    memory = Path('/proc/meminfo').read_text().splitlines()[0].split()[1]
    command = vm.qemu_command(Path('test.qcow2'), 'grub', headless=True, offline=True)
    windows = measure.windows_host() or {}
    return {'cpu_model': cpu_model, 'host_cpus': os.cpu_count(), 'host_memory_bytes': int(memory) * 1024,
            'host_os': platform.system(), 'host_kernel': platform.release(), 'architecture': platform.machine(),
            'power': {k: windows.get(k) for k in ('power_source', 'power_scheme')},
            'qemu': subprocess.check_output(['qemu-system-x86_64', '--version'], text=True).splitlines()[0],
            'cpu': command[command.index('-cpu') + 1], 'accel': command[command.index('-accel') + 1],
            'memory': command[command.index('-m') + 1], 'smp': command[command.index('-smp') + 1],
            'machine': command[command.index('-machine') + 1], 'graphics': command[command.index('-device') + 1],
            'network': command[command.index('-nic') + 1], 'firmware': 'bios-' + verified[2],
            'host_cache': 'warm after verification, not dropped',
            'guest_cache': 'new VM each boot; first login, then reboot with saved profile',
            'guest_idle_seconds': 6, 'storage': 'qcow2 over prepared qcow2 over verified raw'}


def paired_results(rows):
    results = {}
    for phase in ('fresh', 'reboot'):
        index = {(row['pair'], row['profile']): flatten(row) for row in rows if row['phase'] == phase}
        numbers = sorted(n for n, profile in index if profile == 'nekoos')
        if (len(numbers) * 2 != len(index) or any((n, 'nekoos-3s') not in index for n in numbers)
                or numbers != list(range(1, len(numbers) + 1)) or len(numbers) < 5):
            raise ValueError('Incomplete countdown pairs')
        for key in ('vm_to_input_ms', 'before_guest_estimate_ms', 'guest_input_ms'):
            deltas = [index[n, 'nekoos-3s'][key] - index[n, 'nekoos'][key] for n in numbers]
            midpoint = statistics.median(deltas)
            mad = statistics.median(abs(value - midpoint) for value in deltas)
            wins = sum(d > 0 for d in deltas)
            results[phase + '/' + key] = {
                'savings_ms': deltas, 'median_ms': midpoint, 'mad_ms': mad, 'positive': wins,
                'consistent_gain': wins * 5 >= len(deltas) * 4 and midpoint > max(250, 2 * mad)}
    return results


def run(root, verified, selected, repeats, tag, stall=0, *, load_test=False, countdown=False):
    if (selected not in (*PROFILES, 'both') or not 1 <= repeats <= 40 or not 0 <= stall <= 15000
            or not re.fullmatch('[a-z0-9][a-z0-9-]{0,40}', tag)):
        raise ValueError('Invalid benchmark configuration')
    profiles = list(PROFILES if selected == 'both' else [selected])
    if countdown:
        if selected != 'nekoos' or load_test or stall or repeats < 5:
            raise ValueError('The countdown comparison requires at least five full NekoOS pairs')
        profiles = ['nekoos', 'nekoos-3s']
    if load_test and (selected != 'nekoos' or stall):
        raise ValueError('The latency scenario requires the ordinary NekoOS profile')
    inputs = (*INPUTS, latency.PROBE, 'tools/arch_latency.py') if load_test else INPUTS
    if verified[2] != 'grub':
        raise RuntimeError('The desktop benchmark requires a GRUB disk image')
    logs = vm.safe_directory(root / 'build/logs', create=True)
    vm.safe_directory(root / 'out/previews', create=True)
    report = logs / f'arch-benchmark-{tag}.json'
    if os.path.lexists(report):
        raise RuntimeError('A report with this name exists. Choose another --tag.')
    image = dict(line.split('=', 1) for line in (verified[0] / 'snapshot.txt').read_text().splitlines())
    result = {'format': 1, 'result': 'running', 'scope': 'installed-vm', 'started_utc': measure.utc_now(),
              'profile_sha256': image['profile_sha256'], 'snapshot': image['repository_snapshot'],
              **measure.commit(root), 'machine': machine(verified), 'system_sha256': verified[1]['system-template.img'],
              'inputs_sha256': {path: vm.sha256_file(root / path) for path in inputs},
              'packages_sha256': verified[1]['packages.lock'], 'pairs': repeats,
              'profiles': profiles, 'delay_fixture_ms': stall, 'samples': []}
    if load_test:
        result['scenario'] = 'latency'
        result['machine']['workload'] = '20 keys + Mousepad save, idle / one gzip -1 / recovery'
        result['machine']['guest_idle_seconds'] = 3
        result['machine']['guest_cache'] = 'fresh VM, one login, three consecutive turns'
    if countdown:
        result['scenario'] = 'grub-countdown'
        result['countdown_seconds'] = {'nekoos': 1, 'nekoos-3s': 3}

    def save():
        result['summary'] = summarize(result['samples'])
        with vm.open_guarded_log(report) as stream:
            stream.write((json.dumps(result, indent=2, ensure_ascii=False) + '\n').encode())

    save()
    try:
        with tempfile.TemporaryDirectory(prefix='bench-', dir=root / 'build') as name:
            work = Path(name)
            parents = {key: prepare(root, work, verified, key, stall, load_test=load_test) for key in profiles}
            for number in range(1, repeats + 1):
                for profile in profiles if number % 2 else reversed(profiles):
                    disk = work / f'{profile}-{number}.qcow2'
                    subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', '-F', 'qcow2',
                                    '-b', str(parents[profile]), str(disk)], check=True)
                    for phase in (('latency',) if load_test else ('fresh', 'reboot')):
                        print(f'NEKO_BENCH {profile} {number}/{repeats} {phase}', flush=True)
                        sample = boot(root, work, disk, profile, number, phase,
                                      reader=latency.receive if load_test else receive)
                        if sample['guest']['packages_sha256'] != result['packages_sha256']:
                            raise RuntimeError('Package set differs from verified image')
                        result['samples'].append(sample)
                        save()
                        if load_test:
                            print('NEKO_LATENCY_MS', latency.flatten(sample), flush=True)
                        else:
                            print('NEKO_INPUT_MS', sample['host_events_ms']['input'], flush=True)
                    disk.unlink()
        if result['inputs_sha256'] != {path: vm.sha256_file(root / path) for path in inputs}:
            raise RuntimeError('Benchmark source changed during the run')
        if vm.sha256_file(verified[0] / 'system-template.img') != result['system_sha256']:
            raise RuntimeError('Benchmark base changed during the run')
        if countdown:
            result['paired'] = paired_results(result['samples'])
    except BaseException as error:
        result.update(result='failed', reason=type(error).__name__)
        save()
        raise
    result.update(result='passed', finished_utc=measure.utc_now())
    save()
    print(f'NEKO_DESKTOP_BENCHMARK_PASSED {report.name}', flush=True)
    return result


def main(args):
    with vm.file_lock(vm.ROOT / 'build/arch/.test.lock'), vm.file_lock(vm.ROOT / 'build/arch/.build.lock', shared=True):
        run(vm.ROOT, vm.verify_images(vm.ROOT), args.profile, args.pairs, args.tag, args.delay_fixture_ms,
            load_test=args.operation == 'latency', countdown=args.operation == 'countdown')
