"""Recheck the observed game and its unscaled desktop captures without starting a guest."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_openttd_roundtrip as route
import arch_openttd_screen as screen
from arch_report import replay_bytes

SAMPLES = ROOT / 'docs/validation'


class OpenTTDRoute(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (SAMPLES / 'openttd-boot-2026-12-31.json').read_bytes()
        cls.data = json.loads(cls.raw)

    def test_replay_is_offline(self):
        with patch.object(route.vm, 'Guest', side_effect=AssertionError('unexpected boot')):
            summary = replay_bytes(self.raw, route.validate)
        self.assertEqual((summary['boots'], summary['games'], summary['files']), (2, 1, 2))
        self.assertFalse(summary['audio'])
        self.assertFalse(summary['physical_gpu'])

    def test_changed_evidence(self):
        first, second = self.data['boots']
        for fields, value in (
            (('network',), True),
            (('audio',), True),
            (('physical_gpu',), True),
            (('images', 'packages.lock'), 'a'*64),
            (('sources', route.sound.trial.PATCH), '1'*64),
            (('preflight', 'setup', 'session'), True),
            (('boots', 0, 'review', 'sha256'), '2'*64),
            (('boots', 0, 'review', 'tree'), '2'*64),
            (('boots', 0, 'running', 'private'), False),
            (('boots', 0, 'switch', 'thunar'), False),
            (('boots', 0, 'back', 'fullscreen'), [0, 0, 1280, 778]),
            (('boots', 0, 'save', 'trips.sav', 'bytes'), True),
            (('boots', 0, 'off'), 1),
            (('boots', 1, 'boot'), first['boot']),
            (('boots', 1, 'stored', 'profile'), '9'*64),
            (('boots', 1, 'review', 'save'), route.EMPTY),
            (('boots', 1, 'accept', 'confirmed'), False),
            (('boots', 1, 'live'), {}),
            (('boots', 1, 'again', 'trips2.sav'), first['save']['trips.sav']),
            (('boots', 1, 'leave', 'files'), second['live']),
            (('captures', 'restored', 'date'), '9'*64),
            (('captures', 'restored', 'finances'), '9'*64),
            (('captures', 'continued', 'income'), self.data['captures']['saved']['income']),
        ):
            with self.subTest(path=fields):
                data = deepcopy(self.data)
                target = data
                for field in fields[:-1]:
                    target = target[field]
                target[fields[-1]] = value
                with self.assertRaises(ValueError):
                    replay_bytes(json.dumps(data).encode(), route.validate)

    def test_figures_match_the_recorded_frames(self):
        w, h = screen.SIZE
        stride = 3*w + 1
        for key in ('saved', 'restored', 'continued'):
            row = self.data['captures'][key]
            png = (SAMPLES / f'openttd-boot-{key}-2026-12-31.png').read_bytes()
            self.assertEqual(screen.digest(png), row['png'])
            # windows_wind_pixels.png writes a single IDAT and an unfiltered RGB8 row per line.
            self.assertEqual(png[37:41], b'IDAT')
            decoder = zlib.decompressobj()
            raw = decoder.decompress(png[41:-16], stride*h+1)
            self.assertTrue(decoder.eof and not decoder.unused_data)
            self.assertEqual(len(raw), stride*h)
            self.assertFalse(any(raw[::stride]))
            rgb = b''.join(raw[i+1:i+stride] for i in range(0, len(raw), stride))
            self.assertEqual(screen.observe(rgb), {k: row[k] for k in route.FIGURES})
            black = bytearray(rgb)
            # Blank out the positive sign while preserving the number and currency.
            for y in range(128, 137):
                at = 3*(y*w+546)
                black[at:at+27] = b'\x84'*27
            self.assertIsNone(screen.income(black))


if __name__ == '__main__':
    unittest.main()
