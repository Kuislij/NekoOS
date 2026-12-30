"""The offline reader must not equate timeouts with Secure Boot enforcement."""
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT / 'tools'))
import arch_ovmf as runner
import arch_ovmf_keys as keys
import arch_ovmf_media as media
import arch_ovmf_report as report
from test_arch_live_report import example

DENIED = ('BdsDxe: failed to load Boot0002 "UEFI QEMU QEMU USB HARDDRIVE 1-0000:00:02.0-3" '
          'from PciRoot(0x0)/Pci(0x2,0x0)/USB(0x2,0x0): Access Denied -- rejected probably by Secure Boot')


def example_ovmf():
    original = example()['internal_gpt']
    fixtures = original['fixtures']
    disks = original['modes']['uefi-usb']
    files = {build: dict(commit=n * 40, sha256=n * 64, stamp=n * 64, size=2048, root_sha512=n * 128,
                         kernel='7.2.7-arch1-1',
                         parts=dict.fromkeys(('linux', 'initramfs', 'stub', 'guard.cpio', 'unsigned.efi'), n * 64))
             for n, build in [('1', 'previous'), ('2', 'candidate')]}
    certificates = {k: k.encode() for k in ('pk', 'kek', 'old', 'new', 'rescue')}
    signed = {k: media.sha(k.encode() + b'uki') for k in ('old', 'new', 'rescue')}
    updates = {db: media.Update(db, db.encode(), certificates[key]).metadata()
               for db, key in [('db', 'new'), ('dbx', 'old')]}
    original = dict(PK=b'pk', KEK=b'kek', db=b'oldrescue', dbx=bytes(44) + hashlib.sha256(b'').digest())
    states = keys.plans(original, certificates)
    nvram = '0' * 64
    last = 'initial'
    boots = []
    for i, (case, signer, build, phase, outcome) in enumerate(report.TRIALS, 1):
        previous, current = states[last], states[phase]
        file = files[build]
        if outcome == 'firmware-denied':
            evidence = dict(kernel=False, reason=DENIED, screen='f' * 64)
        elif outcome == 'root-denied':
            evidence = dict(root='NEKO_QA_REJECTED_ROOT', desktop=False, poweroff=True)
        else:
            runtime = dict(stub='systemd-stub 262-1-arch', before=previous, after=current,
                           kernel=file['kernel'], boot_id=str(uuid.UUID(int=i)),
                           bootfile=str(uuid.UUID(int=101 if build == 'previous' else 102)),
                           secure_boot=True, setup_mode=False, readonly_usb=True)
            evidence = dict(runtime=runtime, desktop=True, poweroff=True, root=file['root_sha512'],
                            graphics=dict(pci='1af4:1050', driver='virtio_gpu', gl='software'),
                            internal=deepcopy(disks), screen=str(i) * 64)
        next_nvram = str(i) * 64
        boots.append(dict(case=case, outcome=outcome, before=previous.copy(), after=current.copy(), stalls=[],
                          nvram_in=nvram, nvram_out=next_nvram, evidence=evidence, uki=signed[signer],
                          iso=file['sha256'], disks=disks['after_sha256'].copy()))
        last, nvram = phase, next_nvram
    profile = dict(machine='q35', arch='x86_64', smm=True, network='none', physical=False,
                   firmware='OVMF', usb='readonly', production=False, key_storage='temporary-tmpfs',
                   qemu='10.2.1', accelerator='kvm')
    return dict(schema=1, result='passed', platform=profile, sources=dict.fromkeys(report.SOURCES, 'a' * 64),
                firmware=dict(code='a' * 64, template='b' * 64), files=files, certificates=keys.digests(certificates),
                signed=signed, updates=updates, states=states, fixtures=fixtures, initial_nvram='0' * 64, boots=boots)


class OvmfEvidence(unittest.TestCase):
    def test_published_rollover_matches_both_ventoy_images_and_screens(self):
        root = ROOT / 'docs/validation'
        data = json.loads((root / 'ovmf-2026-12-30.json').read_bytes())
        other = json.loads((root / 'ventoy-2026-12-30.json').read_bytes())
        self.assertEqual(report.validate(data)['desktop'], 6)
        for build, label in (('previous', 'testing'), ('candidate', 'replacement')):
            actual = data['files'][build]
            self.assertEqual({name: actual[name] for name in ('commit', 'sha256', 'size', 'stamp')},
                             other['files'][label])
        photos = {event['case']: event['evidence'].get('screen') for event in data['boots']}
        for case in ('untrusted', 'revoked', 'restore', 'return'):
            name = 'denied' if case in ('untrusted', 'revoked') else case
            image = (root / f'ovmf-{name}-2026-12-30.png').read_bytes()
            self.assertEqual(hashlib.sha256(image).hexdigest(), photos[case])

    def test_rollover_with_a_separate_rescue_certificate(self):
        verified = report.validate(example_ovmf())
        self.assertEqual((verified['boots'], verified['desktop'], verified['firmware_denials'],
                          verified['root_denials'], verified['disks_checked'], verified['guest_denials']),
                         (9, 6, 2, 1, 27, 36))
        self.assertIs(verified['production'], False)
        self.assertIs(verified['physical'], False)

    def test_missing_usb_and_timeout_are_not_secure_boot_rejections(self):
        for text in ('', 'Access Denied', 'Security Violation', 'Kernel missing',
                     DENIED.replace('Access Denied -- rejected probably by Secure Boot', 'Not Found')):
            self.assertIsNone(runner.denied(text))
        self.assertEqual(runner.denied('Waiting for UEFI\n' + DENIED + '\n'), DENIED)
        for marker in ('NEKO_QA_MEASURING_ROOT', 'Kernel panic', 'NEKO_ARCH_READY', 'BdsDxe: starting Boot0002'):
            with self.assertRaises(ValueError):
                runner.denied(DENIED + '\n' + marker)

    def test_failed_checks_cannot_be_retried_as_usb_timeouts(self):
        self.assertTrue(runner.transport_stalled(41, 4096, 'Not Found'))
        for elapsed, count, text in ((38, 0, ''), (41, 1048576, ''), (45, -1, ''),
                                     (41, 4096, DENIED), (42, 0, 'NEKO_QA_REJECTED_ROOT'),
                                     (90, 0, 'Security Violation'), (60, 0, 'BdsDxe: starting Boot0002')):
            self.assertFalse(runner.transport_stalled(elapsed, count, text))
        data = example_ovmf()
        first = data['boots'][0]
        stall = dict(read=4096, elapsed_ms=40100, databases=first['before'], disks=first['disks'])
        first['stalls'].append(stall)
        self.assertEqual(report.validate(data)['usb_retries'], 1)
        for change in (dict(read=1048576), dict(elapsed_ms=39999), dict(databases={}), dict(disks={})):
            first['stalls'] = [dict(stall, **change)]
            with self.assertRaises(ValueError):
                report.validate(data)
        first['stalls'] = [stall] * 3
        with self.assertRaises(ValueError):
            report.validate(data)

    def test_runtime_requires_the_same_uefi_and_distinct_sessions(self):
        for change in (
                lambda d: d.update(schema=True), lambda d: d['platform'].update(smm=False),
                lambda d: d['platform'].update(physical=True), lambda d: d['platform'].update(production=True),
                lambda d: d['platform'].update(network='user'), lambda d: d['platform'].update(usb='rw'),
                lambda d: d['files']['previous'].update(root_sha512='2' * 128),
                lambda d: d['files']['previous']['parts'].update({'guard.cpio': '2' * 64}),
                lambda d: d['certificates'].update(rescue=d['certificates']['old']),
                lambda d: d['signed'].update(rescue=d['signed']['new']),
                lambda d: d['updates']['dbx'].update(entry=d['certificates']['new']),
                lambda d: d['states']['overlap'].update(dbx='0' * 64),
                lambda d: d['states']['revoked'].update(dbx=d['states']['initial']['dbx']),
                lambda d: d['states']['revoked'].update(KEK='1' * 64),
                lambda d: d['boots'].pop(), lambda d: d['boots'].reverse(),
                lambda d: d['boots'][0]['evidence'].update(kernel=0),
                lambda d: d['boots'][1].update(nvram_in='a' * 64),
                lambda d: d['boots'][2]['evidence'].update(root='missing device'),
                lambda d: d['boots'][2]['evidence'].update(desktop=True),
                lambda d: d['boots'][3]['evidence']['runtime'].update(secure_boot=1),
                lambda d: d['boots'][3]['evidence']['runtime'].update(setup_mode=True),
                lambda d: d['boots'][4]['evidence']['runtime'].update(readonly_usb=False),
                lambda d: d['boots'][4]['evidence']['runtime'].update(boot_id=str(uuid.UUID(int=2))),
                lambda d: d['boots'][5].update(uki=d['signed']['old']),
                lambda d: d['boots'][5]['evidence']['internal']['qmp']['sata'].update(wr_operations=1),
                lambda d: d['boots'][6]['evidence'].update(reason='Not Found'),
                lambda d: d['boots'][6]['disks'].update(nvme='a' * 64),
                lambda d: d['boots'][7].update(iso=d['files']['candidate']['sha256']),
                lambda d: d['boots'][7]['evidence'].update(poweroff=False),
                lambda d: d['boots'][8]['evidence'].update(root='1' * 128),
                lambda d: d['boots'][8]['evidence']['graphics'].update(gl='hardware'),
                lambda d: d['sources'].pop('tools/arch_ovmf_keys.py')):
            data = example_ovmf()
            change(data)
            with self.subTest(change=change), self.assertRaises((ValueError, KeyError)):
                report.validate(data)

    def test_only_the_expected_credential_list_can_change(self):
        states = example_ovmf()['states']
        compile(keys.GUEST, '<observer>', 'exec')
        with patch.object(keys.ui, 'line') as send:
            for variable in ('PK', 'KEK', 'dbx', ''):
                with self.assertRaises(ValueError):
                    keys.observe(None, '1' * 32, '7.2.7-arch1-1', states['initial'], states['overlap'],
                                 media.Update(variable, b'signed', b'entry'))
            with self.assertRaises(ValueError):
                keys.observe(None, '1' * 32, '7.2.7-arch1-1', states['initial'], states['revoked'], None)
            send.assert_not_called()


class OvmfMedia(unittest.TestCase):
    def test_nonstandard_early_firmware_padding_and_reject_unreviewed_hooks(self):
        def entry(name, value):
            fields = [0] * 13
            fields[6], fields[11] = len(value), len(name) + 1
            header = b'070701' + ''.join(f'{v:08x}' for v in fields).encode() + name + b'\0'
            return header + bytes(-len(header) % 4) + value + bytes(-len(value) % 4)
        head = entry(b'firmware', b'TRAILER!!!\0') + entry(b'TRAILER!!!', b'') + bytes(5036)
        self.assertEqual(media.compressed_offset(io.BytesIO(head + b'\x28\xb5\x2f\xfd')), len(head))
        for bad in (b'', head, head + b'no-zstd', head.replace(b'070701', b'070700')):
            with self.assertRaises(ValueError):
                media.compressed_offset(io.BytesIO(bad))
        with self.assertRaises(ValueError):
            media.protected_hook(media.BEFORE_ROOT, 'a' * 128)
        with patch.object(media, 'ARCHISO', media.sha(media.BEFORE_ROOT)):
            hook = media.protected_hook(media.BEFORE_ROOT, 'a' * 128)
            self.assertLess(hook.index(b'NEKO_QA_REJECTED_ROOT'), hook.index(media.BEFORE_ROOT))
            self.assertIn(b'a' * 128, hook)
            with self.assertRaises(ValueError):
                media.protected_hook(media.BEFORE_ROOT, 'any')

    @unittest.skipUnless(sys.platform == 'linux', 'Only Linux stages OVMF')
    def test_no_existing_usb_link_or_template_is_a_write_target(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(media, 'run') as invoke:
            folder = Path(temp)
            marker = folder / 'qa-usb.raw'
            marker.write_bytes(b'keep me')
            with self.assertRaises(FileExistsError):
                media.Medium(folder, type('File', (), {'size': 2048}))
            marker.rename(folder / 'real')
            marker.symlink_to(folder / 'real')
            with self.assertRaises(FileExistsError):
                media.Medium(folder, type('File', (), {'size': 2048}))
            self.assertEqual(marker.read_bytes(), b'keep me')
            with self.assertRaises(ValueError):
                keys.variables(folder / 'template.fd')
            (folder / 'vars.fd').symlink_to(folder / 'real')
            with self.assertRaises(RuntimeError):
                keys.variables(folder / 'vars.fd')
            folder.chmod(0o755)
            with self.assertRaises(ValueError):
                media.private(folder)
            invoke.assert_not_called()
