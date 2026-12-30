"""Replay the complete OVMF sequence. Unknown, incomplete or reordered trials fail closed."""
import re
import uuid

import arch_graphics_test as ui
import arch_live_report as disks
import arch_vm as vm
from arch_report import require, same, verify_blob

SOURCES = ('tools/arch_ovmf.py', 'tools/arch_ovmf_keys.py', 'tools/arch_ovmf_media.py',
           'tools/arch_ovmf_report.py', 'tools/arch_ventoy_stage.py', 'tools/arch_report.py',
           'tools/arch_graphics_test.py', 'tools/arch_live_report.py', *disks.INPUTS)
# Case, signed boot file, Live data partition, state after shutdown, evidence required.
TRIALS = (
    ('untrusted', 'new', 'candidate', 'initial', 'firmware-denied'),
    ('authorize', 'old', 'previous', 'overlap', 'xfce'),
    ('wrong-root', 'new', 'previous', 'overlap', 'root-denied'),
    ('trial', 'new', 'candidate', 'overlap', 'xfce'),
    ('fallback', 'rescue', 'previous', 'overlap', 'xfce'),
    ('revoke', 'new', 'candidate', 'revoked', 'xfce'),
    ('revoked', 'old', 'previous', 'revoked', 'firmware-denied'),
    ('restore', 'rescue', 'previous', 'revoked', 'xfce'),
    ('return', 'new', 'candidate', 'revoked', 'xfce'),
)
ACTIONS = {'authorize': 'db', 'revoke': 'dbx'}
DENIAL = re.compile(r'BdsDxe: failed to load Boot[0-9A-Fa-f]{4} "UEFI QEMU QEMU USB HARDDRIVE [^"]+" '
                    r'from PciRoot\([^\n]+/USB\([^)]+\): Access Denied -- rejected probably by Secure Boot')


def check_builds(files):
    require(set(files) == {'previous', 'candidate'}, 'Need two distinct Live builds')
    for item in files.values():
        require(set(item) == {'commit', 'sha256', 'size', 'stamp', 'root_sha512', 'parts', 'kernel'}
                and re.fullmatch('[a-f0-9]{40}(?:[a-f0-9]{24})?', item['commit'])
                and vm.valid_digest(item['sha256']) and vm.valid_digest(item['stamp'])
                and type(item['size']) is int and 0 < item['size'] <= 3 * 1024**3 and not item['size'] % 2048
                and re.fullmatch('[0-9a-f]{128}', item['root_sha512'])
                and re.fullmatch(r'\d+\.\d+(?:\.\d+)?-arch\d+-\d+', item['kernel']), 'Invalid ISO identity')
        ui.digests(item['parts'], ('linux', 'initramfs', 'stub', 'guard.cpio', 'unsigned.efi'))
    for key in ('commit', 'sha256', 'stamp', 'root_sha512'):
        require(files['previous'][key] != files['candidate'][key], 'Repeated build field ' + key)
    for key in ('guard.cpio', 'unsigned.efi'):
        require(files['previous']['parts'][key] != files['candidate']['parts'][key], 'Missing signed root policy')


def check_states(data):
    certs, signed = data['certificates'], data['signed']
    ui.digests(certs, ('pk', 'kek', 'old', 'new', 'rescue'))
    ui.digests(signed, ('old', 'new', 'rescue'))
    require(len(set(certs.values())) == 5 and len(set(signed.values())) == 3, 'Expected independent signing roles')
    require(set(data['updates']) == {'db', 'dbx'}, 'Missing authenticated updates')
    for db, key in (('db', 'new'), ('dbx', 'old')):
        ui.digests(data['updates'][db], ('entry', 'auth'))
        require(data['updates'][db]['entry'] == certs[key], 'Wrong signature database update')
    require(data['updates']['db']['auth'] != data['updates']['dbx']['auth'], 'Repeated authentication')
    states = data['states']
    require(set(states) == {'initial', 'overlap', 'revoked'}, 'Unexpected key transition')
    first, both, final = (states[k] for k in ('initial', 'overlap', 'revoked'))
    for values in states.values():
        ui.digests(values, ('PK', 'KEK', 'db', 'dbx'))
        require(values['PK'] == certs['pk'] and values['KEK'] == certs['kek'], 'Changed PK or KEK')
    require(first['db'] != both['db'] and first['dbx'] == both['dbx'] and both['db'] == final['db']
            and both['dbx'] != final['dbx'], 'Enrollment and revocation must be separate')
    return states


def valid_uuid(value):
    return str(uuid.UUID(value)) == value and uuid.UUID(value).int != 0


def validate(data):
    require(set(data) == {'schema', 'result', 'sources', 'platform', 'files', 'firmware', 'certificates',
                          'signed', 'updates', 'states', 'initial_nvram', 'boots', 'fixtures'}
            and same(data['schema'], 1) and data['result'] == 'passed', 'Incomplete OVMF trial')
    profile = data['platform']
    require(same(profile, dict(machine='q35', arch='x86_64', smm=True, network='none', physical=False,
                               firmware='OVMF', usb='readonly', production=False, key_storage='temporary-tmpfs',
                               qemu=profile['qemu'], accelerator=profile['accelerator']))
            and profile['accelerator'] in ('kvm', 'tcg') and re.fullmatch(r'\d+\.\d+\.\d+', profile['qemu']),
            'Unexpected Secure Boot environment')
    ui.digests(data['sources'], SOURCES)
    ui.digests(data['firmware'], ('code', 'template'))
    check_builds(data['files'])
    states = check_states(data)
    labels, hashes = disks.fixtures(data['fixtures'])
    require(len(data['boots']) == len(TRIALS), 'Incomplete boot sequence')
    before, last = 'initial', data['initial_nvram']
    require(vm.valid_digest(last), 'Missing initial NVRAM digest')
    boot_ids, drives = set(), {}
    for trial, event in zip(TRIALS, data['boots'], strict=True):
        case, key, build, after, outcome = trial
        file = data['files'][build]
        require(set(event) == {'case', 'uki', 'iso', 'before', 'after', 'nvram_in', 'nvram_out', 'outcome',
                               'evidence', 'disks', 'stalls'} and event['case'] == case and event['outcome'] == outcome
                and event['uki'] == data['signed'][key] and event['iso'] == file['sha256']
                and event['before'] == states[before] and event['after'] == states[after]
                and event['nvram_in'] == last and vm.valid_digest(event['nvram_out'])
                and event['disks'] == hashes, 'Wrong boot media, NVRAM or disk state: ' + case)
        require(isinstance(event['stalls'], list) and len(event['stalls']) <= 2, 'Unbounded USB retries')
        for stall in event['stalls']:
            require(set(stall) == {'read', 'elapsed_ms', 'databases', 'disks'}
                    and type(stall['read']) is int and 0 <= stall['read'] < 1024**2
                    and type(stall['elapsed_ms']) is int and stall['elapsed_ms'] >= 40000
                    and stall['databases'] == states[before] and stall['disks'] == hashes,
                    'Unverified USB retry')
        if before != after:
            require(event['nvram_out'] != last, 'Firmware update was not persisted')
        e = event['evidence']
        if outcome == 'firmware-denied':
            require(set(e) == {'reason', 'screen', 'kernel'} and e['kernel'] is False
                    and DENIAL.fullmatch(e['reason']) and vm.valid_digest(e['screen']),
                    'Expected an explicit OVMF rejection: ' + case)
        elif outcome == 'root-denied':
            require(same(e, dict(root='NEKO_QA_REJECTED_ROOT', desktop=False, poweroff=True)),
                    'Mismatched root was not rejected')
        else:
            require(set(e) == {'runtime', 'graphics', 'desktop', 'poweroff', 'screen', 'root', 'internal'}
                    and e['desktop'] is True and e['poweroff'] is True and vm.valid_digest(e['screen'])
                    and e['root'] == file['root_sha512'], 'Missing signed root, Xfce or shutdown')
            runtime = e['runtime']
            require(same(runtime, dict(before=states[before], after=states[after], kernel=file['kernel'],
                                       stub=runtime['stub'], secure_boot=True, setup_mode=False, readonly_usb=True,
                                       bootfile=runtime['bootfile'], boot_id=runtime['boot_id']))
                    and re.fullmatch(r'systemd-stub [A-Za-z0-9.+~_-]+', runtime['stub'])
                    and valid_uuid(runtime['bootfile']) and valid_uuid(runtime['boot_id'])
                    and runtime['boot_id'] not in boot_ids, 'Invalid guest firmware or repeated session')
            boot_ids.add(runtime['boot_id'])
            require(drives.setdefault(build, runtime['bootfile']) == runtime['bootfile'], 'Different EFI partition')
            require(e['graphics'] == {'pci': '1af4:1050', 'driver': 'virtio_gpu', 'gl': 'software'},
                    'Unexpected graphics')
            disks.check_mode(e['internal'], labels, hashes)
        before, last = after, event['nvram_out']
    require(len(set(drives.values())) == 2, 'Expected two separate Live partitions')
    return dict(result='passed', boots=len(TRIALS), desktop=len(boot_ids), firmware_denials=2, root_denials=1,
                disks_checked=len(hashes) * len(TRIALS), guest_denials=len(hashes) * len(boot_ids) * 2,
                usb_retries=sum(len(e['stalls']) for e in data['boots']),
                recovered=True, production=False, physical=False)


def check_sources(data, commit):
    for name in SOURCES:
        verify_blob(commit, name, data['sources'][name])
