"""Managed app plans are inventory-bound, reversible and never self-activating."""
from contextlib import redirect_stderr
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_managed_apps as managed
import neko_managed as shared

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
    def test_confirmed_cli_forwards_the_per_boot_limit_without_changing_the_request(self):
        import arch_managed_apps_test as exercise
        import arch_update as update
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            manager = Mock(root=root, timeout=3123)
            with patch.object(exercise.subprocess, 'run', return_value=Mock(returncode=0, stdout='{}')) as run:
                exercise.client(manager, 'install', BROWSER, '--confirm')
                cmd = run.call_args.args[0]
                self.assertEqual(cmd[:5], ['bash', 'os', 'arch', 'apps', '--managed'])
                self.assertEqual(run.call_args.kwargs['timeout'], manager.timeout * 4 + 300)
            state = root / 'out/arch/managed/state.json'
            state.parent.mkdir(parents=True)
            state.touch()
            with patch.object(managed, 'ROOT', root), patch.object(managed.os, 'geteuid', return_value=1000), \
                    patch.object(update, 'Manager') as create, patch.object(update.vm, 'file_lock'), \
                    patch.object(managed, 'execute', return_value={}) as execute, patch('builtins.print'):
                managed.main(cmd[5:])
                create.assert_called_once_with(timeout=3123)
                execute.assert_called_once_with(create.return_value, 'install', BROWSER, True)
                create.reset_mock()
                managed.main(['update', BROWSER, '--json'])
                create.assert_called_once_with()
                execute.assert_called_with(create.return_value, 'update', BROWSER, False)

    def test_invalid_limit_does_not_open_a_generation(self):
        import arch_update as update
        with patch.object(update, 'Manager') as create:
            for value in ('0', '-1', 'none', '2.5'):
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as failure:
                    managed.main(['update', BROWSER, '--confirm', '--timeout', value])
                self.assertEqual(failure.exception.code, 2)
            create.assert_not_called()

    def test_desktop_update_matches_the_cli_and_never_approves_a_release(self):
        listing = 'firefox 156.0.1-1\nlibrewolf 156.0.1_1-1\n'
        digest = hashlib.sha256(listing.encode()).hexdigest()
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, {'XDG_CONFIG_HOME': work}), \
                patch.object(client, 'MANAGED_RELEASE', Path(work) / 'release'), \
                patch.dict(shared.INVENTORIES[base.SNAPSHOT], {('librewolf',): digest}), \
                patch.object(base, 'DB_LOCK', Path(work) / 'db.lck'), \
                patch.object(base, 'query', return_value=listing) as query:
            client.MANAGED_RELEASE.write_text('snapshot=imported\nchannel=local\n')
            catalog = client.local_catalog()
            expected = change(record(installed=['librewolf']), 'update')
            result = client.overview(catalog)['updates']
            query.assert_called_once_with(base.PACMAN, '-Q')
            self.assertEqual(result['transaction'], expected)
            self.assertEqual(result['status'], 'preview')
            self.assertFalse(result['online_check'])
            self.assertFalse(result['blocked_by'])
            for value in (expected['installed_version'], expected['version'], *expected['extra_packages']):
                self.assertIn(value, result['summary'])
            for identity, label in ((BROWSER, 'LibreWolf'), ('org.mozilla.firefox', 'Firefox')):
                self.assertFalse(client.pin_path(identity).exists())
                client.preference(catalog, identity, 'pin', source='arch')
                before = client.pin_path(identity).read_bytes()
                conflict = client.overview(catalog)['updates']
                self.assertEqual(conflict['status'], 'blocked')
                self.assertEqual(conflict['blocked_by'], [label])
                self.assertEqual(conflict['transaction'], expected)
                self.assertEqual(client.pin_path(identity).read_bytes(), before)
                client.preference(catalog, identity, 'unpin')
            for identity in (BROWSER, 'org.mozilla.firefox'):
                client.preference(catalog, identity, 'pin', source='arch')
            self.assertEqual(client.overview(catalog)['updates']['blocked_by'], ['LibreWolf', 'Firefox'])
            client.preference(catalog, BROWSER, 'unpin')
            client.preference(catalog, 'org.mozilla.firefox', 'unpin')
            self.assertEqual(client.overview(catalog)['updates'], result)
            self.assertNotIn('approval_sha256', expected)
            self.assertNotIn('prepared', expected)

    def test_unknown_busy_or_corrupt_guest_state_never_shows_a_stale_upgrade(self):
        listing = 'librewolf 156.0.1_1-1\n'
        digest = hashlib.sha256(listing.encode()).hexdigest()
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, {'XDG_CONFIG_HOME': work}), \
                patch.dict(shared.INVENTORIES[base.SNAPSHOT], {('librewolf',): digest}), \
                patch.object(base, 'DB_LOCK', Path(work) / 'db.lck'):
            def unavailable(text):
                result = shared.update_preview(base.SNAPSHOT, text)
                self.assertIsNone(result['transaction'])
                self.assertEqual(result['status'], 'unavailable')
                self.assertNotIn('157.0', result['summary'])
                return result['summary']

            unavailable(listing + 'changed 1.2-3\n')
            base.DB_LOCK.touch()
            self.assertIn('занята', unavailable(listing))
            base.DB_LOCK.unlink()
            pin = client.pin_path(BROWSER)
            pin.parent.mkdir(parents=True)
            pin.write_text('invalid private pin')
            self.assertNotIn('private', unavailable(listing))
            self.assertEqual(pin.read_text(), 'invalid private pin')

    def test_updated_snapshot_needs_no_second_download_or_pin_change(self):
        listing = 'librewolf 157.0.0_1-1\n'
        digest = hashlib.sha256(listing.encode()).hexdigest()
        with patch.dict(shared.INVENTORIES[TESTING], {('librewolf',): digest}), \
                patch.object(base, 'DB_LOCK', Path('/nonexistent/qa-db.lock')), \
                patch.object(client, 'preference', side_effect=AssertionError('no version change')):
            result = shared.update_preview(TESTING, listing)
            self.assertEqual(result['status'], 'unchanged')
            self.assertFalse(result['transaction']['change'])
            self.assertEqual(result['transaction']['download_bytes'], 0)

    def test_roundtrip_all_reviewed_inventories(self):
        for day in ('imported', TESTING):
            for installed in managed.INVENTORIES[base.SNAPSHOT if day == 'imported' else day]:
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

    def test_support_is_optional_and_bound_to_the_complete_testing_generation(self):
        support = shared.SUPPORT
        with self.assertRaises(RuntimeError):
            change(record(), 'install', support)
        for installed in ((), ('librewolf',), ('ristretto',), ('librewolf', 'ristretto')):
            before = record(TESTING, installed)
            step = change(before, 'install', support)
            self.assertEqual(step['package'], 'flatpak')
            self.assertFalse(step['full_upgrade'])
            self.assertEqual(len(set(step['extra_packages'])), 23)
            self.assertNotIn('xdg-desktop-portal-gtk', step['extra_packages'])
            self.assertNotIn('pipewire', step['extra_packages'])
            self.assertNotIn('python-gobject', step['extra_packages'])
            self.assertEqual(step['download_bytes'], 21060667)
            self.assertEqual(step['installed_bytes_including_dependencies'], 102369164)
            after = record(TESTING, set(installed) | {'flatpak'})
            self.assertEqual(step['after_sha256'], after['facts']['PACKAGES'])
            self.assertIn(support, {r['id'] for r in managed.inventory(after)['installed']})
            again = change(after, 'install', support)
            self.assertFalse(again['change'])
            self.assertEqual(again['download_bytes'], 0)
            for op in ('remove', 'update'):
                with self.assertRaises(RuntimeError):
                    change(after, op, support)

    def test_upgrade_is_the_supported_complete_release_or_noop(self):
        self.assertEqual(TESTING, APPROVED['snapshot'])
        installed = ('librewolf', 'ristretto')
        plan = change(record(installed=installed), 'update')
        self.assertEqual(plan['installed_version'], '156.0.1_1-1')
        self.assertEqual(plan['version'], '157.0.0_1-1')
        self.assertTrue(plan['full_upgrade'])
        self.assertIn('openssl', plan['extra_packages'])
        self.assertEqual(len(plan['extra_packages']), 14)
        self.assertIn('wireplumber', plan['extra_packages'])
        self.assertEqual(plan['download_bytes'], 268597417)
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

    def test_each_flatpak_request_selects_one_exact_package_set_for_its_root(self):
        for family, count, size, installed, selection in (
                (shared.BEFORE_ARCHIVES, 34, 29247539, 143989387, shared.OLDER_SELECTION),
                (shared.BEFORE_AUDIO, 34, 29247539, 143989387, shared.OLDER_SELECTION),
                (shared.BEFORE_LOCK, 26, 21575113, 105694740, shared.AUDIO_SELECTION),
                (shared.BEFORE_VIDEO, 23, 21060667, 102369164, shared.SUPPORT_SELECTION),
                (shared.INVENTORIES, 23, 21060667, 102369164, shared.SUPPORT_SELECTION)):
            audio = family is shared.INVENTORIES or family is shared.BEFORE_VIDEO or family is shared.BEFORE_LOCK
            start = {'snapshot': TESTING, 'facts': {'PACKAGES': family[TESTING][()]}}
            step = change(start, 'install', shared.SUPPORT)
            command = managed.command('f' * 32, step, APPROVED)
            self.assertEqual(len(command), 13)
            self.assertEqual(command[-1], selection)
            self.assertIn(command[-1], (ROOT / 'tools/arch_stage_app.sh').read_text())
            self.assertEqual(len(step['extra_packages']), count)
            self.assertEqual(step['download_bytes'], size)
            self.assertEqual(step['installed_bytes_including_dependencies'], installed)
            with self.assertRaises(RuntimeError):
                managed.command('f' * 32, dict(step, extra_packages=[]), APPROVED)
            with self.assertRaises(RuntimeError):
                managed.command('f' * 32, dict(step, before_sha256='0' * 64), APPROVED)
            source = {'snapshot': 'imported',
                      'facts': {'PACKAGES': family[base.SNAPSHOT][('librewolf',)]}}
            upgrade = change(source, 'update')
            self.assertEqual(len(upgrade['extra_packages']), 14 if audio else 11)
            self.assertEqual(upgrade['download_bytes'], 268597417 if audio else 267842772)
            self.assertEqual(upgrade['after_sha256'], family[TESTING][('librewolf',)])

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
