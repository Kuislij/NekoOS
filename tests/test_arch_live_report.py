"""Replay real and synthetic four-boot reports without launching VMs or opening disks."""
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_iso
import arch_live_disks as guards
import arch_live_report as report


def example():
    plan, drives, access, qmp, hashes = {}, {}, {}, {}, {}
    for i, (bus, drive) in enumerate(zip(guards.BUSES, ('/dev/vdb', '/dev/sda', '/dev/nvme0n1'), strict=True), 1):
        parts, nodes, tests = [], {}, {'thunar': 'volume-error' if i == 2 else 'hidden-node-error'}
        for n, (_, _, name, fs, guid) in enumerate(guards.PARTS, 1):
            label = 'NK' + bus[0].upper() + '_' + name
            ident = f'AB01-001{i}' if fs == 'vfat' else str(uuid.UUID(int=i*100+n))
            parts.append(dict(label=label, fs=fs, uuid=ident, partuuid=str(uuid.UUID(int=i*100+n+10)), guid=guid))
            nodes[label] = drive + ('p' if i == 3 else '') + str(n)
            if fs != 'swap':
                tests[label] = 'NotAuthorized'
        hashes[bus] = str(i)*64
        plan[bus] = dict(serial='nekoqa-' + bus, partitions=parts, before_sha256=hashes[bus])
        drives[bus] = dict(drive=drive, partitions=nodes)
        access[bus] = tests
        qmp[bus] = dict.fromkeys(guards.COUNTERS, 0)
    mode = dict(desktop=drives, end=copy.deepcopy(drives), access=access, qmp=qmp, after_sha256=hashes)
    return dict(result='passed', iso_sha256='a'*64, boot_modes=list(arch_iso.MODES), internal_probe_sha256='b'*64,
                internal_disk_unchanged=True, live_state_reset_between_boots=True,
                internal_gpt=dict(fixtures=plan, modes={m: copy.deepcopy(mode) for m in arch_iso.MODES},
                    negative_control='one byte changed, detected and restored on each fixture before first boot',
                    inputs_sha256=dict.fromkeys(report.INPUTS, 'c'*64)))


class Replay(unittest.TestCase):
    def test_guest_stamps_are_bound_to_the_source_commit(self):
        data = example()
        with self.assertRaises(ValueError):
            report.validate(data, require_build_info=True)
        data['build_info'] = dict(modes={m: dict(commit='a' * 40, sha256='b' * 64) for m in arch_iso.MODES},
                                  window_uefi_cd='e' * 64, sources=dict.fromkeys(arch_iso.BUILD_INPUTS, 'f' * 64))
        replay = report.validate(data, require_build_info=True)
        self.assertEqual((replay['build_commit'], replay['build_sha256']), ('a' * 40, 'b' * 64))
        with self.assertRaisesRegex(ValueError, 'Коммит'):
            report.sources(data, 'd' * 40)
        for defect in (lambda x: x['modes'].pop('bios-usb'),
                       lambda x: x['modes']['uefi-usb'].update(commit='c' * 40),
                       lambda x: x['modes']['bios-cd'].update(sha256='c' * 64),
                       lambda x: x['sources'].pop('live/profiledef.sh'),
                       lambda x: x.update(window_uefi_cd=None)):
            changed = copy.deepcopy(data)
            defect(changed['build_info'])
            with self.assertRaises(ValueError):
                report.validate(changed)

    def test_live_graphics_on_the_four_disks_run(self):
        folder = ROOT / 'docs/validation'
        data = json.loads((folder / 'space-iso-test-disks-graphics-2026-12-30-guest.json').read_bytes())
        summary = report.validate(data, require_graphics=True)
        self.assertEqual((summary['graphics_checks'], summary['disk_checks']), (4, 12))
        self.assertEqual(summary['iso_sha256'], '749a11abea24bcf5b39ab034b6c1725be052940915d957a0444fd5d83fd500f5')
        image = (folder / 'graphics-live-2026-12-30.png').read_bytes()
        self.assertEqual(hashlib.sha256(image).hexdigest(), data['graphics']['overview_bios_usb'])

    def test_graphics_is_required_for_new_builds_and_optional_for_old_reports(self):
        import arch_graphics_test as gpu
        data = example()
        self.assertEqual(report.validate(data)['graphics_checks'], 0)
        with self.assertRaises(ValueError):
            report.validate(data, require_graphics=True)
        boot = json.loads((ROOT / 'docs/validation/graphics-2026-12-30.json').read_bytes())['boots'][0]
        modes = {}
        for mode in arch_iso.MODES:
            fw = mode.split('-')[0]
            modes[mode] = dict(copy.deepcopy(boot['inventory'][0]), live=True, firmware=fw, default_route=True,
                               secure_boot='off' if fw == 'uefi' else 'na', reasons=['live', 'virtual'])
        data['graphics'] = dict(probe='a' * 64, overview_bios_usb='b' * 64, modes=modes,
                                sources=dict.fromkeys(gpu.SOURCES, 'c' * 64))
        self.assertEqual(report.validate(data, require_graphics=True)['graphics_checks'], 4)
        for change in (
                lambda d: d['modes'].pop('bios-cd'),
                lambda d: d['modes']['uefi-usb'].update(live=False),
                lambda d: d['modes']['bios-usb'].update(physical_nvidia_tested=True),
                lambda d: d['modes']['uefi-cd'].update(firmware='bios'),
                lambda d: d['modes']['bios-usb'].update(can_install=True),
                lambda d: d['sources'].pop('arch/graphics/probe.rs'),
                lambda d: d.update(overview_bios_usb=True)):
            edited = copy.deepcopy(data)
            change(edited['graphics'])
            with self.assertRaises(ValueError):
                report.validate(edited)

    def test_completed_live_trial(self):
        source = ROOT / 'docs/validation/space-iso-test-disks-firmware-2026-12-29-guest.json'
        data = json.loads(source.read_text())
        summary = report.validate(data)
        self.assertEqual(summary['disk_checks'], 12)
        self.assertEqual(summary['partition_checks'], 36)
        self.assertEqual(summary['udisks_denials'], 24)
        self.assertEqual(summary['iso_sha256'], 'a965f45db55633e1b04ba9873459be195842249799da9deae48c6f1eed8fccf4')
        self.assertEqual({x['format'] for x in data['archives_uefi_usb']['files']}, {'zip', '7z'})
        self.assertTrue(data['catalog_search_bios_cd'])
        self.assertEqual([x['written_bytes'] for x in data['guest_storage']], [0] * 8)

    def test_device_names_are_data_only_and_boot_order_is_fixed(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / 'live.json'
            path.write_text(json.dumps(example()))
            data = json.loads(subprocess.check_output(
                ['bash', 'os', 'arch', 'iso', 'report', path, '--json'], cwd=ROOT, timeout=12))
            self.assertEqual(data['boot_modes'], ['bios-cd', 'uefi-cd', 'bios-usb', 'uefi-usb'])
            self.assertEqual(data['disk_checks'], 12)
            self.assertEqual(data['partition_checks'], 36)
            self.assertEqual(data['udisks_denials'], 24)
            self.assertFalse(data['checked_git'])

    def test_counters_even_if_bytes_are_restored(self):
        for key in (*guards.COUNTERS, *report.OPTIONAL):
            for wrong in (True, False, 1, None):
                data = example()
                data['internal_gpt']['modes']['uefi-usb']['qmp']['nvme'][key] = wrong
                with self.subTest(key=key, bad=wrong), self.assertRaises(ValueError):
                    report.validate(data)

    def test_missing_partition_access_identity_and_changed_hash_are_rejected(self):
        for operation in ('label', 'uuid', 'modes', 'identity', 'hash', 'thunar', 'efi', 'qmp', 'reset', 'control'):
            data = example()
            gpt = data['internal_gpt']
            row = gpt['modes']['bios-usb']
            if operation == 'label':
                gpt['fixtures']['sata']['partitions'][2]['label'] = 'UNEXPECTED'
            elif operation == 'uuid':
                parts = gpt['fixtures']['virtio']['partitions']
                parts[2]['partuuid'] = parts[0]['partuuid']
            elif operation == 'modes':
                del gpt['modes']['bios-cd']
            elif operation == 'identity':
                row['end']['virtio']['drive'] = '/dev/vda'
            elif operation == 'hash':
                row['after_sha256']['sata'] = 'e'*64
            elif operation == 'thunar':
                row['access']['virtio']['thunar'] = 'mounted'
            elif operation == 'efi':
                row['access']['sata']['NKS_EFI'] = 'wrong'
            elif operation == 'qmp':
                del row['qmp']['sata']['wr_bytes']
            elif operation == 'control':
                gpt['negative_control'] = 'skipped'
            else:
                data['live_state_reset_between_boots'] = False
            with self.subTest(operation=operation), self.assertRaises(ValueError):
                report.validate(data)


if __name__ == '__main__':
    unittest.main()
