"""Paired Xfce measurements using disposable overlays of one verified disk."""
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import tempfile

import arch_benchmark as bench
import arch_compare as compare
import arch_latency as latency
import arch_measure as measure
import arch_vm as vm

PROBE = 'tools/arch_session_guest.py'
IMAGE_PROBE = 'tools/arch_session_image.sh'
INPUTS = (*bench.INPUTS, latency.PROBE, 'tools/arch_latency.py', PROBE, 'tools/arch_session.py',
          'tools/arch_compare.py')
EVENTS = ('start', 'shell', 'keyboard', 'input', 'folder')
HOLD = 384 * 1024**2
WAIT_STATS = r'''
test -e /proc/sys/kernel/sched_schedstats
printf 'kernel.sched_schedstats=1\n' | sudo -n tee /etc/sysctl.d/91-neko-benchmark.conf >/dev/null
test "$(cat /etc/sysctl.d/91-neko-benchmark.conf)" = kernel.sched_schedstats=1
entry="$HOME/.config/autostart/neko-home.desktop"
test -f "$entry" && test ! -L "$entry"
test "$(tail -n1 "$entry")" = X-XFCE-Autostart-Delay=2
test "$(grep -c ^X-XFCE-Autostart-Delay= "$entry")" = 1
'''
IMMEDIATE = r'''
original=$(sha256sum < "$entry")
sed -i '/^X-XFCE-Autostart-Delay=2$/d' "$entry"
! grep -q '^X-XFCE-Autostart-Delay=' "$entry"
test "$original" = "$( { cat "$entry"; echo 'X-XFCE-Autostart-Delay=2'; } | sha256sum )"
'''


def configure(profile):
    if profile not in ('baseline', 'immediate', 'vm-initrd'):
        raise ValueError('Unknown session experiment')
    return WAIT_STATS + (IMMEDIATE if profile == 'immediate' else '')


def inputs(experiment):
    return INPUTS + ((IMAGE_PROBE,) if experiment == 'vm-initrd' else ())


def image_result(serial, profile, expected):
    lines = [line.split() for line in serial.splitlines() if line.startswith('NEKO_SESSION_IMAGE ')]
    if len(lines) != 1 or len(lines[0]) != 8:
        raise ValueError('Expected exactly one boot image measurement')
    _, name, kernel, original, digest, size, modules, duration = lines[0]
    if (profile not in ('baseline', 'vm-initrd') or name != profile or original != expected
            or not re.fullmatch(r'[0-9a-f]{64}', digest)
            or not re.fullmatch(r'[0-9a-zA-Z.+_-]{1,120}', kernel)
            or not all(re.fullmatch(r'[1-9][0-9]{0,15}', n) for n in (size, modules, duration))):
        raise ValueError('Wrong boot image measurement')
    return dict(kernel=kernel, original_sha256=original, sha256=digest, size_bytes=int(size),
                modules=int(modules), build_ms=int(duration))


def verify_images(images, samples=()):
    if not isinstance(images, dict) or set(images) != {'baseline', 'vm-initrd'}:
        raise ValueError('Expected a control and an experiment')
    control, trial = images['baseline'], images['vm-initrd']
    if (not re.fullmatch(r'[0-9a-f]{64}', control['original_sha256'])
            or control['original_sha256'] != trial['original_sha256']
            or control['kernel'] != trial['kernel'] or control['sha256'] == trial['sha256']
            or not 0 < trial['modules'] < control['modules']
            or any(row['guest']['kernel'] != control['kernel'] or 'boot_markers' not in row['guest']
                   for row in samples)):
        raise ValueError('Both profiles must use the same parent and kernel with distinct module sets')
    for image in images.values():
        if (not re.fullmatch(r'[0-9a-f]{64}', image['sha256'])
                or not all(type(image[k]) is int and image[k] > 0 for k in ('size_bytes', 'modules', 'build_ms'))):
            raise ValueError('Missing boot image details')


def receive(guest, pipe, started):
    times = {}
    for event in EVENTS:
        _, at = latency.frame(pipe, {'event': event})
        times[event] = round(at / 1e6 - started * 1000, 3)
        if event == 'keyboard':
            guest.qmp.execute('human-monitor-command', {'command-line': 'sendkey 7 60'})
    series = latency.roundtrips(guest, pipe)
    result, _ = latency.frame(pipe, {'event': 'done'})
    return dict(host_events_ms=times, input_roundtrip_ms=series, guest=result['metrics'])


def metrics(row):
    """Reject idle-only, wrong network, out-of-order or unverified saves."""
    online = row['network'] == 'online'
    host = row['host_events_ms']
    guest = row['guest']
    clock = [host[k] for k in EVENTS]
    ready = guest['desktop']
    windows = guest['observations']
    if (row['network'] not in ('online', 'offline') or guest['network_manager'] != 'active'
            or guest['default_route'] is not online or guest['pressure_bytes'] != HOLD
            or not any('graphical.target' in line for line in guest['chain'])
            or not any('lightdm.service' in line for line in guest['chain'])
            or min(clock) <= 0 or clock != sorted(clock)
            or not 0 < ready['shell_ms'] <= ready['input_ms'] <= ready['folder_ms']
            or not 0 < ready['autostart_thunar_ms'] <= ready['input_ms']
            or not 0 < ready['navigation_ms'] <= ready['folder_ms'] - ready['input_ms']
            or [w['stage'] for w in windows] != list(latency.STAGES)):
        raise ValueError('Invalid boot, network, navigation or load sequence')
    a, b, c = windows
    if (min(a['memory_available_bytes'], c['memory_available_bytes']) - b['memory_available_bytes'] < HOLD / 2
            or b['cpu_busy_pct'] < max(30, a['cpu_busy_pct'] + 20)
            or 'gzip' not in b['active_cpu_ticks']):
        raise ValueError('Background compression or memory pressure was not observed')
    output = latency.flatten(row, online=online)
    output.update(shell_ms=host['shell'], input_ms=host['input'], folder_ms=host['folder'],
                  navigation_ms=ready['navigation_ms'],
                  files_after_shell_ms=ready['autostart_thunar_ms'] - ready['shell_ms'])
    if 'boot_markers' in guest:
        marks = guest['boot_markers']
        if (not all(type(marks[k]) is int and marks[k] > 0
                    for k in ('kernel_us', 'initrd_us', 'userspace_start_us'))
                or marks['kernel_us'] + marks['initrd_us'] != marks['userspace_start_us']
                or marks['userspace_start_us'] > ready['shell_ms'] * 1000):
            raise ValueError('Invalid early boot timing')
        output.update(kernel_ms=marks['kernel_us'] / 1000, initrd_ms=marks['initrd_us'] / 1000,
                      userspace_to_shell_ms=ready['shell_ms'] - marks['userspace_start_us'] / 1000,
                      before_kernel_estimate_ms=host['input'] - ready['input_ms'])
    elif row['profile'] == 'vm-initrd':
        raise ValueError('Missing early boot timing')
    if 'settled' in guest:
        late = guest['settled']
        if (late['stage'] != 'settled' or type(late['waited_ms']) is not int
                or not 15000 <= late['waited_ms'] <= 20000):
            raise ValueError('Missing post-recovery idle interval')
        windows = [*windows, late]
    for sample in windows:
        if (sample['matched_tasks'] <= 0 or sample['wakeups'] <= 0
                or not 0 <= sample['cpu_busy_pct'] <= 100
                or sample['interval_ms'] < 5000 or sample['wakeup_interval_ms'] < sample['interval_ms']):
            raise ValueError('Missing observation interval')
        prefix = sample['stage'] + '_'
        output[prefix + 'wakeups_per_s'] = round(sample['wakeups'] * 1000 / sample['wakeup_interval_ms'], 2)
        for key in ('cpu_busy_pct', 'memory_used_bytes', 'memory_available_bytes', 'swap_used_bytes',
                    'disk_read_bytes', 'disk_written_bytes'):
            output[prefix + key] = sample[key]
    return output


def summary(samples):
    groups = {}
    for row in samples:
        key = '/'.join(row[k] for k in ('network', 'phase', 'profile'))
        group = groups.setdefault(key, {})
        for metric, value in metrics(row).items():
            group.setdefault(metric, []).append(value)
    return {k: {name: round(statistics.median(series), 3) for name, series in group.items()}
            for k, group in groups.items()}


def plan(network, experiment, pairs):
    if network not in ('online', 'offline', 'both') or type(pairs) is not int or not 1 <= pairs <= 30:
        raise ValueError('Invalid session plan')
    configure(experiment)
    modes = ['offline', 'online'] if network == 'both' else [network]
    profiles = ['baseline'] + ([experiment] if experiment != 'baseline' else [])
    for number in range(1, pairs + 1):
        for mode in modes if number % 2 else reversed(modes):
            order = (number + modes.index(mode)) % 2
            for profile in profiles if order else reversed(profiles):
                yield number, mode, profile


def paired(samples, network, experiment, count):
    """Keep the original boot and latency tolerances. Never pool NICs or login phases."""
    steps = list(plan(network, experiment, count))
    expected = [(n, link, p, phase) for n, link, p in steps for phase in ('fresh', 'reboot')]
    actual = [(s['pair'], s['network'], s['profile'], s['phase']) for s in samples]
    if expected != actual:
        raise ValueError('Missing, duplicate or reordered session sample')
    if experiment == 'baseline' or count < compare.MIN_SAMPLES:
        return {'verdict': 'exploratory'}
    phases = {}
    floor = dict(shell_ms=250, input_ms=250, folder_ms=250, navigation_ms=70,
                 **compare.FLOORS['latency'])
    windows = ['idle', 'recovered']
    if any('settled' in row['guest'] for row in samples):
        if not all('settled' in row['guest'] for row in samples):
            raise ValueError('Mixed post-recovery measurement windows')
        windows.append('settled')
    for window in windows:
        for field in ('cpu_busy_pct', 'memory_used_bytes', 'disk_read_bytes', 'disk_written_bytes'):
            floor[window + '_' + field] = compare.FLOORS['idle']['guest_idle_' + field]
    values = {key: metrics(sample) for key, sample in zip(expected, samples)}
    for link, phase in sorted(set((link, phase) for _, link, _, phase in expected)):
        stage = phases[link + '/' + phase] = {}
        for name, limit in floor.items():
            ref, other = [[values[n, link, profile, phase][name] for n in range(1, count + 1)]
                          for profile in ('baseline', experiment)]
            change = compare.evaluate(compare.series(ref), compare.series(other), limit)
            stage[name] = {k: change[k] for k in ('change', 'over', 'status', 'upper')}
            if name in ('input_ms', 'folder_ms'):
                saved = [round(a - b, 3) for a, b in zip(ref, other)]
                middle = statistics.median(saved)
                mad = statistics.median(abs(x - middle) for x in saved)
                wins = sum(d > 0 for d in saved)
                stage[name].update(paired_savings_ms=saved, median_ms=round(middle, 3),
                                   mad_ms=round(mad, 3), positive=wins,
                                   consistent_gain=wins * 5 >= count * 4 and middle > max(250, 2 * mad))
    gains = all(t[key]['consistent_gain'] for t in phases.values() for key in ('input_ms', 'folder_ms'))
    status = {m['status'] for entry in phases.values() for m in entry.values()}
    verdict = 'blocked' if 'blocked' in status or not gains else ('review' if 'review' in status else 'gain')
    return {'verdict': verdict, 'by_phase': phases}


def run(root, verified, args):
    if (verified[2] != 'grub' or type(args.memory) is not int or args.memory not in (1280, 1536, 2048)
            or not re.fullmatch('[a-z0-9][a-z0-9-]{0,40}', args.tag)):
        raise ValueError('Invalid template, memory size or report tag')
    steps = list(plan(args.network, args.experiment, args.pairs))
    profiles = list(dict.fromkeys(profile for _, _, profile in steps))
    logs = vm.safe_directory(root / 'build/logs', create=True)
    vm.safe_directory(root / 'out/previews', create=True)
    report = logs / f'arch-session-{args.tag}.json'
    if os.path.lexists(report):
        raise RuntimeError('Choose an unused report tag')
    machine = bench.machine(verified)
    machine.update(memory=f'{args.memory}M', network=args.network, guest_idle_seconds=5, settled_delay_seconds=15,
                   pressure='384 MiB touched + one gzip -1', event='20 keyboard acknowledgements and Mousepad save',
                   scheduler='kernel.sched_schedstats=1 on both disposable overlays')
    result = dict(format=1, scenario='session', result='running', started_utc=measure.utc_now(),
                  **measure.commit(root), machine=machine, system_sha256=verified[1]['system-template.img'],
                  inputs_sha256={f: vm.sha256_file(root / f) for f in inputs(args.experiment)},
                  packages_sha256=verified[1]['packages.lock'], pairs=args.pairs,
                  profiles=profiles, samples=[])

    def save():
        result['summary'] = summary(result['samples'])
        with vm.open_guarded_log(report) as stream:
            stream.write((json.dumps(result, indent=2, ensure_ascii=False) + '\n').encode())

    save()
    try:
        with tempfile.TemporaryDirectory(prefix='session-', dir=root / 'build') as name:
            work = Path(name)
            images = result.setdefault('boot_images', {}) if args.experiment == 'vm-initrd' else None
            parents = {p: bench.prepare(root, work, verified, p, 0, session_test=True, session_images=images)
                       for p in profiles}
            if images is not None:
                verify_images(images)
                save()
            for number, network, profile in steps:
                disk = work / f'{profile}-{network}-{number}.qcow2'
                subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', '-F', 'qcow2',
                                '-b', str(parents[profile]), str(disk)], check=True)
                for phase in ('fresh', 'reboot'):
                    print(f'NEKO_SESSION {profile} {network} {number}/{args.pairs} {phase}', flush=True)
                    row = bench.boot(root, work, disk, profile + '-' + network, number, phase,
                                     online=network == 'online', memory_mib=args.memory, reader=receive)
                    row.update(profile=profile, network=network)
                    if row['guest']['packages_sha256'] != result['packages_sha256']:
                        raise RuntimeError('Session changed the package set')
                    if 'settled' not in row['guest']:
                        raise RuntimeError('Missing post-recovery idle observation')
                    flat = metrics(row)
                    result['samples'].append(row)
                    save()
                    print('NEKO_SESSION_TIMES', flat['input_ms'], flat['folder_ms'],
                          flat['loaded_input_p95_ms'], flat['loaded_document_ms'], flush=True)
                disk.unlink()
        if images is not None:
            verify_images(images, result['samples'])
        if result['inputs_sha256'] != {f: vm.sha256_file(root / f) for f in inputs(args.experiment)}:
            raise RuntimeError('Session source changed')
        if vm.sha256_file(verified[0] / 'system-template.img') != result['system_sha256']:
            raise RuntimeError('Session template changed')
        result['comparison'] = paired(result['samples'], args.network, args.experiment, args.pairs)
    except BaseException as error:
        result.update(result='failed', reason=type(error).__name__)
        save()
        raise
    result.update(result='passed', finished_utc=measure.utc_now())
    save()
    print('NEKO_SESSION_PASSED', report.name, result['comparison']['verdict'], flush=True)
    return result


def main(args):
    with vm.file_lock(vm.ROOT / 'build/arch/.test.lock'), vm.file_lock(vm.ROOT / 'build/arch/.build.lock', shared=True):
        run(vm.ROOT, vm.verify_images(vm.ROOT), args)
