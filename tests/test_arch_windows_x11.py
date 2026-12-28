"""Regression tests for the disposable windowed installer and its folder scope."""
from contextlib import ExitStack
import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_window_access_guest as guest
import arch_windows_x11 as suite
import arch_windows_kit as kit


@unittest.skipUnless(sys.platform == 'linux', 'Linux file descriptors and user namespaces')
class ProjectScope(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.stack = stack
        self.base = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.folder = self.base / 'Project'
        self.folder.mkdir()
        self.chapter = self.folder / 'Test/Файл.txt'
        self.chapter.parent.mkdir()
        self.chapter.write_bytes(b'original')
        self.private = self.base / 'Other'
        self.private.write_bytes(b'other')

    def test_links_and_fifos_do_not_escape_or_hang(self):
        (self.folder / 'absolute').symlink_to(self.private)
        (self.folder / 'up').symlink_to('../Other')
        (self.folder / 'dir').symlink_to(self.base, target_is_directory=True)
        (self.folder / 'hard').hardlink_to(self.private)
        os.mkfifo(self.folder / 'pipe')
        dirs, files, skipped = guest.snapshot_tree(self.folder, self.stack)
        self.assertEqual(dirs, [Path('/work/Project/Test')])
        self.assertEqual({p.name for p in skipped}, {'absolute', 'up', 'dir', 'hard', 'pipe'})
        self.assertEqual([str(p) for p, _ in files], ['/work/Project/Test/Файл.txt'])
        self.chapter.write_bytes(b'modified')
        self.assertEqual(os.read(files[0][1], 100), b'original')

    def test_linked_project_and_directory_swaps_are_rejected(self):
        link = self.base / 'alias'
        link.symlink_to(self.folder, target_is_directory=True)
        with self.assertRaises(RuntimeError):
            guest.snapshot_tree(link, self.stack)
        original = os.open

        def swap(path, flags, *args, **kwargs):
            if path == 'Test' and 'dir_fd' in kwargs:
                self.chapter.parent.rename(self.base / 'Moved')
                self.chapter.parent.symlink_to(self.base, target_is_directory=True)
            return original(path, flags, *args, **kwargs)

        with patch.object(guest.os, 'open', swap), self.assertRaises(OSError):
            guest.snapshot_tree(self.folder, self.stack)

    def test_duplicate_windows_names_and_excessive_sizes_are_rejected(self):
        for name in ('файл.TXT', 'trailing.', 'stream:name', 'sub\\dir', 'control\nname'):
            bad = self.chapter.parent / name
            bad.touch()
            with self.subTest(name=name), self.assertRaises(RuntimeError):
                guest.snapshot_tree(self.folder, self.stack)
            bad.unlink()
        with (self.folder / 'big').open('xb') as f:
            f.truncate(2**20)
        with self.assertRaises(RuntimeError):
            guest.snapshot_tree(self.folder, self.stack)

    def test_many_and_deep_directories_are_rejected(self):
        path = self.folder
        for i in range(6):
            path = path / str(i)
            path.mkdir()
        with self.assertRaises(RuntimeError):
            guest.snapshot_tree(self.folder, self.stack)
        for folder in reversed([p for p in self.folder.rglob('*') if p.is_dir() and p.name.isdigit()]):
            folder.rmdir()
        for i in range(50):
            (self.folder / str(i)).touch()
        with self.assertRaises(RuntimeError):
            guest.snapshot_tree(self.folder, self.stack)

    def test_no_shared_display_on_absent_x_server(self):
        with patch.dict(os.environ, {'DISPLAY': ':0'}), patch.object(guest.shutil, 'which', return_value=None), \
                patch.object(guest, 'process') as create, self.assertRaisesRegex(RuntimeError, 'Private display'):
            with guest.nested(self.folder):
                self.fail('unexpected fallback')
        create.assert_not_called()


class WindowEvidence(unittest.TestCase):
    def setUp(self):
        binaries = {'Setup1.exe': 'a' * 64, 'Setup2.exe': 'b' * 64}
        self.record = {
            'runner': {'window_access': {'programs': binaries}},
            'qa_packages': {name: sha for name, _, sha in [*kit.PACKAGES.values(), *kit.DISPLAY_PACKAGES.values()]},
            'execution': 'NekoOS on QEMU, local Wine, network disabled', 'remote': False,
            'boots': ['bios', 'uefi'], 'windows_guest': 'not-tested',
            'events': suite.expected(binaries), 'expected': suite.expected(binaries),
        }

    def test_requires_all_checks_for_each_launch(self):
        suite.verify(self.record)
        for check in suite.CHECKS:
            data = copy.deepcopy(self.record)
            data['events'][0]['rows'][1]['checks'][check] = False
            with self.subTest(check=check), self.assertRaises(RuntimeError):
                suite.verify(data)

    def test_no_forged_grants_or_missing_children(self):
        for mutation in ('child', 'folder', 'type', 'remote', 'version', 'setup', 'permission', 'actions'):
            data = copy.deepcopy(self.record)
            upgrade, menu = data['events'][1]['rows']
            if mutation == 'child':
                upgrade['actors'].pop()
            elif mutation == 'folder':
                menu['actors'][0]['read'] = True
            elif mutation == 'type':
                menu['actors'][0]['write'] = 0
            elif mutation == 'remote':
                data['remote'] = True
            elif mutation == 'version':
                menu['installed_sha256'] = 'a' * 64
            elif mutation == 'setup':
                data['events'][0]['rows'][0]['win32'] = 0
            elif mutation == 'permission':
                upgrade['actors'][-1]['sibling'] = True
            else:
                data['events'][1]['actions'].remove('revoke-folder')
            data['expected'] = data['events']
            with self.subTest(mutation=mutation), self.assertRaises(RuntimeError):
                suite.verify(data)

    def test_mixed_suites_and_unreviewed_packages_are_rejected(self):
        with self.assertRaises(RuntimeError):
            kit.medium(None, None, window_access=True, runner=True, desktop=True)
        with self.assertRaises(RuntimeError):
            kit.signatures(None, display=True, compiler=True)
        with self.assertRaises(RuntimeError):
            kit.download(None, 'unknown', 0, 'f' * 64)

    def test_completed_two_boot_evidence(self):
        record = suite.vm.read_json(ROOT / 'docs/validation/windows-window-access-2026-12-29.json')
        self.assertEqual(record['result'], 'passed')
        suite.verify(record)
        self.assertEqual(set(record['runner']['window_access']['sources']), set(suite.SOURCES))
        for key in ('/home/', '/tmp/', '/mnt/', 'password', 'XAUTHORITY', 'cookie'):
            self.assertNotIn(key, str(record))
