"""Verify the Wine provenance chain and damage handling without executing third-party code."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_harbor_build as build


class MediaBuild(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.info = json.loads((ROOT / 'docs/validation/harbor-clock-build-2026-12-30.json').read_text())

    def test_exact_module_pair(self):
        build.validate(self.info)
        self.assertEqual(hashlib.sha256((ROOT / build.PATCH).read_bytes()).hexdigest(), build.PATCH_SHA)
        self.assertEqual(hashlib.sha256((ROOT / build.CLOCK).read_bytes()).hexdigest(), build.CLOCK_SHA)
        self.assertEqual(set(build.MODULES), {'control', 'neko'})
        self.assertEqual(len(build.PARTS), 5)
        for name in build.PARTS:
            self.assertNotEqual(build.MODULES['control'][name], build.MODULES['neko'][name])

    def test_reader_unchanged_but_incomplete_for_clock_comparison(self):
        reader = json.loads((ROOT / 'docs/validation/harbor-build-2026-12-30.json').read_text())
        for variant in build.MODULES:
            self.assertEqual(reader['modules'][variant], {p: build.MODULES[variant][p] for p in build.READER})
        with self.assertRaises(ValueError):
            build.validate(reader)

    def test_reject_changed_recipe_signer_compiler_or_component(self):
        for key in self.info:
            with self.subTest(key=key):
                broken = copy.deepcopy(self.info)
                if key == 'modules':
                    broken[key]['neko'][build.PARTS[0]] = broken[key]['control'][build.PARTS[0]]
                elif key == 'toolchain':
                    broken[key]['packages']['mingw-w64-gcc']['signer'] = '0'*40
                else:
                    broken[key] += '1'
                with self.assertRaises(ValueError):
                    build.validate(broken)

    def test_existing_cache_is_checked_without_network(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            folder = path / 'source'
            folder.mkdir()
            (folder / 'PKGBUILD').write_bytes(b'wrong')
            with patch.object(build.sp, 'run', side_effect=AssertionError('unexpected process')):
                with self.assertRaises((ValueError, RuntimeError)):
                    build.source_archive(path, path, True)
                with self.assertRaises((ValueError, RuntimeError)):
                    build.source_archive(path, path, False)

    def test_reject_same_metadata_with_other_files(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root / 'build.json').write_text(json.dumps(self.info))
            for variant in build.MODULES:
                for part in build.PARTS:
                    file = root / variant / part
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_bytes(b'wrong')
            with self.assertRaises((ValueError, RuntimeError)):
                build.published(root)


if __name__ == '__main__':
    unittest.main()
