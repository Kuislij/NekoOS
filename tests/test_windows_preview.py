"""Exercise the unpackaged worker boundary without starting a Windows program."""
import contextlib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import windows_desktop_build as build


def desktop(name):
    path = ROOT / build.DESKTOP / (name + '.py')
    spec = importlib.util.spec_from_file_location('desktop_' + name, path)
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, 'path', list(sys.path)), patch.dict(sys.modules):
        spec.loader.exec_module(module)
    return module


class Desktop(unittest.TestCase):
    def test_exact_inputs_marker_and_no_implicit_association(self):
        for path in build.INPUTS:
            self.assertTrue((ROOT / path).is_file() and not (ROOT / path).is_symlink())
        self.assertEqual(len(build.INPUTS), len(set(build.INPUTS)))
        self.assertFalse(any(n.name in ('qa-rules.tsv', 'planner.rs', 'setup.rs', 'packages.rs')
                             for n in build.INPUTS))
        item = ROOT / build.DESKTOP / 'org.nekoos.Windows.desktop'
        self.assertIn('NoDisplay=true', item.read_text())
        self.assertIn('Exec=/usr/local/bin/neko-windows-open %f', item.read_text())
        self.assertNotIn('MimeType=', item.read_text())
        self.assertIn('org.nekoos.Windows.desktop', (ROOT / build.DESKTOP / 'associations.rs').read_text())
        for script in ('boundary.py', 'session.py'):
            data = (ROOT / build.DESKTOP / script).read_bytes()
            self.assertFalse(any(word in data for word in build.FORBIDDEN))
        self.assertIn('NekoOS Windows desktop 1', (ROOT / build.RUNNER / 'local.rs').read_text())
        self.assertIn('windows/neko"', (ROOT / build.RUNNER / 'viewer.h').read_text())

    def test_archive_has_fixed_order_and_rejects_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = {'sample/два': b'B', 'sample/one': b'A'}
            build.archive(root / 'a', data)
            build.archive(root / 'b', dict(reversed(list(data.items()))))
            self.assertEqual((root / 'a').read_bytes(), (root / 'b').read_bytes())
            with self.assertRaises(FileExistsError):
                build.archive(root / 'b', data)
            for i, bad in enumerate(('a/../b', '/etc', './local', 'x//y', '')):
                with self.subTest(path=bad), self.assertRaises(RuntimeError):
                    build.archive(root / str(i), {bad: b'x'})

    def test_exact_crate_bytes_and_license_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'registry/src/local/example-1.0.0'
            archives = root / 'registry/cache/local'
            for folder in (src, archives, root / build.APP):
                folder.mkdir(parents=True)
            data = b'test archive'
            cache = archives / 'example-1.0.0.crate'
            cache.write_bytes(data)
            (root / build.APP / 'Cargo.lock').write_text(
                '[[package]]\nname="example"\nversion="1.0.0"\nchecksum="' + hashlib.sha256(data).hexdigest() + '"')
            (src / 'Cargo.toml').write_text('[package]\nname="example"\nversion="1.0.0"\nlicense="MIT"')
            message = json.dumps(dict(reason='compiler-artifact', manifest_path=str(src / 'Cargo.toml')))
            with self.assertRaisesRegex(RuntimeError, 'Missing license'):
                build.crates(root, root, message)
            (src / 'LICENSE').write_text('test notice')
            meta, texts, original = build.crates(root, root, message + '\n' + message)
            self.assertEqual(len(meta), 1)
            self.assertEqual(list(texts.values()), [b'test notice'])
            self.assertEqual(list(original.values()), [data])
            cache.write_bytes(b'changed')
            with self.assertRaisesRegex(RuntimeError, 'Cargo.lock'):
                build.crates(root, root, message)

    @unittest.skipUnless(sys.platform == 'linux', 'Linux file descriptors and paths')
    def test_permissions_for_two_identities_without_a_real_home_or_global_display(self):
        session = desktop('session')
        for uid, gid in ((1000, 1000), (1102, 1103)):
            info = session.identity_files(uid, gid)
            self.assertIn(f':{uid}:{gid}:'.encode(), info['passwd'])
            self.assertIn(f':{gid}:'.encode(), info['group'])
            self.assertEqual(info['pacman.conf'], b'[options]\nArchitecture = auto\n')
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            root = Path(tmp)
            home, work = root / 'home', root / 'work'
            for item in (home, work, work / 'Install'):
                item.mkdir(mode=0o700)
            for stage in ('local-app', 'local-setup'):
                cmd, fds = session.command(work, home, stage, 'приложение 1.exe', ':255',
                                           Path('/tmp/.X11-unix/X255'), root / 'authority', stack)
                self.assertEqual(len(fds), 3)
                x11 = 'NEKO_PRIVATE_GLX'
                self.assertEqual(cmd.count(x11), int(stage == 'local-app'))
                if x11 in cmd:
                    i = cmd.index(x11)
                    self.assertEqual(cmd[i - 1:i + 2], ['--setenv', x11, '1'])
                    self.assertLess(cmd.index('--clearenv'), i)
                    self.assertLess(i, cmd.index('--'))
                self.assertNotIn('/dev/dri', cmd)
                self.assertNotIn('/etc/pacman.d/mirrorlist', cmd)
                self.assertEqual(cmd[cmd.index('/etc/pacman.conf') - 2], '--ro-bind-data')
                self.assertNotIn('/var/lib/pacman/local', cmd)
                visible = {n for n in cmd if isinstance(n, str) and n.startswith('/var/lib/pacman/local/')}
                self.assertEqual(visible, {'/var/lib/pacman/local/' + n for n in
                                           ('ALPM_DB_VERSION', 'wine-11.18-1', 'ntsync-autoload-1-1')})
                for path in visible:
                    self.assertEqual(cmd[cmd.index(path) - 1], '--ro-bind')
                self.assertEqual(cmd[-1], '/work/приложение 1.exe')
                self.assertNotIn(str(Path.home()), cmd)
                self.assertNotIn('/tmp/.X11-unix', cmd)
                for flag in ('--unshare-all', '--disable-userns', '--assert-userns-disabled', '--new-session',
                             '--clearenv', '--no-new-privs', '--die-with-parent'):
                    self.assertIn(flag, cmd)
                install = stage == 'local-setup'
                self.assertEqual(cmd[cmd.index(str(work)) - 1], '--ro-bind' if install else '--bind')
                self.assertEqual('/work/Install' in cmd, install)
                self.assertEqual('--timeout' in cmd, install)
            for stage, name in (('local-app', 'x.msi'), ('local-setup', '../x.exe'),
                                ('local-msi', 'x.exe'), ('game', 'x.exe'), ('local-app', 'C:x.exe')):
                with self.subTest(stage=stage, name=name), self.assertRaises(RuntimeError):
                    session.validate(stage, name, '1')
            session.validate('local-msi', 'Текст.MSI', '1')
            alias = root / 'alias'
            alias.symlink_to(work)
            with self.assertRaises(RuntimeError):
                session.checked(alias)
            path = home / 'status.json'
            path.write_text(json.dumps(dict(schema=1, kind='program', win32=1223, shell=199)))
            self.assertEqual(session.receipt(path, 199), 1223)
            with self.assertRaises(RuntimeError):
                session.receipt(path, 0)
            os.link(path, home / 'extra')
            with self.assertRaises(RuntimeError):
                session.receipt(path, 199)

    def test_outer_work_area_and_resize_constraints(self):
        import shutil
        import subprocess
        source = 'tests/windows_frame_test.c'
        rootfs = ROOT / 'build/arch/rootfs'
        flags = ['cc', '-std=c17', '-Wall', '-Wextra', '-Werror']
        if shutil.which('cc') and Path('/usr/include/X11/Xlib.h').is_file():
            with tempfile.TemporaryDirectory() as name:
                check = Path(name) / 'frame'
                subprocess.run([*flags, ROOT / source, '-lX11', '-o', check], check=True, timeout=30)
                result = subprocess.check_output([check], text=True, timeout=10)
        elif (shutil.which('bwrap') and (rootfs / 'usr/include/X11/Xlib.h').is_file()
              and os.geteuid() != 0):
            with tempfile.TemporaryDirectory(dir=ROOT / 'build') as name:
                result = build.arch(rootfs, ROOT, Path(name),
                                    ' '.join(flags) + f' /tmp/input/{source} -lX11 -o frame && ./frame')
        else:
            self.skipTest('Needs libX11 headers or the isolated Arch build tree')
        self.assertEqual(result, 'work area ok\n')

    def test_presenter_bounds_for_application_and_installer(self):
        canvas = desktop('boundary').canvas
        self.assertEqual(canvas('13 1280 800', 'local-app'), ('13', '1280x800'))
        self.assertEqual(canvas('13 1920 1200', 'local-app'), ('13', '1920x1200'))
        for role in ('local-setup', 'local-msi'):
            self.assertEqual(canvas('14', role), ('14', '800x520'))
            with self.assertRaises(RuntimeError):
                canvas('14 1280 800', role)
        for text in ('0 1280 800', '12 640 480', '2 1921 800', '3 1280 1201', '1 8 8',
                     'no', '1', '123 1280 800 -host-grab', '2  1280 800', '4294967296 800 520'):
            with self.subTest(text=text), self.assertRaises(RuntimeError):
                canvas(text, 'local-app')

    @unittest.skipUnless(sys.platform == 'linux', 'Linux file descriptors')
    def test_private_documents_roundtrip_and_removal(self):
        session = desktop('session')
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            work = root / 'work'
            work.mkdir(mode=0o700)
            other = work / 'same.sav'
            other.write_bytes(b'neighbour')
            saved = work / session.DOCUMENTS
            for index in range(3):
                home = root / str(index) / 'home'
                home.mkdir(parents=True, mode=0o700)
                with contextlib.ExitStack() as stack:
                    fd = session.open_documents(work, home, stack)
                    self.assertFalse(saved.exists())
                    self.assertFalse(os.get_inheritable(fd))
                    self.assertEqual(other.read_bytes(), b'neighbour')
                    save = home / 'Documents' / 'Игра' / 'same.sav'
                    if index == 0:
                        save.parent.mkdir()
                        save.write_bytes(b'first')
                    elif index == 1:
                        self.assertEqual(save.read_bytes(), b'first')
                        save.write_bytes(b'next')
                    else:
                        self.assertEqual(save.read_bytes(), b'next')
                        save.unlink()
                        save.parent.rmdir()
                    session.collect_documents(work, home, fd)
                self.assertEqual(saved.exists(), index != 2)
            self.assertEqual(other.read_bytes(), b'neighbour')

    @unittest.skipUnless(sys.platform == 'linux', 'Linux file descriptors')
    def test_wrong_document_container_cannot_be_merged(self):
        session = desktop('session')
        for scenario in ('alias', 'replaced', 'reserved', 'before', 'marker', 'contents'):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as temp, \
                    contextlib.ExitStack() as stack:
                root = Path(temp)
                work, home, outside = root / 'work', root / 'home', root / 'outside'
                for directory in work, home, outside:
                    directory.mkdir(mode=0o700)
                marker = outside / 'untouched'
                marker.write_bytes(session.FORMAT)
                saved = work / session.DOCUMENTS
                if scenario in ('before', 'marker', 'contents'):
                    if scenario == 'before':
                        saved.symlink_to(outside)
                    else:
                        saved.mkdir()
                        (saved / 'Documents').mkdir()
                        if scenario == 'marker':
                            (saved / 'format').symlink_to(marker)
                        else:
                            (saved / 'format').write_bytes(b'old')
                    with self.assertRaises((RuntimeError, OSError)):
                        session.open_documents(work, home, stack)
                    self.assertFalse((home / 'Documents').exists())
                else:
                    fd = session.open_documents(work, home, stack)
                    documents = home / 'Documents'
                    if scenario == 'reserved':
                        (work / session.DOCUMENTS.upper()).mkdir()
                    else:
                        documents.rename(home / 'old')
                        if scenario == 'alias':
                            documents.symlink_to(outside)
                        else:
                            documents.mkdir()
                    with self.assertRaises((RuntimeError, OSError)):
                        session.collect_documents(work, home, fd)
                    self.assertFalse(saved.exists())
                self.assertEqual(marker.read_bytes(), session.FORMAT)

    @unittest.skipUnless(sys.platform == 'linux', 'Linux display sockets')
    def test_busy_or_outer_display_is_never_reused(self):
        boundary = desktop('boundary')
        with patch.object(boundary.secrets, 'randbelow', return_value=0), patch.dict(os.environ, DISPLAY=':200.0'):
            with patch.object(boundary.os.path, 'lexists', side_effect=lambda p: '201' in str(p)):
                self.assertEqual(boundary.choose_display()[0], ':202')
            with patch.object(boundary.os.path, 'lexists', return_value=True), self.assertRaises(RuntimeError):
                boundary.choose_display()


if __name__ == '__main__':
    unittest.main()
