"""Reproduce ENOSPC in a private tmpfs. Never fill the user's volume."""
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_update as update
from arch_disk_test import INPUTS, command

vm = update.vm
FILES = tuple(dict.fromkeys((*INPUTS, 'tools/arch_space_test.py')))
MIB = 1024**2
OPTIONS = 'nodev,nosuid,noexec,mode=0700'


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def make_fixture(work):
    for path in FILES:
        (work / path).parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(update.ROOT / path, work / path)
    manager = update.Manager(work)
    active, previous = ('gen-' + s * 32 for s in 'ab')
    state = dict(format=2, active=active, previous=previous, trial=None, last_recovery=None,
                 pending=None, generations={})
    for identifier, size in ((active, '8M'), (previous, '1M')):
        path = manager.disk(identifier)
        subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', path, '32M'], check=True)
        subprocess.run(['qemu-io', '-f', 'qcow2', '-c', 'write -P 0xbb 0 ' + size, path],
                       check=True, stdout=subprocess.DEVNULL)
        if identifier == active:
            # A disk filled with the same byte fits the fault budget with
            # compression. Use 4 MiB of noise and 4 MiB of repeated data for both.
            with tempfile.NamedTemporaryFile(dir=work, prefix='noise-') as noise:
                noise.write(random.Random(79).randbytes(4 * MIB))
                noise.flush()
                subprocess.run(['qemu-io', '-f', 'qcow2', '-c', f'write -s {Path(noise.name).name} 0 4M', path],
                               cwd=work, check=True, stdout=subprocess.DEVNULL)
        path.chmod(0o600)
        state['generations'][identifier] = dict(snapshot='imported', seal=None if identifier == active
                                                else vm.sha256_file(path), facts={'KERNEL': 'qa', 'PACKAGES': 'a' * 64})
    manager.home.write_bytes('Испытание нехватки места\n'.encode())
    manager.home.chmod(0o600)
    manager.save(state)
    return manager, state


def exercise(work, *, compact=False):
    """Called only by the private namespace below, without a path argument."""
    def size(limit):
        # Only the synthetic tmpfs is resized. A large limit just lets the real
        # preflight run. Lower it before the candidate disk is created.
        subprocess.run(['mount', '-t', 'tmpfs', '-o', 'remount,' + OPTIONS + ',size=' + str(limit),
                        'tmpfs', work], check=True)

    def usage():
        return shutil.disk_usage(work)

    require(work.parent == update.ROOT / 'build' and not work.is_mount() and work.resolve() == work
            and work.stat().st_uid == os.getuid() and not list(work.iterdir()), 'Unexpected scratch directory')
    subprocess.run(['mount', '-t', 'tmpfs', '-o', OPTIONS + ',size=32M', 'tmpfs', work], check=True)
    require(work.is_mount() and usage().total == 32 * MIB and
            subprocess.check_output(['stat', '-f', '-c', '%T', work]).strip() == b'tmpfs', 'Missing private tmpfs')
    manager, initial = make_fixture(work)
    files = (manager.disk(initial['active']), manager.disk(initial['previous']), manager.home)

    def protected():
        return dict(zip(('active', 'previous', 'document'), (vm.sha256_file(f) for f in files)))

    original = protected()
    before = manager.state_path.read_bytes()
    plan = json.loads(command(manager, 'plan', '--no-cache'))
    require('insufficient_space' in plan['prepare_blockers'] and 'Linux' in plan['storage']['insufficient_space'],
            'The full-volume preflight was not reached')
    command(manager, 'prepare', '--no-cache', error='GiB of free space')
    if compact:
        try:
            manager.prepare(use_cache=False, compact=True)
        except RuntimeError as error:
            require('GiB of free space' in str(error), 'Wrong compact preflight refusal')
        else:
            raise RuntimeError('Compression bypassed the full-volume preflight')
    require(manager.state_path.read_bytes() == before and protected() == original, 'Preflight changed a disk')
    size('30G')
    require(usage().used < 20 * MIB, 'Unexpected fixture size')
    stages = []

    def reduce_space(phase):
        stages.append(phase)
        if phase == 'copy':
            size(usage().used + 2 * MIB)
            require(usage().free == 2 * MIB, 'Wrong copy budget')

    try:
        manager.prepare(use_cache=False, progress=reduce_space, compact=compact)
    except subprocess.CalledProcessError as error:
        require(error.cmd[:2] == ['qemu-img', 'convert'] and ('-c' in error.cmd) == compact
                and ('compression_type=zstd' in error.cmd) == compact, 'Wrong interrupted operation')
    else:
        raise RuntimeError('Copy was expected to run out of space')
    free = usage().free
    state = manager.load()
    pending = state['pending']
    require(stages == ['review', 'source', 'copy'] and pending and pending['phase'] == 'failed'
            and state['active'] == initial['active'] and state['previous'] == initial['previous']
            and original == protected() and 0 < free < MIB, 'Failed copy was not recoverable')
    candidate = manager.disk(pending['id'])
    allocated = candidate.stat().st_blocks * 512
    require(allocated > 0, 'No partial image was left to remove')
    command(manager, 'activate', error='completely tested')
    command(manager, 'forget-previous', error='Keep the fallback')
    with vm.exclusive_image(candidate):
        command(manager, 'discard', error='Image busy')
        require(candidate.exists(), 'Busy disk was deleted')
    command(manager, 'discard')
    reclaimed = usage().free - free
    require(not candidate.exists() and not list(manager.directory.glob('.state-*')) and
            manager.load() == initial and protected() == original and reclaimed > 0, 'Discard lost protected data')
    size('32M')
    retry = work / 'checked-retry.qcow2'
    update.clone(files[0], retry, compact=compact)
    subprocess.run(['qemu-img', 'compare', '-q', '-f', 'qcow2', '-F', 'qcow2', files[0], retry], check=True)
    evidence = update.copy_evidence(retry, compact)
    require(protected() == original and manager.load() == initial, 'Copy retry changed protected files')
    return dict(preflight_refused=True, confirmed_unchanged_sha256=original, copy_budget_bytes=2 * MIB,
                phase=pending['phase'], after_failure_free_bytes=free, partial_bytes=allocated,
                activation_refused=True, fallback_removal_refused=True, busy_discard_refused=True,
                discard_free_change_bytes=reclaimed, copy_retry_matches=True, system_copy=evidence)


def test_space(root, *, compact=False):
    if root != update.ROOT or os.geteuid() == 0:
        raise RuntimeError('Run test-space as the workspace user')
    for tool in ('unshare', 'mount', 'qemu-img', 'qemu-io'):
        if not shutil.which(tool):
            raise RuntimeError(f'Missing host tool: {tool}')
    name = 'arch-space-compact-summary.json' if compact else 'arch-space-summary.json'
    report = vm.safe_directory(root / 'build/logs', create=True) / name
    inputs = {path: vm.sha256_file(root / path) for path in FILES}
    update.atomic_json(report, {'result': 'running'})
    # The child has mount capabilities only in its new user namespace. No
    # pre-existing path can be supplied by the caller. Exiting drops tmpfs.
    script = ('import os,sys,json; sys.path.insert(0,sys.argv[1]); '
              'from arch_space_test import exercise,Path; '
              'print(json.dumps(exercise(Path(sys.argv[2]), compact=sys.argv[3]=="zstd")))')
    folder = Path(tempfile.mkdtemp(prefix='space-', dir=root / 'build'))
    try:
        attempt = subprocess.run(['unshare', '--user', '--map-current-user', '--keep-caps',
                                  '--mount', '--propagation', 'private', sys.executable, '-IBc', script,
                                  str(root / 'tools'), str(folder), 'zstd' if compact else 'plain'],
                                 cwd=root, capture_output=True, text=True,
                                 timeout=180, env={**os.environ, 'LC_ALL': 'C', 'PYTHONDONTWRITEBYTECODE': '1'})
    finally:
        folder.rmdir()
    require(attempt.returncode == 0, 'Private ENOSPC test failed. ' + attempt.stderr[-1400:])
    require('No space left on device' in attempt.stderr, 'Missing qemu-img ENOSPC diagnostic')
    result = json.loads(attempt.stdout)
    require(inputs == {path: vm.sha256_file(root / path) for path in FILES}, 'Storage inputs changed')
    update.atomic_json(report, dict(result='passed', inputs_sha256=inputs, errno='ENOSPC', filesystem='tmpfs',
                                    qemu_img=subprocess.check_output(['qemu-img', '--version'], text=True).splitlines()[0],
                                    **result))
    print('NEKO_SPACE_PASSED')
