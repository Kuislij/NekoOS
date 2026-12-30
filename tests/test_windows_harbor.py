"""Replay both original Media Foundation programs and reject incomplete or mistimed results."""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import windows_harbor_report as report


class HarborReference(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = report.decode((ROOT / 'docs/validation/harbor-windows-2026-12-30.json').read_bytes())
        cls.clip = report.decode(cls.data['logs']['x86-Harbor'].splitlines()[1])

    def test_reference(self):
        results = report.validate(self.data)
        self.assertEqual((results['programs'], results['frames'], results['impulses']), (4, 960, 32))
        self.assertEqual(results['max_offset_ms'], 22)
        self.assertFalse(results['physical_output'])
        for key, _, _ in report.cases():
            clip = report.decode(self.data['logs'][key].splitlines()[1])
            self.assertEqual(clip['seek'], [120, 135, 45000000])
            self.assertEqual(clip['frames'], self.clip['frames'])
            self.assertEqual(clip['audio'], self.clip['audio'])
            self.assertEqual(clip['peaks'], self.clip['peaks'])

    def test_measurements_are_checked_even_after_rehash(self):
        for target, value in [
            ((0, 'bits'), 64), ((0, 'stream'), 1), ((1, 'frames', 47, 2), 46), ((1, 'frames', 0, 4), 170),
            ((1, 'frames', 136, 3), 105), ((1, 'frames', 2, 0), 0), ((1, 'audio', 2, 0), 0),
            ((1, 'audio', 0, 1), 0), ((1, 'seek', 1), 120), ((1, 'seek', 2), 40000000),
            ((2, 'query'), 1), ((2, 'after'), 0x39517c), ((3, 'position'), 0)
        ]:
            changed = copy.deepcopy(self.data)
            rows = list(map(report.decode, changed['logs']['x86-Harbor'].splitlines()))
            current = rows
            for key in target[:-1]:
                current = current[key]
            current[target[-1]] = value
            raw = ''.join(json.dumps(row, separators=(',', ':'))+'\n' for row in rows)
            changed['logs']['x86-Harbor'] = raw
            changed['host']['samples']['x86-Harbor']['log'] = report.sha(raw.encode('ascii'))
            with self.subTest(target=target), self.assertRaises(ValueError):
                report.validate(changed)

    def test_cannot_swap_channels_silence_a_tone_or_change_the_program(self):
        peaks = self.clip['peaks']
        for values in (
                [[i, r, l] for i, l, r in peaks],
                [[i, max(l, r), max(l, r)] for i, l, r in peaks],
                [v for v in peaks if v[0] < 7000], peaks[::-1]):
            with self.assertRaises(ValueError):
                report.audio(self.clip['audio'], values)
        for key in ('log', 'save', 'exe'):
            changed = copy.deepcopy(self.data)
            changed['host']['samples']['x64-Beacon'][key] = 'a' * 64
            with self.subTest(key=key), self.assertRaises(ValueError):
                report.validate(changed)

    def test_no_bias_subtraction_for_pts_or_impulse_lag(self):
        def delayed(ms):
            peaks = [[n+ms, l, r] for n, l, r in self.clip['peaks']]
            return report.decoded(dict(self.clip, peaks=peaks))
        self.assertEqual(delayed(18), [40] * 8)
        self.assertRaises(ValueError, delayed, 19)
        self.assertRaises(ValueError, delayed, -63)
        self.assertRaises(ValueError, report.decoded, dict(self.clip, frames=self.clip['frames'][:-1]))
