"""Verify the offline video test controls and its observations without a running desktop."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / 'docs/validation'
sys.path.insert(0, str(ROOT / 'tools'))
import arch_video_desktop as desktop
import arch_video_desktop_guest as guest
import arch_video_desktop_report as report
import arch_video_test as trial


class VideoDesktop(unittest.TestCase):
    def test_quick_restart_missed_a_flash_despite_reaching_the_end(self):
        trial = json.loads((EVIDENCE / 'video-desktop-delay-2026-12-30.json').read_bytes())
        first = trial['boots'][0]
        self.assertEqual(len(report.monitor(first['graphics']['monitor'], False)), 8)
        states, capture = first['firefox']['states'], first['firefox']['monitor']
        self.assertEqual([states['end'][k] for k in ('ended', 'total', 'dropped')], [True, 240, 34])
        self.assertEqual((len(capture['pulses']), len(capture['flashes'])), (8, 7))
        with self.assertRaisesRegex(ValueError, 'eight distinct'):
            report.monitor(capture, True)
        with self.assertRaises(ValueError):
            report.validate(trial)

    def test_guest_payload_only_after_offline_vm_and_manifest_check(self):
        calls = []
        with patch.object(desktop.ui, 'check', side_effect=lambda _, line: calls.append(line)):
            desktop.deploy(None, 'a' * 32, 'files')
        self.assertIn('NekoVideoQA', calls[0])
        self.assertIn('a' * 32, calls[0])
        self.assertIn('test "$(ls /sys/class/net)" = lo', calls[0])
        self.assertIn('test "$(id -u)" = 1000', calls[0])
        self.assertEqual(len(calls), 1 + len(report.FILES))
        self.assertTrue(all('sha256sum -c' in line for line in calls))
        self.assertEqual(report.MONITOR, guest.MONITOR)
        self.assertEqual(guest.MEDIA, tuple('video/' + x for x in report.MEDIA))
        self.assertEqual(len(report.SOURCES), len(set(report.SOURCES)))
        self.assertIs(report, trial.verifier({'suite': 'video-desktop'}))
        self.assertIsNot(report, trial.verifier({'suite': 'video-codecs'}))

    def test_decoder_initialization_in_one_process_not_capability_advertisement(self):
        prefix = '[RDD 12: MediaSupervisor #1]: D/FFmpegVideo FFMPEG: '
        lines = [prefix + value for value in report.DECODER['events']]
        log = '\n'.join([lines[-1], *lines])
        self.assertEqual(guest.firefox_backend(log), report.DECODER)
        for invalid in [lines[-1], '\n'.join(lines[::-1]), '\n'.join(lines[:-1]),
                        log.replace('false', 'true'), log.replace('video/avc', 'video/av1'),
                        log + '\nVA-API FFmpeg init successful', log.replace('RDD', 'Child'),
                        '\n'.join([lines[0], *(line.replace('RDD 12', 'RDD 13') for line in lines[1:])])]:
            with self.subTest(log=invalid), self.assertRaises(ValueError):
                guest.firefox_backend(invalid)

    def test_split_capture_buffers_keep_the_whole_pulse_but_distinguish_channels(self):
        self.assertEqual(guest.clusters([(100, 0, 40), (202, 0, 48), (241, 1, 25), (530, 1, 30)], 200),
                         [[100, 202, 0, 48], [241, 241, 1, 25], [530, 530, 1, 30]])

    def test_markers_are_visible_and_synchronized_in_both_channels(self):
        def sample():
            return dict(area=[0, 0, 1280, 800], beacon=[978, 234], light_range=[91, 255],
                        audio_blocks=831, light_samples=410,
                        pulses=[[i * 1000 + 500, i * 1000 + 600, i % 2, 778] for i in range(8)],
                        flashes=[[i * 1000 + 530, i * 1000 + 630, 0, 255] for i in range(8)])
        self.assertEqual(report.monitor(sample(), True), [-30] * 8)
        for key, index, value in [
            ('pulses', 1, [1500, 1600, 0, 800]), ('flashes', 7, [7740, 7840, 0, 255]),
            ('pulses', 2, [2500, 2600, 0, 0]), ('flashes', 4, [4530, 4630, 0, 130]),
            ('pulses', 3, [3150, 3590, 1, 982]), ('beacon', 0, 0), ('light_range', 0, 255),
        ]:
            item = sample()
            item[key][index] = value
            with self.subTest(key=key, index=index), self.assertRaises(ValueError):
                report.monitor(item, True)
        item = sample()
        item['flashes'].pop()
        with self.assertRaises(ValueError):
            report.monitor(item, True)
