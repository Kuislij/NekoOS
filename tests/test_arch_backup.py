"""Transfer a powered-off VM without access to its original backing paths."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import arch_backup as backup

vm = backup.vm


@unittest.skipUnless(sys.platform == 'linux' and all(shutil.which(x) for x in
                     ('qemu-img', 'qemu-io', 'mkfs.ext4', 'blkid')), 'requires QEMU and ext4')
class BackupTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory(prefix='neko-backup-')
        self.addCleanup(area.cleanup)
        work = Path(area.name)
        self.root, self.other, self.archive = work / 'source', work / 'other', work / 'archive'
        self.profile = vm.profile_path(self.other, 'copy')
        images = self.root / 'out/arch/images'
        images.mkdir(parents=True)
        for name in vm.IMAGE_NAMES:
            (images / name).write_bytes(name.encode())
        (images / 'boot-mode.txt').write_text('direct\n')
        template = images / 'system-template.img'
        with template.open('wb') as stream:
            stream.truncate(16 * 1024**2)
        subprocess.run(['mkfs.ext4', '-q', '-F', str(template)], check=True)
        (images / 'SHA256SUMS').write_text(''.join(f'{vm.sha256_file(images / name)}  {name}\n'
                                                   for name in vm.IMAGE_NAMES))
        self.disk = vm.prepare_persistent(self.root, vm.verify_images(self.root))[0]
        # A distinct sector in the reserved boot area must make it into the backup.
        subprocess.run(['qemu-io', '-f', 'qcow2', '-c', 'write -P 0xca 0 512',
                        str(self.disk)], check=True, stdout=subprocess.DEVNULL)

    def test_move_restores_user_sectors_and_direct_boot_assets(self):
        before = vm.sha256_file(self.disk)
        digest = backup.backup(self.root, self.archive)
        self.assertEqual(vm.sha256_file(self.disk), before)
        self.root.rename(self.root.with_name('offline'))
        self.assertEqual(backup.inspect_backup(self.archive, digest)[1], digest)
        self.assertEqual(backup.restore(self.other, self.archive, 'copy', digest), digest)
        self.archive.rename(self.archive.with_name('unplugged'))
        disk, mode, kernel, initramfs = vm.prepare_persistent(self.other, profile='copy')
        self.assertEqual((mode, kernel.read_bytes(), initramfs.read_bytes()),
                         ('direct', b'vmlinuz-linux', b'initramfs-linux.img'))
        info = vm.qcow_info(disk)
        self.assertEqual(info['backing-filename-format'], 'raw')
        self.assertEqual(self.profile / info['backing-filename'], Path(info['full-backing-filename']))
        subprocess.run(['qemu-io', '-f', 'qcow2', '-c', 'read -P 0xca 0 512',
                        str(disk)], check=True, stdout=subprocess.DEVNULL)
        self.assertFalse((self.other / 'out/arch/images').exists())
        self.assertFalse(vm.profile_path(self.other).exists())

    def test_external_digest_and_all_members_are_verified_before_publish(self):
        digest = backup.backup(self.root, self.archive)
        with self.assertRaisesRegex(RuntimeError, 'manifest checksum'):
            backup.restore(self.other, self.archive, 'copy', 'f' * 64)
        for name in backup.FILES.values():
            path = self.archive / name
            with self.subTest(name=name):
                with path.open('r+b') as stream:
                    old = stream.read(1)
                    stream.seek(0)
                    stream.write(bytes([old[0] ^ 1]))
                with self.assertRaisesRegex(RuntimeError, 'checksum failed'):
                    backup.restore(self.other, self.archive, 'copy', digest)
                self.assertFalse(self.profile.exists())
                with path.open('r+b') as stream:
                    stream.write(old)
        self.assertFalse(list(self.profile.parent.glob('.neko-transfer-*')))

    def test_missing_extra_linked_and_unsafe_names_are_rejected(self):
        backup.backup(self.root, self.archive)
        path = self.archive / 'vmlinuz-linux'
        outside = self.root / 'external'
        path.rename(outside)
        with self.assertRaisesRegex(RuntimeError, 'Incomplete backup'):
            backup.restore(self.other, self.archive, 'copy')
        for install in (lambda: path.symlink_to(outside), lambda: os.link(outside, path)):
            install()
            with self.assertRaisesRegex(RuntimeError, 'Unsafe file'):
                backup.restore(self.other, self.archive, 'copy')
            path.unlink()
        outside.rename(path)
        (self.archive / 'extra').touch()
        with self.assertRaisesRegex(RuntimeError, 'unexpected additional'):
            backup.inspect_backup(self.archive)
        for name in ('', '..', '../existing', '/tmp', 'a/b', '.hidden', 'x' * 49):
            with self.assertRaisesRegex(RuntimeError, 'profile name'):
                backup.restore(self.other, self.archive, name)
        self.assertFalse(self.profile.exists())

    def test_foreign_backing_and_busy_source_preserve_original(self):
        before = vm.sha256_file(self.disk)
        for lock in (vm.exclusive_image(self.disk), vm.file_lock(self.disk.parent / '.run-lock')):
            with lock, self.assertRaisesRegex(RuntimeError, 'busy|Another build'):
                backup.backup(self.root, self.archive)
        self.assertEqual(vm.sha256_file(self.disk), before)
        foreign = self.root / 'alien'
        foreign.write_bytes(b'wrong base')
        subprocess.run(['qemu-img', 'rebase', '-u', '-f', 'qcow2', '-F', 'raw',
                        '-b', str(foreign), str(self.disk)], check=True)
        changed = vm.sha256_file(self.disk)
        with self.assertRaisesRegex(RuntimeError, 'unexpected backing'):
            backup.backup(self.root, self.archive)
        self.assertEqual(vm.sha256_file(self.disk), changed)
        self.assertFalse(self.archive.exists())

    def test_rehashed_qcow2_cannot_masquerade_as_a_raw_disk(self):
        backup.backup(self.root, self.archive)
        raw = self.archive / 'system.raw'
        shutil.copyfile(self.disk, raw)
        manifest = self.archive / backup.MANIFEST
        meta = vm.read_json(manifest)
        meta['bytes'] = raw.stat().st_size
        meta['record']['base'] = vm.sha256_file(raw)
        manifest.write_text(json.dumps(meta))
        (self.archive / backup.CHECKSUM).write_text(vm.sha256_file(manifest) + '\n')
        with self.assertRaisesRegex(RuntimeError, 'qcow2 header'):
            backup.restore(self.other, self.archive, 'copy')
        self.assertFalse(self.profile.exists())

    def test_transfer_failure_or_existing_destination_never_overwrites(self):
        backup.backup(self.root, self.archive)
        with self.assertRaisesRegex(RuntimeError, 'already exists'):
            backup.backup(self.root, self.archive)
        with patch.object(vm, 'create_qcow', side_effect=OSError('full volume')):
            with self.assertRaisesRegex(OSError, 'full volume'):
                backup.restore(self.other, self.archive, 'copy')
        self.assertFalse(self.profile.exists())
        self.profile.mkdir()
        (self.profile / 'mine').write_bytes(b'user data')
        with self.assertRaisesRegex(RuntimeError, 'already exists'):
            backup.restore(self.other, self.archive, 'copy')
        self.assertEqual((self.profile / 'mine').read_bytes(), b'user data')
