"""The offline media and the irreversible part of the preview have fixed inputs."""
import copy
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, call
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / 'compat/windows/desktop'
sys.path[:0] = [str(ROOT / 'tools'), str(ROOT)]
import windows_preview_bundle as bundle
from compat.windows.desktop import panel


PLAN = '\n'.join(['state=disabled', 'version=0.1.0-2', 'bytes=1000', 'installed=5000', 'needed=6000',
                  'available=7000', 'release=' + 'a' * 64, 'ticket=' + 'b' * 64])
HANDLERS = 'version=987:123\n' + ''.join(f'{name}=false\n' for name in panel.TYPES)


class Panel(unittest.TestCase):
    def test_candidate_has_no_upgrade_path(self):
        trial = PLAN.replace(bundle.VERSION, bundle.CANDIDATE)
        self.assertEqual(panel.Plan.read(trial).action, 'enable')
        self.assertEqual(panel.Plan.read(trial.replace('disabled', 'enabled')).action, 'disable')
        with self.assertRaises(RuntimeError):
            panel.Plan.read(trial.replace('disabled', 'upgrade'))
        with self.assertRaises(RuntimeError):
            panel.Plan.read(trial.replace(bundle.CANDIDATE, '0.1.0-7'))
        with self.assertRaisesRegex(RuntimeError, 'predecessor'):
            bundle.stage(ROOT, None, None, version=bundle.CANDIDATE, predecessor='a' * 64)

    def test_removal_states_the_working_space_instead_of_another_download(self):
        sample = PLAN.replace('5000', str(594 << 20)).replace('6000', str(32 << 20))
        remove = panel.Plan.read(sample.replace('disabled', 'enabled')).summary()
        self.assertIn('594,0 МиБ', remove)
        self.assertIn('Для удаления требуется 32,0 МиБ', remove)
        self.assertNotIn('Загрузка', remove)
        install = panel.Plan.read(sample).summary()
        self.assertIn('Загрузка из сети 0 Б', install)
        self.assertIn('После установки 594,0 МиБ', install)

    def test_strict_controller_response(self):
        plan = panel.Plan.read(PLAN)
        self.assertTrue(plan.allowed)
        self.assertFalse(plan.enabled)
        self.assertEqual((plan.archive, plan.installed, plan.needed, plan.free), (1000, 5000, 6000, 7000))
        for changed in [PLAN + '\nstate=enabled', PLAN + '\nextra=foo', PLAN[:-1], PLAN.replace('a' * 64, 'A' * 64),
                        PLAN.replace('disabled', 'maybe'), PLAN.replace('1000', '-1'), PLAN.replace('5000', '0')]:
            with self.assertRaises(RuntimeError):
                panel.Plan.read(changed)

    @patch.object(panel, 'execute')
    def test_no_consent_or_change_on_insufficient_space(self, execute):
        with self.assertRaisesRegex(RuntimeError, 'места'):
            panel.modify(panel.Plan.read(PLAN.replace('7000', '5999')))
        execute.assert_not_called()

    @patch.object(panel, 'execute')
    def test_install_does_not_make_an_application_the_default(self, execute):
        choices = panel.Choices('absent', (False, False), False)
        panel.modify(panel.Plan.read(PLAN))
        execute.assert_called_once_with(panel.PKEXEC, '--disable-internal-agent', bundle.CONTROL, 'enable', 'b' * 64)
        choices.change('enable', 'msi')
        self.assertEqual(execute.call_args, call(panel.DEFAULTS, 'enable', 'msi', 'absent'))
        with self.assertRaises(RuntimeError):
            choices.change('enable', 'other')

    @patch.object(panel, 'execute')
    def test_only_the_reviewed_upgrade_has_its_own_action_and_leaves_handlers_alone(self, execute):
        raw = PLAN.replace('disabled', 'upgrade')
        plan = panel.Plan.read(raw)
        self.assertEqual(plan.action, 'upgrade')
        self.assertTrue(plan.enabled)
        self.assertIn('Обновление', plan.summary())
        self.assertNotIn('удаления', plan.summary())
        self.assertIn('обновлён', panel.modify(plan))
        execute.assert_called_once_with(panel.PKEXEC, '--disable-internal-agent', bundle.CONTROL, 'upgrade', 'b' * 64)
        for bad in (raw.replace('0.1.0-2', '0.1.0-1'), raw.replace('0.1.0-2', '0.1.0-3'),
                    raw.replace('version=', 'other='), raw.replace('7000', '5999')):
            with self.assertRaises(RuntimeError):
                panel.modify(panel.Plan.read(bad))
        self.assertEqual(execute.call_count, 1)

    @patch.object(panel, 'execute')
    def test_other_user_preferences_are_never_passed_to_pkexec(self, execute):
        execute.return_value = HANDLERS.replace('false', 'true', 1)
        choices = panel.Choices.read()
        self.assertTrue(choices.selected('exe'))
        self.assertFalse(choices.selected('msi'))
        plan = panel.Plan.read(PLAN.replace('disabled', 'enabled'))
        execute.reset_mock()
        execute.side_effect = RuntimeError('cancelled')
        with self.assertRaisesRegex(RuntimeError, 'cancelled'):
            panel.modify(plan)
        action = call(panel.PKEXEC, '--disable-internal-agent', bundle.CONTROL, 'disable', 'b' * 64)
        self.assertEqual(execute.call_args_list, [action])
        execute.reset_mock()
        status = call(panel.DEFAULTS, 'status')
        execute.side_effect = ['', RuntimeError('unreadable')]
        with self.assertRaisesRegex(RuntimeError, 'удалён'):
            panel.modify(plan)
        self.assertEqual(execute.call_args_list, [action, status])
        execute.reset_mock()
        execute.side_effect = ['', HANDLERS.replace('987:123', '988:456'), RuntimeError('changed again')]
        with self.assertRaisesRegex(RuntimeError, 'удалён.*changed again'):
            panel.modify(plan)
        self.assertEqual(execute.call_args_list, [action, status, call(panel.DEFAULTS, 'disable', 'both', '988:456')])

    @patch.object(panel, 'execute')
    def test_an_unreadable_mimeapps_does_not_authorize_an_association(self, execute):
        execute.side_effect = [PLAN, HANDLERS.replace(':', '/')]
        plan, choices, warning = panel.inspect()
        self.assertFalse(plan.enabled)
        self.assertIsNone(choices)
        self.assertIn('Xfce', warning)

    def test_distinct_polkit_actions_without_retained_authorization(self):
        policies = ET.parse(DESKTOP / 'org.nekoos.windows.policy').findall('action')
        self.assertEqual(len(policies), 3)
        for action, verb in zip(policies, ['enable', 'disable', 'upgrade']):
            self.assertEqual(action.get('id'), 'org.nekoos.windows.' + verb)
            self.assertEqual({i.tag: i.text for i in action.find('defaults')}, {
                'allow_any': 'no', 'allow_inactive': 'no', 'allow_active': 'auth_admin'})
            self.assertEqual({i.get('key'): i.text for i in action.findall('annotate')}, {
                'org.freedesktop.policykit.exec.path': bundle.CONTROL,
                'org.freedesktop.policykit.exec.argv1': verb})


class Supply(unittest.TestCase):
    def test_only_reviewed_pairs_offer_an_update(self):
        pairs = {'0.1.0-2': '0.1.0-1', '0.1.0-6': '0.1.0-5'}
        self.assertEqual(bundle.UPGRADE_FROM, pairs)
        self.assertEqual(panel.UPGRADE_FROM, pairs)
        for version in bundle.REVIEWS:
            text = PLAN.replace(bundle.VERSION, version)
            self.assertEqual(panel.Plan.read(text).source_version, '')
            upgrade = text.replace('disabled', 'upgrade')
            if version in pairs:
                if version == bundle.CANDIDATE:
                    for invalid in (bundle.PREVIOUS, bundle.DOCUMENTS, bundle.CANDIDATE):
                        with self.assertRaises(RuntimeError):
                            panel.Plan.read(upgrade + '\nsource=' + invalid)
                    upgrade += '\nsource=' + bundle.GLX
                plan = panel.Plan.read(upgrade)
                self.assertEqual(plan.source_version, pairs[version])
                self.assertEqual(plan.action, 'upgrade')
            else:
                with self.assertRaises(RuntimeError):
                    panel.Plan.read(upgrade)

    def test_metadata_probe_accepts_only_the_matching_reviewed_filename(self):
        trial = Path(bundle.build.PKG)
        with tempfile.TemporaryDirectory() as name, patch.object(bundle.build, 'arch', side_effect=TimeoutError) as run:
            for other in (bundle.PREVIOUS, bundle.VERSION, bundle.PORTABLE, bundle.DOCUMENTS, bundle.GLX, '0.1.0-7'):
                with self.assertRaisesRegex(RuntimeError, 'archive name'):
                    bundle.package_info(trial, ROOT, Path(name), other)
            run.assert_not_called()
            with self.assertRaises(TimeoutError):
                bundle.package_info(trial, ROOT, Path(name), bundle.CANDIDATE)
            run.assert_called_once()

    def test_releases_keep_separate_and_exact_review_records(self):
        self.assertEqual(bundle.VERSION, '0.1.0-2')
        self.assertEqual(bundle.CANDIDATE, bundle.build.VERSION)
        for version in (bundle.PREVIOUS, bundle.VERSION, bundle.PORTABLE, bundle.DOCUMENTS, bundle.GLX, bundle.CANDIDATE):
            self.assertEqual(bundle.reviewed(ROOT, version)['package'], f'neko-windows-{version}-x86_64.pkg.tar.zst')
            self.assertEqual({f for f, _ in bundle.REVIEWS.values()} & set(bundle.sources_for(version)),
                             {bundle.REVIEWS[version][0]})
            with tempfile.TemporaryDirectory() as name:
                root = Path(name)
                path = root / bundle.REVIEWS[version][0]
                path.parent.mkdir(parents=True)
                path.write_bytes((ROOT / bundle.REVIEWS[version][0]).read_bytes() + b'\n')
                with self.assertRaisesRegex(RuntimeError, 'Changed component review'):
                    bundle.reviewed(root, version)

    def test_unreviewed_local_outputs_cannot_be_signed_from_a_self_report(self):
        for version in (bundle.PREVIOUS, bundle.VERSION, bundle.PORTABLE, bundle.DOCUMENTS, bundle.GLX, bundle.CANDIDATE):
            with self.subTest(version=version):
                self.check_supply(version)

    def check_supply(self, version):
        original = bundle.reviewed(ROOT, version)
        self.assertEqual(original['builds'][0], original['builds'][1])
        if version == bundle.CANDIDATE:
            self.assertEqual(original['inputs'], {str(name): bundle.sha(bundle.regular(ROOT / name))
                                                 for name in bundle.build.INPUTS})
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            report = copy.deepcopy(original)
            for filename in (original['package'], original['sources']):
                payload = b'not the reviewed build'
                (folder / filename).write_bytes(payload)
                for build in report['builds']:
                    build[filename] = dict(bytes=len(payload), sha256=bundle.sha(payload))
            (folder / 'build.json').write_bytes(bundle.encode(report))
            with self.assertRaisesRegex(RuntimeError, 'matching builds'):
                bundle.verify_build(ROOT, folder, version)
            (folder / 'build.json').write_bytes(bundle.encode(original))
            with self.assertRaisesRegex(RuntimeError, 'Changed build output'):
                bundle.verify_build(ROOT, folder, version)

    @unittest.skipUnless(shutil.which('rustc'), 'rustc required')
    def test_plan_and_transaction_guards(self):
        with tempfile.TemporaryDirectory() as name:
            binary = Path(name) / 'control'
            env = dict(os.environ, NEKO_PREVIEW_KEY='d' * 64, NEKO_PREVIEW_SIGNER='A' * 40,
                       NEKO_PREVIEW_RELEASE='e' * 64)
            cases = [(version, '') for version in bundle.REVIEWS] + [(bundle.CANDIDATE, 'f' * 64)]
            for version, prior in cases:
                settings = dict(env, NEKO_PREVIEW_VERSION=version, NEKO_PREVIEW_PREVIOUS=prior)
                subprocess.run(['rustc', '--edition=2024', '-Dwarnings', '--test', DESKTOP / 'control.rs',
                                '-o', binary], env=settings, check=True, timeout=90)
                subprocess.run([binary], check=True, timeout=30)


if __name__ == '__main__':
    unittest.main()
