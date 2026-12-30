import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import windows_tide_report as clock


class Clock(unittest.TestCase):
    def setUp(self):
        self.raw = (ROOT / clock.REFERENCE).read_bytes()
        self.runs = json.loads(self.raw)['observations']
        self.first = self.runs['x86'][0]
        self.rows = {row[0]: row for row in self.first['observations']}

    def test_reference(self):
        self.assertEqual(clock.sha((ROOT / clock.SOURCE).read_bytes()), clock.SOURCE_SHA)
        cases = clock.windows(self.raw)
        self.assertEqual(set(cases), {'x86-1', 'x86-2', 'x64-1', 'x64-2'})
        self.assertEqual(sum(r['observations'] for r in cases.values()), 547)
        with self.assertRaises(ValueError):
            clock.windows(self.raw + b'\n')

    def test_end_and_pause_failures_remain_distinct(self):
        self.rows['written'][3] = 10
        self.rows['still'][3] -= 480
        self.rows['done'][3] = 95999
        self.rows['reset'][3] = 1
        self.assertEqual(clock.trial(self.first, 'x86')['failures'],
                         ['before-start', 'backwards', 'pause', 'end', 'reset'])

    def test_one_frame_limit_before_rounding(self):
        rows = self.first['observations']
        self.assertEqual(rows[3][0], 'playing')
        # 1600 frames at 48 kHz is exactly one 30 fps video frame.
        rows[3][1:4] = [rows[2][2], rows[2][2], 1600]
        self.assertNotIn('ahead', clock.trial(self.first, 'x86')['failures'])
        rows[3][3] += 1
        self.assertIn('ahead', clock.trial(self.first, 'x86')['failures'])

    def test_wrong_order_overlap_truncation_or_architecture(self):
        with self.assertRaises(ValueError):
            clock.trial(self.first, 'x64')
        for field, value in ((0, 'still'), (1, 0), (2, True), (3, 5.0)):
            with self.subTest(field=field):
                row = self.rows['playing']
                old, row[field] = row[field], value
                with self.assertRaises(ValueError):
                    clock.trial(self.first, 'x86')
                row[field] = old
        self.runs['x86'].pop()
        with self.assertRaises(ValueError):
            clock.assess(self.runs)

    def test_require_the_original_exe_and_winmm(self):
        cases = {arch: [dict(data=run, program=clock.BINARIES[arch],
                             libraries=['winmm.dll']) for run in rows]
                 for arch, rows in self.runs.items()}
        self.assertEqual(clock.assess(cases, guest=True), clock.windows(self.raw))
        cases['x86'][0]['libraries'].pop()
        with self.assertRaises(ValueError):
            clock.assess(cases, guest=True)
        cases['x86'][0]['libraries'].append('winmm.dll')
        cases['x64'][1]['program'] = clock.BINARIES['x86']
        with self.assertRaises(ValueError):
            clock.assess(cases, guest=True)
