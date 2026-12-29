#!/usr/bin/env python3
"""Rehearse transport and trust faults with real pacman in staging-only VMs."""
from pathlib import Path
import re
import shutil
import tempfile

import arch_update as update
from arch_disk_test import INPUTS, command

vm = update.vm
FIXTURE = 'tests/fixtures/arch-package-faults.sh'
ALL = ['primary', 'secondary', 'packages']
CASES = {
    'valid': (None, ALL),
    'bad-primary': ('download-checksum', ['primary']),
    'bad-secondary': ('download-checksum', ['primary', 'secondary']),
    'bad-packages': ('download-checksum', ALL),
    'wrong-signature': ('signature_invalid', ALL),
    'missing-signature': ('signature_missing', ALL + ALL),
    'cache': ('cache-checksum', []),
    'network': ('network', ALL),
    'not-found': ('not_found', ALL),
    'space': ('space', []),
}


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


class FixtureManager(update.Manager):
    def run_transaction(self, guest, command, interrupt=False, progress=None):
        require(command[:3] == ['sudo', '-n', '/usr/local/bin/neko-update'], 'Unexpected command')
        self.upload_script(guest, vm.read_regular(self.root / FIXTURE), '/run/neko-package-qa')
        super().run_transaction(guest, command[:2] + ['/run/neko-package-qa', self.case] + command[2:],
                                interrupt=interrupt, progress=progress)


def evaluate(manager, name, reason, routes):
    manager.case = name
    print(f'NEKO_TEST_PACKAGE {name}', flush=True)
    fault = 'package-' + name
    log = manager.logs / f'arch-update-prepare-{fault}.log'
    try:
        manager.prepare(fault=fault, use_cache=False)
    except RuntimeError as error:
        if not reason or not log.exists():
            raise
        if f'NEKO_PACKAGE_ERROR code={reason} ' not in vm.terminal_text(log.read_text(errors='replace')):
            raise RuntimeError(f'{name}: wrong failure, expected {reason}: {error}') from error
    else:
        require(reason is None, f'{name}: bad package was accepted')
    serial = vm.terminal_text(log.read_text(errors='replace'))
    versions = dict(re.findall(r'^NEKO_QA_(BEFORE|AFTER)=(tzdata \S+)$', serial, re.M))
    require(set(versions) == {'BEFORE', 'AFTER'}, f'{name}: missing pacman versions')
    seen = re.findall(r'^NEKO_FIXTURE_ROUTE=(\w+)$', serial, re.M)
    require(seen == routes, f'{name}: unexpected routes {seen}')
    state = manager.load()
    if reason:
        require(state['pending']['phase'] == 'failed' and versions['BEFORE'] == versions['AFTER']
                and 'NEKO_UPDATE_DOWNLOAD_READY' not in serial and 'NEKO_UPDATE_PREPARED' not in serial,
                f'{name}: failed after package changes')
        command(manager, 'activate', error='completely tested')
        approval = {'rejected': reason, 'activation_refused': True}
    else:
        match = re.search(r'NEKO_PACKAGE_VERIFIED package=tzdata source=download sha256=([0-9a-f]{64}) signature=ok', serial)
        require(state['pending']['phase'] == 'ready' and versions['BEFORE'] != versions['AFTER'] and match
                and 'NEKO_UPDATE_PREPARED' in serial, 'Good package did not complete signed installation')
        approval = {'verified_sha256': match[1], 'pacman_key_verified': True, 'libalpm_trusted_install': True,
                    'candidate_bios_uefi': True}
    command(manager, 'discard')
    return {'routes': seen, 'before': versions['BEFORE'], 'after': versions['AFTER'], **approval}


def test_packages(root, timeout):
    paths = (*INPUTS, FIXTURE, 'tools/arch_package_test.py')
    inputs = {path: vm.sha256_file(root / path) for path in paths}
    report = root / 'build/logs/arch-package-test-summary.json'
    update.atomic_json(report, {'result': 'running'})
    verified = vm.verify_images(root)
    with tempfile.TemporaryDirectory(prefix='p-', dir=root / 'build') as name:
        work = Path(name)
        for path in paths:
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / path, work / path)
        manager = FixtureManager(work, timeout=timeout)
        try:
            manager.initialize(verified)
            active = manager.load()['active']

            def digests():
                return {'active': vm.sha256_file(manager.disk(active)), 'home': vm.sha256_file(manager.home)}

            before = digests()
            results = {}
            for case, (reason, routes) in CASES.items():
                results[case] = evaluate(manager, case, reason, routes)
                state = manager.load()
                require(state['active'] == active and state['pending'] is None and digests() == before,
                        f'{case}: active generation or HOME changed')
                print(f'NEKO_TEST_PACKAGE_OK {case}', flush=True)
                update.atomic_json(report, {'result': 'running', 'cases': results})
        except Exception:
            for path in manager.logs.glob('arch-update-*.log'):
                with vm.open_guarded_log(report.parent / ('package-' + path.name)) as output:
                    output.write(vm.read_regular(path))
            raise
        require(inputs == {path: vm.sha256_file(work / path) for path in paths}
                == {path: vm.sha256_file(root / path) for path in paths}, 'Package test inputs changed')
        update.atomic_json(report, {'result': 'passed', 'inputs_sha256': inputs, 'cases': results,
                                    'unchanged_sha256_each_trial': before, 'release': manager.release()})
    print('NEKO_PACKAGE_TEST_PASSED', flush=True)
