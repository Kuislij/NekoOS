"""Real GIO default resolution in temporary profiles. No handler is run."""
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from compat.windows.desktop import panel

EXE = 'application/vnd.microsoft.portable-executable'
LEGACY = 'application/x-msdownload'
MSI = 'application/x-msi'
TYPES = (EXE, LEGACY, MSI)
APP = 'org.nekoos.Windows.desktop'
OLD = 'old.desktop'
NEW = 'new.desktop'


@unittest.skipUnless(sys.platform == 'linux' and os.geteuid() and Path('/usr/bin/gio').is_file()
                     and shutil.which('rustc'), 'Linux user, GIO and rustc required')
class WindowsDefaults(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.tool = Path(temp.name) / 'neko-windows-defaults'
        rust = ['rustc', '--edition=2024', '-Dwarnings', ROOT / 'compat/windows/desktop/defaults.rs']
        for extra in (['--test'], []):
            subprocess.run([*rust, *extra, '-o', cls.tool], check=True, timeout=60)
            if extra:
                subprocess.run([cls.tool], capture_output=True, check=True, timeout=30)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.first = self.profile('first')
        self.file = Path(self.first['XDG_CONFIG_HOME']) / 'mimeapps.list'

    def profile(self, name):
        home = self.root / name
        config = home / '.config'
        apps = home / '.local/share/applications'
        apps.mkdir(mode=0o700, parents=True)
        config.mkdir(mode=0o700)
        for app in (OLD, NEW, APP):
            # The viewer itself claims no defaults on installation.
            content = f'[Desktop Entry]\nType=Application\nName={app}\nExec=/usr/bin/true %f\nNoDisplay=true\n'
            if app != APP:
                content += 'MimeType=' + ';'.join(TYPES) + ';\n'
            (apps / app).write_text(content)
        return dict(HOME=str(home), XDG_CONFIG_HOME=str(config), XDG_DATA_HOME=str(apps.parent),
                    XDG_CONFIG_DIRS=str(home / 'etc'), XDG_DATA_DIRS='/usr/share', XDG_CURRENT_DESKTOP='XFCE',
                    PATH='/usr/bin', LC_ALL='C', GIO_USE_VFS='local', GSETTINGS_BACKEND='memory')

    def cmd(self, *args, profile=None, bad=False):
        result = subprocess.run(args, env=profile or self.first, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 2 if bad else 0, (args, result.stderr))
        return result.stdout

    def status(self, profile=None):
        rows = self.cmd(self.tool, 'status', profile=profile).splitlines()
        return dict(row.split('=', 1) for row in rows)

    def change(self, verb, scope, profile=None, bad=False):
        self.cmd(self.tool, verb, scope, self.status(profile)['version'], profile=profile, bad=bad)

    def default(self, kind, app, profile=None):
        line = self.cmd('/usr/bin/gio', 'mime', kind, profile=profile).splitlines()[0]
        self.assertTrue(line.endswith(': ' + app), line)

    def test_scopes_and_two_profiles_with_reenable(self):
        second = self.profile('second')
        self.assertEqual(self.status()['version'], 'absent')
        self.assertFalse(self.file.exists())
        for person in (self.first, second):
            for kind in TYPES:
                self.cmd('/usr/bin/gio', 'mime', kind, OLD, profile=person)
        original = self.file.read_bytes()
        self.change('enable', 'exe')
        self.default(EXE, APP)
        self.default(LEGACY, APP)
        self.default(MSI, OLD)
        self.default(EXE, OLD, second)
        self.change('enable', 'msi', second)
        self.change('enable', 'msi')
        self.change('disable', 'exe')
        self.default(EXE, OLD)
        self.default(MSI, APP)
        self.change('disable', 'both')
        self.assertEqual(self.file.read_bytes(), original)
        self.default(MSI, APP, second)
        self.change('enable', 'both')
        self.default(EXE, APP)
        self.change('disable', 'both')
        self.assertEqual(self.file.read_bytes(), original)

    def test_new_user_choice_beats_removal_and_stale_dialog(self):
        self.change('enable', 'both')
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        version = self.status()['version']
        self.cmd('/usr/bin/gio', 'mime', EXE, NEW)
        prev = self.file.read_bytes()
        self.cmd(self.tool, 'disable', 'both', version, bad=True)
        self.assertEqual(self.file.read_bytes(), prev)
        self.change('disable', 'both')
        self.default(EXE, NEW)
        self.assertNotIn(APP, self.file.read_text())

    def test_removal_updates_only_our_entry_after_user_changed_msi_during_authorization(self):
        for kind in TYPES:
            self.cmd('/usr/bin/gio', 'mime', kind, OLD)
        self.change('enable', 'both')
        handler = Path(self.first['XDG_DATA_HOME']) / 'applications' / APP
        contents = handler.read_bytes()
        execute = panel.execute

        def transact(*args):
            if args[0] != panel.PKEXEC:
                self.assertEqual(args[0], str(self.tool))
                return execute(*args)
            self.assertEqual(args[1:], ('--disable-internal-agent', panel.CONTROL, 'disable', 'b' * 64))
            self.cmd('/usr/bin/gio', 'mime', MSI, NEW)
            handler.unlink()
            return ''

        with patch.dict(os.environ, self.first, clear=True), patch.object(panel, 'DEFAULTS', str(self.tool)), \
                patch.object(panel, 'execute', side_effect=transact):
            self.assertTrue(panel.Choices.read().msi)
            panel.modify(panel.Plan('enabled', '0.1.0-2', 1, 2, 3, 4, 'a' * 64, 'b' * 64))
        self.assertNotIn(APP, self.file.read_text())
        handler.write_bytes(contents)
        self.default(EXE, OLD)
        self.default(LEGACY, OLD)
        self.default(MSI, NEW)

    def test_missing_handler_and_desktop_override_are_not_success(self):
        self.cmd('/usr/bin/gio', 'mime', MSI, OLD)
        before = self.file.read_bytes()
        override = self.file.with_name('xfce-mimeapps.list')
        override.write_text(f'[Default Applications]\n{MSI}={NEW};\n')
        self.default(MSI, NEW)
        self.change('enable', 'both', bad=True)
        self.assertEqual(self.file.read_bytes(), before)
        self.default(MSI, NEW)
        override.unlink()
        (Path(self.first['XDG_DATA_HOME']) / 'applications' / APP).unlink()
        self.change('enable', 'both', bad=True)
        self.assertEqual(self.file.read_bytes(), before)
        self.default(MSI, OLD)

    def test_links_and_ambiguous_defaults_are_never_rewritten(self):
        keep = self.root / 'keep'
        keep.write_text('keep')
        for create in (self.file.symlink_to, self.file.hardlink_to):
            create(keep)
            self.cmd(self.tool, 'enable', 'exe', 'absent', bad=True)
            self.assertEqual(keep.read_text(), 'keep')
            self.file.unlink()
        self.file.write_text(f'[Default Applications]\n{MSI}={OLD}\n{MSI}={NEW}\n')
        before = self.file.read_bytes()
        self.change('enable', 'msi', bad=True)
        self.assertEqual(self.file.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
