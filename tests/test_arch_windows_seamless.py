"""Verify the local X11 display policy without opening the real session."""
import importlib.util
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_windows_kit as kit
import arch_windows_seamless as windows
import windows_seamless_report as replay

spec = importlib.util.spec_from_file_location('display_qa', ROOT / 'compat/windows/seamless/presentation.py')
ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui)
spec = importlib.util.spec_from_file_location('xpra_qa', ROOT / 'compat/windows/seamless/xpra_session.py')
desktop = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desktop)


class PrivateWindowProtocol(unittest.TestCase):
    def test_require_the_reviewed_build_and_local_roles(self):
        for role, version in (('attach', '6.4.5'), ('server', '6.4.4'), ('seamless', '')):
            with self.subTest(role=role, version=version), self.assertRaises(RuntimeError):
                desktop.install(role, version)

    def test_preserve_window_id_type_on_root(self):
        send = mock.Mock()
        desktop.active_window(mock.Mock(xid=42), send)
        send.assert_called_once_with('_NET_ACTIVE_WINDOW', 'window', 42)

    def test_only_drop_late_unsequenced_sizes_in_fullscreen(self):
        state = {'shown': True, 'fullscreen': True, 'geometry': (0, 0, 1280, 800)}
        model = mock.Mock()
        model.get_property.side_effect = state.get
        screen = (1280, 800)
        old = (0, 0, 486, 268)
        self.assertTrue(desktop.stale_window_size(model, old, 0, screen))
        self.assertFalse(desktop.stale_window_size(model, old, 1, screen))
        self.assertFalse(desktop.stale_window_size(model, state['geometry'], 0, screen))
        self.assertFalse(desktop.stale_window_size(model, old, 0, (1024, 640)))
        for field in ('shown', 'fullscreen'):
            with self.subTest(field=field), mock.patch.dict(state, {field: False}):
                self.assertFalse(desktop.stale_window_size(model, old, 0, screen))

    def test_group_name_does_not_replace_a_real_document_title(self):
        hidden, document = mock.Mock(), mock.Mock()
        client = mock.Mock()
        client._group_leader_wids = {hidden: [1, 2]}
        client.get_group_leader.side_effect = [hidden, document, None]
        self.assertIs(desktop.label_groups(client, 'Folio'), client)
        self.assertIs(client.get_group_leader(1, {}, False), hidden)
        self.assertIs(client.get_group_leader(2, {}, False), document)
        self.assertIsNone(client.get_group_leader(3, {}, False))
        hidden.set_title.assert_called_once_with('Folio')
        document.set_title.assert_not_called()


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
        with self.assertRaises(RuntimeError):
            self.display.offer_file(original, expected='Строка 1'.encode())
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


class WindowReportTest(unittest.TestCase):
    def test_recorded_guest_both_transports_and_distinct_documents(self):
        data = replay.read(ROOT / 'docs/validation/window-guest-2026-12-29.json')
        summary = replay.summary(data)
        self.assertEqual([(v['events'], v['median_us'], v['p95_us']) for v in summary.values()],
                         [(80, 1327, 2693), (80, 2714.5, 7321)])
        for change in (lambda d: d['phases'][0]['documents'].reverse(),
                       lambda d: d['boundary'][0].remove('crash-cleanup'),
                       lambda d: d['samples'][3]['events_us'].clear(),
                       lambda d: d['shots'].remove('locked')):
            trial = copy.deepcopy(data)
            change(trial)
            with self.assertRaises(RuntimeError):
                replay.summary(trial)

    def report(self):
        manifest = json.loads((ROOT / windows.REFERENCE).read_bytes())
        phases = []
        for n, label in enumerate(('prepare', 'reopen')):
            docs = ['hi привет!' + ('x' if n else ''), 'Выбрана только эта копия' + ('y' if n else '')]
            phases.append(dict(phase=label, boot=str(n) * 8 + '-081a-48b0-9525-33a704dd1638', uid=1000,
                               wine='wine 11.18-1', size=[400 + n * 100, 200 + n * 50],
                               documents=[hashlib.sha256(text.encode()).hexdigest() for text in docs]))
        return dict(schema=1, suite='neko-seamless-1', network='none', result='passed', remote=False,
                    qa_packages=windows.PACKAGES.copy(), inputs=windows.sources(ROOT),
                    binaries={arch + '/' + exe: manifest['binaries'][arch][exe]
                              for arch, names in windows.PROGRAMS.items() for exe in names},
                    boundary=[windows.BOUNDARY.copy()], shots=[*windows.SHOTS['prepare'], 'locked', 'large'],
                    system_sha256='1'*64, packages_sha256='2'*64, transport='3'*64, media='4'*64,
                    runner={'outputs': {name: {'sha256': '5'*64} for name in ('neko', 'neko-win32.exe')}},
                    phases=phases, samples=[dict(mode=mode, events_us=[1200]*20, warmup_us=[1600]*2,
                                               memory=[4000, 4200], peak=6000, elapsed_us=4000100, cpu_us=27000)
                                           for mode in windows.ORDER])

    def test_summary_excludes_warmup_and_uses_nearest_rank_for_each_path(self):
        data = self.report()
        for i, sample in enumerate(r for r in data['samples'] if r['mode'] == 'windows'):
            sample['warmup_us'] = [4100000, 4200000]
            sample['events_us'] = list(range(20 * i + 1, 20 * i + 21))
        values = replay.summary(data, check_sources=True)
        self.assertEqual(values['windows'], dict(runs=4, events=80, median_us=40.5, p95_us=76,
                         run_medians_us=[10.5, 30.5, 50.5, 70.5], idle_median_bytes=4100,
                         peak_median_bytes=6000, idle_median_core_pct=0.675))
        self.assertEqual(values['separate']['p95_us'], 1200)
        data['inputs']['tools/arch_seamless_guest.py'] = '8' * 64
        self.assertEqual(replay.summary(data), values)
        with self.assertRaises(RuntimeError):
            replay.summary(data, check_sources=True)

    def test_require_both_profiles_real_reopen_and_all_samples(self):
        report = self.report()
        windows.verify(report)
        for change in (lambda d: d['phases'][1].update(boot=d['phases'][0]['boot']),
                       lambda d: d['phases'][1].update(size=[400, 200]),
                       lambda d: d['phases'][1]['documents'].pop(),
                       lambda d: d['boundary'][0].remove('separate-input'),
                       lambda d: d['boundary'][0].remove('active-window-type'),
                       lambda d: d['shots'].remove('consent'),
                       lambda d: d['qa_packages'].popitem(),
                       lambda d: d['binaries'].popitem(),
                       lambda d: d.update(remote=True),
                       lambda d: d['samples'].pop(),
                       lambda d: d['samples'][0].update(mode='windows'),
                       lambda d: d['samples'][1]['events_us'].pop(),
                       lambda d: d['samples'][2].update(elapsed_us=10),
                       lambda d: d['samples'][3].update(peak=4000)):
            altered = copy.deepcopy(report)
            change(altered)
            with self.assertRaises(RuntimeError):
                windows.verify(altered)


if __name__ == '__main__':
    unittest.main()
