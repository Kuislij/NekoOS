"""Launch policy, scoped file copies and clean transaction environments."""
import contextlib
import io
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

APP = Path(__file__).resolve().parents[1] / 'arch/airootfs/usr/local/lib/nekoos/apps'
sys.path.insert(0, str(APP))
import arch_app as app
import neko_access as access
import neko_apps as apps


class AccessTests(unittest.TestCase):
    def test_native_rights_are_not_the_catalog_or_a_compatibility_result(self):
        catalog = apps.local_catalog()
        for item in catalog['applications']:
            selected = apps.plan(catalog, item['id'])['selected']
            policy = selected['permissions']
            self.assertEqual(policy['requested'], selected['access'])
            self.assertTrue(policy['profile'])
            self.assertEqual(set(policy['allowed']), set(access.RESOURCES))
            self.assertIsNone(policy['verified'])
            self.assertEqual(set(policy['allowed'].values()), {'user-permissions'})
            for key in ('gpu', 'audio', 'system-bus', 'control-sockets', 'clipboard', 'unreviewed'):
                self.assertEqual(apps.plan(catalog, item['id'], deny=[key])['status'], 'access')
        for provider in ('aur', 'debian', 'ubuntu', 'flatpak'):
            p = access.disclosure('org.example.Text', {'provider': provider, 'access': ['x11']})
            self.assertEqual(p['mode'], 'adapter-unavailable')
            self.assertEqual(p['allowed']['network'], 'unknown')
            self.assertTrue(access.denied(p, ['network']))

    def test_access_command_does_not_claim_native_isolation(self):
        with patch.dict(os.environ, XDG_CONFIG_HOME='/nonexistent'), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(apps.main(['access', 'org.xfce.Thunar', '--json']), 0)
            self.assertIsNone(json.loads(out.getvalue())['verified'])
            with self.assertRaises(ValueError):
                apps.main(['access', 'org.xfce.Thunar', '--check'])

    def test_copy_does_not_follow_links_or_hang_on_non_documents(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            text = folder / 'input'
            text.write_text('first')
            link = folder / 'link'
            link.symlink_to(text)
            fifo = folder / 'fifo'
            os.mkfifo(fifo)
            for path in (link, folder, fifo, folder / 'missing'):
                with self.assertRaises(ValueError), access.snapshot(path):
                    self.fail('unexpected document')
            with access.snapshot(text) as fd:
                text.write_text('changed')
                self.assertEqual(os.read(fd, 10), b'first')
            with self.assertRaises(OSError):
                os.fstat(fd)
            text.write_bytes(b'a' * (access.LIMIT + 1))
            with self.assertRaises(ValueError), access.snapshot(text):
                self.fail('oversize document')

    def test_isolation_failure_never_falls_back_to_native_open(self):
        with patch.object(access.os, 'geteuid', return_value=1000), \
                patch.dict(os.environ, NEKO_TEST_SECRET='dont-log'), \
                patch.object(access.subprocess, 'run', side_effect=FileNotFoundError('dont-log')) as run:
            with self.assertRaises(RuntimeError) as caught:
                access.preview(APP / 'catalog.json')
            self.assertNotIn('dont-log', str(caught.exception))
            self.assertEqual(run.call_count, 1)
            argv = run.call_args.args[0]
            self.assertEqual(argv[0], '/usr/bin/bwrap')
            self.assertIn('--ro-bind-data', argv)
            self.assertIn('--unshare-user', argv)
            self.assertNotIn(str(APP / 'catalog.json'), argv)
            self.assertNotIn('NEKO_TEST_SECRET', run.call_args.kwargs['env'])
            self.assertEqual(len(run.call_args.kwargs['pass_fds']), 1)
            with self.assertRaises(RuntimeError):
                access.invoke(None, controls=Path('/tmp'))
            self.assertEqual(run.call_args.kwargs['pass_fds'], ())

    @unittest.skipUnless(os.geteuid() and shutil.which('bwrap'), 'needs unprivileged bubblewrap')
    def test_real_bubblewrap_self_test_when_available(self):
        # Linux CI runners may have bubblewrap but disable unprivileged namespaces.
        if subprocess.run(['/usr/bin/bwrap', '--unshare-user', '--unshare-all', '--disable-userns',
                           '--assert-userns-disabled', '--ro-bind', '/usr', '/usr', '--symlink', 'usr/lib', '/lib',
                           '--symlink', 'usr/lib64', '/lib64', '--', '/usr/bin/true'], capture_output=True).returncode:
            self.skipTest('requires nested user namespaces, also exercised in the NekoOS VM')
        with patch.dict(os.environ, NEKO_TEST_SECRET='dont-log', SSH_AUTH_SOCK='/fake/socket'):
            proof = access.verify()
            self.assertTrue(proof['granted']['readonly'])
            self.assertTrue(proof['granted']['controls_hidden'])
            self.assertTrue(proof['revoked']['absent'])
            self.assertNotIn('dont-log', json.dumps(proof))
            with tempfile.TemporaryDirectory() as name:
                path = Path(name) / 'note.txt'
                path.write_bytes('текст\n\x1b[31m\u202e'.encode('utf-8'))
                self.assertEqual(access.preview(path), 'текст\n\ufffd[31m\ufffd')
                path.write_bytes(b'\xff')
                with self.assertRaises(RuntimeError):
                    access.preview(path)

    def test_no_interactive_environment_in_download_authority_or_compiler(self):
        with patch.dict(os.environ, NEKO_TEST_SECRET='dont-log'), \
                patch.object(app.subprocess, 'run') as command, \
                patch.object(app, 'HELPER', Path(app.__file__).resolve()), \
                patch.object(app, 'preview', return_value={'change': True}), \
                patch.object(app.os, 'geteuid', return_value=1000), patch.object(app, 'query', return_value='default a'), \
                patch.object(app, 'payload', return_value=b'data'), patch.object(app.syslog, 'syslog') as record:
            command.return_value = subprocess.CompletedProcess([], 0, stdout=b'data200')
            selection = apps.plan(apps.local_catalog(), app.IDENTITY)
            command.side_effect = [command.return_value, KeyboardInterrupt()]
            with self.assertRaises(KeyboardInterrupt):
                app.request('install', selection, True)
            self.assertEqual(command.call_count, 2)
            for call in command.call_args_list:
                self.assertEqual(call.kwargs['env'], app.ENV)
                self.assertEqual(call.kwargs['cwd'], '/')
            self.assertEqual([call.args[1] for call in record.call_args_list],
                             ['package=ristretto operation=install result=started',
                              'package=ristretto operation=install result=aborted'])
            with self.assertRaises(RuntimeError):
                app.audit('injected', 'dont-log')
            self.assertNotIn('dont-log', str(record.call_args_list))

    def test_build_flags_and_compiler_cannot_inherit_session_secrets(self):
        # Substitute only the binaries in a copy of the actual recipe, without
        # running a compiler or touching /usr/local.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('cc', 'pkg-config'):
                tool = root / name
                tool.write_text('#!/bin/bash\nset -eu\n'
                                'test -z "${NEKO_TEST_SECRET-}${LD_PRELOAD-}${CFLAGS-}"\n'
                                f'echo ok >> {root}/calls\n')
                tool.chmod(stat.S_IRWXU)
            recipe = (APP / 'build.sh').read_text().split('chmod 0755')[0]
            recipe = recipe.replace('/usr/local/lib/nekoos/apps', tmp)
            for name in ('cc', 'pkg-config'):
                recipe = recipe.replace('/usr/bin/' + name, str(root / name))
            result = subprocess.run(['bash', '-c', recipe], env={'PATH': '/usr/bin', 'NEKO_TEST_SECRET': 'dont-log',
                                    'CFLAGS': '-Dprivate'}, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((root / 'calls').read_text().splitlines(), ['ok'] * 3)
