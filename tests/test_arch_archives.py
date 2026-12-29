"""Check the desktop extraction oracle without using a graphical host or a user archive."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_archive_guest as guest
import arch_archives as archives


class ArchiveChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve()
        target = patch.object(guest, 'WORK', self.work)
        target.start()
        self.addCleanup(target.stop)
        self.folder, name, self.archive = guest.paths('zip')
        self.root = self.folder / name
        self.root.mkdir(parents=True)
        self.archive.write_bytes(b'preserve this original file')
        (self.work / 'zip.sha256').write_text(sha256(self.archive.read_bytes()).hexdigest())
        for key, data in guest.files('zip').items():
            file = self.root / key
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data)
        self.game = self.root / 'Game.exe'

    def test_exact_unicode_and_contents(self):
        row = guest.verify('zip')
        self.assertIn('Data/Сцена  01.txt', row['contents'])
        self.assertIn('Мир  Весна', row['folder'])
        self.assertEqual(row['contents']['Data/empty.bin'], sha256(b'').hexdigest())
        self.game.write_bytes(b'other contents')
        with self.assertRaises(RuntimeError):
            guest.verify('zip')

    def test_reject_renamed_files_and_extra_entries(self):
        file = self.root / 'Data/Сцена  01.txt'
        file.rename(file.with_name('Scene 01.txt'))
        with self.assertRaises(RuntimeError):
            guest.verify('zip')
        file.write_bytes(guest.files('zip')['Data/Сцена  01.txt'])
        with self.assertRaises(RuntimeError):
            guest.verify('zip')

    def test_no_executable_bit_or_links(self):
        self.game.chmod(0o755)
        with self.assertRaises(RuntimeError):
            guest.verify('zip')
        control = self.work / 'other'
        self.game.rename(control)
        control.chmod(0o644)
        self.game.symlink_to(control)
        with self.assertRaises(RuntimeError):
            guest.verify('zip')

    def test_damaged_source_archive_fails_even_after_success(self):
        self.archive.write_bytes(b'changed')
        with self.assertRaises(RuntimeError):
            guest.verify('zip')

    def test_only_disappearing_windows_are_retried(self):
        closed = subprocess.CompletedProcess([], 1, b'', b'BadWindow')
        denied = subprocess.CompletedProcess([], 1, b'', b'No display')
        ok = subprocess.CompletedProcess([], 0, '0x000003 0 Thunar.Thunar nekoos Тест  ZIP'.encode(), b'')
        with patch.object(guest.subprocess, 'run', side_effect=[closed, ok]), patch.object(guest.time, 'sleep'):
            self.assertEqual(guest.window('Тест  ZIP'), '3')
        with patch.object(guest.subprocess, 'run', side_effect=[denied, ok]) as run:
            with self.assertRaises(RuntimeError):
                guest.window('Тест  ZIP')
            self.assertEqual(run.call_count, 1)

    def test_both_formats_must_be_accounted_for(self):
        session = Mock()
        line = 'NEKO_ARCHIVE_FILES {"format":"zip"}\n'
        for failure in (line, line * 2, ''):
            session.content.return_value = failure
            with self.assertRaises(RuntimeError):
                archives.results(session)

    def test_disposable_image_kept_the_two_distinct_payloads(self):
        data = json.loads((ROOT / 'docs/validation/archives-2026-12-29.json').read_bytes())
        self.assertEqual(data['result'], 'passed')
        self.assertIs(data['offline'], True)
        self.assertEqual(data['boots'], ['bios', 'uefi'])
        self.assertEqual(data['files'], data['reopened'])
        self.assertEqual([row['format'] for row in data['files']], ['zip', '7z'])
        for row in data['files']:
            self.assertEqual(row['contents'], {name: sha256(value).hexdigest()
                                                for name, value in guest.files(row['format']).items()})
            self.assertEqual(row['folder'], guest.paths(row['format'])[1])
            self.assertEqual(row['game_mode'] & 0o111, 0)
            self.assertEqual(row['uid'], 1000)


if __name__ == '__main__':
    unittest.main()
