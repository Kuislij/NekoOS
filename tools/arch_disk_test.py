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
from arch_boot_test import stage_fixture

vm = update.vm
INPUTS = ('os', 'scripts/arch.sh', 'scripts/arch-update.sh', 'tools/arch_vm.py',
          'tools/arch_update.py', 'tools/arch_storage.py', 'tools/arch_boot_test.py',
          'tools/arch_disk_test.py', 'tools/arch_cache.py', *update.catalog.INPUTS,
          *update.HELPER_INPUTS, *update.APP_INPUTS)
DOCUMENT = '/home/neko/Documents/keep-during-update.txt'
SYSTEM = '/etc/neko-disk-test'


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
            scratch = manager.private_home(pending['id'])
            metadata = manager.state_path.read_bytes()
            monitor = vm.QMP(socket)
            try:
                command(manager, 'discard', error='Image busy')
                if (metadata != manager.state_path.read_bytes() or not candidate.exists() or not scratch.exists()
                        or not monitor.execute('query-status')['running']):
                    raise RuntimeError('Discard changed an in-use generation or stopped the guest')
                monitor.execute('system_powerdown')
                wait_for(lambda: 'Power down' in log.read_text(errors='replace'), 60,
                         'guest ACPI shutdown')
            finally:
                monitor.close()
            wait_for(lambda: not socket.exists(), 20, 'release of staging disk')
            command(manager, 'discard')
            if candidate.exists() or scratch.exists() or manager.load()['pending'] is not None:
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


def run_confirmed(manager, tag, check):
    """Use exactly the interactive launcher's disk selection and serial input."""
    invocation = ['bash', str(manager.root / 'os'), 'arch', 'update', 'run', '--headless']
    with vm.Guest(invocation, manager.logs / f'{tag}.log', timeout=360) as guest:
        guest.wait_for_shell()
        guest.check(update.HOME_CHECK + update.BOOT_CHECK + check, 'NEKO_USER_FILES_READY')
        guest.poweroff()


def damaged_secondary(manager, identifier, role, check):
    target = manager.disk(identifier)
    if role == 'pending':
        with target.open('ab') as stream:
            stream.write(b'changed')
        switch, cleanup, reason = 'activate', 'discard', 'checksum failed'
    else:
        target.write_bytes(b'truncated')
        switch, cleanup, reason = 'rollback', 'forget-previous', 'Cannot read qcow2'
    metadata = manager.state_path.read_bytes()
    status = json.loads(command(manager, 'status'))
    issue, = status['disk_issues']
    if (not status['run_allowed'] or (issue['role'], issue['id']) != (role, identifier)
            or cleanup not in issue['actions'] or reason not in issue['reason']):
        raise RuntimeError(f'Incorrect recovery advice for damaged {role}')
    command(manager, switch, error=reason)
    run_confirmed(manager, f'damaged-{role}', check)
    if metadata != manager.state_path.read_bytes():
        raise RuntimeError('Running the confirmed system unexpectedly changed the selection')
    command(manager, cleanup)
    if target.exists() or manager.load()[role] is not None:
        raise RuntimeError(f'Failed to remove a damaged {role}')


def source_and_recovery(manager):
    # Clone the exact installed root to isolate selection from archive availability.
    # Real package transactions and the unchanged-source case run in update test.
    _, active = stage_fixture(manager, activate=False)
    old = manager.disk(active)
    before = manager.state_path.read_bytes()
    check = f'test "$(cat {SYSTEM})" = retained\ntest -O {DOCUMENT}\n'
    first = check + f'test "$(cat {DOCUMENT})" = first\n'
    latest = check + f'test "$(cat {DOCUMENT})" = latest\n'
    run_confirmed(manager, 'source-edited',
                  f"printf 'neko\\n' | sudo -S -p '' bash -c 'echo retained > {SYSTEM}'\n"
                  f'echo first > {DOCUMENT}\n' + first)
    command(manager, 'activate', error='discard and prepare')
    if manager.state_path.read_bytes() != before or manager.load()['active'] != active:
        raise RuntimeError('Activation hid an edit in /etc')
    command(manager, 'discard')
    candidate, _ = stage_fixture(manager, activate=False)
    damaged_secondary(manager, candidate, 'pending', first)
    print('NEKO_STALE_AND_DAMAGED_CANDIDATE_PASSED', flush=True)

    candidate, _ = stage_fixture(manager, activate=False)
    # Use a throwaway root overlay so only HOME receives this guest's writes.
    with tempfile.TemporaryDirectory(dir=manager.directory) as tmp:
        overlay = Path(tmp) / 'home-edit.qcow2'
        subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', '-F', 'qcow2',
                        '-b', str(old), str(overlay)], check=True)
        with manager.boot(overlay, manager.home, 'home-edit', offline=True) as guest:
            guest.check(update.HOME_CHECK + f'echo latest > {DOCUMENT}\n' + latest, 'NEKO_HOME_EDITED')
            guest.poweroff()
    command(manager, 'activate')
    with manager.guarded_boot(tag='home-selected', offline=True, uefi=True) as guest:
        guest.check(latest, 'NEKO_LATEST_HOME_VISIBLE')
        guest.poweroff()
    state = manager.load()
    if state['active'] != candidate or state['previous'] != active or state['trial'] is not None:
        raise RuntimeError('Updated HOME boot did not keep the selected generation. '
                           f'Last recovery: {state["last_recovery"]}')
    damaged_secondary(manager, active, 'previous', latest)
    print('NEKO_CURRENT_HOME_AND_DAMAGED_PREVIOUS_PASSED', flush=True)
    return {'stale_after_etc_edit_refused': True, 'home_only_edit_visible_uefi': True,
            'confirmed_run_read_file_with_damaged_candidate': True,
            'confirmed_run_read_file_with_damaged_previous': True}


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
        try:
            manager.initialize(verified)
            result = interrupted_stage(manager)
            result.update(source_and_recovery(manager))
        except Exception:
            for path in manager.logs.glob('*.log'):
                with vm.open_guarded_log(report.parent / ('disks-' + path.name)) as output:
                    output.write(vm.read_regular(path))
            raise
        if inputs != {path: vm.sha256_file(work / path) for path in INPUTS} or inputs != {
                path: vm.sha256_file(root / path) for path in INPUTS}:
            raise RuntimeError('Disk test inputs changed during QA')
        update.atomic_json(report, {'result': 'passed', 'inputs_sha256': inputs, **result})
    print('NEKO_DISK_GUARDS_PASSED', flush=True)
