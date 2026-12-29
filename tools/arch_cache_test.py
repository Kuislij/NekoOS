#!/usr/bin/env python3
"""Compare a cold transfer with retrying a real mid-file interruption."""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import tempfile
import time
import uuid

import arch_update as update
from arch_disk_test import INPUTS, command

vm = update.vm

# Slow just the cut trial. Wait for a real partial transfer after earlier
# objects have been published. The two measured runs do not use this shim.
OBSERVE = r'''
set -euo pipefail
curl() {
    local url="${!#}" out='' arg prev='' pid bytes root_blocks cache_blocks
    if [[ "$url" != */firefox-[0-9]*.pkg.tar.* || "$url" == *.sig ]]; then
        /usr/bin/curl "$@"
        return
    fi
    for arg in "$@"; do
        if [[ "$prev" == --output ]]; then out="$arg"; break; fi
        prev=$arg
    done
    [[ "$out" == /var/cache/pacman/pkg/.neko-update.*/package ]] || return 2
    [[ "$1" == -q ]] || return 2
    shift
    /usr/bin/curl -q --limit-rate 512k "$@" &
    pid=$!
    while kill -0 "$pid" 2>/dev/null; do
        if [[ -s "$out" ]]; then
            bytes=$(stat -c %s "$out")
            if (( bytes > 262144 )); then
                root_blocks=$(stat -f -c '%S %a' /)
                cache_blocks=$(stat -f -c '%S %a' /run/neko-downloads.????????)
                printf '\nNEKO_CUT_SPACE=%s %s\n' "$root_blocks" "$cache_blocks" >&2
                printf '\nNEKO_PARTIAL_BYTES=%s\nNEKO_CACHE_CUT_READY\n' "$bytes" >&2
                break
            fi
        fi
        sleep .1
    done
    wait "$pid"
}
export -f curl
exec "$@"
'''


class Cut(RuntimeError):
    """Only raised once QEMU has stopped on the requested marker."""


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def measure(serial, elapsed):
    fetched = re.findall(r'^NEKO_PACKAGE_FETCH package=\S+ route=\w+ http=(200|206) '
                         r'bytes=(\d+) file=\S+(?: resumed=(\d+))?$', serial, re.M)
    require(len(fetched) == len(re.findall(r'^NEKO_PACKAGE_FETCH ', serial, re.M)),
            'Malformed transfer observation')
    total = resumed = 0
    for status, size, offset in fetched:
        n, prefix = int(size), int(offset or 0)
        require(0 <= prefix < n and (status == '206') == (prefix > 0),
                'Inconsistent transfer offset')
        total += n
        resumed += prefix
    verified = re.findall(r'^NEKO_PACKAGE_VERIFIED package=(\S+) source=(\w+) sha256=([0-9a-f]{64}) signature=ok$',
                          serial, re.M)
    stored = re.findall(r'^NEKO_PACKAGE_STORED package=(\S+) bytes=(\d+)$', serial, re.M)
    partial = re.search(r'^NEKO_PARTIAL_BYTES=(\d+)$', serial, re.M)
    if partial:
        rows = re.findall(r'^NEKO_CUT_SPACE=(\d+) (\d+) (\d+) (\d+)$', serial, re.M)
        require(len(rows) == 1, 'Expected one free-space reading at the interruption')
        block, free, cache_block, cache_free = map(int, rows[0])
        available = {'root_free_bytes': block * free, 'cache_free_bytes': cache_block * cache_free}
    else:
        available = None
    return {'successful_response_bytes': total - resumed,
            'completed_file_bytes': total, 'resumed_within_transaction_bytes': resumed,
            'guest_at_cut': available,
            'received_at_cut': int(partial[1]) if partial else None,
            'stored': {name: int(size) for name, size in stored},
            'verified': {name: digest for name, _, digest in verified},
            'reused': sorted(name for name, origin, _ in verified if origin == 'shared'),
            'elapsed_seconds': round(elapsed, 2)}


class Measurement(update.Manager):
    def run_transaction(self, guest, command, interrupt=False, progress=None):
        require(not interrupt and progress is None,
                'Cache trials control the transfer cut and cannot serve an interactive update')
        test = self.case
        self.samples.append(vm.guest_storage(guest, test + '-before'))
        if test == 'cut':
            command = command[:2] + ['bash', '-c', OBSERVE, 'observe'] + command[2:]
        completed = 'NEKO_FINISHED_' + uuid.uuid4().hex
        start = time.monotonic()
        guest.send(f'if {shlex.join(command)} </dev/null; then {vm.marker_command(completed)}; '
                   f'else {vm.marker_command("ARCH_GUEST_FAILED")}; fi')
        guest.wait('NEKO_CACHE_CUT_READY' if test == 'cut' else 'NEKO_UPDATE_DOWNLOAD_READY')
        elapsed = time.monotonic() - start
        self.trial = measure(guest.content(), elapsed)
        if test == 'retry':
            guest.wait(completed)
            require('NEKO_UPDATE_PREPARED' in guest.content().splitlines(), 'Retry did not complete')
            self.samples.append(vm.guest_storage(guest, 'retry-after'))
            return
        guest.qmp.execute('quit')
        guest.process.wait(timeout=10)
        raise Cut(test)


def compare(cold, cut, retry):
    require(cold['successful_response_bytes'] > 0 and not cold['reused'], 'Expected a cold download')
    require(cut['stored'] and cut['received_at_cut'] and 'firefox' not in cut['stored'],
            'Cut did not reach a partial Firefox transfer after a verified object')
    require('firefox' not in retry['reused'] and retry['reused'] == sorted(cut['stored']),
            'Retry used partial data or missed a stored object')
    require(cold['verified'] == retry['verified'], 'Retry used a different package set')
    # Prefixes retained within one transfer are separate from reusing
    # complete, verified cache objects from an earlier interrupted boot.
    saved = cold['completed_file_bytes'] - retry['completed_file_bytes']
    require(saved == sum(cut['stored'].values()), 'Transfer delta does not match the reused package bytes')
    return saved


def rehearse(manager, verified, report):
    manager.initialize(verified)
    manager.samples = []
    selected = manager.load()['active']

    def protected():
        return {'home': vm.sha256_file(manager.home), 'active': vm.sha256_file(manager.disk(selected))}

    original = protected()
    trials = {}
    for case in ('cold', 'cut', 'retry'):
        print(f'NEKO_CACHE_TRIAL {case}', flush=True)
        manager.case = case
        before = manager.cache_operation()
        try:
            manager.prepare(fault='cache-' + case, use_cache=case != 'cold')
        except Cut as error:
            require(str(error) == case and case != 'retry', 'Unexpected termination')
        state = manager.load()
        expected = 'ready' if case == 'retry' else 'failed'
        require(state['active'] == selected and state['pending']['phase'] == expected, 'Unexpected cache trial state')
        after = manager.cache_operation()
        require(after['blocked_by_candidate'] and not after['can_clean'] and after['confirmation'] is None
                and not after['estimated_reclaim_bytes'], 'Cache cleanup allowed while staging')
        command(manager, 'clean-cache', error='Preserving downloads')
        candidate = manager.disk(state['pending']['id'])
        trials[case] = {**manager.trial, 'cache_before_bytes': before['allocated_bytes'],
                        'cache_after_bytes': after['allocated_bytes'], 'candidate_bytes': candidate.stat().st_blocks * 512}
        command(manager, 'discard')
        require(protected() == original, 'Cache trial modified a protected disk')
        update.atomic_json(report, {'result': 'running', 'trials': trials})
    saved = compare(**trials)
    preview = json.loads(command(manager, 'cache-plan'))
    require(preview['can_clean'] and preview['allocated_bytes'] > 0, 'No cache to clean')
    require(preview['owner_uid'] == os.getuid() and preview['estimated_reclaim_bytes'] == preview['allocated_bytes'],
            'Unexpected download image owner or allocation')
    command(manager, 'clean-cache', error='--confirm-cache')
    wrong = ('1' if preview['confirmation'][0] == '0' else '0') + preview['confirmation'][1:]
    command(manager, 'clean-cache', '--confirm-cache', wrong, error='confirmation differs')
    require(json.loads(command(manager, 'cache-plan')) == preview, 'Cleanup without approval changed the cache')
    require(protected() == original, 'Unapproved cleanup changed a protected disk')
    cleaned = json.loads(command(manager, 'clean-cache', '--confirm-cache', preview['confirmation']))
    require(cleaned['owner_uid'] == preview['owner_uid'] and cleaned['removed'] == preview['file']
            and cleaned['allocated_bytes'] == preview['allocated_bytes']
            and manager.downloads.find() is None and protected() == original, 'Cleanup did not match preview')
    return {'trials': trials, 'bytes_saved_on_retry': saved, 'unchanged_sha256': original,
            'guest_storage': manager.samples,
            'cache_preview': preview, 'cleaned': cleaned, 'retry_bios_uefi': True,
            'refused_missing_and_wrong_confirmation': True}


def test_cache(root, timeout):
    paths = (*INPUTS, 'tools/arch_cache_test.py')
    report = root / 'build/logs/arch-cache-summary.json'
    update.atomic_json(report, {'result': 'running'})
    inputs = {path: vm.sha256_file(root / path) for path in paths}
    verified = vm.verify_images(root)
    with tempfile.TemporaryDirectory(prefix='k-', dir=root / 'build') as name:
        work = Path(name)
        for path in paths:
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / path, work / path)
        manager = Measurement(work, timeout=timeout)
        try:
            findings = rehearse(manager, verified, report)
        except Exception:
            for path in manager.logs.glob('arch-update-*.log'):
                with vm.open_guarded_log(report.parent / ('cache-' + path.name)) as output:
                    output.write(vm.read_regular(path))
            raise
        require(inputs == {path: vm.sha256_file(work / path) for path in paths}
                == {path: vm.sha256_file(root / path) for path in paths}, 'Download test inputs changed')
        update.atomic_json(report, {'result': 'passed', 'inputs_sha256': inputs, **findings})
    print('NEKO_DOWNLOAD_CACHE_PASSED', flush=True)
