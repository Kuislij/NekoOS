"""Local advice for one game. No live HTTP or user library required."""
from copy import deepcopy
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'games/airootfs/usr/local/lib/nekoos/apps'))
import game_choice as game
import game_sources as source


def store(**changes):
    data = dict(type='game', steam_appid=620, name='Demo', platforms=dict(windows=True, linux=True))
    data.update(changes)
    return json.dumps({'620': dict(success=True, data=data)}).encode()


def frame(name, fps=60, ms=20, rss=1, **fields):
    result = dict(file=hashlib.sha256(name.encode()).hexdigest(), system='a' * 64, frames=fps * 40,
                  seconds=40, fps=fps, p95_ms=ms - 1, p99_ms=ms, over50=0, peak_rss_gib=rss, software=False)
    result.update(fields)
    return result


class Discovery(unittest.TestCase):
    def test_numeric_appid_or_official_store_url_only(self):
        for value in (' 620 ', 'https://store.steampowered.com/app/620',
                      'https://store.steampowered.com/app/620/Portal_2/?l=ru#top'):
            self.assertEqual(source.appid(value), '620')
        for value in ('620&foo=1', '-1', '0', '0620', '4294967296', '６２０', 'steam://run/620', None,
                      'https://store.steampowered.com.example/app/620', 'https://store.steampowered.com@x/app/620',
                      'file:///home/user', 'https://example.com/app/620', 'x' * 5000):
            with self.subTest(value=str(value)[:50]), self.assertRaises(ValueError):
                source.appid(value)

    def test_untrusted_or_unrelated_store_data(self):
        for raw in [store(type='dlc'), store(steam_appid=621), store(steam_appid='620'),
                    store(name='title\u202E'), store(platforms={'windows': 1, 'linux': False}),
                    store().replace(b'"620":', b'"620":1,"620":'), b'{"620":{"success":false}}',
                    b'\xff', b'x' * (source.MAX_FILE + 1), b'<html>', b'[]']:
            with self.assertRaises(ValueError):
                source.platforms('620', raw)

    @patch.object(source.http.client, 'HTTPSConnection')
    def test_only_send_the_selected_id_no_headers_cookies_or_redirects(self, transport):
        connection = transport.return_value
        response = connection.getresponse.return_value
        response.status = 200
        response.headers.get_content_type.return_value = 'application/json'
        response.read.return_value = store()
        row = source.fetch('https://store.steampowered.com/app/620/name/?ref=private')
        self.assertEqual(row['name'], 'Demo')
        transport.assert_called_once_with('store.steampowered.com', timeout=7)
        connection.request.assert_called_once_with('GET', '/api/appdetails?appids=620&filters=basic,platforms',
                                                   headers={'Accept': 'application/json', 'User-Agent': 'NekoOS/1'})
        response.read.assert_called_once_with(source.MAX_FILE + 1)
        response.status = 302
        with self.assertRaises(ValueError):
            source.fetch('620')
        self.assertEqual(connection.request.call_count, 2)
        self.assertEqual(connection.close.call_count, 2)

    def test_default_library_without_symlinks_or_private_fields(self):
        with tempfile.TemporaryDirectory() as h:
            home = Path(h)
            path = home / '.local/share/Steam/steamapps'
            path.mkdir(parents=True)
            (path / 'libraryfolders.vdf').write_text('sensitive')
            (path / 'appmanifest_13.acf').symlink_to('libraryfolders.vdf')
            (path / 'appmanifest_12.acf').write_bytes(b'sample')
            os.mkfifo(path / 'appmanifest_14.acf')
            entry = dict(id='12', name='Plan', build='1')
            with patch.object(source, 'manifest', return_value=entry) as read:
                self.assertEqual(source.local_games(home), ([entry], True))
                read.assert_called_once_with('12', b'sample')
            (path.parent / 'steamapps').rename(path.parent / 'old')
            path.symlink_to('old')
            self.assertEqual(source.local_games(home), ([], True))

    def test_vdf_identity_and_duplicate_rejection(self):
        try:
            import vdf  # tested with Arch python-vdf in the disposable profile
        except ImportError:
            self.skipTest('Arch python-vdf is in the games profile')
        raw = b'"AppState"\n{\n"appid" "620"\n"name" "Tool"\n"buildid" "1"\n"LastOwner" "private"\n}\n'
        self.assertEqual(source.manifest('620', raw), dict(id='620', name='Tool', build='1'))
        with self.assertRaises(ValueError):
            source.manifest('621', raw)
        with self.assertRaises(ValueError):
            source.manifest('620', raw.replace(b'"LastOwner"', b'"name"'))


class Decision(unittest.TestCase):
    def setUp(self):
        self.note = game.blank('620')
        self.trials = self.note['trials']

    def record(self, mode, count=2, **settings):
        trial = self.trials[mode]
        trial.update(checks=dict.fromkeys(game.CHECKS, 'ok'), scene='scene 1', build='13',
                     measured=True, runtime='trial', checked=date.today().isoformat())
        for i in range(count):
            game.add_run(self.note, mode, frame(mode + str(i), **settings))

    def test_partial_download_never_uses_last_result_or_switches_user_choice(self):
        self.note['store'] = source.platforms('620', store())
        self.assertIsNone(game.recommend(self.note, '13', installation=dict(phase='update'))[0])
        self.record('linux', count=0)
        game.remember(self.note, 'auto', '')
        game.remember(self.note, 'proton', 'Proton 10')
        before = deepcopy(self.note)
        for phase in source.PHASES.keys() - {'listed'}:
            state = dict(phase=phase)
            with self.subTest(phase=phase):
                self.assertIsNone(game.recommend(self.note, '13', installation=state)[0])
                self.assertEqual(game.outcome(self.trials['linux'], False, '13', installation=state)[0], 'stale')
        self.assertEqual(game.recommend(self.note, '13', installation=dict(phase='listed'))[0], 'linux')
        self.assertIsNone(game.recommend(self.note, '14', installation=dict(phase='listed'))[0])
        self.assertEqual(self.note, before)

    def test_default_available_variants_and_unknown_online(self):
        self.assertIsNone(game.recommend(self.note)[0])
        self.note['store'] = source.platforms('620', store())
        self.assertEqual(game.recommend(self.note)[0], 'linux')
        self.note['store']['linux'] = False
        self.assertEqual(game.recommend(self.note)[0], 'proton')
        self.note['online'] = True
        self.assertIsNone(game.recommend(self.note)[0])
        self.note['store']['windows'] = False
        self.assertIsNone(game.recommend(self.note)[0])

    def test_functionality_before_fps_and_revalidation_after_update(self):
        self.record('linux', fps=120, ms=10)
        self.record('proton')
        self.assertEqual(game.recommend(self.note, '13')[0], 'linux')
        for key in ('input', 'save', 'audio', 'graphics', 'play'):
            self.trials['linux']['checks'][key] = 'fail'
            self.assertEqual(game.recommend(self.note)[0], 'proton')
            self.trials['linux']['checks'][key] = 'ok'
        self.trials['linux']['checks']['online'] = 'fail'
        self.assertEqual(game.recommend(self.note)[0], 'linux')
        self.note['online'] = True
        self.assertEqual(game.recommend(self.note)[0], 'proton')
        self.assertIsNone(game.recommend(self.note, '14')[0])
        self.trials['proton']['checks']['save'] = 'fail'
        self.assertIsNone(game.recommend(self.note)[0])

    def test_known_platform_cannot_revalidate_old_multiplayer_or_force_a_switch(self):
        self.note['store'] = source.platforms('620', store())
        self.note['online'] = True
        self.record('linux', count=0)
        game.remember(self.note, 'proton', 'Proton 10')
        game.remember(self.note, 'auto', '')
        original = json.dumps(self.note, sort_keys=True)
        self.assertEqual(game.recommend(self.note, '13')[0], 'linux')
        for online in (True, False):
            self.note['online'] = online
            mode, reason = game.recommend(self.note, '14')
            self.assertIsNone(mode)
            self.assertIn('BuildID', reason)
        self.note['online'] = True
        self.assertEqual(original, json.dumps(self.note, sort_keys=True))
        self.record('proton', count=0)
        self.trials['proton']['build'] = '14'
        self.assertEqual(game.recommend(self.note, '14')[0], 'proton')
        self.assertIsNone(game.recommend(self.note)[0])

    def test_success_for_unlisted_build_does_not_authorize_another_installation(self):
        self.note['store'] = source.platforms('620', store())
        self.record('linux', count=0)
        self.note['store']['linux'] = False
        self.assertIsNone(game.recommend(self.note, '13')[0])

    def test_distinct_compatible_measurements_only(self):
        self.record('linux')
        self.record('proton', fps=75, ms=15)
        self.assertEqual(game.recommend(self.note)[0], 'proton')
        for field, altered in [('measured', False), ('scene', 'other'), ('runtime', ''), ('build', '15')]:
            trial = deepcopy(self.note)
            trial['trials']['linux'][field] = altered
            self.assertIsNone(game.recommend(trial)[0])
        for field, altered in [('system', 'f' * 64), ('seconds', 60), ('software', True)]:
            trial = deepcopy(self.note)
            trial['trials']['linux']['runs'][0][field] = altered
            self.assertIsNone(game.recommend(trial)[0])
        self.trials['linux']['runs'].pop()
        self.assertIsNone(game.recommend(self.note)[0])

    def test_tie_conflict_and_memory_results(self):
        self.record('linux')
        self.record('proton')
        self.assertEqual(game.recommend(self.note)[0], 'linux')
        for row in self.trials['linux']['runs']:
            row['peak_rss_gib'] = 1.7
        self.assertEqual(game.recommend(self.note)[0], 'proton')
        for row in self.trials['proton']['runs']:
            row['over50'] = 20
        self.assertIsNone(game.recommend(self.note)[0])

    @patch.object(game.subprocess, 'run')
    @patch.object(source, 'read_file')
    def test_one_recording_with_both_line_endings_and_old_hashes(self, read, parser):
        sample = b'fields\nNekoOS,test,card,ram,kernel,driver,freq\nframe\ntime\n'
        windows = sample.replace(b'\n', b'\r\n')
        mixed = sample.replace(b'frame\n', b'frame\r\n')
        result = frame('test')
        for field in ('file', 'system'):
            del result[field]
        parser.return_value.returncode = 0
        parser.return_value.stdout = json.dumps(result).encode()
        raw = []
        for data in (sample, windows, mixed):
            read.return_value = data
            run = game.analyze('copy.csv')
            self.assertEqual(parser.call_args.kwargs['input'], data)
            self.assertEqual(run['file'], hashlib.sha256(sample).hexdigest())
            self.assertEqual(run['system'], hashlib.sha256(sample.splitlines()[1]).hexdigest())
            raw.append(run)
        self.assertEqual(raw[0], raw[1])
        self.assertEqual(raw[0], raw[2])
        for old in (sample, windows):
            note = game.blank('620')
            game.add_run(note, 'proton', dict(run, file=hashlib.sha256(old).hexdigest()))
            saved = deepcopy(note)
            for data in (windows, sample, mixed):
                read.return_value = data
                with self.assertRaisesRegex(ValueError, 'уже учтён'):
                    game.analyze('another.csv', record=note)
                self.assertEqual(note, saved)
            read.return_value = sample + b'new\n'
            game.add_run(note, 'linux', game.analyze('second.csv', record=note))
            self.assertEqual(len(note['trials']['linux']['runs']), 1)
            game.validate(note, '620')

    @patch.object(game.subprocess, 'run')
    @patch.object(source, 'read_file', return_value=b'test')
    def test_rejected_frame_context_gives_only_known_explanations(self, read, parser):
        parser.return_value.returncode = 1
        for reason, words in [(b'virtual', 'виртуальная'), (b'adapter', 'модели GPU'),
                              (b'sampling', 'интервал|log_interval'), (b'private', 'полный CSV')]:
            parser.return_value.stderr = reason
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, words):
                game.analyze('private.csv', record=self.note)
            self.assertEqual(self.note, game.blank('620'))

    def test_same_csv_not_both_versions(self):
        self.record('linux')
        with self.assertRaises(ValueError):
            game.add_run(self.note, 'proton', self.trials['linux']['runs'][0])
        with self.assertRaises(ValueError):
            game.add_run(self.note, 'linux', frame('bad', system='b' * 64))
        game.add_run(self.note, 'linux', frame('third'))
        with self.assertRaises(ValueError):
            game.add_run(self.note, 'linux', frame('fourth'))

    def test_private_explicit_choice_return_and_other_appid(self):
        with tempfile.TemporaryDirectory() as h:
            self.record('linux')
            self.assertEqual(game.read('620', h), (game.blank('620'), None))
            game.remember(self.note, 'auto', '')
            game.remember(self.note, 'proton', 'Proton 10')
            game.remember(self.note, 'proton', 'Proton 10')
            token = game.save(self.note, None, h)
            copy, seen = game.read('620', h)
            self.assertEqual((copy, seen), (self.note, token))
            self.assertEqual(copy['previous']['method'], 'auto')
            self.assertEqual(game.recommend(copy)[0], 'linux')
            self.assertEqual(copy['current']['method'], 'proton')
            file = Path(h) / game.ROOT / '620.json'
            self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
            game.remember(copy, **copy['previous'])
            game.save(copy, seen, h)
            self.assertEqual(game.read('620', h)[0]['current']['method'], 'auto')
            self.assertEqual(game.read('621', h), (game.blank('621'), None))
            self.assertFalse((Path(h) / '.local/share/Steam').exists())
            with self.assertRaises(ValueError):
                game.save(self.note, token, h)

    def test_refuse_unsafe_records_and_preserve_corruption(self):
        with tempfile.TemporaryDirectory() as h:
            root = Path(h) / game.ROOT
            root.mkdir(parents=True)
            file = root / '620.json'
            file.write_text('broken')
            with self.assertRaises(ValueError):
                game.save(self.note, None, h)
            self.assertEqual(file.read_text(), 'broken')
            file.unlink()
            file.symlink_to('/dev/null')
            with self.assertRaises(OSError):
                game.save(self.note, None, h)
            file.unlink()
            file.write_text(json.dumps({**self.note, 'appid': '123'}))
            with self.assertRaises(ValueError):
                game.read('620', h)
            file.unlink()
            root.chmod(0o777)
            with self.assertRaises(ValueError):
                game.save(self.note, None, h)

    def test_reject_raw_log_paths_and_nonfinite_data(self):
        self.record('linux')
        for key, value in [('software', 1), ('peak_rss_gib', float('nan')), ('frames', 34),
                           ('file', 'path'), ('fps', 10), ('over50', -1), ('private', 'data')]:
            updated = deepcopy(self.note)
            updated['trials']['linux']['runs'][0][key] = value
            with self.assertRaises(ValueError):
                game.validate(updated, '620')
