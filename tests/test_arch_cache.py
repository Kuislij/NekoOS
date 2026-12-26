"""The download image belongs to staging and is disposable without deleting user data."""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import arch_cache as cache


@unittest.skipUnless(sys.platform == 'linux' and shutil.which('mkfs.ext4') and shutil.which('blkid'),
                     'requires Linux filesystem tools')
class CacheTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.storage = cache.DownloadCache(self.root)
        self.protected = [self.root / name for name in ('home.img', 'gen-a.qcow2', 'gen-b.qcow2', 'state.json')]
        for path in self.protected:
            path.write_bytes(b'protected')

    def tearDown(self):
        for path in self.protected:
            self.assertEqual(path.read_bytes(), b'protected')

    def test_create_once_plan_without_changes_and_clean_only_this_image(self):
        self.assertIsNone(self.storage.plan(False)['file'])
        image, identifier = self.storage.prepare()
        info = image.stat()
        self.assertEqual(info.st_size, 1024**3)
        self.assertEqual(identifier, str(uuid.UUID(hex=image.stem.split('-')[1])))
        self.assertEqual(self.storage.prepare(), (image, identifier))
        plan = self.storage.plan(False)
        self.assertTrue(plan['can_clean'])
        self.assertEqual(plan['allocated_bytes'], info.st_blocks * 512)
        self.assertEqual(self.storage.clean(False)['allocated_bytes'], plan['allocated_bytes'])
        self.assertFalse(image.exists())
        self.assertEqual(self.storage.clean(False)['allocated_bytes'], 0)

    def test_busy_or_pending_cache_is_never_removed(self):
        image, _ = self.storage.prepare()
        self.assertFalse(self.storage.plan(True)['can_clean'])
        with self.assertRaisesRegex(RuntimeError, 'candidate'):
            self.storage.clean(True)
        with cache.vm.exclusive_image(image):
            with self.assertRaises(cache.vm.ImageBusy):
                self.storage.clean(False)
            with self.assertRaises(cache.vm.ImageBusy):
                self.storage.prepare()
        self.assertTrue(image.is_file())

    def test_foreign_damaged_ambiguous_and_substituted_images_are_preserved(self):
        image, _ = self.storage.prepare()
        other = self.root / f'downloads-{uuid.uuid4().hex}.img'
        other.touch(mode=0o600)
        with self.assertRaisesRegex(RuntimeError, 'Unrecognized'):
            self.storage.clean(False)
        other.unlink()
        image.rename(other)
        with self.assertRaisesRegex(RuntimeError, 'filesystem'):
            self.storage.clean(False)
        other.rename(image)
        image.write_bytes(b'damaged')
        with self.assertRaisesRegex(RuntimeError, 'size'):
            self.storage.clean(False)
        image.unlink()
        image.symlink_to(self.protected[0])
        with self.assertRaisesRegex(RuntimeError, 'Unsafe'):
            self.storage.clean(False)
        self.assertTrue(image.is_symlink())
