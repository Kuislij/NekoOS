"""The download image belongs to staging and is disposable without deleting user data."""
from pathlib import Path
import os
import shutil
import sys
import tempfile
import unittest
import uuid
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import arch_cache as cache
import arch_cache_test as trial
import arch_package_test as package


class PrepareHooks(unittest.TestCase):
    def test_completed_files_and_only_the_final_http_body_are_separate(self):
        serial = ('NEKO_PACKAGE_FETCH package=one route=primary http=200 bytes=900 file=a\n'
                  'NEKO_PACKAGE_FETCH package=two route=secondary http=206 bytes=2000000 file=b resumed=1050000\n')
        data = trial.measure(serial, 1)
        self.assertEqual(data['successful_response_bytes'], 950900)
        self.assertEqual(data['completed_file_bytes'], 2000900)
        self.assertEqual(data['resumed_within_transaction_bytes'], 1050000)
        for bad in ('2000000', '-1', '0', '2000001', 'abc'):
            with self.subTest(offset=bad), self.assertRaises(RuntimeError):
                trial.measure(serial.replace('1050000', bad), 1)
        with self.assertRaises(RuntimeError):
            trial.measure(serial.replace('206', '200'), 1)

    def test_partial_transfer_has_an_unambiguous_guest_reading(self):
        serial = 'NEKO_CUT_SPACE=4096 50 4096 42\nNEKO_PARTIAL_BYTES=780320\n'
        self.assertEqual(trial.measure(serial, 1)['guest_at_cut'],
                         {'root_free_bytes': 204800, 'cache_free_bytes': 172032})
        for bad in (serial.splitlines()[1], serial + serial):
            with self.assertRaisesRegex(RuntimeError, 'one free-space'):
                trial.measure(bad, 1)

    def test_cache_trial_accepts_the_manager_call_and_waits_for_the_retry(self):
        recorder = object.__new__(trial.Measurement)
        recorder.case = 'retry'
        recorder.samples = []
        guest = Mock()
        guest.content.return_value = 'NEKO_UPDATE_DOWNLOAD_READY\nNEKO_UPDATE_PREPARED\n'
        with patch.object(trial.vm, 'guest_storage', side_effect=lambda _, tag: tag):
            recorder.run_transaction(guest, ['sudo', '-n', 'neko-update'], interrupt=False, progress=None)
        self.assertEqual(recorder.samples, ['retry-before', 'retry-after'])
        self.assertEqual(guest.wait.call_args_list[0].args, ('NEKO_UPDATE_DOWNLOAD_READY',))
        done = guest.wait.call_args_list[1].args[0]
        self.assertRegex(done, '^NEKO_FINISHED_[0-9a-f]{32}$')
        self.assertIn(done[-32:], guest.send.call_args.args[0].replace("'", ""))
        with self.assertRaisesRegex(RuntimeError, 'interactive'):
            recorder.run_transaction(guest, [], interrupt=False, progress=Mock())
        guest.qmp.execute.assert_not_called()

    def test_package_fault_injection_preserves_the_prepare_arguments(self):
        manager = object.__new__(package.FixtureManager)
        manager.case = 'valid'
        manager.root = Path(__file__).resolve().parents[1]
        manager.upload_script = Mock()
        guest, progress = Mock(), Mock()
        command = ['sudo', '-n', '/usr/local/bin/neko-update', 'qa']
        with patch.object(package.update.Manager, 'run_transaction') as run:
            manager.run_transaction(guest, command, interrupt=False, progress=progress)
        manager.upload_script.assert_called_once()
        run.assert_called_once_with(guest, ['sudo', '-n', '/run/neko-package-qa', 'valid', *command[2:]],
                                    interrupt=False, progress=progress)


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
        self.assertEqual(plan['owner_uid'], os.getuid())
        self.assertEqual(plan['estimated_reclaim_bytes'], info.st_blocks * 512)
        self.assertRegex(plan['confirmation'], '^[a-f0-9]{64}$')
        self.assertEqual(self.storage.plan(False), plan)
        cleaned = self.storage.clean(False, plan['confirmation'])
        self.assertEqual(cleaned['owner_uid'], plan['owner_uid'])
        self.assertEqual(cleaned['allocated_bytes'], plan['allocated_bytes'])
        self.assertIsInstance(cleaned['linux_free_change_bytes'], int)
        self.assertFalse(image.exists())
        self.assertEqual(self.storage.clean(False)['allocated_bytes'], 0)

    def test_busy_or_pending_cache_is_never_removed(self):
        image, _ = self.storage.prepare()
        reviewed = self.storage.plan(False)['confirmation']
        locked = self.storage.plan(True)
        self.assertFalse(locked['can_clean'])
        self.assertIsNone(locked['confirmation'])
        self.assertEqual(locked['estimated_reclaim_bytes'], 0)
        with self.assertRaisesRegex(RuntimeError, 'candidate'):
            self.storage.clean(True, reviewed)
        awaiting_boot = self.storage.plan(False, trial=True)
        self.assertTrue(awaiting_boot['blocked_by_trial'])
        self.assertFalse(awaiting_boot['blocked_by_candidate'])
        self.assertFalse(awaiting_boot['can_clean'])
        self.assertIsNone(awaiting_boot['confirmation'])
        self.assertEqual(awaiting_boot['estimated_reclaim_bytes'], 0)
        with self.assertRaisesRegex(RuntimeError, 'first boot'):
            self.storage.clean(False, reviewed, trial=True)
        self.assertEqual(self.storage.plan(False)['confirmation'], reviewed)
        with cache.vm.exclusive_image(image):
            with self.assertRaises(cache.vm.ImageBusy):
                self.storage.clean(False, reviewed)
            with self.assertRaises(cache.vm.ImageBusy):
                self.storage.prepare()
        self.assertTrue(image.is_file())

    def test_missing_stale_or_reused_confirmation_never_removes_another_image(self):
        image, _ = self.storage.prepare()
        reviewed = self.storage.plan(False)['confirmation']
        with self.assertRaisesRegex(RuntimeError, 'confirm-cache'):
            self.storage.clean(False)
        with self.assertRaisesRegex(RuntimeError, 'confirmation differs'):
            self.storage.clean(False, '0' * 64)
        new_time = image.stat().st_mtime_ns - 1_000_000_000
        os.utime(image, ns=(new_time, new_time))
        with self.assertRaisesRegex(RuntimeError, 'changed'):
            self.storage.clean(False, reviewed)
        self.assertTrue(image.is_file())
        reviewed = self.storage.plan(False)['confirmation']
        self.storage.clean(False, reviewed)
        fresh, _ = self.storage.prepare()
        with self.assertRaisesRegex(RuntimeError, 'changed'):
            self.storage.clean(False, reviewed)
        self.assertTrue(fresh.is_file())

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
