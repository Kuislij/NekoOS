"""#79. Compare independent generation copies on the same verified QA template.

Only test-created files under build/ are ever writable. The source copy is
not the user's VM. Neither variant touches a WSL virtual disk directly.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_measure as measure
from arch_report import object_fields, verify_blob
import arch_update as update
import arch_vm as vm

ORDER = [('bios', False), ('bios', True), ('uefi', True), ('uefi', False),
         ('bios', True), ('bios', False), ('uefi', False), ('uefi', True)]
FILES = ('tools/arch_vm.py', 'tools/arch_update.py', 'tools/arch_measure.py', 'tests/measure_generation_copy.py')
METRICS = ('copy_ms', 'desktop_ms', 'copy_device_bytes', 'session_device_bytes',
           'allocated_bytes', 'after_boot_bytes', 'logical_bytes')


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def verify_disk(source, target, original='qcow2'):
    info = update.standalone(target)
    subprocess.run(['qemu-img', 'check', '-q', '-f', 'qcow2', target], check=True, timeout=600)
    subprocess.run(['qemu-img', 'compare', '-q', '-f', original, '-F', 'qcow2', source, target],
                   check=True, timeout=600)
    return info


def disk_stats(disk):
    with disk.open('rb') as stream:
        os.fsync(stream.fileno())
    meta = vm.safe_regular(disk)
    return meta.st_blocks * 512, meta.st_size


def writes(folder):
    value = measure.counters(folder)[1]
    require(type(value) is int, 'Linux block counters required')
    return value


def millis(start):
    return round((time.monotonic_ns() - start) / 1e6)


def trial(source, parent, index, mode, compact):
    with tempfile.TemporaryDirectory(prefix='copy-', dir=parent) as folder:
        root = Path(folder)
        target = root / 'system.qcow2'
        before = writes(root)
        start = time.monotonic_ns()
        update.clone(source, target, compact=compact)
        allocated, logical = disk_stats(target)
        copy_ms = millis(start)
        finished = writes(root)
        info = verify_disk(source, target)
        compression = info['format-specific']['data']['compression-type']
        require(compression == ('zstd' if compact else 'zlib'), 'Unexpected disk format')
        firmware = vm.uefi_firmware(root) if mode == 'uefi' else None
        command = vm.qemu_command(target, 'grub', headless=True, offline=True, no_reboot=True, firmware=firmware)
        log = ROOT / f'build/logs/arch-generation-copy-{index}.log'
        guest_before = writes(root)
        start = time.monotonic_ns()
        with vm.Guest(command, log, timeout=480) as guest:
            guest.wait_for_shell()
            guest.check(vm.DESKTOP_CHECK, 'NEKO_COPY_XFCE')
            desktop_ms = millis(start)
            guest.check('test "$(ls -1 /sys/class/net)" = lo\n'
                        'printf "NekoOS copy test\\n" > "$HOME/.neko-copy-check"\n'
                        'sync "$HOME/.neko-copy-check"\n'
                        'grep -Fx "NekoOS copy test" "$HOME/.neko-copy-check"', 'NEKO_COPY_WRITABLE')
            guest.poweroff(timeout=150)
        after, _ = disk_stats(target)
        session_writes = writes(root) - guest_before
        update.standalone(target)
        subprocess.run(['qemu-img', 'check', '-q', '-f', 'qcow2', target], check=True, timeout=600)
        return dict(boot=mode, compact=compact, method='zstd' if compact else 'plain',
                    copy_ms=copy_ms, desktop_ms=desktop_ms, copy_device_bytes=finished-before,
                    session_device_bytes=session_writes, allocated_bytes=allocated, after_boot_bytes=after,
                    logical_bytes=logical, virtual_bytes=info['virtual-size'], verified=True, writable=True,
                    shutdown_clean=True, serial_sha256=vm.sha256_file(log))


def verify(data, *, check_sources=False):
    require(type(data['schema']) is int and data['schema'] == 1
            and data['suite'] == 'generation-copies-1' and data['result'] == 'passed'
            and data['network'] == 'none' and data['source_dirty'] is False
            and re.fullmatch('[a-f0-9]{40}', data['commit'])
            and data['before'] == data['after'] == data['template'] and data['seed'] == data['seed_after']
            and type(data['virtual_bytes']) is int and data['virtual_bytes'] > 0 and set(data['sources']) == set(FILES)
            and all(re.fullmatch('[a-f0-9]{64}', value) for value in [
                *data['sources'].values(), data['before'], data['template'], data['seed']]),
            'Different inputs, modified source or missing control')
    trials = data['trials']
    require(len(trials) == len(ORDER), 'Missing counterbalanced boot')
    for row, (mode, compact) in zip(trials, ORDER):
        require(row['boot'] == mode and row['compact'] is compact
                and row['method'] == ('zstd' if compact else 'plain')
                and row['verified'] is row['writable'] is row['shutdown_clean'] is True
                and re.fullmatch('[a-f0-9]{64}', row['serial_sha256'])
                and all(type(row[key]) is int and row[key] > 0 for key in METRICS)
                and type(row['virtual_bytes']) is int and row['virtual_bytes'] == data['virtual_bytes']
                and row['allocated_bytes'] % 512 == 0
                and row['after_boot_bytes'] % 512 == 0, 'Invalid copy or boot measurements')
    require(len({item['serial_sha256'] for item in trials}) == len(ORDER), 'Repeated boot log')
    if check_sources:
        for name in FILES:
            verify_blob(data['commit'], name, data['sources'][name])
    return {method: {k: statistics.median(row[k] for row in trials if row['method'] == method)
                     for k in METRICS} for method in ('plain', 'zstd')}


def measure_series():
    require(os.geteuid() and sys.platform == 'linux' and not str(ROOT).startswith('/mnt/'), 'Linux user required')
    logs = vm.safe_directory(ROOT / 'build/logs', create=True)
    report = logs / 'arch-generation-copy-summary.json'
    require(not os.path.lexists(report), 'Preserve the previous generation copy report first')
    with vm.file_lock(ROOT / 'build/arch/.test.lock'), vm.file_lock(ROOT / 'build/arch/.build.lock', shared=True):
        images, hashes, boot = vm.verify_images(ROOT)
        template = images / 'system-template.img'
        require(boot == 'grub' and shutil.disk_usage(logs).free >= 2 * template.stat().st_size + 2**30,
                'Need the GRUB template and room for two independent disks')
        versions = {name: vm.sha256_file(ROOT / name) for name in FILES}
        data = dict(schema=1, suite='generation-copies-1', result='running', network='none',
                    started_utc=measure.utc_now(), sources=versions, template=hashes[template.name], trials=[],
                    virtual_bytes=template.stat().st_size, qemu=subprocess.check_output(
                        ['qemu-img', '--version'], text=True).splitlines()[0], **measure.commit(ROOT))
        require(data['source_dirty'] is False, 'Need clean test inputs')
        host = measure.windows_host()
        with tempfile.TemporaryDirectory(prefix='copy-test-', dir=ROOT / 'build') as name:
            folder = Path(name)
            seed = folder / 'seed.qcow2'
            update.clone(template, seed, 'raw')
            verify_disk(template, seed, 'raw')
            data['seed'] = vm.sha256_file(seed)
            data['before'] = vm.sha256_file(template)
            require(data['before'] == data['template'], 'Template changed')
            for index, (mode, compact) in enumerate(ORDER, start=1):
                row = trial(seed, folder, index, mode, compact)
                data['trials'].append(row)
                print(index, mode, row['method'], row['allocated_bytes'], row['copy_ms'], row['desktop_ms'], flush=True)
            data['seed_after'] = vm.sha256_file(seed)
            require(data['seed_after'] == data['seed'], 'Seed was written')
        data['after'] = vm.sha256_file(template)
        data['windows_delta'] = measure.host_delta(host, measure.windows_host())
        require(versions == {name: vm.sha256_file(ROOT / name) for name in FILES}, 'Copy code changed')
        summary = verify(dict(data, result='passed'))
        data['result'] = 'passed'
        with report.open('x', encoding='utf-8') as stream:
            json.dump(data, stream, indent=2)
            stream.write('\n')
        return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--verify', type=Path)
    action.add_argument('--run', action='store_true')
    parser.add_argument('--check-sources', action='store_true')
    args = parser.parse_args()
    if args.check_sources and not args.verify:
        parser.error('--check-sources requires --verify')
    if args.verify:
        require(vm.safe_regular(args.verify).st_size <= 1024**2, 'Copy report too large')
        result = verify(json.loads(vm.read_regular(args.verify), object_pairs_hook=object_fields),
                        check_sources=args.check_sources)
    else:
        result = measure_series()
    print(json.dumps(result, indent=2))
