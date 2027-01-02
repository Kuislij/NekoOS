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


class ManagedVideo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads((ROOT / 'docs/validation/driver-playback-2027-01-02.json').read_bytes())

    def test_video_cycle_is_distinct_from_the_failure_suite(self):
        normal = json.loads((ROOT / 'docs/validation/driver-hybrid-2027-01-02.json').read_bytes())
        with self.assertRaises(ValueError):
            report.validate(self.data)
        with self.assertRaises(ValueError):
            report.validate(normal, video=True)
        summary = report.validate(self.data, video=True)
        self.assertEqual((summary['boots'], summary['desktop_checks'], summary['documents']), (13, 8, 3))
        self.assertEqual((summary['recoveries'], summary['controls']), (0, 0))
        self.assertFalse(summary['physical'] or summary['accelerated'])
        self.assertEqual(summary['archives'], 113)
        results = summary['video']
        self.assertEqual(results['thunar'], 4)
        self.assertFalse(results['host_audio'] or results['hardware_decode'])
        self.assertEqual(set(results['sessions']), {'first-base', 'first-update', 'manual'})
        for row in results['sessions'].values():
            self.assertEqual(set(row['mpv_drops']), {'auto', 'cpu', 'high10'})
            for player in ('mpv', 'firefox'):
                self.assertEqual(len(row['audio_minus_screen_ms'][player]), 8)
        self.assertEqual(normal['kit']['plans'], self.data['kit']['plans'])
        self.assertTrue({row['boot'] for row in self.data['boots']}.isdisjoint(
            row['boot'] for row in normal['boots']))

    def test_tied_to_real_boot_and_signature_checks(self):
        for change in (
                lambda d: d.update(schema=3),
                lambda d: d.update(refused=[]),
                lambda d: d['sources'].pop('tools/arch_driver_video.py'),
                lambda d: d['sources'].pop('tools/arch_video_desktop_guest.py'),
                lambda d: d['platform'].update(network='user'),
                lambda d: d['platform'].update(playback_cpus=True),
                lambda d: d['platform'].update(playback_cpus=2),
                lambda d: d['boots'].pop(-2),
                lambda d: d['boots'][-1].update(shutdown=False),
                lambda d: d['boots'][-2].update(renderer='GPU'),
                lambda d: d['verified']['after'].update(checked=36),
                lambda d: d['adapters'].update(after=['10de:25a2=nvidia']),
                lambda d: d['documents']['repeat'].update(home='0' * 36),
                lambda d: d['selections']['manual'].update(generation=d['selections']['first-update']['generation']),
                lambda d: d['history'].update(sequence=1),
                lambda d: d['video']['repeat']['system'].update(boot=d['boots'][0]['boot'])):
            data = deepcopy(self.data)
            change(data)
            with self.subTest(line=change.__code__.co_firstlineno), self.assertRaises(ValueError):
                report.validate(data, video=True)

    def test_movie_handler_and_both_players_are_checked_after_rollback(self):
        for change in (
                lambda v: v.pop('repeat'),
                lambda v: v['manual'].update(firmware='uefi'),
                lambda v: v['manual']['system'].update(cpus=2),
                lambda v: v['first-update']['system']['versions'].update(firefox='156.0.1-1'),
                lambda v: v['manual']['system']['versions'].update(wireplumber='0.5.18-1'),
                lambda v: v['manual'].update(before=v['first-update']['before'], after=v['first-update']['after']),
                lambda v: v['manual']['system'].update(clip='f' * 64),
                lambda v: v['repeat']['system']['handlers'].update({'video/mp4': 'other.desktop'}),
                lambda v: v['repeat']['thunar']['full'].update(fullscreen=False),
                lambda v: v['manual']['firefox']['decoder'].update(process='Parent'),
                lambda v: v['first-update']['firefox']['decoder'].update(accelerated=True),
                lambda v: v['manual']['graphics']['auto']['player'].update(ao='null'),
                lambda v: v['manual']['graphics']['high10'].update(sha256='f' * 64),
                lambda v: v['manual']['graphics']['high10']['player'].update(decoders=['nvdec-copy']),
                lambda v: v['first-update']['graphics']['monitor']['flashes'].pop(),
                lambda v: v['first-update']['firefox']['monitor']['pulses'][2].__setitem__(2, 1),
                lambda v: v['manual']['graphics'].update(monitor=v['first-base']['graphics']['monitor']),
                lambda v: v['manual']['firefox'].update(monitor=v['first-update']['firefox']['monitor'])):
            data = deepcopy(self.data)
            change(data['video'])
            with self.subTest(line=change.__code__.co_firstlineno), self.assertRaises(ValueError):
                report.validate(data, video=True)

    def test_boot_devices_cannot_capture_input_or_connect_to_host_audio(self):
        first, second = media.Playback(), media.Playback()
        self.assertNotEqual(first.token, second.token)
        devices = first.devices(None)
        self.assertIn('none,id=neko-audio0', devices)
        self.assertEqual([arg.split(',')[0] for arg in devices if arg.startswith('hda-')], ['hda-output'])
        self.assertIn('type=1,product=NekoVideoQA,version=' + first.token, devices)
        self.assertNotIn('-nic', devices)
        self.assertNotIn('-drive', devices)
