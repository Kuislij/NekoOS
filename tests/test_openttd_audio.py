"""One-way channel constraints and read-only review of the OpenTTD effects trial."""
import copy
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_openttd_audio as effects
from arch_report import replay_bytes
import arch_windows_playback as output


class Playback(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.work = Path(area.name).resolve()
        self.base = ['/usr/bin/bwrap', '--unshare-all', '--disable-userns', '--clearenv',
                     '--dev', '/dev', '--remount-ro', '/', '--', 'app']

    def test_pipe_reopen_and_no_service_socket(self):
        flags, fifo = output.attach(self.base, self.work)
        self.assertNotIn('/run/output', self.base)
        self.assertEqual(flags[-4:], ['--remount-ro', '/', '--', 'app'])
        self.assertEqual((self.work / 'playback.conf').read_bytes(), output.ALSA)
        self.assertTrue(stat.S_ISFIFO(fifo.stat().st_mode))
        self.assertFalse(any('pulse/native' in arg or 'pipewire-' in arg or '/dev/snd' in arg for arg in flags))
        self.assertIn('--playback', output.CLIENT)
        self.assertNotIn('--record', output.CLIENT)
        self.assertIn(b'playback.pcm', output.ALSA)
        self.assertNotIn(b'capture', output.ALSA)
        with output.endpoints(fifo) as (reader, _):
            self.assertFalse(os.get_inheritable(reader))
            self.assertEqual(stat.S_IMODE(fifo.stat().st_mode), 0o200)
            for block in (b'a'*100, b'b'*100):
                with fifo.open('wb') as stream:
                    stream.write(block)
                self.assertEqual(os.read(reader, len(block)), block)
        with self.assertRaises(OSError):
            os.fstat(reader)

    def test_player_receives_eof_after_the_last_frame(self):
        # A local dummy succeeds only after reading all frames AND EOF. No desktop or sound service.
        from contextlib import contextmanager
        import socket
        import subprocess

        expected = bytes.fromhex('11223344') * 480
        program = ('import sys; raw=sys.stdin.buffer.read(); '
                   'sys.exit(0 if raw==bytes.fromhex("11223344")*480 else 3)')

        @contextmanager
        def player(args, **kw):
            self.assertEqual(args, output.CLIENT)
            with subprocess.Popen([sys.executable, '-IBc', program], **kw) as proc:
                try:
                    yield proc
                finally:
                    if proc.poll() is None:
                        proc.terminate()

        path = self.work / str(os.getuid()) / 'pulse'
        path.mkdir(parents=True)
        with socket.socket(socket.AF_UNIX) as sock, patch.object(output, 'Path', return_value=self.work):
            sock.bind(str(path / 'native'))
            with output.playback(self.base, self.work, player) as (_, child):
                for block in (expected[:600], expected[600:]):
                    with (self.work / 'playback').open('wb') as stream:
                        stream.write(block)
            self.assertEqual(child.returncode, 0)

    def test_early_death_or_drain_timeout_releases_fds(self):
        from contextlib import contextmanager
        import socket
        import subprocess
        from unittest.mock import Mock

        path = self.work / str(os.getuid()) / 'pulse'
        path.mkdir(parents=True)
        for scenario in ('early', 'failed', 'stalled'):
            trial = self.work / scenario
            trial.mkdir(mode=0o700)
            child = Mock()
            child.poll.return_value = 1 if scenario == 'early' else None
            child.wait.return_value = 1
            if scenario == 'stalled':
                child.wait.side_effect = subprocess.TimeoutExpired('pacat', 5)
            closed = []

            @contextmanager
            def player(args, **kw):
                try:
                    yield child
                finally:
                    closed.append(kw['stdin'])

            with self.subTest(case=scenario), socket.socket(socket.AF_UNIX) as sock:
                local = path / 'native'
                sock.bind(str(local))
                error = subprocess.TimeoutExpired if scenario == 'stalled' else ValueError
                with patch.object(output, 'Path', return_value=self.work), self.assertRaises(error):
                    with output.playback(self.base, trial, player):
                        pass
                self.assertEqual(len(closed), 1)
                with self.assertRaises(OSError):
                    os.fstat(closed[0])
                if scenario != 'early':
                    child.wait.assert_called_once_with(timeout=5)
                local.unlink()

    def test_unknown_sandbox_or_reused_folder(self):
        for arg in ('--unshare-all', '--clearenv', '--dev', '--disable-userns', '--remount-ro'):
            command = [k for k in self.base if k != arg]
            with self.subTest(arg=arg), self.assertRaises(ValueError):
                output.attach(command, self.work)
        for arg in ('--share-net', '--dev-bind', '/etc/asound.conf', '/run/output'):
            with self.subTest(arg=arg), self.assertRaises(ValueError):
                output.attach(self.base + [arg], self.work)
        outside = self.work / 'existing'
        outside.write_bytes(b'old')
        (self.work / 'playback.conf').symlink_to(outside)
        with self.assertRaises(FileExistsError):
            output.attach(self.base, self.work)
        with self.assertRaises(ValueError), output.endpoints(outside):
            self.fail('Regular file is not a FIFO')
        self.assertEqual(outside.read_bytes(), b'old')
        self.work.chmod(0o755)
        with self.assertRaises(ValueError):
            output.attach(self.base, self.work)

    def test_record_only_one_emulated_output(self):
        sound = effects.sound
        with patch.object(sound.vm, 'qemu_command', return_value=[
                'qemu', '-drive', 'file=base,format=qcow2,if=virtio']):
            args = (self.work / 'os', self.work / 'socket', ('a', 'b', 'c'), '2'*32)
            with self.assertRaises(ValueError):
                sound.command(*args, record=True, record_desktop=True)
            cmd = sound.command(*args, record_desktop=True)
        self.assertEqual(sum(p.startswith('wav,') for p in cmd), 1)
        self.assertIn('none,id=neko-audio1', cmd)
        self.assertTrue(any(p.startswith('wav,') and p.endswith('id=neko-audio0') for p in cmd))
        self.assertFalse(any('duplex' in p or 'pulse' in p for p in cmd))


class Measurement(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (ROOT / 'docs/validation/openttd-effects-2026-12-31.json').read_bytes()
        cls.data = json.loads(cls.raw)

    def test_real_effect_levels(self):
        with patch.object(effects.vm, 'Guest', side_effect=AssertionError('unexpected boot')):
            result = replay_bytes(self.raw, effects.validate)
        self.assertFalse(result['physical_output'])
        self.assertFalse(result['input'])
        self.assertGreaterEqual(result['matched'], 12)
        self.assertEqual(self.data['play']['exit'], 0)

    def test_compare_both_ends_after_clean_shutdown(self):
        raw = (ROOT / 'docs/validation/openttd-drain-2026-12-31.json').read_bytes()
        after = replay_bytes(raw, effects.validate)
        before = replay_bytes(self.raw, effects.validate)
        self.assertEqual((before['matched'], before['game_bursts'], before['output_bursts']), (27, 29, 28))
        self.assertEqual((after['matched'], after['game_bursts'], after['output_bursts']), (26, 26, 26))
        doc = json.loads(raw)
        x, y = (effects.levels.onsets([max(p) for p in zip(*effects.levels.trace(record, period))])
                for record, period in ((doc['play']['pcm'], 10), (doc['output'], 5)))
        for i in (0, -1):
            self.assertLessEqual(abs(10*(y[i]-x[i]) - after['alignment_ms']), 10)

    def test_output_must_follow_the_events(self):
        source = self.data['play']['pcm']
        for defect in ('silence', 'mono', 'clipped', 'reversed', 'timestamp'):
            data = copy.deepcopy(self.data['output'])
            peaks = data['peaks']
            if defect == 'silence':
                peaks.clear()
            elif defect == 'mono':
                for frame in peaks:
                    frame[2] = 0
            elif defect == 'clipped':
                peaks[0][1] = 32768
            elif defect == 'reversed':
                end = ((data['frames']-1)//240)*5
                data['peaks'] = [[end-t, l, r] for t, l, r in reversed(peaks)]
            else:
                peaks[2][0] = peaks[1][0]
            with self.subTest(defect=defect), self.assertRaises(ValueError):
                effects.levels.match(source, data)

    def test_reject_broader_access_and_wrong_claims(self):
        for fields, value in (
            (('physical_output',), True),
            (('network',), True),
            (('off',), 1),
            (('profile',), 'default'),
            (('reserve', 'sources'), ['desktop-input']),
            (('play', 'first', 'server'), True),
            (('play', 'running', 'audio_device'), True),
            (('play', 'running', 'sha256'), 'a'*64),
            (('play', 'second', 'input'), True),
            (('play', 'drive', 'fullscreen'), [0, 0, 640, 480]),
            (('play', 'released'), False),
            (('match', 'matched'), 0),
        ):
            with self.subTest(fields=fields):
                data = copy.deepcopy(self.data)
                target = data
                for field in fields[:-1]:
                    target = target[field]
                target[fields[-1]] = value
                with self.assertRaises(ValueError):
                    replay_bytes(json.dumps(data).encode(), effects.validate)


if __name__ == '__main__':
    unittest.main()
