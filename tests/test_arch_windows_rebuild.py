"""Validate native artifact identity, compiler removal and benchmark controls."""
from copy import deepcopy
from pathlib import Path
import json
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_windows_desktop as desktop
import arch_windows_kit as kit
import arch_windows_rebuild as native

REPORT = ROOT / 'docs/validation/windows-native-viewer-2026-12-28.json'
DATA = json.loads(REPORT.read_bytes())
REFERENCE = json.loads((REPORT.parent / 'windows-reference-2026-12-28.json').read_bytes())


class NativeBuild(unittest.TestCase):
    def test_artifacts_match_signed_package_pins_and_desktop(self):
        native.verify(DATA['native'])
        desktop.verify(DATA['events'], REFERENCE, True)
        before = DATA['runner']['native_source']
        self.assertEqual(before['packages'], {name: sha for name, _, sha in kit.BUILD_PACKAGES.values()})
        self.assertEqual(set(before['inputs']), set(native.FILES))
        self.assertEqual(DATA['boots'], ['bios', 'uefi'])
        self.assertEqual(DATA['result'], 'passed')

    def test_incomplete_pairs_unremoved_compiler_or_floor_rss_is_invalid(self):
        samples = DATA['native']
        for field, value in (('planner_sha256', '0' * 64), ('compiler_removed', False),
                             ('base', samples[1]['base'][1:]), ('fork_kib', 1000000),
                             ('planner', [[1, 0]] * 10)):
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                bad = deepcopy(samples)
                bad[1][field] = value
                native.verify(bad)

    def test_build_rejects_mixed_archive_dates_and_root(self):
        with self.assertRaisesRegex(RuntimeError, 'pinned'):
            kit.signatures(REPORT, older=True, compiler=True)
        for key, value in (('uid', 0), ('offline', False), ('rustc', 'unknown')):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                bad = deepcopy(DATA['native'])
                bad[0][key] = value
                native.verify(bad)


if __name__ == '__main__':
    unittest.main()
