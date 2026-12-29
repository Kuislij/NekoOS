"""Fail closed on stale evidence, a different disk or a missing application step."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_compatibility as policy
import arch_windows_update as update
import arch_windows_kit as kit

REPORTS = ROOT / 'docs/validation'
WINDOWS = json.loads((REPORTS / 'windows-reference-2026-12-28.json').read_bytes())
GAME = json.loads((REPORTS / 'lantern-windows-2026-12-29.json').read_bytes())
PAIR = {'system': '1' * 64, 'data': '2' * 64}
INPUTS = {'kernel': '7.2.7-arch1-1', 'reference': WINDOWS, 'game_reference': GAME,
          'system_sha256': '3' * 64, 'packages_sha256': '4' * 64, 'runner': {'sha256': '5' * 64}}


class CompatibilityPolicy(unittest.TestCase):
    def test_control_branch_cannot_be_chosen_even_if_injection_failed(self):
        for stage in policy.STAGES:
            expected = policy.expected(stage, INPUTS)
            receipt = policy.decide(stage, INPUTS, expected, pair=PAIR)
            self.assertIs(policy.allows(receipt, INPUTS, PAIR, stage), stage != 'damaged')
            self.assertIs(receipt['approval'] is None, stage == 'damaged')
            for other in set(policy.STAGES) - {stage}:
                self.assertFalse(policy.allows(receipt, INPUTS, PAIR, other))

    def test_one_missing_step_never_passes(self):
        for stage in policy.STAGES:
            expected = policy.expected(stage, INPUTS)
            for step in expected:
                actual = expected.copy()
                del actual[step]
                with self.subTest(stage=stage, step=step):
                    decision = policy.decide(stage, INPUTS, actual, pair=PAIR)
                    self.assertFalse(policy.allows(decision, INPUTS, PAIR, stage))
                    self.assertEqual(decision['result'], 'incomplete')
                    self.assertIsNone(decision['approval'])
                    self.assertEqual([r['step'] for r in decision['checks'] if r['result'] == 'missing'], [step])

    def test_denial_is_not_a_test_result_or_a_pass(self):
        expected = policy.expected('candidate', INPUTS)
        for block in policy.BLOCKERS:
            review = policy.decide('candidate', INPUTS, expected, pair=PAIR, blocker=block)
            self.assertEqual(review['result'], block)
            self.assertFalse(policy.allows(review, INPUTS, PAIR, 'candidate'))
        with self.assertRaises(ValueError):
            policy.decide('candidate', INPUTS, expected, pair=PAIR, blocker='verified')

    def test_typed_observations_and_unexpected_steps(self):
        for step, value in (('open_save', False), ('open_save', 72), ('registry_preserved', 1),
                            ('before_save', '0' * 64), ('wine', 'wine 11.17-1'), ('menu_write', None),
                            ('extra', True), ('association_write', 1), ('uid', 0)):
            actual = policy.expected('candidate', INPUTS)
            actual[step] = value
            decision = policy.decide('candidate', INPUTS, actual, pair=PAIR)
            self.assertFalse(policy.allows(decision, INPUTS, PAIR, 'candidate'))
            self.assertEqual(decision['result'], 'incomplete' if step == 'extra' else 'regression')

    def test_approval_is_specific_to_build_pair_and_exact_observations(self):
        stage = 'candidate'
        actual = policy.expected(stage, INPUTS)
        decision = policy.decide(stage, INPUTS, actual, pair=PAIR)
        for key in INPUTS:
            changed = dict(INPUTS, **{key: '6' * 64})
            self.assertFalse(policy.allows(decision, changed, PAIR, stage))
        for pair in (None, {}, dict(PAIR, system='9' * 64), dict(PAIR, data='a' * 64), dict(PAIR, more=True)):
            self.assertFalse(policy.allows(decision, INPUTS, pair, stage))
        for key in ('approval', 'stage', 'inputs_sha256', 'result', 'eligible', 'schema'):
            self.assertFalse(policy.allows(dict(decision, **{key: None}), INPUTS, PAIR, stage))
        for row in (None, {}, decision['checks'][0]):
            changed = deepcopy(decision)
            changed['checks'].append(row)
            self.assertFalse(policy.allows(changed, INPUTS, PAIR, stage))

    def test_old_profile_must_open_the_newest_files(self):
        baseline = policy.expected('baseline', INPUTS)
        current = policy.expected('candidate', INPUTS)
        old = policy.expected('restored', INPUTS)
        for part in ('document', 'save'):
            self.assertEqual(baseline['after_' + part], current['before_' + part])
            self.assertNotEqual(current['before_' + part], current['after_' + part])
            self.assertEqual(current['after_' + part], old['before_' + part])
            self.assertEqual(current['after_' + part], old['after_' + part])
            actual = dict(old, **{'after_' + part: baseline['after_' + part]})
            self.assertEqual(policy.decide('restored', INPUTS, actual, pair=PAIR)['result'], 'regression')
        self.assertEqual(baseline['profile_version'], old['profile_version'])
        self.assertNotEqual(old['profile_version'], current['profile_version'])

    def test_runtime_media_cannot_be_combined_with_external_or_unrelated_suites(self):
        for mode in ('desktop', 'games', 'history', 'access', 'window_access', 'rebuild', 'integration',
                     'installers', 'archive'):
            with self.subTest(mode=mode), self.assertRaises(RuntimeError):
                kit.medium(None, None, runner=True, profiles=True, review=Path('no-media'), **{mode: True})
        with self.assertRaises(RuntimeError):
            kit.medium(None, None, runner=True, review=Path('no-media'))

    def test_require_acceleration_can_explain_a_missing_device_or_denied_access(self):
        with mock.patch.object(update.vm, 'acceleration', return_value=['-accel', 'tcg']), \
                mock.patch.object(Path, 'exists', return_value=False):
            self.assertEqual(update.requirement(require_kvm=True), 'hardware-unavailable')
        with mock.patch.object(update.vm, 'acceleration', return_value=['-accel', 'tcg']), \
                mock.patch.object(Path, 'exists', return_value=True):
            self.assertEqual(update.requirement(require_kvm=True), 'permission-denied')
        with mock.patch.object(update.shutil, 'which', return_value=None):
            self.assertEqual(update.requirement(require_kvm=False), 'unsupported')

    def test_gui_that_saves_then_exits_with_an_error_cannot_pass(self):
        data = json.loads((REPORTS / 'windows-update-refused-2026-12-29.json').read_bytes())
        self.assertEqual(data['result'], 'regression')
        item, = data['events']
        self.assertIsNone(item['selected'])
        review = item['decision']
        failures = [(r['step'], r['actual']) for r in review['checks'] if r['result'] != 'match']
        self.assertEqual(failures, [('association_exit', dict(schema=1, kind='program', win32=1, shell=1))])
        actual = {r['step']: r['actual'] for r in review['checks']}
        self.assertEqual(review, policy.decide('baseline', data['inputs'], actual, pair=item['pair']))
        self.assertFalse(policy.allows(review, data['inputs'], item['pair'], 'baseline'))
        with self.assertRaises(RuntimeError):
            update.verify(data)


class CompatibilityHistory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = json.loads((REPORTS / 'windows-update-2026-12-29.json').read_bytes())

    def test_only_the_recorded_historical_sources_may_omit_the_new_downloader(self):
        reviewed = self.report['inputs']['sources']
        self.assertNotIn('arch_snapshot.py', reviewed)
        self.assertEqual(policy.identity(reviewed), update.LEGACY_SOURCES)
        current = update.source_hashes()
        self.assertTrue(set(kit.KIT_TOOLS) <= set(current))
        for altered in (dict(reviewed, **{'arch_windows_kit.py': '0' * 64}),
                        {name: digest for name, digest in current.items() if name != 'arch_snapshot.py'}):
            trial = deepcopy(self.report)
            trial['inputs']['sources'] = altered
            with self.assertRaisesRegex(RuntimeError, 'Unreviewed environment'):
                update.verify(trial)

    def test_completed_review_uses_the_two_original_windows_kits(self):
        update.verify(self.report)
        inputs = self.report['inputs']
        for field, fixture in (('reference', WINDOWS), ('game_reference', GAME)):
            sample = inputs[field]
            self.assertEqual(sample['sha256'], policy.identity(fixture))
            self.assertEqual(sample['build'], fixture['build'])
            for arch, images in sample['fixture']['binaries'].items():
                for name, value in images.items():
                    self.assertEqual(value, fixture['fixture']['binaries'][arch][name])
        baseline, broken, updated, restored = self.report['events']
        self.assertEqual([e['decision']['result'] for e in self.report['events']],
                         ['verified', 'regression', 'verified', 'verified'])
        self.assertEqual(broken['selected'], 'baseline')
        self.assertEqual(baseline['active'], updated['previous'])
        self.assertEqual(updated['pair']['data'], restored['source_data'])
        self.assertEqual(baseline['pair']['system'], restored['parent_system'])
        for event in (baseline, updated, restored):
            actual = {r['step']: r['actual'] for r in event['decision']['checks']}
            for key, value in policy.expected(event['stage'], INPUTS).items():
                self.assertEqual(policy.identity(actual[key]), policy.identity(value))

    def test_each_of_the_four_boot_records_is_required(self):
        for i in range(4):
            for key, value in (('baseline_unchanged', False), ('selected', None),
                               ('allocated_bytes', {'system': 0, 'data': 8}), ('firmware', 'unknown'),
                               ('boot', self.report['events'][(i + 1) % 4]['boot'])):
                changed = deepcopy(self.report)
                changed['events'][i][key] = value
                with self.subTest(stage=i, field=key), self.assertRaises(RuntimeError):
                    update.verify(changed)
            changed = deepcopy(self.report)
            changed['events'][i]['decision']['checks'].pop()
            with self.assertRaises(RuntimeError):
                update.verify(changed)
            changed['events'].pop(i)
            with self.assertRaises(RuntimeError):
                update.verify(changed)

    def test_a_rollback_must_reuse_the_old_profile_and_the_new_data(self):
        a, _, b, _ = self.report['events']
        for key, value in (('parent_system', b['pair']['system']), ('source_data', a['pair']['data']),
                           ('previous', b['active']), ('active', b['active']), ('pair', a['pair'])):
            changed = deepcopy(self.report)
            changed['events'][3][key] = value
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                update.verify(changed)

    def test_only_a_complete_and_cleaned_test_can_be_rechecked(self):
        for key, value in (('result', 'incomplete'), ('temporary_disks_removed', False), ('stage', 'restored')):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                update.verify(dict(self.report, **{key: value}))

    def test_a_changed_system_never_starts_a_vm_or_refreshes_a_receipt(self):
        with mock.patch.object(update.vm, 'verify_images', return_value=(
                None, {'system-template.img': '0' * 64}, 'grub')), \
                mock.patch.object(update, 'exercise') as boot, \
                mock.patch.object(update.vm, 'open_guarded_log') as save:
            with self.assertRaisesRegex(RuntimeError, 'Repeat the review'):
                update.check_current(REPORTS / 'windows-update-2026-12-29.json', None, None)
        save.assert_not_called()
        boot.assert_not_called()

    def test_compare_does_not_fetch_anything_missing_from_the_cache(self):
        with tempfile.TemporaryDirectory() as name, mock.patch.object(kit.subprocess, 'run') as command:
            with self.assertRaisesRegex(RuntimeError, 'Missing cached test input'):
                kit.download(Path(name), *kit.OLDER_DB, offline=True)
            command.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, 'Offline comparison requires'):
            kit.medium(None, None, compare_only=True)

    def test_the_complete_media_manifest_is_compared_offline(self):
        inputs = self.report['inputs']
        hashes = {'system-template.img': inputs['system_sha256'], 'packages.lock': inputs['packages_sha256']}
        runner = dict(inputs['runner'], review=GAME, build_ms=1)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(update.vm, 'verify_images', return_value=(None, hashes, 'grub')), \
                mock.patch.object(update.vm, 'acceleration', return_value=['-accel', inputs['acceleration']]), \
                mock.patch.object(update, 'source_hashes', return_value=inputs['sources']), \
                mock.patch.object(update, 'qemu_version', return_value=inputs['qemu']), \
                mock.patch.object(update, 'ROOT', Path(tmp)), \
                mock.patch.object(kit, 'medium', return_value=(None, '0' * 64, WINDOWS, runner)) as build:
            (Path(tmp) / 'build').mkdir()
            with self.assertRaisesRegex(RuntimeError, 'medium'):
                update.check_current(REPORTS / 'windows-update-2026-12-29.json', None, None)
            self.assertTrue(build.call_args.kwargs['compare_only'])
