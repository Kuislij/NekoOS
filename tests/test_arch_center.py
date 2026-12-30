"""The graphical catalog exposes the regular client and never handles an administrator password."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'arch/airootfs/usr/local/lib/nekoos/apps'))
sys.path.insert(0, str(ROOT / 'tools'))
import arch_center_test
import arch_app as helper
import neko_apps as apps


class CatalogTests(unittest.TestCase):
    def test_finish_appfinder_word_and_send_enter_only_to_unchanged_window(self):
        body = r'''
focus_class() { :; }
sleep() { :; }
key() { if test "$1" = Return; then echo 'sent Return'; fi; }
xdotool() {
    case "$1" in
        type) test "$4" = 'neko-apps '; typed=yes ;;
        getactivewindow)
            if test "$typed" = yes && test "$mode" = moved; then echo 405; else echo 303; fi ;;
        search)
            if test "$typed" = yes && test "$mode" = hidden; then return 1; fi
            echo 303 ;;
        *) return 1 ;;
    esac
}
typed=no
launch_catalog
'''
        for mode in ('moved', 'hidden', 'focused'):
            script = 'set -euo pipefail\nmode=' + mode + '\ndesktop_environment() { :; }\n'
            result = subprocess.run(['bash', '-c', script + arch_center_test.UI + body],
                                    text=True, capture_output=True, timeout=4)
            self.assertEqual(result.returncode == 0, mode == 'focused')
            sent = [s for s in result.stdout.splitlines() if s.startswith('sent')]
            self.assertEqual(sent, ['sent Return'] if mode == 'focused' else [])

    def setUp(self):
        self.catalog = apps.catalog_for_snapshot(helper.SNAPSHOT)

    def test_find_by_task_in_two_languages(self):
        for query, ident in [('фото', helper.IDENTITY), ('image viewer', helper.IDENTITY),
                             ('проводник', 'org.xfce.Thunar'), ('блокнот', 'org.xfce.mousepad'),
                             ('text editor', 'org.xfce.mousepad'), ('файрфокс', 'org.mozilla.firefox')]:
            self.assertIn(ident, [v['id'] for v in apps.search(self.catalog, query)])

    def test_only_installed_and_supported_packages_are_visible(self):
        rows = [dict(id='org.xfce.Thunar', name='Thunar', version='4.20.10-1')]
        with patch.object(apps, 'installed_apps', return_value=rows), patch.object(helper, 'query', return_value=''), \
                patch.object(apps, 'desktop_mode') as scope:
            for mode in ('disk', 'managed', 'live'):
                scope.return_value = mode
                view = apps.overview(self.catalog)
                self.assertFalse(view['updates']['online_check'])
                self.assertEqual(view['updates']['installed'], rows)
                self.assertEqual({row['id'] for row in view['results']},
                                 {'org.xfce.Thunar', helper.IDENTITY} if mode == 'disk' else {'org.xfce.Thunar'})
                self.assertNotIn(apps.LIBREWOLF, str(view))

    def test_graphical_plan_is_the_same_read_only_request_as_the_cli(self):
        record = apps.plan(self.catalog, helper.IDENTITY)
        with patch.object(apps, 'desktop_mode', return_value='disk'), patch.object(helper, 'request') as request:
            request.return_value = dict(change=True, recovery=False, download_bytes=helper.BYTES)
            for installed, operation in ((True, 'remove'), (False, 'install')):
                record['can_open'] = installed
                result = apps.desktop_card(record)
                request.assert_called_with(operation, record)
                self.assertEqual(result['transaction'], request.return_value)
                self.assertGreater(result['free_bytes'], 0)
            request.side_effect = subprocess.CalledProcessError(1, ['pacman'])
            failed = apps.desktop_card(record)
            self.assertIsNone(failed['transaction'])
            self.assertIn('зависимости', failed['note'])
            request.side_effect = RuntimeError('База не совпадает')
            self.assertEqual(apps.desktop_card(record)['note'], 'База не совпадает')

    def test_no_button_on_forbidden_source_or_guest_type(self):
        record = dict(apps.plan(self.catalog, helper.IDENTITY), can_open=True)
        with patch.object(helper, 'request') as request, patch.object(apps, 'desktop_mode') as scope:
            for mode in ('live', 'managed'):
                scope.return_value = mode
                self.assertIsNone(apps.desktop_card(record)['transaction'])
            scope.return_value = 'disk'
            for bad in (dict(selected=None), dict(migration={'future': True}), dict(selected={'provider': 'aur'})):
                self.assertIsNone(apps.desktop_card(dict(record, **bad))['transaction'])
            request.assert_not_called()

    def test_polkit_restricts_program_and_requires_new_interactive_authorization(self):
        policy = ROOT / 'arch/airootfs/usr/share/polkit-1/actions/org.nekoos.apps.policy'
        entries = ET.parse(policy).getroot().findall('action')
        self.assertEqual(len(entries), 2)
        for action, operation in zip(entries, ('install', 'remove')):
            annotation = {a.attrib['key']: a.text for a in action.findall('annotate')}
            self.assertEqual(annotation, {'org.freedesktop.policykit.exec.path': str(helper.HELPER),
                                          'org.freedesktop.policykit.exec.argv1': operation})
            self.assertEqual({c.tag: c.text for c in action.find('defaults')},
                             {'allow_active': 'auth_admin', 'allow_any': 'no', 'allow_inactive': 'no'})
        with patch.object(helper.subprocess, 'run') as command:
            helper.authorize('install', b'fixed-input', True)
            self.assertEqual(command.call_args.args[0],
                             ['/usr/bin/pkexec', '--disable-internal-agent', str(helper.HELPER), 'install'])
            self.assertEqual(command.call_args.kwargs['input'], b'fixed-input')
            self.assertNotIn('DISPLAY', command.call_args.kwargs['env'])
            with self.assertRaises(RuntimeError):
                helper.authorize('shell', b'', True)
            self.assertEqual(command.call_count, 1)
            for rc, fragment in ((126, 'отменено'), (127, 'авторизации'), (1, 'проверка')):
                command.side_effect = subprocess.CalledProcessError(rc, ['do-not-log'])
                with self.assertRaisesRegex(RuntimeError, fragment):
                    helper.authorize('remove', b'', True)

    def test_failed_or_cancelled_client_returns_safe_json_and_nonzero(self):
        with patch.object(helper, 'request', side_effect=RuntimeError('Отменено')) as request, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            result = apps.main(['install', '--json', helper.IDENTITY, '--graphical', '--confirm'])
            self.assertEqual(result, 1)
            self.assertEqual(request.call_args.args[-2:], (True, True))
            self.assertEqual(json.loads(output.getvalue()),
                             {'operation': 'install', 'applied': False, 'error': 'Отменено'})
