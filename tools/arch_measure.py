#!/usr/bin/env python3
"""Read-only storage inventory and peak measurements for predefined NekoOS QA commands."""
import argparse
import base64
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time

import arch_vm as vm

ROOT = Path(__file__).resolve().parents[1]
PREVIEW = ['test-windows-preview', '--package', 'build/windows-preview-02']
GAMES = ['--games', 'build/lantern-01']
JOBS = {
    'build': ['build'],
    'reuse': ['build', '--reuse'],
    'iso-build': ['iso', 'build'],
    'iso-test': ['iso', 'test', '--no-build', '--headless', '--timeout', '900', '--apps', '--archives'],
    'iso-test-disks': ['iso', 'test', '--no-build', '--headless', '--timeout', '900',
                       '--apps', '--archives', '--disks', '--graphics'],
    'test-apps': ['test-apps', '--installed-client'],
    'test-center': ['test-center'],
    'test-managed-apps': ['update', 'test-apps'],
    'test-managed-center': ['update', 'test-center'],
    'test-managed-window': ['update', 'test-window'],
    'test-update': ['update', 'test'],
    'test-update-compact': ['update', 'test', '--compact'],
    'test-boot': ['update', 'test-boot'],
    'test-cache': ['update', 'test-cache'],
    'test-packages': ['update', 'test-packages'],
    'test-disks': ['update', 'test-disks'],
    'test-space': ['update', 'test-space'],
    'test-space-compact': ['update', 'test-space', '--compact'],
    'test-flatpak': ['update', 'test-flatpak', '--timeout', '2700'],
    'test-windows-update': ['test-windows-update', '--kit', 'build/probes-01', '--games', 'build/lantern-01',
                            '--timeout', '1500', '--require-kvm'],
    'test-windows-preview': [*PREVIEW, *GAMES, '--timeout', '1200'],
    'test-windows-preview-local': [*PREVIEW, '--local', 'build/local-01', '--timeout', '1800'],
    'test-windows-preview-upgrade': [*PREVIEW, *GAMES, '--upgrade-from', 'build/windows-preview-01',
                                     '--timeout', '1500'],
}
GUEST_SUMMARIES = {
    'test-apps': 'arch-apps-test-summary.json',
    'test-cache': 'arch-cache-summary.json',
    'test-update': 'arch-update-test-summary.json',
    'test-update-compact': 'arch-update-compact-summary.json',
    'test-windows-update': 'arch-windows-update-summary.json',
    'test-windows-preview': 'arch-windows-preview-summary.json',
    'test-windows-preview-local': 'arch-windows-preview-summary.json',
    'test-windows-preview-upgrade': 'arch-preview-upgrade-summary.json',
    'iso-test': 'arch-iso-test-summary.json',
    'iso-test-disks': 'arch-iso-test-summary.json',
}
SCENARIO_SUMMARIES = {
    'test-managed-apps': 'arch-managed-apps-summary.json',
    'test-managed-center': 'arch-managed-center-summary.json',
    'test-managed-window': 'arch-managed-window-summary.json',
    'test-flatpak': 'arch-managed-flatpak-summary.json',
    'test-space': 'arch-space-summary.json',
    'test-space-compact': 'arch-space-compact-summary.json',
    'test-disks': 'arch-disk-test-summary.json',
    'test-packages': 'arch-package-test-summary.json',
}


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')


def commit(root):
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=root, text=True, timeout=15).strip()
    try:
        return {'commit': git('rev-parse', 'HEAD'), 'source_dirty': bool(git('status', '--porcelain'))}
    except (OSError, subprocess.SubprocessError):
        return {'commit': None, 'source_dirty': None}


def windows_command(stream=False):
    """Only collect volume, file allocation and power state. Do not mount or compact the VHD."""
    distro = os.environ.get('WSL_DISTRO_NAME')
    program = shutil.which('powershell.exe')
    if not distro or not program:
        return None
    script = r'''
$ErrorActionPreference = 'Stop'
$name = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('DISTRO_DATA'))
$entry = @(Get-ChildItem 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss' |
    Get-ItemProperty | Where-Object { $_.DistributionName -eq $name })
if ($entry.Count -ne 1) { exit 1 }
$path = $entry[0].BasePath -replace '^\\\\\?\\', ''
if ($path -notmatch '^[A-Za-z]:\\') { exit 1 }
$drive = [IO.DriveInfo]::new($path.Substring(0, 3))
$info = [ordered]@{
    volume=$drive.Name.Substring(0, 2)
    free_bytes=$drive.AvailableFreeSpace
    vhdx_length_bytes=$null
    vhdx_allocated_bytes=$null
    power_source=$null
    power_scheme=$null
}
try {
    $definition = '[DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)] public static extern uint GetCompressedFileSizeW(string file, out uint high);'
    Add-Type -Namespace NekoStorage -Name Kernel -MemberDefinition $definition
} catch { }
function Read-NekoVolume {
    $info.free_bytes=$drive.AvailableFreeSpace
    $info.vhdx_allocated_bytes=$null
    $info.vhdx_length_bytes=$null
    $files = @(Get-ChildItem -LiteralPath $path -File -Filter '*.vhdx')
    if ($files.Count -ne 1 -or ($files[0].Attributes -band [IO.FileAttributes]::ReparsePoint)) { return }
    $info.vhdx_length_bytes=$files[0].Length
    try {
        [uint32]$high = 0
        $low = [NekoStorage.Kernel]::GetCompressedFileSizeW($files[0].FullName,[ref]$high)
        if ($low -ne [uint32]::MaxValue) {
            $info.vhdx_allocated_bytes=([uint64]$high -shl 32) + [uint64]$low
        }
    } catch { }
}
try {
    Add-Type -AssemblyName System.Windows.Forms
    $info.power_source = [Windows.Forms.SystemInformation]::PowerStatus.PowerLineStatus.ToString()
    $scheme = (powercfg.exe /getactivescheme) -join ' '
    if ($scheme -match '[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}') { $info.power_scheme=$Matches[0] }
} catch { }
if (NEKO_STREAM) {
    while ([Console]::ReadLine() -eq 'sample') {
        Read-NekoVolume
        [Console]::WriteLine(($info | ConvertTo-Json -Compress))
        [Console]::Out.Flush()
    }
} else {
    Read-NekoVolume
    $info | ConvertTo-Json -Compress
}
'''.replace('NEKO_STREAM', '$true' if stream else '$false').replace(
        'DISTRO_DATA', base64.b64encode(distro.encode()).decode())
    encoded = base64.b64encode(script.encode('utf-16le')).decode()
    return [program, '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded]


def windows_host():
    command = windows_command()
    if not command:
        return None
    try:
        data = subprocess.run(command, capture_output=True, check=True, timeout=20).stdout
        return json.loads(data)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def bucket(root, relative, eligible=None, *, seen=None):
    """Do not follow links or cross mounts. Count allocated extents only once per bucket."""
    path = root / relative
    stats = {'path': relative, 'files': 0, 'allocated_bytes': 0, 'logical_bytes': 0, 'skipped': 0,
             'review_bytes': 0, 'review_files': 0, 'review_by_uid': {}, 'shared_bytes': 0}
    try:
        vm.safe_directory(path.parent)
        dev = root.stat().st_dev
        path.lstat()
    except FileNotFoundError:
        return {**stats, 'present': False}
    except (RuntimeError, OSError):
        return {**stats, 'present': None, 'skipped': 1}
    if seen is None:
        seen = set()
    todo = [path]
    while todo:
        node = todo.pop()
        try:
            info = node.lstat()
            if info.st_dev != dev or stat.S_ISLNK(info.st_mode):
                stats['skipped'] += 1
                continue
            if stat.S_ISDIR(info.st_mode):
                if os.path.ismount(node):
                    stats['skipped'] += 1
                    continue
                todo.extend(node.iterdir())
                continue
            if not stat.S_ISREG(info.st_mode):
                stats['skipped'] += 1
                continue
            pair = info.st_dev, info.st_ino
            if pair in seen:
                stats['shared_bytes'] += info.st_blocks * 512
                continue
            seen.add(pair)
            stats['files'] += 1
            stats['allocated_bytes'] += info.st_blocks * 512
            stats['logical_bytes'] += info.st_size
            if (eligible and info.st_nlink == 1 and info.st_uid in (0, os.getuid()) and node.parent == path
                    and re.fullmatch(eligible, node.name)):
                stats['review_files'] += 1
                stats['review_bytes'] += info.st_blocks * 512
                owner = stats['review_by_uid'].setdefault(str(info.st_uid), {'files': 0, 'bytes': 0})
                owner['files'] += 1
                owner['bytes'] += info.st_blocks * 512
        except OSError:
            stats['skipped'] += 1
    return {**stats, 'present': True}


def inventory(root):
    root = vm.safe_directory(root)
    seen = set()
    # The ordinary VM usually hard-links its base to the system template.
    # Charge each inode to the first group only. Breakdowns are independent.
    groups = {
        'system_template': bucket(root, 'out/arch/images', seen=seen),
        'ordinary_vm': bucket(root, 'out/arch/disks', seen=seen),
        'managed_vm_including_home': bucket(root, 'out/arch/managed', seen=seen),
        'live_iso': bucket(root, 'out/arch/iso', seen=seen),
        'arch_cache': bucket(root, 'cache/arch', seen=seen),
        'logs': bucket(root, 'build/logs', r'arch[-a-zA-Z0-9_.]+\.log', seen=seen),
        'previews': bucket(root, 'out/previews', r'arch[-a-zA-Z0-9_.]+\.png', seen=seen),
        'rootfs': bucket(root, 'build/arch/rootfs', seen=seen),
    }
    details = {}
    packages = bucket(root, 'cache/arch/packages', r'[A-Za-z0-9_+@.:-]+\.pkg\.tar\.(?:zst|xz)(?:\.sig)?')
    groups['arch_cache']['includes_packages'] = True
    folder = root / 'out/arch/managed'
    if groups['managed_vm_including_home']['present']:
        try:
            vm.safe_directory(folder)
            if vm.safe_regular(folder / 'state.json').st_size > 1024**2:
                raise ValueError('Oversized VM manifest')
            state = vm.read_json(folder / 'state.json')
            for role in ('active', 'previous'):
                identifier = state.get(role)
                if isinstance(identifier, str) and re.fullmatch(r'gen-[0-9a-f]{32}', identifier):
                    details[role] = bucket(root, f'out/arch/managed/{identifier}.qcow2')
            details['home'] = bucket(root, 'out/arch/managed/home.img')
        except (ValueError, RuntimeError, OSError, AttributeError):
            details['incomplete_metadata'] = True
    free = shutil.disk_usage(root)
    return {'format': 1, 'checked_utc': utc_now(), **commit(root),
            'linux': {'used_bytes': free.used, 'free_bytes': free.free}, 'windows': windows_host(),
            'groups': groups, 'managed_breakdown': details, 'package_cache': packages,
            'unique_group_bytes': sum(row['allocated_bytes'] for row in groups.values()),
            'review_only': True, 'review_total_bytes': sum(row['review_bytes'] for row in [*groups.values(), packages]),
            'excludes_user_disks_and_home': True}


def counters(root):
    device = root.stat().st_dev
    disk = Path('/sys/dev/block') / f'{os.major(device)}:{os.minor(device)}' / 'stat'
    writes = None
    try:
        # Linux block stat sectors are always expressed in 512-byte units.
        writes = int(disk.read_text().split()[6]) * 512
    except (OSError, ValueError, IndexError):
        pass
    return shutil.disk_usage(root).used, writes


def network_sample(path=Path('/proc/net/dev')):
    """Keep interface names in memory only, so a reset cannot look like a small transfer."""
    devices = {}
    try:
        for line in path.read_text().splitlines()[2:]:
            name, sep, values = line.rpartition(':')
            name = name.strip()
            if name == 'lo':
                continue
            fields = values.split()
            if not name or not sep or len(fields) != 16 or name in devices:
                return None
            rx, tx = int(fields[0]), int(fields[8])
            if min(rx, tx) < 0:
                return None
            devices[name] = (rx, tx)
    except (OSError, ValueError):
        return None
    return devices or None


def network_delta(previous, current):
    if not previous or not current or previous.keys() != current.keys():
        return None
    rx = tx = 0
    for name, (received, sent) in current.items():
        old_rx, old_tx = previous[name]
        if received < old_rx or sent < old_tx:
            return None
        rx += received - old_rx
        tx += sent - old_tx
    return rx, tx


def host_delta(before, after):
    """Volume free space and VHDX allocation measure different things."""
    if not before or not after or not before.get('volume') or before['volume'] != after.get('volume'):
        return None
    def diff(key):
        if type(before.get(key)) is int and type(after.get(key)) is int:
            return after[key] - before[key]
        return None
    return {'free_bytes': diff('free_bytes'), 'vhdx_allocated_bytes': diff('vhdx_allocated_bytes')}


def peak_command(job, timeout=None):
    if job not in JOBS:
        raise ValueError('Unknown QA command')
    cmd = ['bash', 'os', 'arch', *JOBS[job]]
    if timeout is not None:
        if job not in ('test-managed-apps', 'test-managed-center', 'test-managed-window',
                       'test-cache', 'test-packages', 'test-update', 'test-update-compact'):
            raise ValueError('--timeout only applies to update and package staging tests')
        if type(timeout) is not int or timeout < 1:
            raise ValueError('--timeout must be positive')
        cmd += ['--timeout', str(timeout)]
    return cmd


def peak(root, job, tag=None, timeout=None):
    cmd = peak_command(job, timeout)
    logs = vm.safe_directory(root / 'build/logs', create=True)
    if tag is not None and not re.fullmatch('[a-z0-9][a-z0-9-]{0,40}', tag):
        raise ValueError('Invalid timeline tag')
    suffix = '-' + tag if tag else ''
    target = logs / ('arch-peak-' + job + suffix + '.json')
    result = {'format': 1, 'started_utc': utc_now(), **commit(root), 'result': 'running',
              'command': cmd, 'scope': 'Linux filesystem containing the workspace, including concurrent writes',
              'windows_before': windows_host(), 'columns': ['elapsed_ms', 'additional_bytes', 'written_bytes']}
    if timeout is not None:
        result['guest_timeout_seconds'] = timeout
    if tag:
        import arch_footprint as footprint
        volume = (result['windows_before'] or {}).get('volume')
        # A named trace is evidence. Never silently replace another run.
        with vm.file_lock(logs / '.arch-peak.lock'):
            if os.path.lexists(target):
                raise RuntimeError('Choose an unused timeline tag')
            result.update(format=2, job=job, tag=tag, inputs_sha256={
                path: vm.sha256_file(ROOT / path) for path in ('tools/arch_measure.py', 'tools/arch_footprint.py')})
            with footprint.Timeline(root, windows_command(stream=True), volume) as trace:
                trace.sample(0)
                return measure_job(root, cmd, result, target, trace)
    return measure_job(root, cmd, result, target)


def report_stamp(path):
    if not os.path.lexists(path):
        return None
    meta = vm.safe_regular(path)
    return meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns


def fresh_summary(report, old):
    """Bind the bytes we checked, never a result left by an earlier boot."""
    current = report_stamp(report)
    if not current or current == old or current[2] > 16 * 1024**2:
        raise RuntimeError('No fresh test result')
    raw = vm.read_regular(report)
    receipt = vm.parse_json(raw, report.name)
    if not isinstance(receipt, dict) or receipt.get('result') != 'passed':
        raise RuntimeError('No successful test result')
    if report_stamp(report) != current:
        raise RuntimeError('Test result changed during measurement')
    return hashlib.sha256(raw).hexdigest()


def measure_job(root, cmd, result, target, trace=None):
    job = result.get('job') if trace else None
    outcome = SCENARIO_SUMMARIES.get(job) or GUEST_SUMMARIES.get(job)
    if outcome:
        report = target.parent / outcome
        old = report_stamp(report)
    with vm.open_guarded_log(target) as out:
        out.write((json.dumps(result) + '\n').encode())
    before = counters(root)
    previous_write = before[1]
    previous = network_sample()
    totals = (0, 0) if previous else None
    traffic = [[0, *(totals or (None, None))]]
    start = time.monotonic()
    if trace:
        result['execution_start_unix_ms'] = time.time_ns() // 1_000_000
    samples = [[0, 0, 0 if before[1] is not None else None]]
    with subprocess.Popen(cmd, cwd=root) as process:
        while True:
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
            used, writes = counters(root)
            if previous_write is None or writes is None or writes < previous_write:
                previous_write = delta = None
            else:
                previous_write = writes
                delta = writes - before[1]
            samples.append([round((time.monotonic() - start) * 1000), used - before[0], delta])
            current = network_sample()
            change = network_delta(previous, current)
            # One gap invalidates totals through the end, even if an interface reappears.
            totals = tuple(a + b for a, b in zip(totals, change)) if totals and change else None
            traffic.append([samples[-1][0], *(totals or (None, None))])
            previous = current
            if trace:
                trace.sample(samples[-1][0], final=process.returncode is not None)
            if process.returncode is not None:
                break
    if trace:
        result['timeline'] = trace.report()
    result.update(result='passed' if process.returncode == 0 else 'failed', returncode=process.returncode,
                  duration_ms=samples[-1][0], linux_start_bytes=before[0], peak_extra_bytes=max(s[1] for s in samples),
                  written_bytes=samples[-1][2], samples=samples, windows_after=windows_host())
    result['linux_end_delta_bytes'] = samples[-1][1]
    result['windows_delta'] = host_delta(result['windows_before'], result['windows_after'])
    result['network'] = {
        'scope': 'Linux network namespace, all non-loopback interfaces including concurrent and forwarded traffic',
        'columns': ['elapsed_ms', 'received_bytes', 'sent_bytes'],
        'received_bytes': traffic[-1][1], 'sent_bytes': traffic[-1][2], 'samples': traffic,
    }
    if outcome and process.returncode == 0:
        # A later run can replace the fixed-name summary. Retain the failed
        # measurement for diagnosis, but never mark it as passed or running.
        key = 'guest_summary_sha256' if job in GUEST_SUMMARIES else 'scenario_sha256'
        try:
            result[key] = fresh_summary(report, old)
        except (OSError, RuntimeError, ValueError, RecursionError) as error:
            result['result'] = 'unverified'
            with vm.open_guarded_log(target) as out:
                out.write((json.dumps(result, ensure_ascii=False) + '\n').encode())
            raise RuntimeError('No fresh successful result for ' + job) from error
    with vm.open_guarded_log(target) as out:
        out.write((json.dumps(result, ensure_ascii=False) + '\n').encode())
    print(f"Отчёт {target.name} · время {result['duration_ms'] / 1000:g} с · "
          f"прирост занятого места до {result['peak_extra_bytes'] / 1024**3:.2f} ГиБ")
    if trace:
        def signed(delta):
            return f'{delta:+,}'.replace(',', ' ') if delta is not None else 'нет данных'

        host = result['windows_delta'] or {}
        print(f"Байты после операции · занято в Linux {signed(result['linux_end_delta_bytes'])} · "
              f"занято VHDX {signed(host.get('vhdx_allocated_bytes'))} · "
              f"свободно на томе Windows {signed(host.get('free_bytes'))}")
    return process.returncode


def describe(report):
    def size(value):
        return f'{value / 1024**3:.2f} ГиБ' if value is not None else 'нет данных'

    lines = ['Занято в Linux — ' + size(report['linux']['used_bytes']),
             'Свободно в Linux — ' + size(report['linux']['free_bytes'])]
    if report['windows']:
        lines.append('VHDX на ' + report['windows']['volume'] + ' — ' +
                     size(report['windows']['vhdx_allocated_bytes']))
    for item in report['groups'].values():
        if item['present'] is False:
            continue
        note = ' (нижняя оценка)' if item['skipped'] else ''
        if item['shared_bytes']:
            note += f", уже учтено {size(item['shared_bytes'])}"
        lines.append(f"{item['path']} — {size(item['allocated_bytes'])}{note}")
    for role, item in report['managed_breakdown'].items():
        if isinstance(item, dict):
            lines.append(f"  {role} — {size(item['allocated_bytes'])}")
    lines.append('Для ручного просмотра, без удаления')
    for item in [*report['groups'].values(), report['package_cache']]:
        for owner, group in item['review_by_uid'].items():
            lines.append(f"{item['path']} · UID {owner} · {group['files']} файлов · до {size(group['bytes'])}")
    lines.append('Кэш может потребоваться для повторной сборки. Освобождение блоков Linux не уменьшает VHDX автоматически.')
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest='operation', required=True)
    catalog = sub.add_parser('catalog', allow_abbrev=False,
                             help='Measure real GTK frames, plan queries and memory during rapid navigation')
    catalog.add_argument('--tag', required=True)
    catalog.add_argument('--pairs', type=int, default=6)
    comparison = catalog.add_mutually_exclusive_group()
    comparison.add_argument('--compare', action='store_true')
    comparison.add_argument('--compare-owner', action='store_true', help='try one owner/version query in QA')
    catalog.add_argument('--timeout', type=int, default=1800)
    review = sub.add_parser('catalog-report', allow_abbrev=False,
                            help='Verify saved GTK frames, per-stage counters and paired catalog results')
    review.add_argument('report', type=Path)
    review.add_argument('--check-sources', action='store_true')
    review.add_argument('--json', action='store_true')
    sub.add_parser('storage').add_argument('--json', action='store_true')
    peak_cmd = sub.add_parser('peak', allow_abbrev=False)
    peak_cmd.add_argument('job', choices=sorted(JOBS))
    peak_cmd.add_argument('--timeline', metavar='TAG', help='record space by file type and the host volume')
    peak_cmd.add_argument('--timeout', type=int, help='seconds per guest boot in package staging tests')
    review_peak = sub.add_parser('peak-report', allow_abbrev=False,
                                 help='Recompute peak space, device writes and host deltas from saved timelines')
    review_peak.add_argument('reports', type=Path, nargs='+')
    review_peak.add_argument('--guest', type=Path, metavar='SUMMARY',
                             help='verify one matching guest summary and show checkpoints for each boot')
    review_peak.add_argument('--scenario', type=Path, metavar='SUMMARY',
                             help='verify the linked functional test and its measured operation')
    review_peak.add_argument('--check-sources', action='store_true')
    review_peak.add_argument('--json', action='store_true')
    bench = sub.add_parser('desktop', allow_abbrev=False)
    bench.add_argument('--profile', choices=('nekoos', 'arch-xfce', 'both'), default='both')
    bench.add_argument('--pairs', type=int, default=5, help='fresh and repeat boots per profile')
    bench.add_argument('--tag', required=True, help='unique report label, lowercase letters, digits and hyphens')
    bench.add_argument('--delay-fixture-ms', type=int, default=0,
                       help='QA only: controlled delay before keyboard readiness')
    load = sub.add_parser('latency', allow_abbrev=False)
    load.add_argument('--tag', required=True)
    load.add_argument('--boots', type=int, default=5, dest='pairs')
    load.set_defaults(profile='nekoos', delay_fixture_ms=0)
    pair = sub.add_parser('countdown', allow_abbrev=False)
    pair.add_argument('--tag', required=True)
    pair.add_argument('--pairs', type=int, default=5)
    pair.set_defaults(profile='nekoos', delay_fixture_ms=0)
    session = sub.add_parser('session', allow_abbrev=False,
                             help='Measure Xfce login, navigation, input and recovery under memory pressure')
    session.add_argument('--tag', required=True)
    session.add_argument('--pairs', type=int, default=5)
    session.add_argument('--memory', type=int, choices=(1280, 1536, 2048), default=1536, metavar='MiB')
    session.add_argument('--network', choices=('both', 'offline', 'online'), default='both')
    session.add_argument('--experiment', choices=('baseline', 'immediate', 'vm-initrd'), default='baseline')
    replay = sub.add_parser('session-report', allow_abbrev=False,
                            help='Recompute all Xfce session results from an existing report')
    replay.add_argument('report', type=Path)
    replay.add_argument('--check-sources', action='store_true')
    replay.add_argument('--require-gain', action='store_true')
    replay.add_argument('--json', action='store_true')
    for mode in ('limits', 'compare'):
        comparison = sub.add_parser(mode, allow_abbrev=False)
        comparison.add_argument('baseline', type=Path)
        if mode == 'compare':
            comparison.add_argument('candidate', type=Path)
        comparison.add_argument('--profile', choices=('nekoos', 'arch-xfce'), default='nekoos')
        comparison.add_argument('--component', choices=('all', 'boot', 'applications', 'idle', 'latency'), default='all')
        comparison.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    if args.operation == 'peak-report':
        import arch_peak_report
        return arch_peak_report.main(args)
    if args.operation == 'catalog-report':
        import arch_catalog_report
        return arch_catalog_report.main(args)
    if args.operation == 'session-report':
        import arch_session_report
        return arch_session_report.main(args)
    if args.operation in ('limits', 'compare'):
        import arch_compare
        return arch_compare.main(args)
    if os.geteuid() == 0 or sys.platform != 'linux' or str(ROOT).startswith('/mnt/'):
        parser.error('use the regular user in a native Linux workspace')
    if args.operation == 'storage':
        result = inventory(ROOT)
        print(json.dumps(result, indent=2, ensure_ascii=False) if args.json else describe(result))
        return 0
    if args.operation == 'session':
        import arch_session
        arch_session.main(args)
        return 0
    if args.operation == 'catalog':
        import arch_catalog_speed
        arch_catalog_speed.main(args)
        return 0
    if args.operation in ('desktop', 'latency', 'countdown'):
        import arch_benchmark
        arch_benchmark.main(args)
        return 0
    return peak(ROOT, args.job, args.timeline, args.timeout)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_MEASUREMENT_FAILED: {error}')
