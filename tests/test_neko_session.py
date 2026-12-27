"""Reconcile generations against a disposable HOME and never mutate user launchers."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / 'arch/airootfs/usr/local/lib/nekoos/apps'
sys.path.insert(0, str(APP))
import neko_apps as client
import neko_session as session


class ManagedSessionTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.data = self.root / 'data'
        self.state = self.root / 'state/nekoos/apps'
        stack.enter_context(patch.dict(os.environ, HOME=str(self.root), XDG_DATA_HOME=str(self.data),
                                      XDG_STATE_HOME=str(self.root / 'state'), XDG_CONFIG_HOME=str(self.root / 'settings')))
        self.gen = stack.enter_context(patch.object(session, 'active', return_value='gen-' + 'a'*32))
        self.files = stack.enter_context(patch.object(client, 'installed_apps'))
        self.usable = stack.enter_context(patch.object(client, 'installed_launcher', return_value=Path('packaged')))
        self.lock = self.root / 'pacman.lock'
        stack.enter_context(patch.object(session, 'PACMAN_LOCK', self.lock))
        self.db = stack.enter_context(patch.object(session.subprocess, 'run'))
        self.entry = self.data / 'applications/librewolf.desktop'
        if os.geteuid() == 0:
            self.skipTest('reconcile must never run as root')

    def reconcile(self, new=False, installed=True):
        self.gen.return_value = 'gen-' + ('b' if new else 'a') * 32
        version = '157.0.0_1-1' if new else '156.0.1_1-1'
        self.files.return_value = [{'id': client.LIBREWOLF, 'version': version, 'package': 'librewolf'}] if installed else []
        catalog = client.catalog_for_snapshot('2026/10/01' if new else '2026/09/29')
        state = session.reconcile(client, catalog)
        self.assertEqual(state, json.loads((self.state / 'current.json').read_text()))
        self.assertEqual(state, json.loads((self.state / 'generations' / (state['generation'] + '.json')).read_text()))
        return state

    def test_return_to_a_and_b_no_downgrade_and_restore_missing_records(self):
        document = self.root / 'notes'
        document.write_bytes(b'untouched')
        a = self.reconcile()
        first = Path(a['installed'][0]['profile'])
        first.mkdir(parents=True)
        (first / 'state').write_text('A')
        launcher = self.entry.read_bytes()
        (self.state / 'current.json').unlink()
        self.entry.unlink()
        self.assertEqual(self.reconcile(), a)
        self.assertEqual(self.entry.read_bytes(), launcher)
        b = self.reconcile(new=True)
        second = Path(b['installed'][0]['profile'])
        self.assertNotEqual(first, second)
        second.mkdir(parents=True)
        (second / 'state').write_text('B')
        self.assertEqual(self.reconcile(), a)
        self.assertEqual(self.reconcile(new=True), b)
        self.assertEqual(len(list((self.state / 'generations').glob('*.json'))), 2)
        self.assertFalse(self.reconcile(installed=False)['installed'])
        self.assertFalse(self.entry.exists())
        self.assertEqual((first / 'state').read_text(), 'A')
        self.assertEqual((second / 'state').read_text(), 'B')
        self.assertEqual(document.read_bytes(), b'untouched')

    def test_existing_or_edited_launcher_and_mime_choices_win(self):
        self.reconcile()
        self.entry.write_text('custom')
        defaults = self.root / 'settings/mimeapps.list'
        defaults.parent.mkdir(exist_ok=True)
        defaults.write_text('[Default Applications]\ntext/html=my-browser.desktop\n')
        for installed in (False, True):
            state = self.reconcile(installed=installed)
            self.assertEqual(state['launchers'][client.LIBREWOLF], 'user')
            self.assertEqual(self.entry.read_text(), 'custom')
            self.assertIn('my-browser.desktop', defaults.read_text())
        self.entry.unlink()
        self.entry.symlink_to(defaults)
        self.reconcile(installed=False)
        self.assertTrue(self.entry.is_symlink())
        self.assertIn('my-browser.desktop', defaults.read_text())

    def test_busy_or_unverified_inventory_cannot_publish_new_launcher(self):
        self.lock.touch()
        with self.assertRaises(RuntimeError):
            self.reconcile()
        self.assertFalse(self.entry.exists())
        self.lock.unlink()
        self.usable.return_value = None
        self.assertFalse(self.reconcile()['installed'][0]['can_open'])
        self.assertFalse(self.entry.exists())
        self.assertIsNone(self.db.call_args.kwargs['env'].get('SSH_AUTH_SOCK'))

    def test_interrupted_mime_rebuild_retries_without_duplicating_entries(self):
        self.db.side_effect = OSError('fixture')
        with self.assertRaises(OSError):
            self.reconcile()
        self.assertFalse((self.state / 'current.json').exists())
        self.assertTrue(self.entry.is_file())
        self.db.side_effect = None
        self.assertEqual(self.reconcile()['launchers'][client.LIBREWOLF], 'active')
        self.assertEqual(list(self.entry.parent.glob('*.desktop')), [self.entry])

    def test_browser_only_accepts_named_profiles_and_document_urls(self):
        version = '156.0.1_1-1'
        args = session.browser_args(client.LIBREWOLF, version, ['file:///tmp/test%20page.html', 'https://example.org'])
        self.assertEqual(args[:2], ['/usr/bin/librewolf', '--profile'])
        self.assertEqual(Path(args[2]), session.profile(client.LIBREWOLF, version))
        for bad in (['--allow-downgrade'], ['file://remote/path'], ['https://name:secret@example.org'],
                    ['//remote/path'], ['file:////remote/path'], ['relative.html'], ['/tmp/bad\nfile'],
                    [' file:///tmp/x'], [' https://example.org'], ['/tmp/' + 'я' * 2000],
                    ['javascript:1'], ['file:/\nunsafe'], ['--profile', '/tmp/profile']):
            with self.assertRaises(ValueError):
                session.browser_args(client.LIBREWOLF, version, bad)
        with self.assertRaises(ValueError):
            session.browser_args(client.LIBREWOLF, '../escape', [])
        outside = self.root / 'outside'
        outside.mkdir()
        (self.data).mkdir()
        (self.data / 'nekoos').symlink_to(outside, target_is_directory=True)
        with self.assertRaises(RuntimeError):
            session.open_browser(client, client.LIBREWOLF, version, [])
        self.assertFalse(list(outside.iterdir()))

    def test_local_file_expanded_by_gio_is_one_encoded_uri(self):
        doc = self.root / 'Проект #01? файл %20.html'
        urls = [str(doc), doc.as_uri(), 'https://example.org/a?b=c#ok']
        args = session.browser_args(client.LIBREWOLF, '156.0.1_1-1', urls)
        self.assertEqual(args[3:], [doc.as_uri(), doc.as_uri(), urls[2]])
        self.assertIn('%23', args[3])
        self.assertIn('%3F', args[3])
        self.assertIn('%2520', args[3])
