"""Prove the Live test refuses changes and cannot take a user disk path."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_iso as iso
import arch_live_disks as guards
import arch_live_guest as live


class TestProbes(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name).resolve()

    def test_only_exclusive_files_in_private_temp_directories(self):
        image = self.work / 'internal-sata.img'
        user = self.work / 'must-keep'
        user.write_bytes(b'my files')
        image.symlink_to(user)
        with patch.object(guards, 'run') as command:
            with self.assertRaises(FileExistsError):
                guards.create(self.work, 'sata')
            image.unlink()
            image.write_bytes(b'old probe')
            with self.assertRaises(FileExistsError):
                guards.create(self.work, 'sata')
            self.assertEqual(image.read_bytes(), b'old probe')
            with self.assertRaises(RuntimeError):
                guards.create(self.work, '../unknown')
            self.work.chmod(0o755)
            with self.assertRaises(RuntimeError):
                guards.create(self.work, 'nvme')
            self.assertEqual(user.read_bytes(), b'my files')
            command.assert_not_called()

    def test_internal_disks_only_in_explicit_live_test(self):
        with patch.object(iso.os, 'geteuid', return_value=1000), patch.object(iso.subprocess, 'run') as run, \
                contextlib.redirect_stderr(io.StringIO()):
            for action in ('run', 'verify'):
                with self.assertRaises(SystemExit):
                    iso.main([action, '--disks'])
            with patch.object(guards.shutil, 'which', return_value=None), self.assertRaisesRegex(RuntimeError, 'sfdisk'):
                iso.main(['test', '--disks'])
            run.assert_not_called()

    def test_qmp_requires_a_unique_named_drive_and_all_zero_write_counters(self):
        probe = guards.Probe('virtio', self.work / 'x', 'a' * 64, ())
        clean = dict.fromkeys(guards.COUNTERS, 0)
        sample = dict(device=probe.identifier, stats=clean)
        self.assertEqual(probe.counters([sample, {'device': 'other'}]), clean)
        for wrong in ([], [sample, sample], [dict(sample, stats={})]):
            with self.assertRaises(RuntimeError):
                probe.counters(wrong)
        for metric in (*guards.COUNTERS, 'invalid_unmap_operations', 'failed_unmap_operations'):
            for value in (1, -1, False, None):
                with self.subTest(metric=metric, value=value), self.assertRaises(RuntimeError):
                    probe.counters([dict(sample, stats={**clean, metric: value})])

    @unittest.skipUnless(sys.platform == 'linux' and all(shutil.which(x) for x in
                         ('sfdisk', 'mkfs.fat', 'mkfs.ext4', 'mkswap', 'blkid')), 'Linux partition tools')
    def test_actual_generated_gpt_with_three_filesystems_and_negative_control(self):
        disk = guards.create(self.work, 'virtio')
        self.assertEqual([p['fs'] for p in disk.partitions], ['vfat', 'ext4', 'swap'])
        self.assertEqual([p['label'] for p in disk.partitions], ['NKV_EFI', 'NKV_DATA', 'NKV_SWAP'])
        self.assertEqual(disk.unchanged(), disk.sha256)
        self.assertEqual(disk.image.stat().st_size, guards.CAPACITY)
        self.assertLess(disk.image.stat().st_blocks * 512, guards.CAPACITY // 2)
        args = disk.arguments()
        self.assertIn('format=raw', args[1])
        self.assertIn('virtio-blk-pci,drive=nekoqa-virtio,serial=nekoqa-virtio', args)
        with disk.image.open('r+b') as out:
            out.seek(-512, os.SEEK_END)
            out.write(b'BROKEN!!')
        with self.assertRaises(guards.DiskChanged):
            disk.arguments()

    def test_guest_requires_all_three_access_reports_and_every_denial(self):
        probes = [guards.Probe(bus, self.work / bus, 'c' * 64, (
            {'label': bus + '_EFI', 'fs': 'vfat'}, {'label': bus + '_DATA', 'fs': 'ext4'},
            {'label': bus + '_SWAP', 'fs': 'swap'})) for bus in guards.BUSES]
        token = 'NEKO_INTERNAL_example'
        data = {bus: {'thunar': 'volume-error', bus + '_EFI': 'NotAuthorized',
                      bus + '_DATA': 'NotAuthorized'} for bus in guards.BUSES}
        guest = Mock()
        guest.content.side_effect = lambda: token + ' ' + json.dumps(data)
        with patch.object(guards.uuid, 'uuid4', return_value=Mock(hex='example')):
            self.assertEqual(guards.guest_check(guest, probes, 'access'), data)
            with self.assertRaises(RuntimeError):
                guards.guest_check(guest, probes[:-1], 'access')
            for name in ('thunar', 'nvme_DATA', 'nvme_EFI'):
                value = data['nvme'].pop(name)
                with self.assertRaises(RuntimeError):
                    guards.guest_check(guest, probes, 'access')
                data['nvme'][name] = value
            del data['sata']
            with self.assertRaises(RuntimeError):
                guards.guest_check(guest, probes, 'access')

    def test_error_or_missing_mount_tool_is_not_an_authorization_denial(self):
        record = {'virtio': {'partitions': {'NKV_DATA': '/dev/vdb2', 'NKV_SWAP': '/dev/vdb3'}}}
        denied = 'org.freedesktop.UDisks2.Error.NotAuthorized: denied'
        with patch.object(live, 'thunar_attempt', return_value='volume-error'), \
                patch.object(live.subprocess, 'run') as run:
            for code, error in ((0, denied), (1, 'device busy'), (1, 'No such device')):
                run.return_value = Mock(returncode=code, stderr=error)
                with self.assertRaises(RuntimeError):
                    live.access(record)
            run.return_value = Mock(returncode=1, stderr=denied)
            self.assertEqual(live.access(record)['virtio']['NKV_DATA'], 'NotAuthorized')
            self.assertEqual(run.call_args.args[0],
                             ['udisksctl', 'mount', '--no-user-interaction', '-b', '/dev/vdb2'])

    def test_only_real_unambiguous_computer_entries_are_sent_to_thunar(self):
        first = 'computer:///Disk%20A.volume\t0\t(mountable)\tstandard::display-name=NKV_DATA unix::device-file=/dev/vdb2'
        other = 'computer:///Other.volume\t0\t(mountable)\tstandard::display-name=NKV_DATA2 unix::device-file=/dev/vdb20'
        lookup = lambda rows: live.volume_uri('NKV_DATA', '/dev/vdb2', rows)
        self.assertEqual(lookup(other + '\n' + first), 'computer:///Disk%20A.volume')
        self.assertEqual(lookup('computer:///NKV_DATA.volume'), 'computer:///NKV_DATA.volume')
        self.assertIsNone(lookup(other))
        with self.assertRaises(RuntimeError):
            lookup(first + '\n' + first)
        with self.assertRaises(RuntimeError):
            lookup(first.replace('computer:///', 'https://'))


if __name__ == '__main__':
    unittest.main()
