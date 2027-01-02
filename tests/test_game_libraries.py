"""Read-only discovery for a private Steam fixture, without an account or a client."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'games/airootfs/usr/local/lib/nekoos/apps'))
import game_sources as source


def vdf(value):
    """Emit the small subset used by the fixtures, including escaped paths."""
    def pair(k, v):
        key = json.dumps(k, ensure_ascii=False)
        if isinstance(v, dict):
            return key + '\n{\n' + ''.join(pair(a, b) for a, b in v.items()) + '}\n'
        return key + ' ' + json.dumps(v, ensure_ascii=False) + '\n'
    return ''.join(pair(k, v) for k, v in value.items())


class SteamMounts(unittest.TestCase):
    def test_only_mounted_local_drives_with_an_unambiguous_root(self):
        def probe(name, content):
            return source.local_mount(Path(name), (Path('/run/media/test'), Path('/mnt')), io.BytesIO(content))

        media = b'72 35 8:32 / /run/media/test/Games\\0402 rw shared:42 - ext4 /dev/example rw\n'
        nas = b'73 72 0:240 / /run/media/test/Games\\0402/nas rw - nfs remote:/ rw\n'
        path = '/run/media/test/Games 2'
        self.assertEqual(probe(path + '/steamapps', media + nas), (Path(path), os.makedev(8, 32)))
        for location, data in (
                (path, media * 2), (path, media.replace(b'ext4', b'autofs')),
                (path + '/nas/folder', media + nas), (path + 'a', media), ('/mnt/games', media),
                ('/run/media/different/disk', media.replace(b'test', b'different')),
                ('/mnt/c', b'10 1 0:94 / /mnt/c rw - 9p drvfs rw\n')):
            with self.subTest(path=location), self.assertRaises(ValueError):
                probe(location, data)

    def test_wrong_volume_symlinks_and_foreign_paths_are_not_scanned(self):
        with tempfile.TemporaryDirectory() as h:
            root = Path(h)
            home, drive = root / 'home', root / 'volume'
            home.mkdir()
            path = drive / 'Games'
            (path / 'steamapps').mkdir(parents=True)
            (drive / 'alias').symlink_to('Games')
            device = drive.stat().st_dev
            with patch.object(source, 'external_volume', return_value=(drive, device)):
                with source.steamapps(home, path) as folder:
                    self.assertTrue(os.path.samestat(os.fstat(folder), (path / 'steamapps').stat()))
                with self.assertRaises((ValueError, OSError)), source.steamapps(home, drive / 'alias'):
                    self.fail('Alias accepted')
                with self.assertRaises(ValueError), source.owned_directory(drive, 'new', True, volume=device):
                    self.fail('Creation on external volume')
            self.assertFalse((drive / 'new').exists())
            with patch.object(source, 'external_volume', return_value=(drive, device + 1)):
                with self.assertRaises(ValueError), source.steamapps(home, path):
                    self.fail('Different device')
            with patch.object(source.os, 'open', wraps=os.open) as opening:
                with self.assertRaises(ValueError), source.steamapps(home, Path('/etc')):
                    self.fail('Unrelated path')
                opening.assert_not_called()


class SteamLibraries(unittest.TestCase):
    def setUp(self):
        try:
            import vdf as parser
        except ImportError:
            self.skipTest('The offline gaming VM provides python-vdf')
        self.assertTrue(parser.loads)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.main = self.home / source.STEAM
        self.extra = self.home / 'Игры 2'
        for root in (self.main, self.extra):
            (root / 'steamapps').mkdir(parents=True)
        self.registry = self.main / 'steamapps/libraryfolders.vdf'
        self.one = self.add(self.main, '11', 'B', '7')
        self.two = self.add(self.extra, '22', 'A', '8')

    def add(self, root, key, name, build):
        row = dict(appid=key, name=name, buildid=build, LastOwner='private', installdir='unrelated')
        (root / 'steamapps' / f'appmanifest_{key}.acf').write_text(vdf(dict(AppState=row)), encoding='utf-8')
        return dict(id=key, name=name, build=build)

    def register(self, *roots):
        rows = {str(i): {'path': str(path), 'apps': {'12345': '4'}, 'contentid': 'private'}
                for i, path in enumerate(roots)}
        self.registry.write_text(vdf(dict(libraryfolders=rows)), encoding='utf-8-sig')

    def test_two_formats_deletion_and_no_metadata_leak(self):
        self.assertEqual(source.local_games(self.home), ([self.one], False))
        self.register(self.main, self.extra, self.extra)
        before = self.registry.read_bytes()
        with patch.object(source.http.client, 'HTTPSConnection', side_effect=AssertionError), \
                patch.object(source, 'manifest', wraps=source.manifest) as manifest:
            self.assertEqual(source.local_games(self.home), ([self.two, self.one], False))
            self.assertEqual(manifest.call_count, 2)
        self.assertEqual(self.registry.read_bytes(), before)
        self.registry.write_text(vdf({'LibraryFolders': {'ContentStatsID': 'ignored', '1': str(self.extra)}}))
        self.assertEqual(source.local_games(self.home), ([self.two, self.one], False))
        self.extra.rename(self.home / 'unplugged')
        self.assertEqual(source.local_games(self.home), ([self.one], True))

    def test_conflicting_builds_never_use_scan_order(self):
        self.register(self.extra)
        self.add(self.extra, '11', 'B', '7')
        self.assertEqual(source.local_games(self.home), ([self.two, self.one], False))
        self.add(self.extra, '11', 'B', '8')
        third = self.home / 'Library3'
        (third / 'steamapps').mkdir(parents=True)
        self.add(third, '11', 'B', '7')
        for roots in ((third, self.extra), (self.extra, third)):
            self.register(*roots)
            self.assertEqual(source.local_games(self.home), ([self.two], True))

    def test_do_not_follow_links_or_unregistered_paths(self):
        link = self.home / 'alias'
        link.symlink_to(self.extra)
        for root in (link, self.home / '..' / self.home.name / self.extra.name, 'relative', '/etc', '/'):
            self.register(root)
            with self.subTest(root=root):
                self.assertEqual(source.local_games(self.home), ([self.one], True))
        self.register(self.extra)
        self.extra.chmod(0o777)
        self.assertEqual(source.local_games(self.home), ([self.one], True))
        self.extra.chmod(0o700)
        moved = self.registry.rename(self.home / 'registry')
        self.registry.symlink_to(moved)
        self.assertEqual(source.local_games(self.home), ([self.one], True))

    def test_broken_registration_and_global_limits(self):
        for content in (b'\xff', b'x' * (source.MAX_FILE+1),
                        b'"libraryfolders"\n{\n"0" "x"\n"0" "y"\n}\n',
                        b'"libraryfolders"\n{\n"1"\n{\n"apps" "private"\n}\n}\n'):
            self.registry.write_bytes(content)
            self.assertEqual(source.local_games(self.home), ([self.one], True))
        self.register(*[self.home / str(i) for i in range(20)])
        paths, skipped = source.library_paths(self.home)
        self.assertTrue(skipped)
        self.assertEqual(len(paths), source.MAX_LIBRARIES)
        self.register(self.extra)
        for i in range(6000, 6511):
            self.add(self.main, str(i), 'Aux', '1')
        games, skipped = source.local_games(self.home)
        self.assertTrue(skipped)
        self.assertEqual(len(games), 512)
        self.assertNotIn(self.two, games)


if __name__ == '__main__':
    unittest.main()
