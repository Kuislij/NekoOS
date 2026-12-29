"""Replay the non-secret assertions from the original profile reports."""
import hashlib
import json
from pathlib import Path
import unittest

EVIDENCE = Path(__file__).resolve().parents[1] / 'docs/validation'


def report(name):
    return json.loads((EVIDENCE / f'personal-{name}-2026-12-29.json').read_bytes())


def screenshot(name):
    data = (EVIDENCE / f'personal-{name}-2026-12-29.png').read_bytes()
    if not data.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ValueError('Not a PNG')
    return hashlib.sha256(data).hexdigest()


class PersonalEvidence(unittest.TestCase):
    def test_isolated_window_and_profile_runs_used_the_same_template(self):
        desk = report('window')
        system = report('profile')
        for run in (desk, system):
            self.assertEqual(run['result'], 'passed')
            self.assertRegex(run['template'], '^[a-f0-9]{64}$')
        self.assertEqual(desk['template'], system['template'])
        self.assertLessEqual(system['sources'].items(), desk['sources'].items())
        self.assertTrue(desk['password_mismatch_rejected'] and desk['public_account_rejected'])
        self.assertFalse(desk['physical'])
        self.assertEqual(desk['network'], 'offline')
        for step in ('create', 'run', 'greeter'):
            self.assertEqual(screenshot('window-' + step), desk['screenshots'][f'arch-personal-window-{step}.png'])
        for step in ('standard-desktop', 'admin-document', 'unattended', 'updated-document',
                     'recovered', 'returned-document', 'changed-desktop'):
            self.assertEqual(screenshot(step), system['screenshots'][step])

    def test_a_focused_form_was_painted_when_returning_from_a_missing_greeter(self):
        data = report('lock')
        window = report('lock-window')
        order = report('order')
        self.assertEqual((data['result'], window['result']), ('passed', 'passed'))
        self.assertEqual(window['template'], data['template'])
        self.assertEqual(data['template'], order['fixed_template'])
        self.assertLessEqual(data['sources'].items(), window['sources'].items())
        for path, digest in order['inputs_sha256'].items():
            if not path.startswith('tests/'):
                self.assertEqual(data['sources'][path], digest)
        self.assertTrue(window['public_account_rejected'] and window['password_mismatch_rejected'])
        self.assertEqual(data['painted'], ['visitor-created', 'standard-login', 'owner-created', 'admin-login',
                                           'unattended', 'updated-login', 'recovered', 'returned-login',
                                           'password-login', 'stale-password-refused', 'changed-login'])
        for stage in ('owner-created', 'unattended', 'recovered', 'returned-document',
                      'stale-password-refused', 'changed-desktop'):
            self.assertEqual(screenshot('lock-' + stage), data['screenshots'][stage])

    def test_account_roles_and_update_history(self):
        for name in ('profile', 'lock'):
            with self.subTest(name=name):
                self.check_update(report(name))

    def check_update(self, data):
        self.assertEqual((data['root'], data['demo'], data['serial']), ('locked', 'absent', 'null, ttyS0 getty masked'))
        self.assertEqual([(a['role'], a['locale'], a['sudo']) for a in data['accounts']],
                         [('standard', 'en_US.UTF-8', False), ('admin', 'ru_RU.UTF-8', True)])
        for user in data['accounts']:
            self.assertEqual(user['home_mode'], '0700')
            self.assertEqual(user['uid'], 1000)
        step = data['upgrade']
        self.assertEqual(step['update_boots'], ['bios', 'uefi'])
        self.assertIn('without user input', step['activation'])
        self.assertIn('GREETER', step['failure'])
        self.assertIn('refused stale root', step['changed_password'])
        self.assertEqual(step['initial'], step['returned'])
        self.assertNotEqual(step['updated']['PACKAGES'], step['returned']['PACKAGES'])
        doc = step['document']
        self.assertEqual(len({doc['initial'], doc['edited'], doc['updated']}), 3)
        self.assertEqual(doc['updated'], doc['returned'])


if __name__ == '__main__':
    unittest.main()
