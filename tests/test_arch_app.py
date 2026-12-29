"""Read-only selection and the one explicitly supported pacman transaction."""
import hashlib
import fcntl
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'arch/airootfs/usr/local/lib/nekoos/apps'))
import arch_app as app
import neko_apps as client
import panel


def fake_response(rc, data):
    return SimpleNamespace(returncode=rc, stdout=data)


class ArchAppTests(unittest.TestCase):
    def setUp(self):
        self.catalog = client.validate(client.read_json(client.CATALOG))
        self.record = client.plan(self.catalog, app.IDENTITY)
        self.expected = f'extra|{app.PACKAGE}|{app.VERSION}|{app.SHA256}|{app.FILENAME}\n'

    def test_exact_package_authorization_and_metadata(self):
        self.assertEqual(self.record['selected']['package_version'], app.VERSION)
        self.assertEqual(hashlib.sha256(app.SIGNATURE).hexdigest(),
                         '7917cd131081ee60aefbb41c35eb07e3dfaa3ef05c51bb4bbb7f8d1ed7dd738d')
        sources = (ROOT / 'arch/sources.sh').read_text()
        self.assertIn('ARCH_REPOSITORY_SNAPSHOT=' + app.SNAPSHOT, sources)
        for repo, digest in app.DATABASES.items():
            self.assertIn('ARCH_' + repo.upper() + '_SHA256=' + digest, sources)
        with patch.object(app, 'preview') as preview, patch.object(app.os, 'geteuid', return_value=1000):
            for field, value in [('provider', 'aur'), ('channel', 'other'), ('package', 'fake'),
                                 ('package_version', '0.14.0-2'), ('architecture', 'i686'), ('reasons', ['trust_invalid'])]:
                changed = dict(self.record, selected={**self.record['selected'], field: value})
                with self.subTest(field=field), self.assertRaises(RuntimeError):
                    app.request('install', changed, True)
            with self.assertRaises(RuntimeError):
                app.request('remove', dict(self.record, migration={'to': 'arch'}), True)
            with self.assertRaises(RuntimeError):
                app.request('install', client.plan(self.catalog, 'org.mozilla.firefox'), True)
            preview.assert_not_called()

    def test_only_reviewed_base_plus_optional_application(self):
        before = 'a 1-1\nz 2-1\n'
        with patch.object(app, 'BASE', hashlib.sha256(before.encode()).hexdigest()):
            self.assertFalse(app.package_state(before))
            self.assertTrue(app.package_state('a 1-1\nristretto 0.14.0-1\nz 2-1\n'))
            for change in ('z 3-1\n', 'ristretto 0.15-1\n', 'ristretto 0.14.0-1\n' * 2, 'extra 1-1\n'):
                with self.subTest(change=change), self.assertRaises(RuntimeError):
                    app.package_state(before + change)

    def test_non_mutating_preview_and_idempotent_request(self):
        with patch.object(app, 'check_guest', return_value=False) as state, \
                patch.object(app.os, 'geteuid', return_value=1000), \
                patch.object(app, 'query', return_value=self.expected), \
                patch.object(app, 'download') as get, patch.object(app.subprocess, 'run') as command:
            plan = app.request('install', self.record)
            self.assertEqual(plan['download_bytes'], 275178)
            self.assertEqual(plan['installed_delta_bytes'], 1102258)
            self.assertFalse(plan['applied'])
            self.assertFalse(app.request('remove', self.record, True)['change'])
            state.return_value = True
            self.assertFalse(app.request('install', self.record, True)['change'])
            get.assert_not_called()
            command.assert_not_called()

    def test_no_extra_targets_or_implicit_updates(self):
        with patch.object(app, 'check_guest', return_value=False) as state, patch.object(app, 'query') as ask:
            for text in ('', self.expected + 'core|another\n', self.expected.replace('extra|', 'core|'),
                         self.expected.replace(app.SHA256, '0' * 64)):
                ask.return_value = text
                with self.subTest(output=text), self.assertRaises(RuntimeError):
                    app.preview('install')
            ask.return_value = self.expected
            with patch.object(app.shutil, 'disk_usage', return_value=SimpleNamespace(free=0)), \
                    self.assertRaisesRegex(RuntimeError, 'места'):
                app.preview('install')
            state.return_value = True
            ask.return_value = 'ristretto|0.14.0-1\nother|1-1\n'
            with self.assertRaises(RuntimeError):
                app.preview('remove')
            ask.return_value = 'ristretto|0.14.0-1\n'
            self.assertEqual(app.preview('remove')['installed_delta_bytes'], -1102258)

    def test_guest_constraints(self):
        with patch.object(Path, 'read_text', return_value='ID=nekoos\nBUILD_ID=arch-desktop-dev\n'), \
                patch.object(app, 'query') as query, patch.object(app.os.path, 'ismount', return_value=True):
            for responses in (['oracle'], ['kvm', 'overlay overlay'], ['kvm', '/dev/vda3 ext4']):
                query.side_effect = responses
                with self.assertRaises(RuntimeError):
                    app.check_guest()
        with patch.object(Path, 'read_text', return_value='ID=arch\n'), self.assertRaises(RuntimeError):
            app.check_guest()

    def test_transport_retry_never_masks_tampering(self):
        data = b'valid'
        with patch.object(app, 'BYTES', len(data)), patch.object(app, 'SHA256', hashlib.sha256(data).hexdigest()), \
                patch.object(app.subprocess, 'run') as command:
            for failure in (fake_response(7, b'000'), fake_response(22, b'404'), fake_response(22, b'503')):
                command.side_effect = [failure, fake_response(0, data + b'200')]
                self.assertEqual(app.download(), data)
                self.assertIn('umea.archive.pkgbuild.com', command.call_args.args[0][-1])
            for failure in (fake_response(60, b'000'), fake_response(0, b'wrong200'), fake_response(0, b'x200'),
                            fake_response(0, data + b'206'), fake_response(22, b'403')):
                command.reset_mock()
                command.side_effect = [failure, fake_response(0, data + b'200')]
                with self.assertRaises(RuntimeError):
                    app.download()
                self.assertEqual(command.call_count, 1)
            command.side_effect = [fake_response(6, b'000')] * 2
            with self.assertRaisesRegex(RuntimeError, 'архива'):
                app.download()

    def test_helper_refuses_input_before_privileged_actions(self):
        with patch.object(app.os, 'geteuid', return_value=0), patch.object(app, 'HELPER', Path(app.__file__).resolve()), \
                patch.object(app, 'preview') as before, patch.object(app.subprocess, 'run') as command:
            for op, data in [('shell', b''), ('remove', b'other'), ('install', b''), ('install', b'X' * app.BYTES)]:
                with self.subTest(op=op), self.assertRaises(RuntimeError):
                    app.apply(op, data)
            before.assert_not_called()
            command.assert_not_called()

    def test_helper_excludes_concurrent_requests_and_rechecks_after_lock(self):
        with tempfile.TemporaryDirectory() as work, patch.object(app.os, 'geteuid', return_value=0), \
                patch.object(app, 'HELPER', Path(app.__file__).resolve()), \
                patch.object(app, 'LOCK', Path(work) / 'transaction.lock'), \
                patch.object(app, 'preview', return_value={'change': False}) as before, \
                patch.object(app.subprocess, 'run') as command:
            with app.LOCK.open('xb') as held:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaises(BlockingIOError):
                    app.apply('remove', b'')
                before.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, 'уже изменился'):
                app.apply('remove', b'')
            before.assert_called_once_with('remove')
            command.assert_not_called()

    def test_only_own_exact_lock_is_a_recovery_candidate(self):
        with tempfile.TemporaryDirectory() as work, patch.object(app, 'DB_LOCK', Path(work) / 'lock'), \
                patch.object(app, 'WITNESS', Path(work) / 'proof'), \
                patch.object(app, 'check_environment'):
            app.DB_LOCK.touch(mode=0o600)
            self.assertFalse(app.witnessed_lock())
            app.WITNESS.touch()
            self.assertFalse(app.witnessed_lock())
            app.WITNESS.unlink()
            os.link(app.DB_LOCK, app.WITNESS)
            self.assertEqual(app.witnessed_lock(), os.geteuid() == 0)
            # Even a correct marker does not allow clearing a live pacman lock.
            with patch.object(app, 'witnessed_lock', return_value=True), \
                    patch.object(app.subprocess, 'run', return_value=fake_response(0, b'')), \
                    self.assertRaisesRegex(RuntimeError, 'занята'):
                app.recover_install(Path(work) / 'test.pkg')
            self.assertTrue(app.DB_LOCK.exists())
            app.DB_LOCK.unlink()
            app.DB_LOCK.touch()
            self.assertFalse(app.witnessed_lock())

    def test_recovery_rejects_replaced_files_links_and_completed_database(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            target = root / 'usr/bin/ristretto'
            target.parent.mkdir(parents=True)
            target.write_bytes(b'prefix')
            directory = root / 'var/lib/pacman/local' / f'ristretto-{app.VERSION}'
            directory.mkdir(parents=True)
            mtree = directory / 'mtree'
            mtree.write_bytes(b'data')
            def inspect():
                return app.partial_files(root, [('.MTREE', b'data'), ('usr/bin/ristretto', b'prefix-rest')],
                                         uid=os.geteuid())
            self.assertEqual([x[0] for x in inspect()], [mtree, target])
            (directory / 'desc').touch()
            with self.assertRaises(RuntimeError):
                inspect()
            (directory / 'desc').unlink()
            target.write_bytes(b'foreign')
            with self.assertRaises(RuntimeError):
                inspect()
            self.assertEqual(target.read_bytes(), b'foreign')
            self.assertEqual(mtree.read_bytes(), b'data')
            target.unlink()
            target.symlink_to(mtree)
            with self.assertRaises(RuntimeError):
                inspect()
            target.unlink()
            os.link(mtree, target)
            with self.assertRaises(RuntimeError):
                inspect()

    def test_helper_uses_an_offline_signed_transaction_and_cleans_up_on_error(self):
        data = b'unit test, no actual package'
        temporary = tempfile.TemporaryDirectory
        with temporary() as work, patch.object(app.os, 'geteuid', return_value=0), \
                patch.object(app, 'HELPER', Path(app.__file__).resolve()), \
                patch.object(app, 'LOCK', Path(work) / 'transaction.lock'), \
                patch.object(app, 'DB_LOCK', Path(work) / 'db.lck'), \
                patch.object(app, 'WITNESS', Path(work) / 'proof'), \
                patch.object(app, 'BYTES', len(data)), patch.object(app, 'SHA256', hashlib.sha256(data).hexdigest()), \
                patch.object(app, 'preview', return_value={'change': True}), \
                patch.object(app, 'check_guest', side_effect=[True, False]) as check, \
                patch.object(app.tempfile, 'TemporaryDirectory', side_effect=lambda **kw: temporary(dir=work)), \
                patch.object(app.subprocess, 'run') as command:
            def transaction(args, **options):
                config = Path(args[2])
                self.assertEqual(config.parent.parent, Path(work))
                self.assertEqual(args[:2], ['/usr/bin/pacman', '--config'])
                self.assertEqual(args[3], '--noconfirm')
                guard, = options.pop('pass_fds')
                self.assertEqual(os.fstat(guard).st_ino, app.LOCK.stat().st_ino)
                self.assertEqual(options, {'cwd': '/', 'env': app.ENV, 'stdin': subprocess.DEVNULL, 'check': True})
                settings = config.read_text().splitlines()
                self.assertIn('LocalFileSigLevel = Required TrustedOnly', settings)
                self.assertIn('SigLevel = Required TrustedOnly', settings)
                self.assertEqual([x for x in settings if x.startswith('[')], ['[options]'])
                self.assertFalse(any(x.startswith(('Server', 'Include')) for x in settings))
                with app.LOCK.open() as duplicate, self.assertRaises(BlockingIOError):
                    fcntl.flock(duplicate, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if args[4] == '-U':
                    hook = (config.parent / '00-neko-ristretto.hook').read_text()
                    self.assertIn('When = PreTransaction', hook)
                    self.assertIn('AbortOnFail', hook)
                    package = config.parent / app.FILENAME
                    self.assertEqual(args[4:], ['-U', '--', str(package)])
                    self.assertEqual(package.read_bytes(), data)
                    self.assertEqual(Path(str(package) + '.sig').read_bytes(), app.SIGNATURE)
                else:
                    self.assertEqual(args[4:], ['-R', '--', 'ristretto'])
                    self.assertEqual(list(config.parent.iterdir()), [config])
                if command.call_count == 1:
                    raise subprocess.CalledProcessError(1, args)
            command.side_effect = transaction
            with self.assertRaises(subprocess.CalledProcessError):
                app.apply('install', data)
            check.assert_not_called()
            self.assertEqual(list(Path(work).iterdir()), [app.LOCK])
            app.apply('install', data)
            app.apply('remove', b'')
            self.assertEqual(list(Path(work).iterdir()), [app.LOCK])
            self.assertEqual(command.call_count, 3)

    def test_request_uses_fixed_helper_and_rechecks_after_authorization(self):
        with patch.object(app.os, 'geteuid', return_value=1000), \
                patch.object(app, 'HELPER', Path(app.__file__).resolve()), \
                patch.object(app, 'preview', return_value={'change': True}), \
                patch.object(app, 'query', side_effect=['', 'default via fe80::1 dev eth0']), \
                patch.object(app, 'download', return_value=b'contents'), \
                patch.object(app, 'check_guest', side_effect=[True, True]), patch.object(app.subprocess, 'run') as run:
            self.assertTrue(app.request('install', self.record, True)['applied'])
            self.assertEqual(run.call_args.args[0],
                             ['/usr/bin/sudo', '--', '/usr/bin/python3', '-IB', str(app.HELPER), 'install'])
            self.assertEqual(run.call_args.kwargs['input'], b'contents')
            with self.assertRaisesRegex(RuntimeError, 'не подтверждён'):
                app.request('remove', self.record, True)

    def test_no_route_does_not_download_or_request_elevation(self):
        with patch.object(app.os, 'geteuid', return_value=1000), \
                patch.object(app, 'HELPER', Path(app.__file__).resolve()), \
                patch.object(app, 'preview', return_value={'change': True}), \
                patch.object(app, 'query', return_value='') as route, \
                patch.object(app, 'download') as get, patch.object(app.subprocess, 'run') as run:
            self.assertFalse(app.request('install', self.record)['applied'])
            route.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, 'Нет маршрута'):
                app.request('install', self.record, True)
            self.assertEqual([call.args[1] for call in route.call_args_list], ['-4', '-6'])
            get.assert_not_called()
            run.assert_not_called()

    def test_installed_list_includes_only_catalog_packages(self):
        with patch.object(app, 'query', return_value='thunar 4.20.10-1\nunlisted 2\nristretto 0.14.0-1\n'):
            self.assertEqual({row['package'] for row in client.installed_apps(self.catalog)}, {'thunar', 'ristretto'})

    def test_preview_cli_machine_output(self):
        with tempfile.TemporaryDirectory() as home, patch.dict('os.environ', XDG_CONFIG_HOME=home), \
                patch.object(app.os, 'geteuid', return_value=1000), patch.object(app, 'check_guest', return_value=False), \
                patch.object(app, 'query', return_value=self.expected), patch('sys.stdout', new=io.StringIO()) as out:
            self.assertEqual(client.main(['install', app.IDENTITY, '--json']), 0)
            self.assertFalse(json.loads(out.getvalue())['applied'])
            self.assertFalse(list(Path(home).iterdir()))

    def test_new_profile_gets_only_one_volume_control_next_to_its_clock(self):
        root = ET.fromstring('''<channel>
          <property name="panels"><property name="panel-1">
            <property name="plugin-ids" type="array"><value value="2"/><value value="4"/></property>
          </property></property>
          <property name="plugins">
            <property name="plugin-1" value="launcher"/>
            <property name="plugin-2" value="systray"/>
            <property name="plugin-4" value="clock"/>
          </property></channel>''')
        panel.add_volume(root)
        first = ET.tostring(root)
        panel.add_volume(root)
        self.assertEqual(first, ET.tostring(root))
        top = root.find(".//property[@name='plugin-ids']")
        self.assertEqual([v.attrib['value'] for v in top], ['2', '3', '4'])
        self.assertEqual(root.find(".//property[@name='plugin-3']").attrib['value'], 'pulseaudio')
        with self.assertRaises(ValueError):
            panel.add_volume(ET.fromstring('<channel/>'))
        top.append(ET.Element('value', value='99'))
        with self.assertRaisesRegex(ValueError, 'Invalid Xfce panel slot'):
            panel.add_volume(root)

    def test_new_profile_keeps_existing_dock_entries(self):
        root = ET.fromstring('''<channel>
          <property name="panels"><property name="panel-2">
            <property name="plugin-ids" type="array"><value value="3"/><value value="1"/></property>
          </property></property>
          <property name="plugins">
            <property name="plugin-1"><property name="items"><value value="xfce4-appfinder.desktop"/></property></property>
            <property name="plugin-3" value="showdesktop"/>
          </property></channel>''')
        panel.add_launcher(root)
        first = ET.tostring(root)
        panel.add_launcher(root)
        self.assertEqual(first, ET.tostring(root))
        dock = root.find(".//property[@name='plugin-ids']")
        self.assertEqual([v.attrib['value'] for v in dock], ['3', '2', '1'])
        self.assertIsNotNone(root.find(".//property[@name='plugin-2']//value[@value='neko-apps.desktop']"))
        with self.assertRaises(ValueError):
            panel.add_launcher(ET.fromstring('<channel/>'))
