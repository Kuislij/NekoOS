"""Application identity, native version ordering and explainable offline selection."""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'arch/airootfs/usr/local/lib/nekoos/apps'))
import neko_apps as apps

IDENTITY = 'org.example.Draw'


def build(source, **options):
    item = {
        'provider': source, 'package': source + '-draw', 'channel': 'testing', 'publisher': 'Example',
        'edition': 'desktop', 'architecture': 'x86_64', 'upstream': '2.0', 'revision': '1',
        'package_version': '2.0-1', 'requires': ['x11'], 'features': ['layers'], 'access': ['user-files'],
        'availability': 'present', 'trust': 'verified', 'compatibility': 'verified',
        'checked_on': '2026-12-26', 'evidence': 'synthetic fixture'
    }
    return {**item, **options}


def catalog(*items):
    return apps.validate({'format': 1, 'target': 'fixture', 'interfaces': ['x11'], 'applications': [{
        'id': IDENTITY, 'name': 'Draw', 'publisher': 'Example', 'summary': 'Drawing tool',
        'versions': ['1.0', '2.0rc1', '2.0'], 'variants': list(items)
    }]})


class CardTests(unittest.TestCase):
    def test_identity_across_names_and_publishers(self):
        value = catalog(build('arch'), build('debian', package='exampledraw'))
        other = deepcopy(value['applications'][0])
        other.update(id='net.different.Draw', publisher='Different',
                     variants=[build('arch', package='another', publisher='Different')])
        value['applications'].append(other)
        self.assertEqual(len(apps.search(apps.validate(value), 'draw')), 2)
        self.assertEqual(apps.search(value, 'EXAMPLEdraw')[0]['id'], IDENTITY)
        self.assertEqual(apps.card(value, 'Draw')['status'], 'not_found')
        self.assertEqual(len(apps.card(value, IDENTITY)['variants']), 2)
        other['variants'][0]['package'] = 'arch-draw'
        with self.assertRaisesRegex(ValueError, 'maps to two'):
            apps.validate(value)

    def test_different_revisions_and_interfaces(self):
        value = catalog(build('arch'), build('arch', revision='2', package_version='2.0-2'),
                        build('debian', architecture='arm64', requires=['wayland'], publisher='Elsewhere'),
                        build('ubuntu', upstream='2.0rc1', package_version='2.0~rc1-1'))
        cards = apps.card(value, IDENTITY, exact='2.0')['variants']
        self.assertEqual([row['reasons'] for row in cards[:2]], [[], []])
        self.assertEqual(cards[2]['reasons'], ['publisher', 'architecture', 'missing_interface'])
        self.assertEqual(cards[3]['reasons'], ['version_conflict'])
        self.assertIn('unknown_version', apps.card(value, IDENTITY, minimum='999')['variants'][0]['reasons'])
        self.assertIn('version_conflict', apps.card(value, IDENTITY, minimum='2.0')['variants'][3]['reasons'])

    def test_cannot_infer_unknown_compatibility(self):
        value = catalog(build('flatpak', compatibility='unknown', trust='unknown', edition='server'))
        row = apps.card(value, IDENTITY, require=['opengl'], deny=['user-files'])['variants'][0]
        self.assertEqual(row['reasons'], ['edition', 'missing_feature', 'access', 'trust_unknown',
                                         'compatibility_unknown'])
        self.assertIsNone(apps.version_compare('flatpak', 'ab2', 'ba1'))

    def test_bad_mapping_and_corrupt_metadata(self):
        for changed in [dict(upstream='99'), dict(checked_on='2026-02-31'), dict(trust='sure'),
                        dict(access='all'), dict(package_version='-v'), dict(package='bad\nname')]:
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                catalog(build('arch', **changed))
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            catalog(build('arch'), build('arch'))
        with self.assertRaisesRegex(RuntimeError, 'duplicate keys'):
            apps.unique_keys([('format', 1), ('format', 1)])

    @unittest.skipUnless(shutil.which('dpkg'), 'requires dpkg')
    def test_native_debian(self):
        compare = apps.version_compare
        self.assertEqual(compare('debian', '2:1.0-1', '1:8.0-1'), 1)
        self.assertEqual(compare('ubuntu', '2.0~rc1-1', '2.0-1'), -1)
        self.assertEqual(compare('debian', '2.0-10', '2.0-2'), 1)
        self.assertEqual(compare('debian', '2.0', '2.0-0'), 0)

    @unittest.skipUnless(shutil.which('vercmp'), 'requires pacman vercmp')
    def test_native_arch(self):
        compare = apps.version_compare
        self.assertEqual(compare('arch', '2:1.0-1', '1:8.0-1'), 1)
        self.assertEqual(compare('aur', '2.0rc1-1', '2.0-1'), -1)
        self.assertEqual(compare('arch', '2.0-10', '2.0-2'), 1)

    def test_unavailable_native_tools(self):
        with patch.object(apps.subprocess, 'run', side_effect=FileNotFoundError):
            for source in ('arch', 'ubuntu'):
                self.assertIsNone(apps.version_compare(source, '2.0-10', '2.0-2'))

    def test_cli_catalog(self):
        for operation, query in [('search', 'Thunar'), ('show', 'org.xfce.Thunar')]:
            output = subprocess.run(['bash', 'os', 'arch', 'apps', operation, query, '--json'],
                                    cwd=ROOT, check=True, text=True, capture_output=True)
            result = json.loads(output.stdout)
            self.assertEqual(result.get('results', [result])[0]['id'], 'org.xfce.Thunar')
            self.assertIn('Thunar', apps.describe(result))


class ChoiceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / 'config'
        environment = patch.dict(os.environ, XDG_CONFIG_HOME=str(self.directory))
        environment.start()
        self.addCleanup(environment.stop)
        self.value = catalog(build('flatpak'), build('debian', architecture='amd64'),
                             build('ubuntu', architecture='all'), build('aur'), build('arch'))

    def choose(self, **options):
        return apps.preference(self.value, IDENTITY, 'plan', **options)

    def test_priority_and_disabled_recipes(self):
        first = self.choose()
        self.assertEqual(first['selected']['provider'], 'arch')
        self.assertTrue(first['confirmation_required'])
        self.assertIn('aur_disabled', first['variants'][3]['reasons'])
        self.value['applications'][0]['variants'][-1]['availability'] = 'absent'
        self.assertEqual(self.choose()['selected']['provider'], 'ubuntu')
        self.assertEqual(self.choose(allow_aur=True)['selected']['provider'], 'aur')
        self.assertEqual(self.choose(source='aur')['status'], 'aur_disabled')
        self.assertEqual(self.choose(source='flatpak')['selected']['provider'], 'flatpak')
        self.assertFalse(self.choose(source='debian')['confirmation_required'])
        self.assertFalse(self.directory.exists())

    def test_preference_and_restrictions(self):
        order = apps.order_tuple('debian,arch,ubuntu,aur,flatpak')
        self.assertEqual(self.choose(order=order)['selected']['provider'], 'debian')
        with self.assertRaises(ValueError):
            apps.order_tuple('arch,arch,aur,ubuntu,flatpak')
        with self.assertRaises(ValueError):
            self.choose(package_version='1')
        for change, reason in [(dict(edition='server'), 'edition'), (dict(architecture='arm64'), 'architecture'),
                               (dict(publisher='Someone'), 'publisher'), (dict(trust='unknown'), 'trust_unknown'),
                               (dict(compatibility='unknown'), 'compatibility_unknown'),
                               (dict(availability='unavailable'), 'unavailable')]:
            value = catalog(build('arch', **change), build('debian'))
            self.assertEqual(apps.plan(value, IDENTITY, source='arch')['status'], reason)
            self.assertEqual(apps.plan(value, IDENTITY)['selected']['provider'], 'debian')
        self.assertEqual(self.choose(deny=['user-files'])['status'], 'access')
        self.assertEqual(self.choose(exact='1.0')['status'], 'version_conflict')
        self.assertEqual(apps.plan(catalog(), IDENTITY)['status'], 'absent')
        self.assertEqual(apps.plan(self.value, 'org.example.Missing')['status'], 'not_found')

    def test_signature_failure_stops_selection(self):
        self.value['applications'][0]['variants'][-1]['trust'] = 'invalid'
        self.assertEqual(self.choose()['status'], 'trust_invalid')
        self.assertIsNone(self.choose()['selected'])
        failed = apps.preference(self.value, IDENTITY, 'pin', source='arch')
        self.assertEqual(failed['status'], 'trust_invalid')
        self.assertFalse(apps.pin_path(IDENTITY).exists())

    def test_version_ranking_inside_source(self):
        builds = catalog(build('debian', package_version='2.0-2', revision='2'),
                         build('debian', package_version='2.0-10', revision='10'))
        with patch.object(apps, 'version_compare', return_value=1) as native:
            selected = apps.plan(builds, IDENTITY)
            native.assert_called_once_with('debian', '2.0-10', '2.0-2')
        self.assertEqual(selected['selected']['revision'], '10')
        with patch.object(apps, 'version_compare', return_value=None):
            self.assertEqual(apps.plan(builds, IDENTITY)['status'], 'unknown_version')
            picked = apps.plan(builds, IDENTITY, source='debian', package_version='2.0-2')
            self.assertEqual(picked['selected']['revision'], '2')
        with patch.object(apps, 'version_compare', side_effect=AssertionError):
            self.assertEqual(self.choose()['status'], 'selected')
        ambiguous = catalog(build('arch'), build('arch', channel='alternate'))
        self.assertEqual(apps.plan(ambiguous, IDENTITY)['status'], 'choice_required')
        self.assertEqual(apps.plan(ambiguous, IDENTITY, channel='alternate')['status'], 'selected')

    def test_pin_migration_unavailability_and_exact_build(self):
        location = apps.pin_path(IDENTITY)
        result = apps.preference(self.value, IDENTITY, 'pin', source='debian')
        self.assertEqual(result['status'], 'pinned')
        self.assertEqual(location.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.choose()['selected']['provider'], 'debian')
        saved = location.read_bytes()
        switch = self.choose(source='arch')
        self.assertEqual(switch['migration']['from']['provider'], 'debian')
        self.assertTrue(switch['migration']['rollback'])
        self.assertEqual(apps.preference(self.value, IDENTITY, 'pin', source='arch')['status'],
                         'change_requires_unpin')
        self.assertEqual(location.read_bytes(), saved)
        variant = self.value['applications'][0]['variants'][1]
        variant.update(availability='unavailable')
        self.assertEqual(self.choose()['status'], 'unavailable')
        self.assertIsNone(self.choose()['selected'])
        variant.update(availability='present', package_version='2.0-2', revision='2')
        self.assertEqual(self.choose()['status'], 'pinned_unavailable')
        apps.preference(None, IDENTITY, 'unpin')
        self.assertFalse(location.exists())
        self.assertEqual(self.choose()['selected']['provider'], 'arch')

    def test_pin_errors_do_not_overwrite_old_data(self):
        location = apps.pin_path(IDENTITY)
        with self.assertRaises(ValueError):
            apps.pin_path('../../x')
        with apps.pin_lock(location.with_suffix('.lock')):
            with self.assertRaises(RuntimeError):
                apps.preference(self.value, IDENTITY, 'pin', source='arch')
        destination = location.parent / 'other'
        destination.write_bytes(b'preserve')
        location.symlink_to(destination)
        with self.assertRaises(RuntimeError):
            apps.preference(self.value, IDENTITY, 'unpin')
        self.assertEqual(destination.read_bytes(), b'preserve')
        location.unlink()
        location.write_text('{"format": 1}')
        with self.assertRaises(ValueError):
            self.choose()

    def test_command_line_parity_and_preferences(self):
        def invoke(*args, expected=0):
            p = subprocess.run(['bash', 'os', 'arch', 'apps', *args], cwd=ROOT, text=True, capture_output=True)
            self.assertEqual(p.returncode, expected, p.stderr)
            return p.stdout
        command = ['plan', 'org.xfce.Thunar', '--require', 'create-folder']
        self.assertEqual(invoke(*command).rstrip(), json.loads(invoke(*command, '--json'))['explanation'])
        invoke('pin', 'org.xfce.Thunar', '--source', 'arch', '--version', '4.20.10')
        self.assertEqual(json.loads(invoke(*command, '--json'))['pin']['package_version'], '4.20.10-1')
        invoke('unpin', 'org.xfce.Thunar')
        self.assertIsNone(json.loads(invoke(*command, '--json'))['pin'])
        refused = json.loads(invoke('plan', 'org.mozilla.firefox', '--deny', 'network', '--json', expected=1))
        self.assertEqual(refused['status'], 'access')
        self.assertFalse(refused['can_open'])
        self.assertIn(refused['heading'], refused['explanation'])
        self.assertIn(refused['details'], refused['explanation'])

    def test_only_selected_package_with_exact_installed_version_can_launch(self):
        record = apps.plan(apps.validate(apps.read_json(apps.CATALOG)), 'org.xfce.Thunar')
        accepted = SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_uid=0)
        fake = lambda s: SimpleNamespace(stdout=s + '\n', returncode=0)
        with patch.object(apps.os, 'geteuid', return_value=1000), \
                patch.object(Path, 'lstat', return_value=accepted), patch.object(apps.subprocess, 'run') as command:
            command.side_effect = [fake('thunar 4.20.10-1'), fake('thunar')]
            self.assertEqual(apps.installed_launcher(record), Path('/usr/share/applications/thunar.desktop'))
            command.side_effect = [fake('thunar 4.20.11-1')]
            self.assertIsNone(apps.installed_launcher(record))
            command.side_effect = [fake('thunar 4.20.10-1'), fake('other')]
            self.assertIsNone(apps.installed_launcher(record))
            accepted.st_mode |= 0o002
            self.assertIsNone(apps.installed_launcher(record))
            accepted.st_mode = stat.S_IFREG | 0o644
            record['selected']['package'] = 'another-file-manager'
            self.assertIsNone(apps.installed_launcher(record))
        with patch.object(apps.os, 'geteuid', return_value=0):
            self.assertIsNone(apps.installed_launcher(record))

    def test_catalog_launcher_rechecks_identity_without_a_shell(self):
        value = apps.validate(apps.read_json(apps.CATALOG))
        path = Path('/usr/share/applications/thunar.desktop')
        with patch.object(apps, 'installed_launcher', return_value=path), patch.object(apps.subprocess, 'run') as cmd:
            apps.launch(value, 'org.xfce.Thunar')
            self.assertEqual(cmd.call_args.args[0], ['/usr/bin/gio', 'launch', str(path)])
            self.assertNotIn('shell', cmd.call_args.kwargs)
        with patch.object(apps, 'installed_launcher', return_value=None), self.assertRaises(RuntimeError):
            apps.launch(value, 'org.xfce.Thunar')
