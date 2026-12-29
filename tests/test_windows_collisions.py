"""Independent event and registry namespace tests."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import windows_collisions as col

REFERENCE = ROOT / 'docs/validation/collisions-windows-2026-12-29.json'


class Windows(unittest.TestCase):
    def setUp(self):
        self.ref = json.loads(REFERENCE.read_bytes())

    def test_controls_prove_detection_before_a_shared_signal_or_write(self):
        self.assertEqual(col.check_reference(self.ref, ROOT), self.ref['documents'])
        for index, wrong in ((1, 0), (2, 74), (3, 66), (8, 0), (9, False)):
            data = copy.deepcopy(self.ref)
            data['steps'][index]['exit'] = wrong
            with self.subTest(index=index), self.assertRaises(ValueError):
                col.check_reference(data, ROOT)

    def test_same_name_in_windows_was_only_the_negative_control(self):
        self.ref['independent'] = 'same-names'
        with self.assertRaises(ValueError):
            col.check_reference(self.ref, ROOT)

    def test_reject_crossed_sources_and_unreviewed_bytes(self):
        data = copy.deepcopy(self.ref)
        data['fixture']['sources']['gauge/gauge.c'] = 'a' * 64
        with self.assertRaises(ValueError):
            col.check_reference(data, ROOT)
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            (path / 'manifest.json').write_text(json.dumps(self.ref['fixture']))
            (path / 'x64/kit').mkdir(parents=True)
            for program in col.APPROVED:
                (path / 'x64/kit' / program).write_bytes(b'changed')
            with self.assertRaises(ValueError):
                col.fixture(path, ROOT)


if __name__ == '__main__':
    unittest.main()
