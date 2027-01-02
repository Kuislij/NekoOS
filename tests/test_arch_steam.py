"""Replay only a fixed-size Steam QA summary. No guessing at account or hardware status."""
from contextlib import redirect_stderr
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_steam_test as qa
import arch_personal as personal


def example():
    rows = []
    for phase in qa.PHASES:
        row = dict(step='done', uid=1000, phase=phase, libraries=deepcopy(qa.LIBS),
                   card=True, free_mib=3500 if phase == 'space' else 25000,
                   client=phase == 'reopen', ready=phase in ('download', 'reopen'))
        if not row['ready']:
            row['blocked'] = True
        else:
            row.update(bootstrap=True, client_process=True, webhelper=True, library=True, closed=True, window='sign-in')
        if phase == 'offline':
            row.update(sound='virtual-sink', scenes=['opengl64', 'vulkan64', 'opengl32', 'vulkan32'],
                       manifest='fixture', comparison='cancelled',
                       demo=dict(tool='vkcube', source='MangoHud', frames=1300, seconds=35.1, renderer='software'))
        if phase == 'reopen':
            row.update(diagnostic=dict(context='guest-system', arch=['x86_64', 'i386'],
                                       tests=['glx/gl', 'x11/vulkan'], renderer='llvmpipe',
                                       tool_sha256='1' * 64, i386_vulkan_sha256='2' * 64))
        if phase == 'download':
            row.update(cancelled=True, other_client='discord-cancelled')
        rows.append(row)
    return dict(schema='neko-steam-1', result='passed', inventory=personal.GAMES_PACKAGES,
                template='1' * 64, document_unchanged=True, sources=dict.fromkeys(qa.FILES, 'a' * 64), boots=rows)


class SteamReport(unittest.TestCase):
    def test_reject_raw_fields_hardware_claims_or_missing_samples(self):
        for phase, part, key, value in [(3, 'diagnostic', 'context', 'game'),
                                        (3, 'diagnostic', 'messages', ['private']),
                                        (3, 'diagnostic', 'arch', ['x86_64']),
                                        (1, 'demo', 'frames', True),
                                        (1, 'demo', 'seconds', 1),
                                        (1, 'demo', 'renderer', 'physical'),
                                        (1, 'demo', 'path', '/private')]:
            with self.subTest(key=key):
                data = example()
                data['boots'][phase][part][key] = value
                with self.assertRaises((ValueError, RuntimeError)):
                    qa.validate(data)

    def test_signed_out_is_not_account_authentication(self):
        data = example()
        result = qa.validate(data)
        self.assertTrue(result['client'])
        self.assertEqual(result['sign_in_windows'], 2)
        self.assertFalse(any(result[k] for k in ('account_tested', 'game_tested', 'physical_gpu')))
        data['boots'][3]['window'] = 'client'
        self.assertEqual(qa.validate(data)['sign_in_windows'], 1)
        data['boots'] = data['boots'][:2]
        self.assertFalse(qa.validate(data)['client'])

    def test_additional_library_fixture_is_separate_from_a_real_client(self):
        data = example()
        del data['boots'][2:]
        self.assertFalse(qa.validate(data)['library_fixture'])
        data['schema'] = 'neko-steam-2'
        with self.assertRaises(ValueError):
            qa.validate(data)
        data['boots'][1]['folders'] = dict(extra=True, selection='local', duplicate='merged',
                                          conflict='skipped', cleaned=True)
        result = qa.validate(data)
        self.assertTrue(result['library_fixture'])
        self.assertFalse(any(result[k] for k in ('client', 'account_tested', 'game_tested')))
        for change in (dict(cleaned=False), dict(path='invalid'), dict(extra=1), dict(conflict='merged'),
                       dict(selection='steam'), dict(owner='private')):
            modified = deepcopy(data)
            modified['boots'][1]['folders'].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                qa.validate(modified)
        data['schema'] = 'neko-steam-1'
        with self.assertRaises(ValueError):
            qa.validate(data)

    def test_replay_actual_offline_selection_and_previous_sign_in_screen(self):
        path = ROOT / 'docs/validation/steam-libraries-2027-01-02.json'
        data = json.loads(path.read_bytes())
        expected = dict(result='passed', boots=2, client=False, library_fixture=True,
                        account_tested=False, game_tested=False, physical_gpu=False, sign_in_windows=0)
        self.assertEqual(qa.validate(data), expected)
        old = json.loads(path.with_name('steam-client-2026-12-30.json').read_bytes())
        self.assertEqual(qa.validate(old), dict(expected, boots=4, client=True, sign_in_windows=2,
                                              library_fixture=False))
        self.assertNotEqual(data['template'], old['template'])
        self.assertEqual(data['inventory'], old['inventory'])
        for mutation in (lambda r: r['boots'][1].pop('folders'),
                         lambda r: r['boots'][1]['folders'].update(steam_id=1),
                         lambda r: r.update(schema='neko-steam-1')):
            changed = deepcopy(data)
            mutation(changed)
            with self.assertRaises(ValueError):
                qa.validate(changed)

    def test_incomplete_or_private_results_blocked(self):
        for key, value in (('document_unchanged', 1), ('environment', {}), ('sources', {}),
                           ('inventory', '1' * 64), ('boots', example()['boots'][:3])):
            with self.subTest(key=key), self.assertRaises(ValueError):
                qa.validate({**example(), key: value})
        for phase, change in [(0, dict(free_mib=True)), (0, dict(free_mib=7000)), (0, dict(blocked=1)),
                              (1, dict(uid=0)), (1, dict(scenes=[])), (1, dict(sound='default')),
                              (2, dict(cancelled=False)), (2, dict(client=True)), (2, dict(webhelper=False)),
                              (2, dict(window='untrusted title')), (2, dict(user='login')),
                              (3, dict(library=1)), (3, dict(closed=False)), (3, dict(client=False))]:
            data = example()
            data['boots'][phase].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                qa.validate(data)
        data = example()
        data['boots'][1]['libraries']['32']['Vulkan'] = False
        with self.assertRaises(ValueError):
            qa.validate(data)

    def test_online_opt_in_and_no_profile_argument(self):
        self.assertFalse(personal.parse(['test-games']).download)
        self.assertTrue(personal.parse(['test-games', '--download']).download)
        for flags in (['--download', '--verify', 'name'], ['--commit', 'a' * 40], ['--profile', 'my-pc']):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                personal.parse(['test-games', *flags])

    def test_disks_restricted_to_private_lab(self):
        with tempfile.TemporaryDirectory() as name, patch.object(qa.subprocess, 'run') as command:
            root = Path(name)
            manager = personal.Personal(root, personal.destination(root, 'games'), 60)
            with self.assertRaises(ValueError):
                qa.disk_tool(root, manager, 'debugfs', '-w')
            command.assert_not_called()
