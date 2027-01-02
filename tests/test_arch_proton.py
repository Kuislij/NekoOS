"""Checks for the offline #66 trial. Never run umu, an EXE or a VM in unit tests."""
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_proton_guest as guest
import arch_proton_kit as kit
import arch_proton_report as report
import arch_proton_screen as view
from arch_report import replay_bytes


class IsolatedProton(unittest.TestCase):
    def test_guest_is_pinned_and_does_not_replace_sniper(self):
        raw = kit.program(ROOT)
        self.assertEqual(raw, kit.program(ROOT))
        self.assertNotEqual(raw, kit.runtime.program(ROOT))
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            self.assertEqual(set(z.namelist()), {'__main__.py', 'arch_steam_guest.py', 'expected.json'})
            self.assertEqual(z.read('__main__.py'), (ROOT / 'tools/arch_proton_guest.py').read_bytes())
            self.assertEqual(json.loads(z.read('expected.json')), kit.expected())
        self.assertEqual(kit.INPUTS['game'][2], kit.game.INPUTS[1][2])
        self.assertEqual(kit.expected()['program'], kit.game.EXE)
        with tempfile.TemporaryDirectory() as name, patch.object(kit.runtime.packages.snapshot, 'fetch') as fetch:
            cache = Path(name).resolve()
            work = cache / 'work'
            work.mkdir()
            (cache / Path(kit.INPUTS['launcher'][0]).name).write_bytes(b'wrong')
            with self.assertRaises((ValueError, RuntimeError)):
                kit.runtime.prepare(work, cache, inputs=kit.INPUTS)
            self.assertFalse(any(work.iterdir()))
            fetch.assert_not_called()

    @unittest.skipUnless(sys.platform == 'linux', 'POSIX signal test')
    def test_stop_drains_the_output_even_if_the_child_flushes_more_than_a_pipe(self):
        # Synthetic silence only. No audio or graphical session.
        code = """import os
import signal
def finish(*_):
    os.write(1, bytes(512 * 1024))
    raise SystemExit(0)
signal.signal(signal.SIGTERM, finish)
os.write(1, b'R')
signal.pause()"""
        with guest.sp.Popen([sys.executable, '-IBc', code], stdout=guest.sp.PIPE) as reader:
            try:
                self.assertEqual(reader.stdout.read(1), b'R')
                guest.stop_audio(reader)
                self.assertEqual(reader.returncode, 0)
            finally:
                if reader.poll() is None:
                    reader.kill()

    def test_unresponsive_reader_is_reaped_and_the_trial_fails(self):
        reader = Mock()
        reader.poll.return_value = None
        reader.communicate.side_effect = guest.sp.TimeoutExpired('reader', 5)
        with self.assertRaisesRegex(guest.Failure, 'audio-close'):
            guest.stop_audio(reader)
        reader.terminate.assert_called_once_with()
        reader.kill.assert_called_once_with()
        reader.wait.assert_called_once_with(timeout=5)

    def test_game_and_renderer_must_share_the_wine_pid(self):
        path = '012c:0130:trace:loaddll:build_module Loaded L"X:\\\\portable\\\\openttd.exe" at 0: native\n'
        def trace(pid, renderer):
            return (f'{pid}:0130:trace:d3d:cap GL_RENDERER: "{renderer}".\n'
                    f'{pid}:0130:trace:d3d:cap GL_VERSION: "4.2".\n')
        other = trace('0118', 'cpu')
        game = trace('012c', 'gpu')
        self.assertEqual(guest.driver(other + path + game + game), {'renderer': 'gpu', 'version': '4.2'})
        for value in (other + path, game, path + game + trace('012c', 'cpu'), path + game + path.replace('012c', '0118')):
            with self.subTest(value=value), self.assertRaises(guest.Failure):
                guest.driver(value)

    def test_no_swapped_save_directory(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name).resolve()
            store = folder / 'store'
            store.mkdir()
            (store / 'hillroad.sav').write_bytes(b'x' * 1234)
            (folder / 'save').symlink_to(store, target_is_directory=True)
            with patch.object(guest, 'FILES', folder):
                with self.assertRaises(guest.Failure):
                    guest.saves(1)

    def test_centered_dialog_relocated_but_no_arbitrary_offset(self):
        w, h = view.SIZE
        x, y, width, height = view.AREAS['quit']
        header = b'P6\n1280 800\n255\n'
        value = hashlib.sha256(b'\x66' * width * height * 3).hexdigest()
        with patch.dict(view.EXPECTED, quit=value):
            for dy in (0, 13, 14, 34):
                raw = bytearray(w * h * 3)
                for j in range(y + dy, y + dy + height):
                    start = 3 * (j * w + x)
                    raw[start:start + width*3] = b'\x66' * width * 3
                result = view.locate(header + raw, ('quit',), 'opengl')
                self.assertEqual(None if dy == 34 else dy, None if result is None else result['shift'])
                raw[start] = 77
                self.assertIsNone(view.locate(header + raw, ('quit',), 'opengl'))

    def test_release_modifier_after_interruption(self):
        class Input:
            def __init__(self):
                self.events = []

            def execute(self, command, values):
                for event in values['events']:
                    data = event['data']
                    self.events.append((command, data['key']['data'], data['down']))

        expected = [('input-send-event', key, down) for key, down in
                    (('ctrl', True), ('q', True), ('q', False), ('ctrl', False))]
        keyboard = Input()
        with patch.object(view.time, 'sleep'):
            view.chord(keyboard, 'ctrl', 'q')
        self.assertEqual(keyboard.events, expected)
        keyboard = Input()
        with patch.object(view.time, 'sleep', side_effect=[None, RuntimeError('interrupted')]):
            with self.assertRaises(RuntimeError):
                view.chord(keyboard, 'ctrl', 'q')
        self.assertEqual(keyboard.events, expected)


class RecordedProton(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (ROOT / 'docs/validation/umu-proton-2027-01-02.json').read_bytes()

    def test_replay_needs_no_runtime(self):
        with patch.object(guest.sp, 'Popen', side_effect=AssertionError('unexpected process')):
            summary = replay_bytes(self.raw, report.validate)
        self.assertEqual(summary['boots'], 3)
        self.assertEqual(summary['restored'], 2)
        self.assertEqual(summary['saves'], 3)
        self.assertTrue(summary['rollback'])
        self.assertFalse(summary['physical_linux'] or summary['steam_library'])

    def test_xres_owner_and_motion_required_without_steam_or_local_card_claims(self):
        data = json.loads(self.raw)
        data.update(schema=report.SCHEMA, sources=dict.fromkeys(report.SOURCES, 'a' * 64))
        sample = dict(status='sampled', request='unset', scope='window', activity=dict(source='none'),
                      local=False, updates=45, presentations=0)
        for boot in data['boots']:
            boot['guest']['game']['observer'] = dict(sample=deepcopy(sample), xres_owner=True,
                                                       steam_request='refused')
        result = report.validate(data)
        self.assertEqual((result['window_samples'], result['mismatched_appids_refused']), (3, 3))
        for change in (dict(steam_request='accepted'), dict(xres_owner=1), dict(pid=42),
                       dict(sample=dict(sample, updates=0)), dict(sample=dict(sample, local=True)),
                       dict(sample=dict(sample, scope='steam')), dict(sample=dict(sample, request='nvidia'))):
            with self.subTest(change=change):
                trial = deepcopy(data)
                trial['boots'][1]['guest']['game']['observer'].update(change)
                with self.assertRaises(ValueError):
                    report.validate(trial)
        with self.assertRaises(ValueError):
            report.validate(dict(data, schema=report.ORIGINAL))
        with self.assertRaises(ValueError):
            report.validate(dict(data, sources=json.loads(self.raw)['sources']))

    def test_published_screens_and_fullscreen_reset(self):
        data = json.loads(self.raw)
        path = ROOT / 'docs/validation'
        for index, stages in enumerate((('graphics', 'saved'), ('graphics', 'restored'),
                                        ('scaled', 'menu', 'restored'))):
            phase = report.ORDER[index]
            for stage in stages:
                file = path / f'umu-{phase}-{stage}-2027-01-02.png'
                digest = hashlib.sha256(file.read_bytes()).hexdigest()
                self.assertEqual(digest, data['boots'][index]['frames'][stage]['sha256'])
        frames = data['boots'][2]['frames']
        crisp = deepcopy(frames)
        del crisp['scaled']
        view.verify(crisp, 'rollback')
        # A stretched screen alone never qualifies as a restored menu.
        frames['menu'] = frames['scaled']
        with self.assertRaises(ValueError):
            report.validate(data)

    def test_no_game_without_its_own_frames_signal_abi_and_save(self):
        data = json.loads(self.raw)
        guest_path = ('boots', 1, 'guest')
        play = (*guest_path, 'game')
        proc = (*play, 'process')
        frames = ('boots', 1, 'frames')
        for path, value in [
            (('profile', 'steam_client'), True), (('profile', 'runtime'), 'sniper'),
            (('inputs', 'program'), '0'*64), (('inputs', 'name'), 'Wine'), (('host', 'private'), True),
            (('boots', 0, 'exit_code'), False), (('boots', 2, 'poweroff'), False),
            ((*guest_path, 'boot'), data['boots'][0]['guest']['boot']), ((*guest_path, 'steamid'), 123),
            ((*play, 'code'), False), ((*play, 'switched'), False), ((*play, 'window_ms'), -1),
            ((*play, 'audio', 'source'), 'any'), ((*play, 'audio', 'peak'), [400, 0]),
            ((*play, 'audio', 'audible'), [50, 1]), ((*play, 'audio', 'samples'), True),
            ((*proc, 'gl', 'renderer'), 'real NVIDIA'), ((*proc, 'isolated_mount'), False),
            ((*proc, 'nodes'), []), ((*proc, 'dll'), report.process('default')['dll']),
            (('boots', 2, 'guest', 'game', 'process'), report.process('opengl')),
            ((*guest_path, 'before', 'hillroad', 'sha256'), 'a'*64),
            ((*frames, 'restored', 'parts', 'road'), view.EXPECTED['terrain']),
            ((*frames, 'graphics', 'parts', 'adapter'), view.EXPECTED['dxvk']),
            ((*frames, 'selected', 'shift'), 50), ((*frames, 'dialog', 'shift'), False),
            ((*frames, 'saved', 'parts', 'balance'), view.EXPECTED['initial']),
            ((*frames, 'restored', 'parts', 'date'), '0'*64),
            ((*frames, 'return', 'parts', 'date'), '0'*64),
        ]:
            item = deepcopy(data)
            row = item
            for key in path[:-1]:
                row = row[key]
            row[path[-1]] = value
            with self.subTest(path=path), self.assertRaises((ValueError, KeyError)):
                report.validate(item)

    def test_missing_rollback_lost_input_or_old_save(self):
        data = json.loads(self.raw)
        for stage in ['return', 'restored', 'continued', 'quit', 'saved']:
            copy = deepcopy(data)
            del copy['boots'][-1]['frames'][stage]
            with self.subTest(stage=stage), self.assertRaises(ValueError):
                report.validate(copy)
        final = data['boots'][-1]['guest']
        final['files']['returntrip'] = final['files']['hillroad']
        with self.assertRaises(ValueError):
            report.validate(data)
        data['boots'].pop()
        with self.assertRaises(ValueError):
            report.validate(data)


if __name__ == '__main__':
    unittest.main()
