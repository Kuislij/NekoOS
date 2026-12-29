"""Verify the local X11 display policy without opening the real session."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_windows_kit as kit

spec = importlib.util.spec_from_file_location('display_qa', ROOT / 'compat/windows/seamless/presentation.py')
ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui)


class DisplayTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.base = base
        self.display = q = ui.Presentation(base)
        q.root = base / 'private'
        q.inbox = q.root / 'inbox'
        for directory in (q.root, q.inbox, base / 'work', base / 'home'):
            directory.mkdir(mode=0o700)
        q.display, q.sock, q.key = ':117', q.root / 'sockets/X117', q.root / 'inner'
        q.channel = mock.Mock()
        q.channel.poll.return_value = None

    def test_pinned_packages(self):
        self.assertEqual(len(kit.WINDOW_PACKAGES), 16)
        self.assertEqual(sum(f[1] for f in kit.WINDOW_PACKAGES.values()), 17991726)
        for group in ('older', 'compiler', 'display'):
            with self.assertRaises(RuntimeError):
                kit.signatures(None, seamless=True, **{group: True})
        for entry in kit.WINDOW_PACKAGES.values():
            with self.assertRaisesRegex(RuntimeError, 'Missing cached'):
                kit.download(self.base, *entry, offline=True)
            with self.assertRaisesRegex(RuntimeError, 'Unreviewed'):
                kit.download(self.base, entry[0], entry[1] + 1, entry[2], offline=True)

    def test_explicit_read_only_copy(self):
        original = self.base / 'Файл 1.txt'
        original.write_text('Строка 1')
        self.display.offer_file(original)
        original.write_text('Строка 2')
        copy = self.display.inbox / 'selected.txt'
        self.assertEqual(copy.read_text(), 'Строка 1')
        self.display.revoke()
        self.display.revoke()
        self.assertFalse(copy.exists())
        self.assertEqual(original.read_text(), 'Строка 2')

    def test_no_indirect_or_binary_input(self):
        data = self.base / 'valid.txt'
        link = self.base / 'link.txt'
        link.symlink_to(data)
        for content in (b'', b'\0', b'\xff', b'x' * (ui.LIMIT + 1)):
            data.write_bytes(content)
            with self.assertRaises((ValueError, RuntimeError)):
                self.display.offer_file(data)
        data.write_text('private')
        for path in (link, data.with_name('another.txt')):
            if path != link:
                path.hardlink_to(data)
            with self.assertRaises(RuntimeError):
                self.display.offer_file(path)
        self.assertEqual(list(self.display.inbox.iterdir()), [])

    def test_bad_text_never_starts_helper(self):
        with mock.patch.object(ui.subprocess, 'Popen') as start:
            for value in ('', '\x00', 'ю' * (ui.LIMIT // 2 + 1)):
                with self.assertRaises(RuntimeError):
                    self.display.offer_text(value)
            start.assert_not_called()

    def test_never_forward_desktop_to_program(self):
        with mock.patch.dict(os.environ, {'DISPLAY': ':0', 'XAUTHORITY': '/home/neko/.Xauthority'}):
            helper = list(map(str, self.display.args()))
            program = list(map(str, self.display.args(self.base)))
        for args in (helper, program):
            self.assertIn('--clearenv', args)
            self.assertIn('--unshare-all', args)
            self.assertIn('--disable-userns', args)
            self.assertIn(str(self.display.key), args)
            self.assertIn(str(self.display.sock), args)
            for name in (':0', '/home/neko/.Xauthority', '/home/neko', '/tmp/.X11-unix/X0',
                         str(self.display.root / 'outer'), str(self.display.root / 'link/local')):
                self.assertNotIn(name, args)
        self.assertNotIn('/inbox', helper)
        index = program.index('/inbox')
        self.assertEqual(program[index-2:index], ['--ro-bind', str(self.display.inbox)])

    def test_closed_display_or_tampered_directory(self):
        self.display.channel.poll.return_value = 1
        with self.assertRaises(RuntimeError):
            self.display.args(self.base)
        self.display.channel.poll.return_value = None
        (self.base / 'home').chmod(0o755)
        with self.assertRaises(RuntimeError):
            self.display.args(self.base)
        for target in ('remote:5', ':117', ':11.1', 'user@host', ':0\n', '0'):
            with self.assertRaises(RuntimeError):
                ui.auth(self.base, target)


if __name__ == '__main__':
    unittest.main()
