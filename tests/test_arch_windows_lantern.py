"""Reference checks use no compiler, external data or guest."""
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_windows_lantern as game
from arch_windows_kit import check_pe

REFERENCE = ROOT / 'docs/validation/lantern-windows-2026-12-29.json'


class GameEvidence(unittest.TestCase):
    def setUp(self):
        self.reference = json.loads(REFERENCE.read_bytes())
        self.manifest = self.reference['fixture']

    def test_windows_games_have_independent_progress_and_matching_sources(self):
        game.verify(self.reference, self.manifest)
        saves = {s[name]['save_sha256'] for s in self.reference['samples'].values()
                 for name in ('installed-first', 'portable-second')}
        self.assertEqual(len(saves), 4)

    def test_fails_if_only_low_byte_recorded_or_missing_part_was_ignored(self):
        sample = self.reference['samples']['x86']
        for key in ('cancel', 'missing-part', 'portable-reopen'):
            with self.subTest(key=key):
                original = sample.pop(key)
                with self.assertRaises(RuntimeError):
                    game.verify(self.reference, self.manifest)
                sample[key] = original | {'exit': 1223 & 255 if key == 'cancel' else 1}
                with self.assertRaises(RuntimeError):
                    game.verify(self.reference, self.manifest)
                sample[key] = original

    def test_duplicate_images_and_changed_sources_are_invalid(self):
        images = self.manifest['binaries']
        first = images['x86']['Game.exe']
        images['x86']['Game.exe'] = images['x64']['Game.exe']
        with self.assertRaises(RuntimeError):
            game.verify(self.reference, self.manifest)
        images['x86']['Game.exe'] = first
        self.manifest['sources']['games/install.c'] = '0' * 64
        with self.assertRaises(RuntimeError):
            game.verify(self.reference, self.manifest)

    def test_old_console_installer_and_new_graphical_installer_have_distinct_subsystems(self):
        header = bytearray(512)
        header[:2] = b'MZ'
        struct.pack_into('<I', header, 60, 128)
        struct.pack_into('<4sHH', header, 128, b'PE\0\0', 0x14c, 3)
        struct.pack_into('<HHH', header, 148, 224, 2, 0x10b)
        struct.pack_into('<H', header, 220, 2)
        check_pe(header, 'x86', 'Setup.exe', gui_setup=True)
        with self.assertRaises(RuntimeError):
            check_pe(header, 'x86', 'Setup.exe')
        struct.pack_into('<H', header, 220, 3)
        check_pe(header, 'x86', 'Setup.exe')
        with self.assertRaises(RuntimeError):
            check_pe(header, 'x86', 'Setup.exe', gui_setup=True)

    def test_archives_have_a_single_root_no_saved_progress_and_windows_attributes(self):
        with tempfile.TemporaryDirectory() as folder:
            for arch, season in game.SEASONS.items():
                target = Path(folder) / (arch + '.zip')
                game.write_archive(target, b'example', season)
                root = 'Мир  ' + season + '/'
                with zipfile.ZipFile(target) as src:
                    self.assertEqual(set(src.namelist()), {root + name for name in
                                     ('.neko-test-root', 'Game.exe', 'Data/Карта  01.txt')})
                    self.assertEqual(src.read(root + 'Data/Карта  01.txt'), season.encode())
                    self.assertEqual(src.read(root + 'Game.exe'), b'example')
                    for item in src.infolist():
                        self.assertEqual(item.create_system, 0)
                        self.assertEqual(item.external_attr, 0x20)
                        self.assertTrue(item.flag_bits & 0x800)
                with self.assertRaises(FileExistsError):
                    game.write_archive(target, b'different', season)
