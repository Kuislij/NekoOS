#!/usr/bin/env python3
"""Rehearse two upgrades, including a kernel change, on private generations."""
import hashlib
import json
from pathlib import Path
import shlex
import shutil
import tempfile
from unittest.mock import patch

import arch_update as update
from arch_disk_test import INPUTS, command
from arch_release_qa import signed_fixture

vm = update.vm
NEXT = 'arch/releases/qa-kernel.json'
CURRENT = 'arch/releases/testing.json'
FIRST = '/home/neko/Documents/before-chain.txt'
SECOND = '/home/neko/Documents/after-kernel.txt'
KERNEL = r'''
test "$(findmnt -rn -o SOURCE /)" = /dev/vda3
test "$(cat "/usr/lib/modules/$(uname -r)/pkgbase")" = linux
test -s "/usr/lib/modules/$(uname -r)/modules.dep"
test -s "/usr/lib/modules/$(uname -r)/modules.alias"
grep -Fxq 'SigLevel = Required TrustedOnly DatabaseOptional' /etc/pacman.conf
grep -Fxq 'LocalFileSigLevel = Required' /etc/pacman.conf
'''


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def check_file(path):
    digest = hashlib.sha256(update.NOTE.encode()).hexdigest()
    return f'test -O {path}; test "$(sha256sum {path} | cut -d" " -f1)" = {digest}\n'


def write_file(path):
    return f'printf %s {shlex.quote(update.NOTE)} > {path}\n' + check_file(path)


def selected_boot(manager, expected, tag, release, checks, uefi=False):
    with manager.guarded_boot(tag=tag, uefi=uefi, timeout=360) as guest:
        state = manager.load(check_disks=False)
        require(state['active'] == expected and not state['trial'] and not state['last_recovery'],
                f'{tag}: wrong generation or unexpected recovery')
        pins = ''.join(f'echo "{digest}  /var/lib/pacman/sync/{name}.db" | sha256sum -c -\n'
                       for name, digest in release['databases'].items())
        guest.check(update.HOME_CHECK + KERNEL + pins + checks, 'NEKO_CHAIN_GUEST_OK')
        vm.check_network(guest, strict=True)
        facts = manager.facts(guest)
        require(facts == state['generations'][expected]['facts'], f'{tag}: packages or kernel changed')
        guest.poweroff()
    return facts


def trial_failures(manager, first_id, oldest):
    def hashes():
        return {name: vm.sha256_file(path) for name, path in (
            ('fallback', manager.disk(oldest)), ('active', manager.disk(first_id)), ('home', manager.home))}

    before = hashes()
    for fault in ('space', 'offline', 'interrupt'):
        print(f'NEKO_CHAIN_RETAINING_FALLBACK: {fault}', flush=True)
        try:
            if fault == 'space':
                with patch.object(shutil, 'disk_usage', return_value=shutil._ntuple_diskusage(100, 99, 1)):
                    manager.prepare()
            else:
                manager.prepare(fault=fault)
        except RuntimeError as error:
            state = manager.load()
            if fault == 'space':
                require('free space' in str(error) and state['pending'] is None, 'Wrong space failure point')
            else:
                require(state['pending']['phase'] == 'failed', 'Failed staging not recorded')
                if fault == 'offline':
                    log = (manager.logs / 'arch-update-prepare-offline.log').read_text(errors='replace')
                    require('NEKO_UPDATE_ERROR: No network route;' in log, 'Wrong network failure point')
                else:
                    require('QA interrupted a real ALPM transaction' in str(error), 'Missed real package interruption')
                command(manager, 'activate', '--replace-previous', error='completely tested')
                command(manager, 'discard')
        else:
            raise RuntimeError(f'{fault} unexpectedly succeeded')
        state = manager.load()
        require(state['active'] == first_id and state['previous'] == oldest and not state['pending']
                and hashes() == before, f'{fault} changed a protected disk')
    return before


def run_chain(manager, verified, next_release):
    manager.initialize(verified)
    original = manager.load()
    oldest = original['active']
    first_release, first_approval = manager.approved_release()
    catalog = update.catalog
    old_signature = catalog.read(manager.root / catalog.APPROVAL)
    manager.health(oldest, manager.home, 'chain-start', extra=write_file(FIRST))
    manager.prepare()
    first = manager.load()['pending']['id']
    command(manager, 'activate')
    first_facts = selected_boot(manager, first, 'chain-first', first_release, check_file(FIRST))
    plan = json.loads(command(manager, 'plan'))
    require(plan['prepare_blockers'] == ['already_active'], 'Wrong plan for an installed snapshot')
    command(manager, 'prepare', error='already active')
    require(manager.load()['previous'] == oldest, 'Same snapshot lost the fallback')
    print('NEKO_CHAIN_FIRST_CONFIRMED', flush=True)
    # Only the test checkout receives the next snapshot. No user catalog is edited.
    policy, signature = signed_fixture(next_release, first_approval['sequence'] + 1, 'qa-kernel')
    policy['keys'].update(catalog.read(manager.root / catalog.POLICY)['keys'])
    update.atomic_json(manager.root / catalog.POLICY, policy)
    update.atomic_json(manager.root / CURRENT, next_release)
    update.atomic_json(manager.root / catalog.APPROVAL, signature)
    plan = json.loads(command(manager, 'plan'))
    require(plan['can_prepare'] and plan['previous'] == oldest, 'Cannot stage while retaining the fallback')
    protected = trial_failures(manager, first, oldest)
    manager.prepare()
    staged = manager.load()
    second = staged['pending']['id']
    require(len(staged['generations']) == 3 and staged['previous'] == oldest
            and vm.sha256_file(manager.disk(oldest)) == protected['fallback']
            and vm.sha256_file(manager.home) == protected['home'], 'Second prepare modified stored data')
    command(manager, 'activate', error='--replace-previous')
    require(manager.disk(oldest).exists(), 'Implicit activation removed the recovery system')
    command(manager, 'activate', '--replace-previous')
    state = manager.load()
    require(not manager.disk(oldest).exists() and state['previous'] == first and state['active'] == second
            and len(state['generations']) == 2, 'Replacement kept the wrong recovery disk')
    second_facts = selected_boot(manager, second, 'chain-kernel-bios', next_release,
                                 check_file(FIRST) + write_file(SECOND))
    require(first_facts['KERNEL'] != second_facts['KERNEL'] and first_facts['PACKAGES'] != second_facts['PACKAGES'],
            'Second release did not change the running kernel and packages')
    checks = check_file(FIRST) + check_file(SECOND)
    require(selected_boot(manager, second, 'chain-kernel-uefi', next_release, checks, uefi=True) == second_facts,
            'A confirmed UEFI boot changed the kernel or packages')
    # Keep both keys trusted. Replaying a valid old signature must not rewind the
    # host checkpoint. The stale catalog must not prevent offline local recovery.
    checkpoint = manager.directory / catalog.CHECKPOINT
    accepted = catalog.read(checkpoint)
    require(accepted['sequence'] == first_approval['sequence'] + 1, 'New catalog was not accepted')
    update.atomic_json(manager.root / CURRENT, first_release)
    update.atomic_json(manager.root / catalog.APPROVAL, old_signature)
    rollback = update.check_rollback(manager, manager.load(), checks)
    command(manager, 'prepare', error='replay of an older testing catalog')
    require(accepted == catalog.read(checkpoint) and manager.load()['pending'] is None,
            'Local rollback rewound approval history or replay created a candidate')
    return {'releases': [first_release, next_release], 'imported': original['generations'][oldest]['facts'],
            'new_key_accepted': True, 'older_catalog_refused_after_offline_rollback': True,
            'accepted_sequence': accepted['sequence'],
            'first': first_facts, 'second': second_facts, 'rollback': rollback,
            'same_release_preserved_fallback': True, 'space_offline_interrupt_preserved_sha256': protected,
            'max_system_disks': 3, 'replacement_explicit': True, 'kernel_bios_uefi': True,
            'modules_storage_network_desktop': True, 'home_files': [FIRST, SECOND]}


def test_chain(root, timeout):
    report = root / 'build/logs/arch-chain-summary.json'
    update.atomic_json(report, {'result': 'running'})
    paths = (*INPUTS, NEXT, 'tools/arch_chain_test.py', 'tools/arch_release_qa.py')
    inputs = {path: vm.sha256_file(root / path) for path in paths}
    verified = vm.verify_images(root)
    next_release = update.release_record(vm.read_json(root / NEXT))
    with tempfile.TemporaryDirectory(prefix='c-', dir=root / 'build') as name:
        work = Path(name)
        for path in paths:
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / path, work / path)
        manager = update.Manager(work, timeout=timeout)
        try:
            result = run_chain(manager, verified, next_release)
        except Exception:
            for path in manager.logs.glob('arch-update-*.log'):
                with vm.open_guarded_log(report.parent / ('chain-' + path.name)) as output:
                    output.write(vm.read_regular(path))
            raise
    require(inputs == {path: vm.sha256_file(root / path) for path in paths}, 'Chain test inputs changed')
    update.atomic_json(report, {'result': 'passed', 'inputs_sha256': inputs, **result})
    print('NEKO_UPDATE_CHAIN_PASSED', flush=True)
