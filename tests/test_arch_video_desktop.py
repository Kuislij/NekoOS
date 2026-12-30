"""Verify the offline video test controls and its observations without a running desktop."""
import copy
import hashlib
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
    def test_paired_replays_keep_both_failures_and_the_same_video_and_template(self):
        baseline = None
        boots = set()
        for sample, expected in (('2cpu-a', None), ('4cpu-a', 84), ('4cpu-b', 87), ('2cpu-b', None)):
            data = json.loads((EVIDENCE / f'video-quick-{sample}-2026-12-30.json').read_bytes())
            bios, uefi = data['boots']
            common = [data[k] for k in ('inputs', 'template', 'probe', 'display', 'restart')]
            common += [bios['system'][k] for k in ('clip', 'versions', 'audio', 'size')]
            baseline = baseline or common
            self.assertEqual(common, baseline)
            self.assertEqual(data['cpus'], int(sample[0]))
            self.assertEqual(data['restart'], 'quick')
            self.assertFalse(data['physical_linux'])
            for record in (bios, uefi):
                self.assertNotIn(record['system']['boot'], boots)
                boots.add(record['system']['boot'])
            if expected is not None:
                result = report.validate(data)
                self.assertEqual(max(map(abs, result['audio_minus_screen_ms']['firefox'])), expected)
                continue
            with self.assertRaisesRegex(ValueError, 'eight distinct'):
                report.validate(data)
            capture = bios['firefox']['monitor']
            if sample == '2cpu-a':
                with self.assertRaisesRegex(ValueError, 'more than 200 ms'):
                    report.monitor(capture, True)
            else:
                self.assertEqual((len(capture['pulses']), len(capture['flashes'])), (8, 7))
                self.assertEqual(max(map(abs, report.monitor(bios['graphics']['monitor'], False))), 62)

    def test_quick_replay_rejects_mislabeled_runs(self):
        fast = json.loads((EVIDENCE / 'video-quick-4cpu-a-2026-12-30.json').read_bytes())
        result = report.validate(fast)
        self.assertEqual((result['cpus'], result['restart'], result['resume_ms'],
                          result['first_motion_callback_ms']), (4, 'quick', 450, 96))
        for key, value in (('restart', 'paused'), ('restart', 'unknown'), ('cpus', 2),
                           ('cpus', 4.0), ('cpus', 6), ('schema', 1)):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                report.validate(dict(fast, **{key: value}))
        for boot in fast['boots']:
            with self.subTest(boot=boot['firmware']), self.assertRaises(ValueError):
                report.boot(dict(boot, system=dict(boot['system'], cpus=2)), boot['firmware'], 4)
        legacy = dict(fast['inputs'])
        legacy[report.FILES['firefox.html']] = report.LEGACY_PAGE
        with self.assertRaises(ValueError):
            report.validate(dict(fast, inputs=legacy))

    def test_control_records_browser_time_after_the_host_pause_and_monitor_start(self):
        trial = json.loads((EVIDENCE / 'video-paused-2cpu-2026-12-30.json').read_bytes())
        result = report.validate(trial)
        self.assertEqual((result['restart'], result['cpus'], result['resume_ms']), ('paused', 2, 9521))
        self.assertGreater(result['resume_ms'], trial['boots'][0]['firefox']['idle_ms'])
        self.assertEqual(max(map(abs, result['audio_minus_screen_ms']['firefox'])), 86)
        with self.assertRaises(ValueError):
            report.validate(dict(trial, restart='quick'))

    def test_quick_replay_and_cpu_options_apply_only_to_desktop_boots(self):
        for options in (['--cpu', '--quick-replay'], ['--wsl-rtx3050', '--cpus', '4'],
                        ['--verify', 'saved.json', '--quick-replay'], ['--desktop', '--cpus', '1']):
            with self.subTest(options=options), patch.object(sys, 'argv', ['test-video', *options]), \
                    patch.object(sys, 'stderr'), patch.object(trial, 'run') as run, \
                    patch.object(trial, 'replay') as replay, self.assertRaises(SystemExit) as result:
                trial.main()
            self.assertEqual(result.exception.code, 2)
            run.assert_not_called()
            replay.assert_not_called()

    def test_quick_replay_arms_before_reset_and_never_uses_the_long_pause(self):
        calls = []

        def watch(_, action):
            calls.append(action)
            return {}

        with patch.object(desktop, 'observe', side_effect=watch), patch.object(desktop, 'wait_closed'), \
                patch.object(desktop, 'ui'), patch.object(desktop.controls, 'pointer'), \
                patch.object(desktop.time, 'sleep') as sleep, patch.object(desktop, 'vm') as vm:
            vm.qmp.key.side_effect = calls.append
            result = desktop.firefox(vm, lambda name: None, quick=True)
        i = calls.index('start-replay')
        self.assertEqual(calls[i:i + 6], ['start-replay', 'r', 'browser-reset', 'spc', 'browser-end', 'stop-replay'])
        self.assertNotIn('settled', result['states'])
        self.assertIsNone(result['idle_ms'])
        sleep.assert_called_once_with(.55)

    def test_browser_clock_separates_resume_from_the_first_advancing_frame_callback(self):
        # Exercise only the time boundaries here. Desktop captures use real page observations.
        original = json.loads((EVIDENCE / 'video-desktop-2026-12-30.json').read_bytes())['boots'][0]['firefox']
        for restart, low, high in [('quick', 1, 600), ('paused', 8000, 20000)]:
            row = copy.deepcopy(original)
            states = row['states']
            if restart == 'quick':
                row['idle_ms'] = None
                del states['settled']
            for point in states.values():
                point.update(resume=None, motion=None)
            for delay in (low, high):
                for stage in ('end', 'exit'):
                    states[stage].update(resume=delay, motion=55)
                self.assertEqual(report.firefox(row, restart)['resume'], delay)
            for key, value in (('resume', low - 1), ('resume', high + 1), ('resume', True),
                               ('motion', None), ('motion', -1), ('motion', 8001)):
                altered = copy.deepcopy(row)
                for stage in ('end', 'exit'):
                    altered['states'][stage][key] = value
                with self.subTest(restart=restart, key=key, value=value), self.assertRaises(ValueError):
                    report.firefox(altered, restart)
            for stage, key in (('exit', 'motion'), ('exit', 'resume'), ('reset', 'motion')):
                altered = copy.deepcopy(row)
                altered['states'][stage][key] = high - 1 if key == 'resume' else 54
                with self.subTest(restart=restart, stage=stage, key=key), self.assertRaises(ValueError):
                    report.firefox(altered, restart)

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

    def test_two_boot_capture_matches_the_generated_files_and_screen_hashes(self):
        data = json.loads((EVIDENCE / 'video-desktop-2026-12-30.json').read_bytes())
        codecs = json.loads((EVIDENCE / 'video-cpu-2026-12-30.json').read_bytes())
        checks = report.validate(data)
        self.assertEqual(checks['thunar'], 2)
        self.assertEqual(data['probe'], codecs['probe'])
        bios = data['boots'][0]
        for mode, name in (('auto', 'h264'), ('cpu', 'h264'), ('high10', 'high10')):
            self.assertEqual(bios['graphics'][mode]['sha256'], codecs['measurements']['software'][name]['sha256'])
        for key in ('file', 'summary', 'paused', 'fallback', 'browser'):
            png = (EVIDENCE / f'video-desktop-{key}-2026-12-30.png').read_bytes()
            self.assertEqual(hashlib.sha256(png).hexdigest(), bios['shots'][key])
            self.assertEqual([int.from_bytes(png[i:i + 4], 'big') for i in (16, 20)], [1280, 800])

    def test_reports_must_prove_the_playback_path_and_distinct_boot(self):
        original = json.loads((EVIDENCE / 'video-desktop-2026-12-30.json').read_bytes())
        for path, value in [
            ('network', 0), ('physical_linux', True), ('display.0', 800),
            (('template', 'system-template.img'), '2' * 64),
            ('inputs', {}),
            ('boots.1.system.boot', original['boots'][0]['system']['boot']),
            ('boots.1.system.clip', '4' * 64), ('boots.1.thunar.window.player', 'wine'),
            ('boots.1.system.handlers.video/mp4', 'other.desktop'), ('boots.1.thunar.full.fullscreen', False),
            ('boots.0.system.audio.monitor', 'input'), ('boots.0.system.audio.volume.0', 0),
            ('boots.0.graphics.high10.player.pixel', 'yuv420p'), ('boots.0.graphics.high10.player.seeks', 0),
            ('boots.0.graphics.auto.player.decoders', ['nvdec']), ('boots.0.graphics.auto.player.ao', 'null'),
            ('boots.0.graphics.auto.player.sync_p95_ms', 600), ('boots.0.graphics.cpu.requested', 'auto'),
            ('boots.0.firefox.idle_ms', 600), ('boots.0.firefox.states.settled.time', 2000),
            ('boots.0.firefox.states.settled.ready', 2), ('boots.0.firefox.decoder.accelerated', True), ('boots.0.firefox.decoder.events', []),
            ('boots.0.firefox.states.seek.time', 0), ('boots.0.firefox.states.exit.fullscreen', True),
            ('boots.0.firefox.states.end.dropped', 300), ('boots.0.firefox.states.end.presented', 0),
            ('boots.0.firefox.states.end.error', 3),
        ]:
            changed = copy.deepcopy(original)
            obj = changed
            *fields, field = path.split('.') if isinstance(path, str) else path
            for name in fields:
                obj = obj[int(name) if name.isdecimal() else name]
            obj[int(field) if field.isdecimal() else field] = value
            with self.subTest(path=path), self.assertRaises(ValueError):
                report.validate(changed)
