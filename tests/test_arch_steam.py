"""Replay only a fixed-size Steam QA summary. No guessing at account or hardware status."""
from contextlib import redirect_stderr
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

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
    def test_recorded_window_reports_share_one_profile_but_only_umu_runs_the_game(self):
        folder = ROOT / 'docs/validation'
        steam = json.loads((folder / 'steam-window-2027-01-02.json').read_bytes())
        umu = json.loads((folder / 'umu-window-2027-01-02.json').read_bytes())
        self.assertEqual(steam['template'], umu['template'])
        result = qa.validate(steam)
        self.assertFalse(result['physical_gpu'] or result['client'] or result['game_tested'])
        self.assertTrue(result['restored_request'])

    def test_one_window_needs_the_visible_controls_and_no_implicit_hardware_claim(self):
        data = example()
        samples = [dict(sample=dict(status='sampled', scope='steam', request=mode, presentations=0,
                                    updates=10, activity=dict(source='none'), local=False),
                        visible=True, xres_owner=True, mismatch='refused') for mode in ('unset', 'nvidia', 'unset')]
        data.update(schema=qa.GPU_SCHEMA, sources=dict.fromkeys(qa.inputs(qa.GPU_SCHEMA), 'a' * 64),
                    boots=[dict(step='done', phase='gpu', uid=1000, source='vkcube', samples=samples, cancelled=True,
                                library_fixture=True, record_unchanged=True, client=False)])
        summary = qa.validate(data)
        self.assertEqual(summary['window_samples'], 3)
        self.assertFalse(any(summary[k] for k in ('client', 'game_tested', 'physical_gpu', 'account_tested')))
        for patch in (dict(local=True), dict(request='unset'), dict(updates=0), dict(updates=True),
                      dict(presentations=-1), dict(scope='window'), dict(pid=1), dict(activity=dict(source='nvml-sm'))):
            with self.subTest(patch=patch):
                changed = deepcopy(data)
                changed['boots'][0]['samples'][1]['sample'].update(patch)
                with self.assertRaises((ValueError, RuntimeError)):
                    qa.validate(changed)
        for key, value in (('visible', 1), ('mismatch', 'allowed'), ('xres_owner', False)):
            changed = deepcopy(data)
            changed['boots'][0]['samples'][2][key] = value
            with self.assertRaises((ValueError, RuntimeError)):
                qa.validate(changed)
        data['sources'].pop('arch/graphics/scene/window/x11.rs')
        with self.assertRaises((ValueError, RuntimeError)):
            qa.validate(data)
        self.assertTrue(personal.parse(['test-games', '--window-gpu']).window_gpu)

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

    def test_import_evidence_needs_original_csv_and_every_negative_control(self):
        data = example()
        del data['boots'][2:]
        data['schema'] = 'neko-steam-3'
        data['boots'][1]['folders'] = dict(extra=True, selection='local', duplicate='merged',
                                           conflict='skipped', cleaned=True)
        with self.assertRaises(ValueError):
            qa.validate(data)
        demo = data['boots'][1]['demo']
        demo['imports'] = dict(line_endings='same', duplicate='refused', virtual_header='refused',
                               missing_gpu='refused', source_unchanged=True)
        result = qa.validate(data)
        self.assertTrue(result['frame_imports'] and result['library_fixture'])
        self.assertFalse(any(result[k] for k in ('client', 'game_tested', 'physical_gpu')))
        for change in (dict(missing_gpu='ok'), dict(duplicate='accepted'), dict(source_unchanged=1),
                       dict(virtual_header=True), dict(line_endings='changed'), dict(absolute_path='private')):
            altered = deepcopy(data)
            altered['boots'][1]['demo']['imports'].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                qa.validate(altered)
        data['schema'] = 'neko-steam-2'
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
        self.assertFalse(personal.parse(['test-games']).storage)
        only_media = personal.parse(['test-games', '--storage'])
        self.assertTrue(only_media.storage)
        self.assertFalse(only_media.download)
        self.assertTrue(personal.parse(['test-games', '--download']).download)
        for flags in (['--window-gpu', '--storage'], ['--download', '--window-gpu'],
                      ['--storage', '--download'], ['--storage', '--verify', 'name'],
                      ['--download', '--verify', 'name'], ['--commit', 'a' * 40], ['--profile', 'my-pc']):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                personal.parse(['test-games', *flags])

    def test_disks_restricted_to_private_lab(self):
        with tempfile.TemporaryDirectory() as name, patch.object(qa.subprocess, 'run') as command:
            root = Path(name)
            manager = personal.Personal(root, personal.destination(root, 'games'), 60)
            with self.assertRaises(ValueError):
                qa.disk_tool(root, manager, 'debugfs', '-w')
            command.assert_not_called()

    def test_replay_three_independent_boots_with_one_virtual_ext4_drive(self):
        folder = ROOT / 'docs/validation'
        data = json.loads((folder / 'steam-volume-2027-01-02.json').read_bytes())
        offline = json.loads((folder / 'steam-libraries-2027-01-02.json').read_bytes())
        self.assertEqual(data['template'], offline['template'])
        result = qa.validate(data)
        self.assertEqual(result['boots'], 3)
        self.assertTrue(result['virtual_ext4'] and result['media_unchanged'] and result['reconnected'])
        self.assertFalse(any(result[k] for k in ('client', 'game_tested', 'account_tested',
                                                 'physical_gpu', 'physical_usb')))
        for mutation in (lambda d: d['boots'].pop(),
                         lambda d: d['boots'][0].update(read_only=1),
                         lambda d: d['boots'][0].update(separate_device=False),
                         lambda d: d['boots'][0].update(unmounted=False),
                         lambda d: d['boots'][1].update(selected='external'),
                         lambda d: d['boots'][1].update(count=2),
                         lambda d: d['boots'][2].update(boot=d['boots'][0]['boot']),
                         lambda d: d['boots'][2].update(local_unchanged=False),
                         lambda d: d['boots'][2].update(path='unexpected'),
                         lambda d: d['media'].__setitem__(3, '0' * 64),
                         lambda d: d['media'].pop(),
                         lambda d: d.update(schema='neko-steam-2')):
            changed = deepcopy(data)
            mutation(changed)
            with self.assertRaises(ValueError):
                qa.validate(changed)

    def test_capacity_requires_current_visible_free_space_on_both_media(self):
        data = json.loads((ROOT / 'docs/validation/steam-volume-2027-01-02.json').read_bytes())
        self.assertFalse(qa.validate(data)['measured_space'])
        data['schema'] = 'neko-steam-storage-2'
        with self.assertRaises(ValueError):
            qa.validate(data)
        for row in data['boots']:
            row['space'] = dict(unit='GiB/100', free_first=2912, short_40=1088,
                                external_read_only=2 if row['mounted'] else None,
                                free_after_refresh=2911, remaining_1=2811, external_after_refresh=None)
        self.assertTrue(qa.validate(data)['measured_space'])
        for index, wrong in ((0, dict(external_read_only=None)), (2, dict(external_read_only=True)),
                             (1, dict(external_read_only=0)), (0, dict(external_after_refresh=2)),
                             (2, dict(short_40=1089)), (1, dict(remaining_1=2812)),
                             (1, dict(free_first=2912.0)), (0, dict(free_after_refresh=0)),
                             (2, dict(unit='GB')), (1, dict(path='unwanted'))):
            changed = deepcopy(data)
            changed['boots'][index]['space'].update(wrong)
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                qa.validate(changed)
        data['schema'] = 'neko-steam-storage-1'
        with self.assertRaises(ValueError):
            qa.validate(data)

    def test_external_disk_rejects_existing_output_and_non_lab_directory(self):
        with tempfile.TemporaryDirectory() as name, patch.object(qa.subprocess, 'run') as command:
            root = Path(name)
            with self.assertRaises(ValueError):
                qa.library_image(root)
            lab = root / 'pc-private'
            lab.mkdir(mode=0o700)
            target = lab / 'test-library.img'
            target.write_bytes(b'keep')
            with self.assertRaises(FileExistsError):
                qa.library_image(lab)
            command.assert_not_called()
            self.assertEqual(target.read_bytes(), b'keep')

    def test_hotplug_requires_a_fixed_unchanged_read_only_file(self):
        with tempfile.TemporaryDirectory(prefix='pc-') as name:
            folder = Path(name)
            qmp = Mock()
            path = folder / 'test-library.img'
            with patch.object(qa, 'USB_BYTES', 16):
                path.write_bytes(b'0' * 16)
                digest = qa.vm.sha256_file(path)
                path.chmod(0o600)
                with self.assertRaises(ValueError):
                    qa.connect_library(folder, qmp, digest)
                path.chmod(0o400)
                with self.assertRaises(ValueError):
                    qa.connect_library(folder, qmp, 'a' * 64)
                qmp.execute.assert_not_called()
                qa.connect_library(folder, qmp, digest)
                add, attach = qmp.execute.call_args_list
                self.assertEqual(add.args[0], 'blockdev-add')
                options = add.args[1]
                self.assertEqual(options['driver'], 'raw')
                self.assertTrue(options['read-only'] and options['file']['read-only'])
                self.assertEqual(options['file']['filename'], str(path))
                self.assertEqual(attach.args[0], 'device_add')
                self.assertEqual(attach.args[1]['driver'], 'usb-storage')
                self.assertTrue(attach.args[1]['removable'])
                self.assertEqual(attach.args[1]['drive'], options['node-name'])
