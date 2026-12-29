"""Verify the reference on the host. Send only the programs, not expected outcomes, into the VM."""
import json
from pathlib import Path
import shutil
import tempfile

import arch_vm as vm
import arch_windows_kit as kit
from arch_windows_kit import require
import arch_windows_runner as runner
import arch_windows_test as qa
import windows_trace as trace

PREFIX = 'arch-windows-trace'
INPUTS = ('arch_windows_test.py', 'arch_windows_kit.py', 'arch_windows_runner.py', 'arch_vm.py',
          'arch_windows_trace.py', 'windows_trace.py', 'Build-WindowsProbes.ps1')


def prepare(base, dest, root=vm.ROOT):
    reference = trace.read(base / 'reference.json')
    meta = trace.read(base / 'manifest.json')
    trace.check_report(reference)
    require(reference['environment'] == 'windows-host' and reference['fixture'] == meta
            and all(trace.complete(row) for row in reference['runs']), 'Missing matching Windows trace')
    for name in trace.SOURCES:
        require(vm.sha256_file(root / 'compat/windows/probes' / name) == meta['sources'][name],
                'Windows fixture code changed')
    dest.mkdir()
    for arch in trace.ARCHES:
        folder = vm.safe_directory(base / arch / 'kit')
        binary = vm.read_regular(folder / 'Trace.exe')
        require(kit.digest(binary) == meta['binaries'][arch]['Trace.exe'], 'Trace executable changed')
        kit.check_pe(binary, arch, 'Trace.exe')
        out = dest / arch / 'kit'
        out.mkdir(parents=True)
        (out / 'Trace.exe').write_bytes(binary)
    (dest / 'manifest.json').write_text(json.dumps(meta))
    shutil.copyfile(root / 'tools/windows_trace.py', dest / 'windows_trace.py')
    return reference


def collect(guest, mode, reference):
    repeats = reference['repetitions']
    guest.check('desktop_environment\n' + f'python3 -IB /mnt/windows_trace.py guest {mode} --repetitions {repeats}',
                'NEKO_TRACE_DONE_' + mode.upper())
    lines = guest.content().splitlines()
    runtime = f'NEKO_TRACE_RUNTIME {mode} '
    version, = [line[len(runtime):] for line in lines if line.startswith(runtime)]
    prefix = f'NEKO_TRACE_EVENT {mode} '
    rows = [json.loads(line[len(prefix):]) for line in lines if line.startswith(prefix)]
    data = dict(schema=1, suite=trace.SUITE, environment=mode, filesystem='ext4', platform=version,
                fixture=reference['fixture'], repetitions=repeats, runs=rows)
    trace.check_report(data)
    return data


def run(base, timeout):
    root = vm.ROOT
    logs = vm.safe_directory(root / 'build/logs', create=True)
    images, hashes, boot = vm.verify_images(root)
    require(boot == 'grub', 'Trace tests require an Arch GRUB template')

    def inputs():
        return {name: vm.sha256_file(root / 'tools' / name) for name in INPUTS}

    def save(name, value):
        blob = (json.dumps(value, separators=(',', ':')) + '\n').encode()
        with vm.open_guarded_log(logs / f'{PREFIX}-{name}.json') as stream:
            stream.write(blob)
        return kit.digest(blob)

    result = dict(schema=1, suite=trace.SUITE, result='running', network='none',
                  system_sha256=hashes['system-template.img'], packages_sha256=hashes['packages.lock'],
                  inputs=inputs(), qa_packages={name: sha for name, _, sha in kit.PACKAGES.values()},
                  reports={}, comparison={})
    save('summary', result)
    with tempfile.TemporaryDirectory(prefix='win-trace-', dir=root / 'build') as name:
        work = Path(name)
        files = work / 'files'
        reference = prepare(base, files)
        result['reports']['windows'] = save('windows', reference)
        result['runner'] = runner.build(root, files / 'runner', work)
        kit.packages(root, files)
        medium, checksum = kit.pack(work, files)
        disk = work / 'system.qcow2'
        vm.create_qcow(disk, images / 'system-template.img')
        cmd = vm.qemu_command(disk, boot, headless=True, offline=True, no_reboot=True)
        cmd += ['-drive', f'file={str(medium).replace(",", ",,")},format=raw,if=virtio,readonly=on']
        with vm.Guest(cmd, logs / f'{PREFIX}.log', timeout=timeout) as guest:
            guest.wait_for_shell()
            guest.check(vm.DESKTOP_CHECK, 'NEKO_TRACE_DESKTOP')
            guest.check(qa.MOUNT.replace('@SHA@', checksum), 'NEKO_TRACE_MEDIA')
            guest.check(qa.INSTALL, 'NEKO_TRACE_PACKAGES')
            for mode in ('wine', 'neko'):
                if mode == 'neko':
                    guest.check(qa.RUNNER_INSTALL + qa.RUNNER_CHECK, 'NEKO_TRACE_LAUNCHER')
                guest.check(qa.CHECK, 'NEKO_TRACE_OFFLINE_' + mode.upper())
                print('NEKO_TRACE_START', mode, flush=True)
                data = collect(guest, mode, reference)
                result['reports'][mode] = save(mode, data)
                result['comparison'][mode] = trace.compare(reference, data)
                if mode == 'wine':
                    stock = data
                else:
                    result['comparison']['neko_vs_wine'] = trace.compare(stock, data)
                save('summary', result)
                print('NEKO_TRACE_COMPARISON', mode, result['comparison'][mode], flush=True)
            guest.check(qa.CHECK + qa.RUNNER_CHECK, 'NEKO_TRACE_FINAL')
            guest.poweroff()
    require(inputs() == result['inputs'] and vm.sha256_file(images / 'system-template.img') == result['system_sha256'],
            'Trace test inputs changed')
    equal = all(item['status'] == 'match' for item in result['comparison'].values())
    result['result'] = 'match' if equal else 'differences'
    save('summary', result)
    print('NEKO_TRACE_FINISHED', result['result'], flush=True)
    return 0 if equal else 1
