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
import arch_openttd_upgrade as upgrade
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
        for key in ('saved', 'restored', 'continued'):
            with self.subTest(frame=key):
                check_frame(self, self.data['captures'][key], f'openttd-boot-{key}')


class OpenTTDUpgrade(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (SAMPLES / 'openttd-upgrade-2026-12-31.json').read_bytes()
        cls.data = json.loads(cls.raw)

    def test_validate_three_boots_without_launching_anything(self):
        with patch.object(upgrade.vm, 'Guest', side_effect=AssertionError('unexpected boot')):
            summary = replay_bytes(self.raw, upgrade.validate)
        self.assertEqual(summary['versions'], ['0.1.0-5', '0.1.0-6', '0.1.0-5'])
        self.assertEqual((summary['boots'], summary['saves']), (3, 3))

    def test_unrelated_or_incomplete_predecessor_cannot_enable_upgrade(self):
        component = self.data['components']['old']
        invalid = deepcopy(component)
        invalid['public']['release.tsv.sig'] = 'QUJD'
        for prior in (invalid, {}, self.data['components']['new'], dict(component, base='e'*64),
                      dict(component, predecessor='a'*64), component['trust']['release.tsv']):
            with self.subTest(wrong=type(prior).__name__):
                with self.assertRaises((ValueError, RuntimeError)):
                    upgrade.bundle.stage(ROOT, None, None, version=upgrade.NEW, previous_release=prior)

    def test_cannot_restore_an_old_profile_or_claim_another_updater(self):
        original, candidate, rollback = self.data['boots']
        first = self.data['records']['original']
        later = self.data['records']['candidate']
        for fields, value in (
            (('admin',), True),
            (('portable',), False),
            (('network',), True),
            (('components', 'new', 'predecessor'), 'e'*64),
            (('components', 'old', 'trust', 'release.tsv'), 'e'*64),
            (('components', 'new', 'inputs', 'compat/windows/desktop/control.rs'), 'f'*64),
            (('media', 'new'), self.data['media']['old']),
            (('records', 'candidate', 'version'), first['version']),
            (('records', 'candidate', 'checks'), [v for v in later['checks'] if v != 'cancel']),
            (('records', 'candidate', 'captures'), {}),
            (('records', 'candidate', 'shortcut', 'exe'), '0'*64),
            (('records', 'rollback', 'shortcut', 'sha256'), '0'*64),
            (('records', 'rollback', 'parents', 'data'), first['files']['data']),
            (('records', 'rollback', 'parents', 'system'), later['files']['system']),
            (('records', 'rollback', 'files'), later['files']),
            (('boots', 2, 'boot'), original['boot']),
            (('boots', 2, 'off'), 1),
            (('boots', 2, 'accept', 'confirmed'), False),
            (('boots', 2, 'live'), original['save']),
            (('boots', 2, 'review', 'profile'), 'a'*64),
            (('boots', 2, 'stored'), original['leave']),
            (('boots', 2, 'again', 'trips3.sav'), candidate['again']['trips2.sav']),
            (('boots', 2, 'leave', 'files'), rollback['live']),
            (('captures', 'returned', 'date'), self.data['captures']['saved']['date']),
            (('captures', 'returned', 'income'), self.data['captures']['saved']['income']),
            (('captures', 'resumed', 'finances'), self.data['captures']['returned']['finances']),
        ):
            with self.subTest(path=fields):
                data = deepcopy(self.data)
                target = data
                for field in fields[:-1]:
                    target = target[field]
                target[fields[-1]] = value
                with self.assertRaises((ValueError, RuntimeError)):
                    replay_bytes(json.dumps(data).encode(), upgrade.validate)

    def test_check_newest_progress_on_screen(self):
        for key in ('saved', 'restored', 'continued', 'returned', 'resumed'):
            with self.subTest(frame=key):
                check_frame(self, self.data['captures'][key], f'openttd-upgrade-{key}')
        for stage, name in (('candidate', 'update'), ('candidate', 'finder'), ('rollback', 'review')):
            path = SAMPLES / f'openttd-upgrade-{stage}-{name}-2026-12-31.png'
            self.assertEqual(screen.digest(path.read_bytes()), self.data['records'][stage]['captures'][name])


def check_frame(self, row, prefix):
    w, h = screen.SIZE
    stride = 3*w + 1
    png = (SAMPLES / f'{prefix}-2026-12-31.png').read_bytes()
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
