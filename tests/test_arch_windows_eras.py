"""Do not promote classification, or a run of another build, to native compatibility."""
from pathlib import Path
from unittest.mock import patch
import json
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_windows_eras as eras

RECORDS = ROOT / 'docs/validation'
DESKTOP = RECORDS / 'windows-viewer-2026-12-28.json'
DATA = RECORDS / 'windows-generations-2026-12-28.json'


class HistoricalMedia(unittest.TestCase):
    def test_recorded_media_and_provenance(self):
        report = eras.vm.read_json(DATA)
        reference = eras.vm.read_json(eras.REFERENCE)
        self.assertEqual(report['catalog_sha256'], eras.vm.sha256_file(eras.CATALOG))
        for key, file in (('reference', eras.REFERENCE), ('runner', eras.RUNNER), ('desktop', DESKTOP)):
            self.assertEqual(report['evidence'][key], eras.vm.sha256_file(file))
        viewer = eras.report_input(DESKTOP, reference)
        eras.desktop.verify(viewer['events'], reference, True)
        self.assertEqual(report['planner_sha256'], viewer['runner']['with_planner']['files']['neko']['sha256'])
        eras.runner.verify_runner(eras.report_input(eras.RUNNER, reference)['events'], reference)
        entries = eras.vm.read_json(eras.CATALOG)['entries']
        self.assertEqual(len(set(x['target'] for x in entries)), 6)
        for item, row in zip(entries, report['results'], strict=True):
            self.assertEqual(item['material'], row['material'])
            self.assertEqual(item['target'], row['target'])
            if 'observed' in row:
                self.assertEqual(row['observed']['sha256'], item.get('member_sha256', item['sha256']))
                self.assertEqual(row['observed']['machine'], item['architecture'])
                self.assertIs(row['observed']['can_launch'], False)
                self.assertEqual(row['windows_reference'], 'missing')
        self.assertEqual(report['counts'], {'compared': 1, 'local-only': 1, 'identified-only': 3,
                                           'original-media-required': 1})

    def test_changed_media_is_rejected_before_planning(self):
        with tempfile.TemporaryDirectory() as name, patch.object(eras, 'inspect') as inspect:
            root = Path(name)
            item = eras.vm.read_json(eras.CATALOG)['entries'][1]
            with (root / item['material']).open('xb') as f:
                f.truncate(item['size'])
            with self.assertRaisesRegex(RuntimeError, 'Unexpected original'):
                eras.collect(root, DATA, DESKTOP)
            inspect.assert_not_called()

    def test_wrong_report_is_not_a_reference(self):
        reference = eras.vm.read_json(eras.REFERENCE)
        for key, value in (('result', 'running'), ('remote', True), ('boots', ['bios']),
                           ('reference_sha256', '0' * 64), ('binaries', {})):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as name:
                path = Path(name) / 'invalid.json'
                data = eras.vm.read_json(DESKTOP)
                data[key] = value
                path.write_text(json.dumps(data))
                with self.assertRaisesRegex(RuntimeError, 'Wrong reference'):
                    eras.report_input(path, reference)


if __name__ == '__main__':
    unittest.main()
