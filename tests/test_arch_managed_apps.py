"""Managed app plans are inventory-bound, reversible and never self-activating."""
from contextlib import redirect_stderr
from copy import deepcopy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_managed_apps as managed

client = managed.apps
base = managed.base
BROWSER = managed.BROWSER
VIEWER = managed.VIEWER
TESTING = managed.TESTING
APPROVED = json.loads((ROOT / 'arch/releases/testing.json').read_text())


def record(snapshot='imported', installed=()):
    day = base.SNAPSHOT if snapshot == 'imported' else snapshot
    return {'snapshot': snapshot, 'facts': {'KERNEL': 'kernel',
            'PACKAGES': managed.INVENTORIES[day][tuple(sorted(installed))]}}


def change(source, action='install', identity=BROWSER):
    return managed.transaction(source, APPROVED, {'operation': action, 'id': identity})


class ManagedAppTests(unittest.TestCase):
    def test_roundtrip_all_reviewed_inventories(self):
        for day in ('imported', TESTING):
            for installed in ((), ('librewolf',), ('ristretto',), ('librewolf', 'ristretto')):
                source = record(day, installed)
                for identity, package in ((BROWSER, 'librewolf'), (VIEWER, 'ristretto')):
                    present = package in installed
                    action = 'remove' if present else 'install'
                    opposite = 'install' if present else 'remove'
                    with self.subTest(day=day, installed=installed, identity=identity):
                        self.assertFalse(change(source, opposite, identity)['change'])
                        step = change(source, action, identity)
                        self.assertTrue(step['change'])
                        self.assertFalse(step['full_upgrade'])
                        self.assertEqual(step['generation_snapshot'], day)
                        self.assertEqual(step['extra_packages'], [])
                        target = record(day, set(installed) ^ {package})
                        self.assertEqual(step['after_sha256'], target['facts']['PACKAGES'])
                        reverse = change(target, opposite, identity)
                        self.assertEqual(step['application_delta_bytes'], -reverse['application_delta_bytes'])
                        self.assertEqual(step['before_sha256'], reverse['after_sha256'])

    def test_upgrade_is_the_supported_complete_release_or_noop(self):
        self.assertEqual(TESTING, APPROVED['snapshot'])
        installed = ('librewolf', 'ristretto')
        plan = change(record(installed=installed), 'update')
        self.assertEqual(plan['installed_version'], '156.0.1_1-1')
        self.assertEqual(plan['version'], '157.0.0_1-1')
        self.assertTrue(plan['full_upgrade'])
        self.assertIn('openssl', plan['extra_packages'])
        self.assertEqual(len(plan['extra_packages']), 11)
        self.assertEqual(plan['download_bytes'], 267842772)
        self.assertEqual(plan['after_sha256'], record(TESTING, installed)['facts']['PACKAGES'])
        for source, identity in ((record(TESTING, installed), BROWSER), (record(installed=installed), VIEWER)):
            no_op = change(source, 'update', identity)
            self.assertFalse(no_op['change'])
            self.assertEqual(no_op['generation_snapshot'], source['snapshot'])
            self.assertFalse(no_op['extra_packages'])
            self.assertEqual(no_op['download_bytes'], 0)
        with self.assertRaises(RuntimeError):
            change(record(), 'update')

    def test_rejects_unknown_inventories_releases_and_overrides(self):
        for arg in (None, {}, {'operation': 'install', 'id': BROWSER, 'path': '/tmp/other'},
                    {'operation': 'update', 'id': 'org.xfce.Thunar'}, {'operation': 'install', 'id': ['bad']},
                    {'operation': 'run', 'id': BROWSER}):
            with self.assertRaises(RuntimeError):
                managed.transaction(record(), APPROVED, arg)
        for day, digest in [('imported', 'a' * 64), (TESTING, base.BASE), ('other', base.BASE)]:
            with self.assertRaises(RuntimeError):
                change({'snapshot': day, 'facts': {'PACKAGES': digest}})
        with self.assertRaises(RuntimeError):
            managed.transaction(record(), dict(APPROVED, snapshot='2026/10/02'),
                                {'operation': 'install', 'id': VIEWER})
        with patch.object(client, 'plan', return_value={'selected': None}), self.assertRaises(RuntimeError):
            change(record())

    def test_request_previews_and_noops_cannot_stage(self):
        manager = Mock()
        manager.load.return_value = {'active': 'a', 'generations': {'a': record()}, 'previous': 'p'}
        manager.approved_release.return_value = APPROVED, {'sha256': 'a' * 64}
        manager.staging_plan.return_value = {'prepare_blockers': [], 'storage': {}, 'previous': 'p'}
        self.assertFalse(managed.execute(manager, 'install', BROWSER)['prepared'])
        self.assertFalse(managed.execute(manager, 'remove', VIEWER, True)['change'])
        manager.staging_plan.return_value['prepare_blockers'] = ['unconfirmed_boot']
        with self.assertRaisesRegex(RuntimeError, 'unconfirmed_boot'):
            managed.execute(manager, 'install', VIEWER, True)
        manager.prepare.assert_not_called()
        manager.activate.assert_not_called()

    def test_candidate_metadata_cannot_change_target_package_or_advance_snapshot(self):
        source = record()
        request = {'operation': 'install', 'id': BROWSER}
        state = {'active': 'a', 'generations': {'a': source, 'b': record(installed=['librewolf'])},
                 'pending': {'phase': 'ready', 'id': 'b', 'source': {}, 'approval_sha256': 'b' * 64,
                             'release': APPROVED, 'application': request}}
        managed.validate_candidate(state)
        for modified in ({'application': dict(request, id=VIEWER)}, {'application': None},
                         {'application': dict(request, operation='remove')}):
            with self.assertRaises(RuntimeError):
                managed.validate_candidate(dict(state, pending={**state['pending'], **modified}))
        for invalid in [record(TESTING, ('librewolf',)), record(), record(installed=['ristretto'])]:
            with self.assertRaises(RuntimeError):
                managed.validate_candidate(dict(state, generations={'a': source, 'b': invalid}))
        for field in ('source', 'approval_sha256'):
            copy = deepcopy(state)
            del copy['pending'][field]
            with self.assertRaises(RuntimeError):
                managed.validate_candidate(copy)

    def test_catalog_versions_follow_the_root_and_keep_old_pins(self):
        with tempfile.TemporaryDirectory() as work, patch.object(client, 'MANAGED_RELEASE', Path(work) / 'release'):
            old = client.local_catalog()
            client.MANAGED_RELEASE.write_text('snapshot=imported\nchannel=local\n')
            self.assertEqual(old, client.local_catalog())
            client.MANAGED_RELEASE.write_text('snapshot=' + TESTING + '\nchannel=testing\n')
            new = client.local_catalog()
            for identity, version in ((BROWSER, '157.0.0_1-1'), ('org.mozilla.firefox', '157.0-1')):
                pin = client.pinned(identity, client.plan(old, identity)['selected'])
                self.assertEqual(client.plan(new, identity)['selected']['package_version'], version)
                self.assertEqual(client.plan(new, identity, pin)['status'], 'pinned_unavailable')
                self.assertIsNotNone(client.plan(old, identity, pin)['selected'])
            for bad in ('', 'snapshot=unknown', 'snapshot=imported\nsnapshot=imported'):
                client.MANAGED_RELEASE.write_text(bad)
                with self.assertRaises(ValueError):
                    client.local_catalog()

    def test_no_abbreviated_confirmation(self):
        for main in (managed.main, client.main):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as failure:
                main(['install', VIEWER, '--conf'])
            self.assertEqual(failure.exception.code, 2)

    def test_guest_receives_only_reviewed_data(self):
        for source in (record(), record(TESTING)):
            plan = change(source)
            command = managed.command('a' * 32, plan, APPROVED)
            self.assertEqual(command[:3], ['sudo', '-n', '/run/neko-stage-app'])
            self.assertEqual(command[6:8], list((base.DATABASES if source['snapshot'] == 'imported'
                                                 else APPROVED['databases']).values()))
            self.assertEqual(command[8:10], ['librewolf', plan['version']])
            for script in (managed.check_before, managed.check_after, managed.health_check):
                subprocess.run(['bash', '-n', '-c', script(plan)], check=True)
        helper = ROOT / 'tools/arch_stage_app.sh'
        text = helper.read_text()
        self.assertNotIn('--nodeps', text)
        self.assertNotIn('--overwrite', text)
        self.assertIn('SigLevel = Required TrustedOnly', text)
        self.assertNotIn('-Syy', text)
        self.assertIn('-R --noconfirm -- "$package"', text)
        self.assertNotEqual(subprocess.run(['bash', helper, 'arbitrary'], capture_output=True).returncode, 0)
