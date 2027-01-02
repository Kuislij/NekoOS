"""Playback proof must cover the visible interval, decoder identity, controls and restart."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_video_test as trial
import arch_video_window as window
import arch_video_window_guest as guest
import arch_video_window_report as report


class WindowEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = ROOT / 'docs/validation/video-wsl-window-2027-01-02.json'
        cls.evidence = json.loads(path.read_text())

    def test_return_and_fallback_are_separate_visible_playbacks(self):
        self.assertIs(trial.verifier(self.evidence), report)
        summary = report.validate(self.evidence)
        self.assertTrue(summary['resumed_nvdec'] and summary['fallback'])
        self.assertFalse(summary['physical_linux'] or summary['host_display'] or summary['audio_output'])
        self.assertEqual([r['decoder'] for r in summary['runs']], ['no', 'nvdec-copy', 'no', 'nvdec-copy'])
        self.assertTrue(all(200 <= r['observed_frames'] <= 240 for r in summary['runs']))
        self.assertEqual([bool(r['peak_decode']) for r in summary['runs']], [False, True, False, True])

    def test_disallow_claims_outside_the_lab_and_mismatched_programs(self):
        for key in ('physical_linux', 'host_display', 'audio', 'network', 'idle_cuda_context'):
            data = deepcopy(self.evidence)
            data['platform'][key] = not data['platform'][key]
            with self.subTest(key=key), self.assertRaises(ValueError):
                report.validate(data)
        for key, entry in (('bridge', 'libnvcuvid.so.1'), ('inputs', report.GUEST),
                           ('host_tools', 'Xvfb'), ('inputs', 'arch/graphics/scene/usage.rs')):
            data = deepcopy(self.evidence)
            data[key][entry] = ''
            with self.subTest(key=entry), self.assertRaises(ValueError):
                report.validate(data)
        data = deepcopy(self.evidence)
        data['probe'] = '0' * 64
        with self.assertRaises(ValueError):
            report.validate(data)

    def test_cannot_promote_a_replay_or_a_null_output(self):
        for change in (
                lambda r: r.pop(),
                lambda r: r.__setitem__(3, r[1]),
                lambda r: r[3].update(cost=r[1]['cost']),
                lambda r: r[3].update(display=r[1]['display']),
                lambda r: r[2].update(sha256=r[1]['sha256']),
                lambda r: r[2].update(method='no'),
                lambda r: r[2]['player'].update(decoders=['nvdec-copy']),
                lambda r: r[1]['player'].update(vo='null'),
                lambda r: r[0]['player'].update(ao='pipewire'),
                lambda r: r[1]['player'].update(end='stop'),
                lambda r: r[3].update(interval=[0, 10000000000])):
            data = deepcopy(self.evidence)
            change(data['measurements']['runs'])
            with self.subTest(line=change.__code__.co_firstlineno), self.assertRaises(ValueError):
                report.validate(data)

    def test_telemetry_needs_real_samples_during_playback_and_quiet_controls(self):
        for idx, mutation in (
                (0, lambda s: s[8].__setitem__(2, None)),
                (0, lambda s: s[8].__setitem__(2, 1)),
                (2, lambda s: s[15].__setitem__(1, 1)),
                (2, lambda s: s[15].__setitem__(2, 1)),
                (1, lambda s: s.__delitem__(slice(6, 12))),
                (3, lambda s: s.__delitem__(slice(None, 6))),
                (3, lambda s: s.__delitem__(slice(-6, None)))):
            data = deepcopy(self.evidence)
            mutation(data['measurements']['runs'][idx]['cost']['samples'])
            with self.subTest(line=mutation.__code__.co_firstlineno), self.assertRaises(ValueError):
                report.validate(data)
        data = deepcopy(self.evidence)
        for row in data['measurements']['runs'][1]['cost']['samples']:
            row[2] = int(row[0] < 900)
        with self.assertRaisesRegex(ValueError, 'sustained'):
            report.validate(data)

    def test_bad_pixels_and_bad_clock_do_not_count_as_video(self):
        frames = self.evidence['measurements']['runs'][0]['display']
        for pos, byte in ((0, 0), (3, 0), (7, 130), (14, 255)):
            raw = bytearray.fromhex(frames[0][1])
            raw[pos] = byte
            with self.subTest(pos=pos), self.assertRaises(ValueError):
                report.scanout([[frames[0][0], raw.hex()], *frames[1:]], 9000)
        for rows in (frames[:-12], frames[12:], frames[:110], frames[:8] + frames[8:9] + frames[8:],
                     frames[:24] + frames[38:], [r for r in frames if not 15 <= report.marker(bytes.fromhex(r[1]))[0] <= 17],
                     [[i, raw] for i, (_, raw) in enumerate(frames)],
                     [[1, frames[0][1]], [1, frames[1][1]], *frames[2:]]):
            with self.subTest(size=len(rows)), self.assertRaises(ValueError):
                report.scanout(rows, 9000)
        self.assertIsNone(report.marker(bytes.fromhex(frames[0][1])[:14]))
        self.assertIsNone(report.marker(bytes.fromhex(frames[0][1])[:6] + b'\xff' * 9))

    def test_strip_absolute_clock_and_exclude_samples_between_players(self):
        record = dict(runs=[dict(cost={'wall_us': 8000001}, interval=[ns, ns + 8000000000])
                            for ns in (1000000000, 10000000000)])
        rows = [(0, 'old'), (1200000000, 'one'), (9900000000, 'gap'), (10201000000, 'two')]
        result = window.match(deepcopy(record), rows, 0, 20000000000)
        self.assertEqual([r['display'] for r in result['runs']], [[[200, 'one']], [[201, 'two']]])
        self.assertTrue(all('interval' not in r for r in result['runs']))
        for lower, upper in ((2000000000, 20000000000), (0, 17000000000)):
            with self.assertRaises(ValueError):
                window.match(deepcopy(record), rows, lower, upper)
        record['runs'][1]['interval'] = [8000000000, 16000000000]
        with self.assertRaises(ValueError):
            window.match(record, rows, 0, 20000000000)

    @patch.object(guest.ct, 'CDLL')
    def test_monitoring_context_released_even_when_the_player_fails(self, library):
        driver = library.return_value
        for name in ('cuInit', 'cuDeviceGet', 'cuDevicePrimaryCtxRetain', 'cuDevicePrimaryCtxRelease_v2'):
            getattr(driver, name).return_value = 0
        with self.assertRaisesRegex(RuntimeError, 'player'):
            with guest.primary_context():
                raise RuntimeError('player')
        driver.cuDevicePrimaryCtxRelease_v2.assert_called_once()
        driver.cuDevicePrimaryCtxRetain.return_value = 1
        with self.assertRaisesRegex(ValueError, 'retain'):
            with guest.primary_context():
                self.fail('ran without measurement context')
        driver.cuDevicePrimaryCtxRelease_v2.assert_called_once()
