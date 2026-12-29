"""Offline checks for trusted origins, exact deployment consent, and per-user choices."""
import base64
import configparser
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'arch/airootfs/usr/local/lib/nekoos/apps'))
import neko_apps as client
import neko_flatpak as adapter
import flatpak_store as store

APP = store.MOUSEPAD
REF = store.ref(APP)
LATEST, PREVIOUS, OLD = store.BUILDS[APP]
PLATFORM = 'f' * 64
METADATA = f'''[Application]
name={APP}
runtime=org.freedesktop.Platform/x86_64/26.08
command=mousepad
[Context]
shared=ipc;
sockets=fallback-x11;wayland;
filesystems=host;xdg-run/gvfs;
'''
CONFIG = f'''[core]
mode=bare-user-only
[remote "{store.SOURCE}"]
url={store.ORIGIN}
gpg-verify=true
gpg-verify-summary=true
'''


def config(text):
    item = configparser.ConfigParser(interpolation=None, delimiters=('=',), strict=True)
    item.optionxform = str
    item.read_string(text)
    return item


class TrustTests(unittest.TestCase):
    def test_signed_rebuild_review_matches_the_client_and_permissions(self):
        # Offline consistency check. Replaying a review cannot check remote signatures again.
        path = ROOT / 'docs/validation/flatpak-revisions-2026-12-29.json'
        report = json.loads(path.read_bytes())
        self.assertEqual(report['schema'], 1)
        self.assertEqual((report['origin'], report['keys'], report['key_sha256'], report['verified_remotes']),
                         (store.ORIGIN, store.KEYS, store.KEY_SHA256, 1))
        self.assertFalse(report['application_executed'] or report['plan_applied'])
        rows = {r['ref']: r for r in report['rows']}
        expected = {key for app in store.APPS for key in (store.ref(app), store.LANGUAGES[app])}
        self.assertEqual(len(report['rows']), len(expected))
        self.assertEqual(set(rows), expected)
        self.assertEqual(len({r[k] for r in rows.values() for k in ('commit', 'previous')}), 2 * len(rows))
        for r in rows.values():
            self.assertIs(r['previous_metadata_identical'], True)
            self.assertEqual(hashlib.sha256(r['metadata'].encode()).hexdigest(), r['metadata_sha256'])
            self.assertGreater(r['installed_bytes'], 0)
        for app in store.APPS:
            program, lang = rows[store.ref(app)], rows[store.LANGUAGES[app]]
            versions = store.BUILDS[app]
            self.assertEqual((program['commit'], program['previous']), tuple(versions)[:2])
            self.assertEqual(versions[program['previous']], versions[program['commit']])
            self.assertEqual(program['version'], versions[program['commit']])
            self.assertEqual(program['subpaths'], [])
            store.parse_metadata(app, program['metadata'])
            self.assertEqual(lang['previous'], store.PREVIOUS_RU[lang['ref']])
            self.assertEqual((lang['commit'], lang['installed_bytes']), store.RUSSIAN[lang['ref']])
            self.assertEqual(lang['subpaths'], ['/ru'])
            self.assertIsNone(lang['version'])
            metadata = config(lang['metadata'])
            self.assertEqual(metadata.sections(), ['Runtime', 'ExtensionOf'])
            self.assertEqual(dict(metadata['Runtime']), {'name': app + '.Locale'})
            self.assertEqual(dict(metadata['ExtensionOf']), {'ref': store.ref(app)})

    def test_only_the_expected_key_from_the_exact_origin(self):
        blob = b'public-key'
        descriptor = b'[Flatpak Repo]\nUrl=' + store.ORIGIN.encode() + b'\nGPGKey=' + base64.b64encode(blob) + b'\n'
        with patch.object(store, 'KEY_SHA256', hashlib.sha256(blob).hexdigest()):
            self.assertEqual(store.parse_key(descriptor), blob)
            for payload in (descriptor.replace(b'https:', b'http:'), descriptor.replace(b'GPGKey=', b'GPGKey=#'),
                            descriptor.replace(base64.b64encode(blob), b'YWJj'), descriptor + descriptor,
                            b'x' * 32769, b'\xff', b''):
                with self.assertRaises(RuntimeError):
                    store.parse_key(payload)

    def test_no_alternate_package_origin_or_disabled_verification(self):
        store.verify_config(config(CONFIG))
        for value in (CONFIG.replace('gpg-verify=true', 'gpg-verify=false'),
                      CONFIG.replace('summary=true', 'summary=false'),
                      CONFIG.replace('https://', 'http://'), CONFIG.replace(store.ORIGIN, store.ORIGIN + 'alt/'),
                      CONFIG + 'contenturl=https://another.example/\n', CONFIG + 'URL=http://example.invalid\n',
                      CONFIG + '[remote "other"]\n', CONFIG + 'gpgkeypath=/tmp/another-key\n',
                      CONFIG.replace('mode=', 'parent=/tmp/other\nmode=')):
            with self.assertRaises(RuntimeError):
                store.verify_config(config(value))

    def test_imported_keyring_must_match_the_reviewed_fingerprints_and_have_no_extras(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            repo = folder / 'repo'
            repo.mkdir()
            (repo / 'config').write_text(CONFIG)
            ring = repo / (store.SOURCE + '.trustedkeys.gpg')
            ring.write_bytes(b'key')
            value = ('pub:-:\nfpr:::::::::' + store.KEYS[0] + ':\nsub:-:\nfpr:::::::::' + store.KEYS[1] + ':\n')
            with patch.object(store.subprocess, 'run', return_value=Mock(returncode=0)) as run:
                run.return_value.stdout = value.encode()
                store.verify_origin(folder)
                for changed in (value + 'pub:-:\n', value.replace('pub:-', 'pub:r'), value.replace('sub:-', 'sub:e'),
                                value.replace(store.KEYS[1], '0' * 40), value + 'fpr:::::::::extra:\n'):
                    run.return_value.stdout = changed.encode()
                    with self.assertRaises(RuntimeError):
                        store.verify_origin(folder)
                ring.unlink()
                ring.symlink_to(repo / 'config')
                with self.assertRaises(RuntimeError):
                    store.verify_origin(folder)

    def test_metadata_rejects_another_program_runtime_or_new_permissions(self):
        store.parse_metadata(APP, METADATA)
        for text in (METADATA.replace('26.08', '27.08'), METADATA.replace('mousepad', 'other'),
                     METADATA.replace('shared=ipc;', 'shared=ipc;network;'), METADATA + 'devices=all;\n',
                     METADATA + '[System Bus Policy]\norg.example.Files=talk\n',
                     METADATA.replace('wayland;', 'wayland;session-bus;')):
            with self.assertRaises(RuntimeError):
                store.parse_metadata(APP, text)
        with self.assertRaises(RuntimeError):
            store.ref('org.unreviewed.Thing')


def operation(key, digest, *, kind='install', size=12, source=store.SOURCE):
    item = Mock()
    item.get_operation_type.return_value.value_nick = kind
    item.get_ref.return_value = key
    item.get_commit.return_value = digest
    item.get_metadata.return_value.to_data.return_value = (METADATA, len(METADATA))
    item.get_remote.return_value = source
    item.get_subpaths.return_value = []
    item.get_download_size.return_value = size
    item.get_installed_size.return_value = 120
    return item


class Transaction:
    """libflatpak does no writes if ready returns False."""
    def __init__(self, ops):
        self.ops = ops
        self.callbacks = {}
        self.commits = []

    def connect(self, name, function):
        self.callbacks[name] = function

    def get_operations(self):
        return self.ops

    def run(self, cancellable):
        if not self.callbacks['ready'](self):
            return False
        self.commits.append(self.ops)
        return True

    def set_no_interaction(self, value):
        assert value

    def set_disable_related(self, value):
        assert value

    def set_disable_auto_pin(self, value):
        assert value

    def set_default_arch(self, value):
        assert value == 'x86_64'

    def add_install(self, source, ref, paths):
        assert source == store.SOURCE
        assert paths == (['/ru'] if ref in store.RUSSIAN else None)

    def add_update(self, ref, paths, commit):
        assert commit is None and paths == (['/ru'] if ref in store.RUSSIAN else None)

    def add_uninstall(self, ref):
        pass


class TransactionTests(unittest.TestCase):
    def setUp(self):
        self.backend = object.__new__(store.Store)
        self.backend.russian = False
        self.backend.fp = Mock()
        self.backend.verify = Mock()
        self.backend.root = Path('/unused')
        self.backend.installation = Mock()
        self.backend.installed = Mock(return_value={})
        self.backend.unused = Mock(return_value=set())
        self.backend.glib = Mock(Error=OSError)
        self.runtime = operation(store.RUNTIME, PLATFORM)
        self.app = operation(REF, LATEST)
        self.trans = Transaction([self.runtime, self.app])
        self.backend.fp.Transaction.new_for_installation.return_value = self.trans
        self.free = Mock(free=2**32)
        for p in (patch.object(store, 'check_overrides'), patch('shutil.disk_usage', return_value=self.free)):
            p.start()
            self.addCleanup(p.stop)

    def request(self, token=None, action='install', generation='gen-A'):
        return self.backend.transact(APP, action, generation, reviewed=token)

    def test_consent_matches_program_dependencies_commit_and_generation(self):
        plan = self.request()
        self.assertFalse(plan['applied'])
        self.assertEqual(plan['download_bytes'], 24)
        self.assertFalse(self.trans.commits)
        token = plan['ticket']
        with self.assertRaisesRegex(RuntimeError, 'План изменился'):
            self.request(token, generation='gen-B')
        for change in (operation(store.RUNTIME, 'e' * 64), operation(store.RUNTIME, PLATFORM, size=1)):
            self.trans.ops = [change, self.app]
            with self.assertRaisesRegex(RuntimeError, 'План изменился'):
                self.request(token)
        self.trans.ops = [self.runtime, self.app]
        self.free.free = store.SPACE_RESERVE
        with self.assertRaisesRegex(RuntimeError, 'Недостаточно места'):
            self.request(token)
        self.assertFalse(self.trans.commits)
        self.free.free = 2**32
        self.backend.installed.side_effect = [{}, {}, {store.RUNTIME: PLATFORM, REF: LATEST}]
        self.assertTrue(self.request(token)['applied'])
        self.assertEqual(len(self.trans.commits), 1)

    def test_unknown_refs_origins_subpaths_and_incomplete_install_plans_are_refused(self):
        partial = operation(REF, LATEST)
        partial.get_subpaths.return_value = ['files/bin']
        for steps in ([self.runtime], [operation(REF, OLD)], [operation(REF, LATEST, source='other')],
                      [self.app, self.app], [self.app, operation('runtime/other', PLATFORM)], [partial],
                      [operation(REF, LATEST, size=0)], [operation(REF, LATEST, kind='update')]):
            self.trans.ops = steps
            with self.assertRaises(RuntimeError):
                self.request()
        self.assertFalse(self.trans.commits)

    def test_update_compares_with_deployed_commit_even_when_size_matches(self):
        self.backend.installed.return_value = {store.RUNTIME: PLATFORM, REF: OLD}
        self.trans.ops = [operation(REF, LATEST, kind='update')]
        plan = self.request(action='update')
        self.assertEqual(plan['operations'][0]['commit'], LATEST)
        self.backend.installed.return_value = {store.RUNTIME: 'a' * 64, REF: OLD}
        with self.assertRaisesRegex(RuntimeError, 'План изменился'):
            self.request(plan['ticket'], action='update')
        self.assertFalse(self.trans.commits)

    def test_rebuild_updates_its_installed_locale_but_never_installs_the_old_pair(self):
        language = store.LANGUAGES[APP]
        old_translation = store.PREVIOUS_RU[language]
        translation = store.RUSSIAN[language][0]
        self.assertEqual(store.BUILDS[APP][PREVIOUS], store.BUILDS[APP][LATEST])
        before = {store.RUNTIME: PLATFORM, REF: PREVIOUS, language: old_translation}
        self.backend.installed.return_value = before
        item = operation(language, translation, kind='update')
        item.get_subpaths.return_value = ['/ru']
        self.trans.ops = [operation(REF, LATEST, kind='update'), item]
        plan = self.request(action='update')
        self.assertEqual([o['commit'] for o in plan['operations']], [LATEST, translation])
        current = dict(id=APP, installed=before)
        self.assertIn(PREVIOUS[:12], adapter.build_label(current))
        self.assertIn(LATEST[:12], adapter.build_label(current, latest=True))
        self.assertIn(PREVIOUS[:12] + ' → ' + LATEST[:12], adapter.describe(plan))
        self.assertIn(translation[:12], adapter.describe(plan))
        item.get_commit.return_value = old_translation
        with self.assertRaisesRegex(RuntimeError, old_translation[:12]):
            self.request(action='update')
        item.get_subpaths.return_value = []
        with self.assertRaisesRegex(RuntimeError, store.SUBSET):
            self.request(action='update')
        self.trans.ops = [operation(REF, LATEST, kind='update')]
        with self.assertRaisesRegex(RuntimeError, store.INCOMPLETE):
            self.request(action='update')
        self.backend.installed.return_value = {}
        self.trans.ops = [self.runtime, operation(REF, PREVIOUS)]
        with self.assertRaisesRegex(RuntimeError, PREVIOUS[:12]):
            self.request()
        self.assertFalse(self.trans.commits)

    def test_only_reviewed_russian_subsets_are_added_and_space_covers_the_upper_bound(self):
        self.backend.russian = True
        keys = (store.LANGUAGES[APP], store.PLATFORM_RU)
        translations = [operation(key, store.RUSSIAN[key][0]) for key in keys]
        for item in translations:
            item.get_subpaths.return_value = ['/ru']
        self.trans.ops += translations
        plan = self.request()
        self.assertEqual(plan['language_download_max_bytes'], 24)
        self.assertEqual(plan['installed_bytes'], 240 + sum(store.RUSSIAN[k][1] for k in keys))
        self.assertEqual(plan['download_bytes'], 24)
        self.free.free = store.SPACE_RESERVE + plan['installed_bytes'] + 47
        with self.assertRaisesRegex(RuntimeError, 'Недостаточно места'):
            self.request(plan['ticket'])
        for paths in ([], ['/ru', '/fr'], ['/en']):
            translations[0].get_subpaths.return_value = paths
            with self.assertRaises(RuntimeError):
                self.request()
        translations[0].get_subpaths.return_value = ['/ru']
        translations[0].get_commit.return_value = '0' * 64
        with self.assertRaises(RuntimeError):
            self.request()
        self.trans.ops.pop()
        self.trans.ops.pop()
        with self.assertRaises(RuntimeError):
            self.request()
        self.assertFalse(self.trans.commits)

    def test_residual_language_is_removed_only_when_unused(self):
        key = store.PLATFORM_RU
        digest = store.RUSSIAN[key][0]
        self.backend.installed.return_value = {key: digest}
        self.trans.ops = [operation(key, digest, kind='uninstall')]
        with self.assertRaises(RuntimeError):
            self.request(action='cleanup')
        self.backend.unused.return_value = {key}
        self.assertEqual([key], [o['ref'] for o in self.request(action='cleanup')['operations']])
        self.assertFalse(self.trans.commits)

    def test_commit_result_must_match_the_reviewed_inventory(self):
        preview = self.request()
        self.backend.installed.side_effect = [{}, {}, {store.RUNTIME: PLATFORM, REF: OLD}]
        with self.assertRaisesRegex(RuntimeError, 'отличается от плана'):
            self.request(preview['ticket'])

    def test_no_default_route_cannot_hide_a_signature_failure(self):
        self.backend.gio = Mock()
        error = Mock(domain='ostree-gpg-error-quark')
        error.matches.return_value = False
        with patch.object(store, 'no_default_route', return_value=True):
            self.assertEqual(self.backend.issue(error), store.TRUST)
            error.domain = 'g-io-error-quark'
            self.assertEqual(self.backend.issue(error), store.NETWORK)

    def test_cleanup_requires_unused_runtime_and_never_touches_another_application(self):
        self.trans.ops = [operation(store.RUNTIME, PLATFORM, kind='uninstall')]
        self.backend.unused.return_value = {store.RUNTIME}
        self.backend.installed.return_value = {store.RUNTIME: PLATFORM, store.ref(store.VIEWER): 'e' * 64}
        with self.assertRaises(RuntimeError):
            self.request(action='cleanup')
        self.backend.installed.return_value = {store.RUNTIME: PLATFORM}
        self.backend.unused.return_value = set()
        with self.assertRaises(RuntimeError):
            self.request(action='cleanup')
        self.backend.unused.return_value = {store.RUNTIME}
        plan = self.request(action='cleanup')
        self.assertEqual(plan['download_bytes'], 0)
        self.assertFalse(self.trans.commits)

    def test_removal_of_the_last_application_is_not_implicit_cleanup(self):
        self.backend.installed.return_value = {store.RUNTIME: PLATFORM, REF: LATEST}
        self.trans.ops = [operation(REF, LATEST, kind='uninstall'), operation(store.RUNTIME, PLATFORM, kind='uninstall')]
        with self.assertRaises(RuntimeError):
            self.request(action='remove')
        self.assertFalse(self.trans.commits)


class SourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.home / 'config'),
                                      'XDG_DATA_HOME': str(self.home / 'data')})
        env.start()
        self.addCleanup(env.stop)
        self.catalog = client.catalog_for_snapshot(client.TESTING_SNAPSHOT)
        self.rows = {REF: OLD, store.RUNTIME: PLATFORM}
        for p in (patch.object(adapter, 'supported', return_value=True),
                  patch.object(adapter, 'local', return_value=self.rows),
                  patch.object(adapter, 'native', return_value='0.7.0-1'),
                  patch.object(adapter, 'ensure_idle'), patch.object(store, 'check_overrides'),
                  patch.object(adapter.neko_session, 'active', return_value='gen-A')):
            p.start()
            self.addCleanup(p.stop)
        adapter.enrich(client, self.catalog)

    def test_explicit_choice_switches_and_restores_without_overwriting_profiles(self):
        def selected():
            return client.preference(self.catalog, APP, 'plan')['selected']['provider']

        self.assertEqual(selected(), 'arch')
        self.assertEqual({row['id'] for row in client.search(self.catalog, 'флатпак')}, set(store.APPS))
        document = self.home / 'name #01?.txt'
        document.write_text('work')
        with patch.object(adapter.neko_session, 'reconcile'), patch.object(client, 'local_catalog'):
            request = adapter.operate(client, APP, 'use-flatpak')
            self.assertEqual(selected(), 'arch')
            with self.assertRaises(RuntimeError):
                adapter.operate(client, APP, 'use-flatpak', reviewed='a' * 64)
            self.assertEqual(selected(), 'arch')
            adapter.operate(client, APP, 'use-flatpak', reviewed=request['ticket'])
            self.assertEqual(selected(), 'flatpak')
            with self.assertRaisesRegex(RuntimeError, 'вернитесь'):
                adapter.operate(client, APP, 'remove')
            plan = adapter.operate(client, APP, 'use-arch')
            adapter.operate(client, APP, 'use-arch', reviewed=plan['ticket'])
        self.assertEqual(selected(), 'arch')
        self.assertEqual(document.read_text(), 'work')

    def test_pin_busy_and_unknown_preference_stop_switching(self):
        client.preference(self.catalog, APP, 'pin', source='arch')
        with self.assertRaisesRegex(RuntimeError, 'закрепление'):
            adapter.operate(client, APP, 'use-flatpak')
        client.preference(self.catalog, APP, 'unpin')
        plan = adapter.operate(client, APP, 'use-flatpak')
        with patch.object(adapter, 'ensure_idle', side_effect=RuntimeError('busy')), self.assertRaises(RuntimeError):
            adapter.operate(client, APP, 'use-flatpak', reviewed=plan['ticket'])
        path = adapter.source_path(client, APP)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"provider":"other"}')
        with self.assertRaises(RuntimeError):
            adapter.choose(client, APP, 'arch')
        self.assertEqual(json.loads(path.read_text()), {'provider': 'other'})

    def test_exact_pin_persists_across_disappearance_without_arch_fallback(self):
        client.preference(self.catalog, APP, 'pin', source='flatpak')
        self.assertEqual(client.preference(self.catalog, APP, 'plan')['selected']['revision'], OLD)
        archived = client.catalog_for_snapshot(client.TESTING_SNAPSHOT)
        plan = client.preference(archived, APP, 'plan')
        self.assertIsNone(plan['selected'])
        self.assertEqual(plan['status'], 'pinned_unavailable')

    def test_menu_reconciliation_keeps_user_edits(self):
        entries = self.home / 'data/applications'
        entries.mkdir(parents=True)
        adapter.reconcile(client, self.catalog, entries)
        path = entries / 'org.nekoos.Flatpak.Mousepad.desktop'
        self.assertEqual(path.read_bytes(), adapter.launcher(APP))
        self.assertIn('TryExec=/usr/bin/flatpak', path.read_text())
        self.assertNotIn('MimeType=', path.read_text())
        path.write_text('my launcher')
        empty = client.catalog_for_snapshot(client.TESTING_SNAPSHOT)
        self.assertEqual(adapter.reconcile(client, empty, entries)['flatpak/' + APP], 'user')
        self.assertEqual(path.read_text(), 'my launcher')

    def test_file_urls_are_local_and_must_not_pass_through_a_link(self):
        file = self.home / 'Работа #1?.txt'
        file.write_text('ok')
        self.assertEqual(adapter.document_path(file.as_uri()), file)
        link = self.home / 'link'
        link.symlink_to(file)
        for value in (str(link), 'file://example.org/etc/a', 'relative', str(self.home),
                      'https://other.invalid/', file.as_uri() + '?relative=1'):
            with self.assertRaises(RuntimeError):
                adapter.document_path(value)

    def test_portal_revokes_only_its_own_grant_even_if_launch_fails(self):
        file = self.home / 'Работа #1?.txt'
        file.write_text('ok')
        target = f'/run/user/{os.geteuid()}/doc/nXy_211-q/{file.name}'
        with patch('pathlib.Path.is_file', return_value=True), \
                patch.object(subprocess, 'run', return_value=Mock(returncode=0, stdout=target + '\n')) as run:
            with self.assertRaisesRegex(RuntimeError, 'launch'):
                with adapter.portal(store.VIEWER, str(file)) as files:
                    self.assertEqual(files, [target])
                    raise RuntimeError('launch')
            request, revoke = [call.args[0] for call in run.call_args_list]
            self.assertTrue({'--unique', '--transient', '--allow-read', '--forbid-write'}.issubset(request))
            self.assertEqual(revoke, [adapter.BINARY, 'document-unexport', '--doc-id', '--', 'nXy_211-q'])

    def test_file_grant_is_not_reused_for_another_document_or_dangerous_argument(self):
        file = self.home / 'Работа.txt'
        file.write_text('ok')
        with patch.object(subprocess, 'run', return_value=Mock(returncode=0, stdout='/tmp/other/file\n')) as run:
            with self.assertRaises(RuntimeError), adapter.portal(APP, str(file)):
                self.fail('unexpected grant')
            run.assert_called_once()
            self.assertIn('--allow-write', run.call_args.args[0])
        with self.assertRaises(RuntimeError):
            adapter.open_app(client, APP, [str(file), '--help'])


if __name__ == '__main__':
    unittest.main()
