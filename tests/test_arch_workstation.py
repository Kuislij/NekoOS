"""Replay the wired Xfce and playback observations, including failed variants."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_workstation as probe


class WaveCapture(unittest.TestCase):
    def test_explicit_codec_route_needs_two_unmuted_stereo_amplifiers(self):
        route = dict(profiles=['neko-qemu-hda.conf'] * 2, ports=['neko-qemu-hda'] * 2,
                     amplifiers=[[74, 74], [74, 74]])
        probe.check_route(route)
        for key, bad in (('ports', ['analog-output', 'neko-qemu-hda']), ('profiles', ['default.conf'] * 2),
                         ('amplifiers', [[128, 128], [74, 74]]), ('amplifiers', [[74, 73], [74, 74]]),
                         ('amplifiers', [[74, 74]]), ('amplifiers', [[0, 0], [74, 74]])):
            with self.subTest(key=key, bad=bad), self.assertRaises(RuntimeError):
                probe.check_route({**route, key: bad})

    def test_padding_does_not_change_the_rms_and_onset_stays_visible(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / 'capture.wav'
            path.touch()
            empty = probe.samples(path, 44)
            self.assertEqual(empty, dict(frames=0, peak=0, rms=0, audible_frames=0))
            with wave.open(str(path), 'wb') as stream:
                stream.setnchannels(2)
                stream.setsampwidth(2)
                stream.setframerate(44100)
                stream.writeframes(struct.pack('<hh', 32000, -32000) * 127)
                stream.writeframes(bytes(4 * 19) + struct.pack('<hh', 120, -120) * 31 + bytes(4 * 11))
            self.assertEqual(probe.samples(path, 44 + 127 * 4),
                             dict(frames=61, peak=120, rms=120, audible_frames=31))
            self.assertEqual(probe.samples(path, 44)['peak'], 32000)
            path.write_bytes(path.read_bytes() + b'x')
            with self.assertRaises(RuntimeError):
                probe.samples(path, 44)
            path.write_bytes(b'bad')
            with self.assertRaises(RuntimeError):
                probe.samples(path, 44)

    def test_documented_command_and_invalid_timeout_do_not_boot_a_vm(self):
        result = subprocess.run(['bash', 'os', 'arch', 'test-settings', '--help'], cwd=ROOT, timeout=10,
                                capture_output=True, text=True, check=True)
        self.assertIn('--timeout', result.stdout)
        result = subprocess.run(['bash', 'os', 'arch', 'test-settings', '--timeout', '0'], cwd=ROOT, timeout=10,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn('positive timeout', result.stderr)


class DesktopEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = json.loads((ROOT / 'docs/validation/desktop-settings-2026-12-29.json').read_bytes())

    def test_hardware_claims_are_separate_from_virtual_playback(self):
        self.assertEqual(self.report['result'], 'passed')
        self.assertEqual(self.report['wifi'], 'not-tested')
        self.assertEqual(self.report['physical_audio'], 'not-tested')
        probe.verify_result(self.report)

    def test_initial_playback_and_rollback_on_both_initramfs_images(self):
        import arch_input

        results = ROOT / 'docs/validation'
        templates = set()
        documents = set()
        for variant in ('stock', 'short'):
            def read(name):
                return json.loads((results / f'{name}-routing-{variant}-2026-12-29.json').read_bytes())

            keys, audio = read('input'), read('workstation')
            self.assertEqual(keys['template'], audio['template'])
            self.assertEqual(audio['schema'], 3)
            self.assertEqual((keys['result'], audio['result']), ('passed', 'passed'))
            self.assertEqual(set(keys['profiles']), {'plain', 'managed'})
            for profile in keys['profiles'].values():
                arch_input.verify_points(profile)
                documents.add(profile['reopened']['sha256'])
            probe.verify_result(audio)
            templates.add(audio['template'])
            silenced = deepcopy(audio)
            first = silenced['logins'][0]['playback']['first']['pcm'][0]
            first.update(audible_frames=0, peak=0, rms=0)
            with self.assertRaises(RuntimeError):
                probe.verify_result(silenced)
        self.assertEqual(len(templates), 2)
        self.assertEqual(len(documents), 1)

    def test_locked_session_on_fresh_rebooted_upgraded_and_restored_disks(self):
        evidence = ROOT / 'docs/validation'
        before = json.loads((evidence / 'desktop-lock-before-2026-12-29.json').read_bytes())
        screenshot = evidence / 'desktop-lock-before-2026-12-29.png'
        self.assertIn('NEKO_LOCK_ACTION 1', before['observed'])
        self.assertEqual(hashlib.sha256(screenshot.read_bytes()).hexdigest(), before['screenshot'])
        result = json.loads((evidence / 'desktop-lock-2026-12-29.json').read_bytes())
        self.assertEqual(result['schema'], 2)
        self.assertNotEqual(before['template'], result['template'])
        self.assertEqual(result['result'], 'passed')
        probe.verify_result(result)
        for i in range(4):
            with self.subTest(login=i):
                changed = deepcopy(result)
                del changed['logins'][i]['lock']['cancelled']
                with self.assertRaises(RuntimeError):
                    probe.verify_result(changed)

    def reject(self, edits):
        for index, keys, value in edits:
            with self.subTest(stage=index, path=keys):
                changed = deepcopy(self.report)
                row = changed['logins'][index]
                for key in keys[:-1]:
                    row = row[key]
                row[keys[-1]] = value
                with self.assertRaises(RuntimeError):
                    probe.verify_result(changed)

    def test_screen_lock_must_survive_cancel_and_restore_the_same_session(self):
        state = dict(session='100', editor='250', note='a' * 64)
        data = {stage: dict(state, dialog=stage in ('prompt', 'again'),
                            active=stage not in ('beforelock', 'unlocked'))
                for stage in ('beforelock', 'locked', 'prompt', 'cancelled', 'again', 'unlocked')}
        probe.check_lock(data, state['note'])
        for stage, key, value in (('locked', 'active', False), ('prompt', 'dialog', False),
                                  ('cancelled', 'active', False), ('again', 'dialog', False),
                                  ('unlocked', 'session', '200'), ('unlocked', 'editor', '300'),
                                  ('unlocked', 'note', 'b' * 64), ('unlocked', 'active', True)):
            with self.subTest(stage=stage, key=key):
                bad = deepcopy(data)
                bad[stage][key] = value
                with self.assertRaises(RuntimeError):
                    probe.check_lock(bad, state['note'])
        with self.assertRaises(RuntimeError):
            probe.check_lock({}, state['note'])

    def test_silent_first_output_stays_in_the_incomplete_report(self):
        samples = deepcopy(self.report['logins'][0]['playback'])
        samples['first']['pcm'][0] = dict(frames=44100, peak=0, audible_frames=0, rms=0)
        capture = mock.Mock()
        capture.play.side_effect = [samples[k] for k in ('first', 'quiet', 'loud', 'muted', 'again')]
        row = {}
        with mock.patch.object(probe, 'observe'), mock.patch.object(probe.time, 'sleep'), \
                self.assertRaisesRegex(RuntimeError, 'Insufficient PCM on the active output at first'):
            probe.playback(None, capture, row)
        self.assertEqual(row['playback'], samples)

    def test_a_volume_label_is_not_proof_of_audible_sound(self):
        audio = self.report['logins'][0]['playback']
        self.reject([
            (0, ['playback', 'quiet', 'pcm'], audio['loud']['pcm']),
            (0, ['playback', 'muted', 'pcm'], audio['loud']['pcm']),
            (0, ['playback', 'again', 'pcm'], audio['muted']['pcm']),
            (0, ['playback', 'first', 'pcm'], audio['again']['pcm']),
            (0, ['playback', 'loud', 'volume'], 55),
            (1, ['session', 'sound', 'default'], probe.FIRST),
            (2, ['session', 'services', 'pipewire'], 'failed'),
            (3, ['playback', 'pcm'], audio['muted']['pcm']),
        ])

    def test_renewed_dhcp_dns_and_offline_document_are_all_required(self):
        self.reject([
            (0, ['disconnected', 'route'], True),
            (0, ['reconnected', 'dhcp'], 'not-tested'),
            (1, ['link', 'dns'], 'not-tested'),
            (2, ['link', 'https'], 'skipped'),
            (3, ['document', 'previous'], '0' * 64),
            (3, ['document', 'document'], self.report['logins'][2]['document']['document']),
        ])

    def test_new_logins_require_unchanged_settings_and_an_actual_upgrade_and_return(self):
        rows = self.report['logins']
        self.reject([
            (0, ['configured', 'scale'], 1.0),
            (1, ['settings', 'shortcuts'], ['alt_shift']),
            (1, ['settings', 'us_ru'], False),
            (1, ['session', 'boot'], rows[0]['session']['boot']),
            (2, ['settings', 'actual_dpi'], 96),
            (2, ['settings', 'timezone'], 'Europe/Moscow'),
            (2, ['package_inventory'], rows[0]['package_inventory']),
            (2, ['session', 'packages', 'wireplumber'], '0.5.17-2'),
            (3, ['generation'], rows[2]['generation']),
            (3, ['settings', 'mode'], '1280x800'),
        ])
