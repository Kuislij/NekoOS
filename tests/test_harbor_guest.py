import base64
import contextlib
import gzip
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_harbor as entry
import arch_harbor_audio as cable
import arch_harbor_guest as recorder
import arch_harbor_kit as kit
import arch_harbor_plan as plan
import arch_harbor_signals as signals
import arch_harbor_vm as guest


class ArchivedSignals(unittest.TestCase):
    def test_strict_single_member_and_bound(self):
        body = b'Z' * 4096
        blob = gzip.compress(body, mtime=0)
        self.assertEqual(entry.unpack(blob, len(body)), body)
        with self.assertRaises(ValueError):
            entry.unpack(blob, len(body) - 1)
        for invalid in (body, blob[:-1], blob + b'x', blob * 2, blob[:-8] + bytes(8)):
            with self.subTest(length=len(invalid)), self.assertRaises(ValueError):
                entry.unpack(invalid, len(body))

    def test_archive_replays_the_same_data_and_retains_source_checks(self):
        raw = ROOT / 'docs/validation/harbor-windows-2026-12-30.json'
        original = entry.verify(raw, None)
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / 'trial.json.gz'
            blob = gzip.compress(raw.read_bytes(), mtime=0)
            path.write_bytes(blob)
            with patch.object(entry.report, 'sources') as verify:
                replay = entry.verify(path, 'a' * 40)
            verify.assert_called_once()
            self.assertEqual(verify.call_args.args[1], 'a' * 40)
            self.assertEqual(replay, dict(original, checked_git=True, compressed_sha256=entry.report.sha(blob)))
            path.write_bytes(gzip.compress(b'{"suite":1,"suite":2}'))
            with self.assertRaisesRegex(ValueError, 'Повторяющееся поле'):
                entry.verify(path, None)


class RecorderStatus(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        change = patch.object(recorder, 'BASE', Path(area.name))
        change.start()
        self.addCleanup(change.stop)
        self.key, self.step = 'x86-Beacon', 'switch'
        _, self.logs = recorder.folders(self.key, self.step)
        self.logs.mkdir(parents=True)

    def test_warning_is_not_terminal_and_success_waits_for_atomic_result(self):
        (self.logs / 'listen.log').write_text('playback warning\n')

        def delayed(ready, label, timeout):
            self.assertFalse(ready())
            self.assertTrue((self.logs / 'stop').exists())
            recorder.write(self.logs / 'signals.json', {'complete': True})
            self.assertTrue(ready())
        with patch.object(recorder, 'wait_for', side_effect=delayed):
            self.assertEqual(recorder.monitor(self.key, self.step, False), {'complete': True})

    def test_real_worker_failure_keeps_the_cause_and_never_opens_missing_result(self):
        with (self.logs / 'listen.log').open('w') as stream, contextlib.redirect_stderr(stream), \
                patch.object(recorder, 'listen_output', side_effect=ValueError('Corked stream after move')), \
                self.assertRaises(SystemExit):
            recorder.record_output(self.key, self.step)
        self.assertIn('Corked stream after move', (self.logs / 'listen.log').read_text())
        self.assertFalse((self.logs / 'signals.json').exists())
        result = recorder.monitor(self.key, self.step, False)
        self.assertEqual(result, {'monitor_failure': 'Corked stream after move'})
        with patch.object(guest.ui, 'line', return_value=''), patch.object(guest, 'unpack', return_value=result), \
                self.assertRaisesRegex(RuntimeError, r'x86-Beacon/switch .*Corked stream after move'):
            guest.observe(None, 'stop', self.key, self.step)

    def test_readiness_failure_wins_and_untrusted_log_text_stays_in_guest(self):
        (self.logs / 'listen.log').write_text('x' * 10000 + '\nValueError: /private/file\n')
        (self.logs / 'ready').touch()
        (self.logs / 'listen.failed').touch()
        with patch.object(recorder, 'spawn'):
            self.assertEqual(recorder.monitor(self.key, self.step, True), {'monitor_failure': 'Recorder failed'})
        with patch.object(guest.ui, 'line', return_value=''), \
                patch.object(guest, 'unpack', return_value={'monitor_failure': '/private/file'}), \
                self.assertRaisesRegex((ValueError, RuntimeError), 'Unexpected recorder diagnostic'):
            guest.observe(None, 'record', self.key, self.step)

    def test_dead_worker_does_not_invent_samples_or_consume_the_deadline_twice(self):
        with patch.object(recorder, 'wait_for', side_effect=RuntimeError('No recorder')) as waited:
            self.assertEqual(recorder.monitor(self.key, self.step, False),
                             {'monitor_failure': 'Recorder did not finish'})
            self.assertEqual(waited.call_count, 1)


class StreamRoute(unittest.TestCase):
    def setUp(self):
        self.sinks = [dict(name=name, index=i, properties={'object.id': str(i + 10),
                                                          'object.serial': str(i + 200)})
                      for name, i in ((recorder.PRIMARY, 58), (recorder.SECONDARY, 57))]
        self.src = dict(index=134, sink=58, corked=False, properties={'object.id': '80', 'object.serial': '146'})
        self.dest = dict(self.src, sink=57)

    def simulate(self, *samples):
        remaining = iter(samples)

        def fake(*args):
            if args == ('pactl', '-f', 'json', 'list', 'sinks'):
                return json.dumps(self.sinks)
            if args == ('pactl', '-f', 'json', 'list', 'sink-inputs'):
                return json.dumps(next(remaining))
            self.assertEqual(args, ('pw-metadata', '-n', 'default', '80', 'target.object', '257', 'Spa:Id'))
            return ''
        with patch.object(recorder, 'command', side_effect=fake) as command:
            data = recorder.move_output()
            self.assertEqual(sum(call.args[0] == 'pw-metadata' for call in command.call_args_list), 1)
            return data

    def test_move_the_exact_node_to_the_sink_serial_then_wait_for_actual_routing(self):
        result = self.simulate([self.src], [self.src], [self.dest])
        self.assertEqual(result, dict(before=recorder.PRIMARY, after=recorder.SECONDARY, stream=134))

    def test_no_acknowledgement_without_the_original_live_stream(self):
        for sample, failure in (([], 'No stream'), ([self.src, self.dest], 'Multiple streams'),
                                ([dict(self.dest, corked=True)], 'Corked stream'),
                                ([dict(self.dest, index=2)], 'replaced'),
                                ([dict(self.dest, properties={'object.id': '80', 'object.serial': '155'})],
                                 'replaced')):
            with self.subTest(sample=sample), self.assertRaisesRegex(ValueError, failure):
                self.simulate([self.src], sample)

    def test_never_guess_a_pipewire_identity_or_move_an_unrelated_device(self):
        for value in (None, '0', '-1', '14x', '4294967295', 57, True):
            self.sinks[1]['properties']['object.serial'] = value
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'Invalid PipeWire identity'):
                self.simulate([self.src])
        self.sinks[1]['name'] = 'another-device'
        with self.assertRaisesRegex(ValueError, 'Wrong output pair'):
            self.simulate([self.src])

    def test_same_sink_until_timeout_is_still_a_failure(self):
        def timeout(check, label, seconds):
            self.assertEqual(seconds, 1.5)
            self.assertFalse(check())
            raise RuntimeError('No ' + label)
        with patch.object(recorder, 'wait_for', side_effect=timeout), self.assertRaisesRegex(
                RuntimeError, 'No audio route change'):
            self.simulate([self.src], [self.src])


class HarborGuest(unittest.TestCase):
    def test_only_explicit_guest_arguments(self):
        for args in (['--guest', 'kit'], ['--clip', '--tide', 'dir'], ['--timeout', '123', '--clip'],
                     ['--modules', 'dir', '--reference', 'a'], ['--clip', '--download'],
                     ['--guest', 'kit', '--modules', 'dir', '--cache', 'cache', '--tide', 't', '--timeout', '0']):
            with self.subTest(args=args), patch.object(sys, 'argv', ['arch_harbor.py'] + args), \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                entry.main()
            self.assertEqual(exc.exception.code, 2)

    def test_untrusted_serial_records(self):
        def pack(value):
            return base64.b64encode(zlib.compress(value)).decode()

        self.assertEqual(guest.unpack(pack(b'{"ok":1}')), {'ok': 1})
        for payload in [pack(b'{"a":1,"a":2}'), pack(b'{}')[:-3], pack(b' ' * 400000 + b'{}'),
                        base64.b64encode(zlib.compress(b'{}') + b'extra').decode()]:
            with self.subTest(payload=payload[:20]), self.assertRaises((ValueError, zlib.error)):
                guest.unpack(payload)

    def test_each_control_changes_only_its_target(self):
        self.assertEqual(plan.VARIANTS['repeat'], 'neko')
        self.assertEqual(set(plan.hashes()), set(plan.SOURCES))
        self.assertEqual(len(plan.references()), 2)
        for part in kit.build.PARTS:
            source = 'neko' if part in kit.build.READER else 'control'
            self.assertEqual(kit.PROFILES['reader'][part], kit.PROFILES[source][part])
            self.assertEqual(len({kit.PROFILES[v][part] for v in ('stock', 'control', 'neko')}), 3)
        self.assertEqual([kit.phase(n) for n in ('wine', 'ntsync-autoload', 'gst-plugins-good',
                                                'gst-libav', 'alsa-utils')],
                         ['wine', 'wine', 'demux', 'codecs', 'output'])

    def test_only_playback_and_fresh_private_sink(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name).resolve()
            disk = folder / 'vm.qcow2'
            wav = folder / 'output.wav'
            args = [disk, folder / 'q.sock', '0'*32, folder / 'check.iso', wav]
            with patch.object(guest.vm, 'acceleration', return_value=['-accel', 'kvm', '-cpu', 'host']):
                cmd = guest.command(*args)
            self.assertEqual(cmd[cmd.index('-nic')+1], 'none')
            self.assertEqual(cmd[cmd.index('-smp')+1], str(plan.PLATFORM['vcpus']))
            self.assertEqual(sum(f.startswith('hda-output,') for f in cmd), 2)
            self.assertFalse(any('duplex' in f for f in cmd))
            self.assertEqual([cmd[i+1].split(',')[0] for i, f in enumerate(cmd) if f == '-audiodev'],
                             ['none', 'wav'])
            wav.touch()
            with self.assertRaises(ValueError):
                guest.command(*args)

    def test_namespace_pid_needs_the_actual_executable(self):
        with tempfile.TemporaryDirectory() as name:
            exe = Path(name) / 'Harbor.exe'
            exe.touch()
            info = exe.stat()
            dev = ':'.join(f'{n:02x}' for n in (os.major(info.st_dev), os.minor(info.st_dev)))
            row = f'1000-2000 r--p 00000000 {dev} {info.st_ino} /game/Harbor.exe'
            self.assertTrue(cable.image_mapping(row, exe, info))
            for bad in (row + ' (deleted)', row.replace(dev, 'ff:ff'), row.replace('Harbor', 'Beacon'),
                        row.replace(' /game/', ' /other/'), row.replace(f' {info.st_ino} ', ' 0 ')):
                self.assertFalse(cable.image_mapping(bad, exe, info))

    def test_unknown_profile_cannot_start_an_install(self):
        for phase, variant in [('audio', 'stock'), ('wine', 'reader/../stock')]:
            with self.assertRaises(ValueError):
                guest.install(None, '0'*32, dict(sha256='a'*64, checksums='b'*64), phase, variant)


class Signals(unittest.TestCase):
    area = [114, 140, 640, 360]

    def movie(self, lag=0, switch=False):
        lights = [[t, 255 if 500 <= t % 1000 < 600 else 90] for t in range(0, 8000, 10)]
        audio = [[], []]
        for t in range(0, 8000, 10):
            tone = 500 <= (t-lag) % 1000 < 600
            sink = int(switch and t >= 3000)
            for i, out in enumerate(audio):
                levels = [0, 0]
                if tone and i == sink:
                    levels[t//1000 % 2] = 3300
                out.append([t, *levels])
        change = dict(at=2720, completed=2930, stream=73, before=signals.PRIMARY,
                      after=signals.SECONDARY) if switch else None
        return dict(area=self.area, beacon=[603, 237], lights=lights, audio=audio, change=change)

    def test_no_recentering_skipped_flashes_or_swapped_speakers(self):
        self.assertFalse(signals.analyze(self.movie(-100), self.area, 'run')['failures'])
        self.assertEqual(signals.analyze(self.movie(110), self.area, 'run')['failures'], ['sync'])
        lost = self.movie()
        lost['lights'] = [r for r in lost['lights'] if not 2500 <= r[0] < 2600]
        self.assertIn('lights', signals.analyze(lost, self.area, 'run')['failures'])
        wrong = self.movie()
        for row in wrong['audio'][0]:
            row[1:] = row[1:][::-1]
        self.assertIn('stereo', signals.analyze(wrong, self.area, 'run')['failures'])

    def test_switch_moves_the_same_sound_after_three_tones(self):
        movie = self.movie(switch=True)
        stats = signals.analyze(movie, self.area, 'switch')
        self.assertEqual(stats['counts'], [3, 5])
        self.assertFalse(stats['failures'])
        movie['change']['completed'] = 3710
        self.assertIn('switch', signals.analyze(movie, self.area, 'switch')['failures'])
        movie['change']['before'] = signals.SECONDARY
        with self.assertRaises(ValueError):
            signals.analyze(movie, self.area, 'switch')

    def test_pause_must_be_silent_on_both_outputs(self):
        movie = self.movie()
        movie['audio'] = [[[t, 0, 0] for t in range(0, 1200, 10)] for _ in range(2)]
        signals.analyze(movie, self.area, 'again')
        movie['audio'][1][3][1] = 1
        with self.assertRaises(ValueError):
            signals.analyze(movie, self.area, 'again')

    def test_no_tone_before_the_grant(self):
        peaks = [[n*1000+500, *([4000, 0] if not n % 2 else [0, 4000])] for n in range(8)]
        data = dict(frames=384000, before=44, after=44, sha256='d'*64, peaks=peaks)
        self.assertEqual(len(signals.dedicated(data)), 8)
        data['after'] = 192000
        with self.assertRaises(ValueError):
            signals.dedicated(data)


if __name__ == '__main__':
    unittest.main()
