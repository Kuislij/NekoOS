#!/usr/bin/env python3
"""Exercise the public update commands in an isolated Linux checkout."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time

import arch_update as update

vm = update.vm
INPUTS = ('os', 'scripts/arch.sh', 'scripts/arch-update.sh', 'tools/arch_vm.py',
          'tools/arch_update.py', 'tools/arch_disk_test.py', 'arch/releases/testing.json',
          'arch/airootfs/usr/local/bin/neko-update')


def command(manager, *args, error=None):
    result = subprocess.run(['bash', 'os', 'arch', 'update', *args], cwd=manager.root,
                            text=True, capture_output=True, timeout=300)
    if error is None and result.returncode:
        raise RuntimeError(f'{args} failed: {result.stderr}')
    if error is not None and (result.returncode != 1 or error not in result.stderr):
        raise RuntimeError(f'Expected {error} from {args}, got {result.returncode}: {result.stderr}')
    return result.stdout


def wait_for(predicate, seconds, description):
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() > deadline:
            raise RuntimeError(f'Timed out waiting for {description}')
        time.sleep(.1)


def interrupted_stage(manager):
    state = manager.load()
    files = (manager.disk(state['active']), manager.home)
    before = [vm.sha256_file(path) for path in files]
    log = manager.logs / 'arch-update-prepare-normal.log'
    with vm.open_guarded_log(manager.logs / 'stage-worker.log') as output:
        worker = subprocess.Popen(['bash', 'os', 'arch', 'update', 'prepare'], cwd=manager.root,
                                  start_new_session=True, stdout=output, stderr=subprocess.STDOUT)
        try:
            def guest_ready():
                if worker.poll() is not None:
                    raise RuntimeError('Preparation exited before the test could interrupt it')
                return log.exists() and 'NEKO_ARCH_READY' in vm.terminal_text(
                    log.read_text(errors='replace')).splitlines()

            wait_for(guest_ready, 300, 'staging guest')
            socket, = manager.directory.glob('managed-boot-*/qmp.sock')
            worker.kill()  # SIGKILL the manager only. QEMU still owns the image.
            worker.wait(timeout=10)
            pending = manager.load(check_disks=False)['pending']
            if pending['phase'] != 'preparing':
                raise RuntimeError('Did not interrupt a real prepare transaction')
            candidate = manager.disk(pending['id'])
            metadata = manager.state_path.read_bytes()
            monitor = vm.QMP(socket)
            try:
                command(manager, 'discard', error='Image busy')
                if (metadata != manager.state_path.read_bytes() or not candidate.exists()
                        or not monitor.execute('query-status')['running']):
                    raise RuntimeError('Discard changed an in-use generation or stopped the guest')
                monitor.execute('system_powerdown')
                wait_for(lambda: 'Power down' in log.read_text(errors='replace'), 60,
                         'guest ACPI shutdown')
            finally:
                monitor.close()
            wait_for(lambda: not socket.exists(), 20, 'release of staging disk')
            command(manager, 'discard')
            if candidate.exists() or manager.load()['pending'] is not None:
                raise RuntimeError('Discard left a pending transaction after shutdown')
        except BaseException:
            # Only the private test session created just above, never another VM.
            try:
                os.killpg(worker.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            worker.wait(timeout=10)
            raise
    if before != [vm.sha256_file(path) for path in files]:
        raise RuntimeError('Interrupted preparation modified live system or home')
    print('NEKO_INTERRUPTED_PREPARE_PASSED', flush=True)
    return {'preserved_active_sha256': before[0], 'preserved_home_sha256': before[1],
            'busy_discard_refused': True, 'discard_after_shutdown': True}


def test_disk_guards(root=update.ROOT):
    report = root / 'build/logs/arch-disk-test-summary.json'
    update.atomic_json(report, {'result': 'running'})
    verified = vm.verify_images(root)
    inputs = {path: vm.sha256_file(root / path) for path in INPUTS}
    with tempfile.TemporaryDirectory(prefix='dsk-', dir=root / 'build') as name:
        work = Path(name)
        for path in INPUTS:
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / path, work / path)
        manager = update.Manager(work)
        manager.initialize(verified)
        result = interrupted_stage(manager)
        if inputs != {path: vm.sha256_file(work / path) for path in INPUTS} or inputs != {
                path: vm.sha256_file(root / path) for path in INPUTS}:
            raise RuntimeError('Disk test inputs changed during QA')
        update.atomic_json(report, {'result': 'passed', 'inputs_sha256': inputs, **result})
    print('NEKO_DISK_GUARDS_PASSED', flush=True)
