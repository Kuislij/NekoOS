import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import arch_openttd as scenario
import arch_openttd_kit as kit
from arch_report import replay_bytes


class Archive(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        self.cache = self.root / 'cache'
        self.out = self.root / 'out'
        self.cache.mkdir()
        self.out.mkdir()
        self.sample = self.cache / 'data.zip'
        self.sample.write_bytes(b'input')
        spec = ('sample/data.zip', 5, hashlib.sha256(b'input').hexdigest(),
                hashlib.md5(b'input', usedforsecurity=False).hexdigest(),
                hashlib.sha1(b'input', usedforsecurity=False).hexdigest())
        recipes = patch.object(kit, 'INPUTS', (spec,))
        recipes.start()
        self.addCleanup(recipes.stop)

    def test_pinned_local_file_without_network_or_execution(self):
        with patch.object(kit.subprocess, 'run', side_effect=AssertionError):
            entries = kit.stage(self.cache, self.out)
        self.assertEqual(list(entries), ['data.zip'])
        self.assertEqual((self.out / 'data.zip').read_bytes(), b'input')
        self.assertFalse(os.access(self.out / 'data.zip', os.X_OK))
        with self.assertRaises(ValueError):
            kit.stage(self.cache, self.out)

    def test_wrong_bytes_links_and_missing_input_stop_before_any_download(self):
        with patch.object(kit.subprocess, 'run', side_effect=AssertionError):
            self.sample.write_bytes(b'wrong')
            with self.assertRaises(ValueError):
                kit.stage(self.cache, self.out, download=True)
            self.sample.unlink()
            with self.assertRaises(ValueError):
                kit.stage(self.cache, self.out)
            self.sample.symlink_to(self.root / 'other')
            with self.assertRaises(OSError):
                kit.stage(self.cache, self.out, download=True)
        self.assertFalse(list(self.out.iterdir()))

    def test_invalid_fresh_download_never_becomes_a_cached_file(self):
        self.sample.unlink()

        def fake(argv, **kwargs):
            self.assertEqual(argv[-1], kit.ORIGIN + 'sample/data.zip')
            Path(argv[argv.index('--output') + 1]).write_bytes(b'wrong')
        with patch.object(kit.subprocess, 'run', side_effect=fake), self.assertRaises(ValueError):
            kit.stage(self.cache, self.out, download=True)
        self.assertFalse(self.sample.exists())
        self.assertFalse(list(self.out.iterdir()))


class Report(unittest.TestCase):
    def test_preflight_has_no_game_result_and_keeps_both_denials(self):
        bundle = scenario.bundle
        pinned = bundle.reviewed(scenario.vm.ROOT, bundle.VERSION)
        setup, zip_hash = [spec[2] for spec in kit.INPUTS[:2]]
        extractor = dict(zip=zip_hash, files=146, exe=kit.EXE, bytes=18909520, execute_bit=False,
                         basesets={k: v[1] for k, v in kit.BASESETS.items()})
        doc = dict(schema=1, suite='openttd-preflight', result='observed',
                   inputs={Path(url).name: dict(url=kit.ORIGIN + url, bytes=size, sha256=sha)
                           for url, size, sha, _, _ in kit.INPUTS},
                   sources=dict.fromkeys(scenario.SOURCES, 'a'*64),
                   images=dict.fromkeys(scenario.vm.IMAGE_NAMES, 'b'*64),
                   captures=dict.fromkeys(('setup', 'limit'), 'c'*64),
                   package=dict(filename=pinned['package'], **pinned['builds'][0][pinned['package']]),
                   checks={'download': dict(archive=zip_hash, setup=setup),
                           'setup': dict(refused=True, sha256=setup, session=False,
                                         reason='Найдена заявка повышенных прав'),
                           'limit': dict(refused=True, sha256=kit.EXE, session=False, reason='16 МиБ на файл'),
                           'close-limit': {'closed': True}, 'close-setup': {'closed': True}, 'extract': extractor},
                   admin=False, network=False, game_tested=False)
        doc['images']['packages.lock'] = bundle.BASE

        def read():
            return replay_bytes(json.dumps(doc).encode(), scenario.validate)
        self.assertFalse(read()['game_tested'])
        for row, key, value in ((doc, 'game_tested', True), (doc['checks']['setup'], 'refused', 1),
                                (extractor, 'exe', '0'*64), (doc['checks']['limit'], 'session', True),
                                (doc['package'], 'sha256', '1'*64), (doc, 'network', True),
                                (doc, 'account', 'unrelated')):
            with self.subTest(key=key), patch.dict(row, {key: value}), self.assertRaises(ValueError):
                read()


if __name__ == '__main__':
    unittest.main()
