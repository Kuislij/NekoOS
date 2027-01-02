"""An update with audio and video must retain the real driver gate and its own evidence."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_driver_report as report
import arch_driver_video as media
import arch_driver_trial as driver


class VideoControls(unittest.TestCase):
    def test_recorded_two_cpu_measurements_remain_rejected(self):
        failed = json.loads((ROOT / 'docs/validation/driver-playback-2cpu-failed-2027-01-02.json').read_bytes())
        self.assertEqual(failed['result'], 'incomplete')
        self.assertEqual(len(failed['boots']), 13)
        with self.assertRaises(ValueError):
            report.validate(failed, video=True)
        for tag in media.TAGS:
            system = failed['video'][tag]['system']
            self.assertEqual(system['cpus'], 2)
            self.assertEqual(system['clip'], failed['video']['first-base']['system']['clip'])
        for tag in ('first-base', 'manual'):
            media.desktop.playback(failed['video'][tag], 2, 'paused')
        updated = failed['video']['first-update']
        self.assertEqual(updated['system']['versions']['firefox'], '157.0-1')
        self.assertEqual(updated['firefox']['states']['end']['dropped'], 24)
        for player in ('graphics', 'firefox'):
            with self.assertRaisesRegex(ValueError, 'eight distinct'):
                media.desktop.monitor(updated[player]['monitor'], player == 'firefox')

    def test_cpu_count_is_scoped_to_sessions_with_a_playback_device(self):
        manager = object.__new__(driver.DriverManager)
        manager.report = dict(schema=3)
        self.assertTrue(all(manager.boot_cpus(tag) == 2 for tag in report.BOOTS))
        manager.report = dict(schema=4, platform=dict(playback_cpus=4))
        for tag in report.VIDEO_BOOTS:
            self.assertEqual(manager.boot_cpus(tag), 4 if tag in media.TAGS else 2)
