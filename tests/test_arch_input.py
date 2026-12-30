"""Replay observations from real virtual keyboards and tablets without booting a guest."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_input as probe
import arch_input_guest as guest

REPORTS = ROOT / 'docs/validation'


class InputEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.installed = json.loads((REPORTS / 'desktop-input-2026-12-29.json').read_bytes())
        cls.live = json.loads((REPORTS / 'virtualbox-input-2026-12-29.json').read_bytes())

    def test_same_utf8_document_from_both_hypervisors(self):
        for report in (self.installed, self.live):
            self.assertEqual(report['result'], 'passed')
            self.assertIs(report['physical'], False)
            self.assertEqual(report['host_scaling'], 'not-tested')
            self.assertEqual(report['fullscreen'], 'not-tested')
        self.assertIs(self.live['unregistered'], True)
        self.assertEqual(self.live['network'], 'offline-then-nat-https-200')
        self.assertEqual(self.installed['network'], 'offline')
        self.assertEqual(self.installed['boots'], ['bios', 'uefi'])
        self.assertEqual(set(self.installed['profiles']), {'plain', 'managed'})
        probe.verify_points(self.live['points'], live=True)
        for points in self.installed['profiles'].values():
            probe.verify_points(points)
            self.assertEqual(points['reopened']['sha256'], self.live['points']['saved']['sha256'])
        self.assertNotIn('reopened', self.live['points'])

    def test_virtualbox_software_display_cannot_claim_physical_gpu_or_allow_changes(self):
        state = dict(complete=True, live=True, firmware='bios', secure_boot='na', default_route=False,
                     mode='diagnostic', physical_nvidia_tested=False, can_install=False, options=[],
                     reasons=['live', 'virtual', 'offline'],
                     cards=[dict(pci='15ad:0405', family='vmware', branch='virtual',
                                 driver='vmwgfx', module='vmwgfx')],
                     gl=dict(mode='software', matched=False, pci=None, renderer='llvmpipe'))
        self.assertEqual(guest.virtual_graphics(state)['driver'], 'vmwgfx')
        for change in (dict(can_install=0), dict(physical_nvidia_tested=True), dict(default_route=True),
                       dict(live=False), dict(options=['nvidia']), dict(cards=[dict(state['cards'][0], driver='-')]),
                       dict(gl=dict(state['gl'], mode='accelerated')), dict(gl=dict(state['gl'], pci='10de:25a2'))):
            with self.assertRaises(RuntimeError):
                guest.virtual_graphics(dict(state, **change))

    def test_active_graphics_page_must_fit_the_small_screen(self):
        for rect, fits in (([23, 58, 690, 512], True), ([23, 58, 690, 545], False), ([-5, 58, 690, 512], False)):
            with mock.patch.object(guest, 'x', side_effect=['42', 'Графика NekoOS — Драйверы']), \
                    mock.patch.object(guest, 'display', return_value=[800, 600]), \
                    mock.patch.object(guest, 'rectangle', return_value=rect):
                if fits:
                    self.assertEqual(guest.graphics_window()['page'], 'drivers')
                else:
                    with self.assertRaises(RuntimeError):
                        guest.graphics_window()

    def test_virtualbox_live_input_with_the_audio_profile_and_optional_serial_log(self):
        baseline = None
        for suffix, serial in (('', False), ('-serial', True)):
            report = json.loads((REPORTS / f'virtualbox-audio{suffix}-2026-12-29.json').read_bytes())
            self.assertEqual(report['result'], 'passed')
            self.assertEqual(report['phase'], 'done')
            self.assertIs(report['serial_diagnostics'], serial)
            self.assertIs(report['physical'], False)
            self.assertIs(report['unregistered'], True)
            self.assertEqual(report['network'], 'offline-then-nat-https-200')
            self.assertLess(0, report['additions_ms'])
            self.assertLess(report['additions_ms'], report['ready_ms'])
            self.assertEqual(report['points']['saved']['sha256'], self.live['points']['saved']['sha256'])
            probe.verify_points(report['points'], live=True)
            for setting, value in (('audio-enabled', 'on'), ('audio-in', 'off'),
                                   ('audio-out', 'on'), ('audio-controller', 'hda')):
                profile = report['profile']
                self.assertEqual(profile[profile.index('--' + setting) + 1], value)
            build = tuple(report[k] for k in ('iso', 'commit', 'observer', 'driver', 'profile'))
            if baseline:
                self.assertEqual(build, baseline)
            baseline = build

    def test_drag_scroll_focus_and_resize_are_required(self):
        for key, name, wrong in (
                ('initial', 'layout', 'us'), ('moved', 'pointer', [100, 100]),
                ('dragged', 'windows', {'thunar': [0, 0, 600, 410]}),
                ('second', 'pointer', [42, 42]), ('second', 'marks', {'q': 7, 'w': 7}),
                ('first', 'sha256', '0' * 64), ('saved', 'sha256', '1' * 64), ('saved', 'mixed', 1),
                ('thunar', 'active', 'mousepad'), ('returned', 'active', 'thunar'),
                ('small', 'screen', [1280, 800]), ('expanded', 'screen', [800, 600])):
            points = deepcopy(self.live['points'])
            points[key][name] = wrong
            with self.subTest(key=key, field=name), self.assertRaises(RuntimeError):
                probe.verify_points(points, live=True)

    def test_the_frame_must_remain_reachable_after_the_monitor_shrinks(self):
        for app in ('mousepad', 'thunar'):
            for box in ([-8, 10, 680, 510], [0, -2, 680, 510], [320, 149, 680, 510], [0, 0, 0, 0]):
                points = deepcopy(self.installed['profiles']['managed'])
                points['small']['windows'][app] = box
                with self.subTest(app=app, box=box), self.assertRaises(RuntimeError):
                    probe.verify_points(points)

    def test_same_boot_or_changed_text_is_not_persistence(self):
        sample = self.installed['profiles']['plain']
        for field, value in (('boot', sample['initial']['boot']), ('boot', 'other'),
                             ('mixed', False), ('sha256', sample['second']['sha256'])):
            points = deepcopy(sample)
            points['reopened'][field] = value
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                probe.verify_points(points)

    def test_cannot_send_out_of_bounds_pointer_events(self):
        qmp = mock.Mock()
        for x, y in ((-1, 0), (0, -1), (800, 400), (300, 600)):
            with self.assertRaises(RuntimeError):
                probe.pointer(qmp, [800, 600], x, y)
        qmp.move.assert_not_called()
        probe.pointer(qmp, [800, 600], 799, 599)
        qmp.move.assert_called_once_with(32767, 32767)

    def test_wait_for_a_delayed_focus_change_without_resending_the_chord(self):
        guest = mock.Mock()
        with mock.patch.object(probe, 'read', side_effect=[dict(active='mousepad'), dict(active='thunar')]), \
                mock.patch.object(probe.time, 'sleep'), \
                mock.patch.object(probe.time, 'monotonic', side_effect=[100, 100.5, 102]):
            result = probe.switch_focus(guest, 'thunar')
        self.assertEqual(result['focus_samples'], ['mousepad', 'thunar'])
        self.assertEqual(result['host_observation_ms'], 2000)
        guest.qmp.key.assert_called_once_with('alt-tab')

    def test_stuck_focus_is_still_a_failure(self):
        guest = mock.Mock()
        with mock.patch.object(probe, 'read', return_value=dict(active='mousepad')), \
                mock.patch.object(probe.time, 'sleep'), \
                mock.patch.object(probe.time, 'monotonic', side_effect=[100, 100.5, 104]):
            with self.assertRaisesRegex(RuntimeError, 'expected thunar'):
                probe.switch_focus(guest, 'thunar')
        guest.qmp.key.assert_called_once_with('alt-tab')

    @unittest.skipUnless(shutil.which('pwsh'), 'Requires PowerShell')
    def test_live_launcher_and_test_share_the_same_virtual_devices(self):
        script = ROOT / 'tests/Test-NekoLive.ps1'
        result = subprocess.run(['pwsh', '-NoProfile', '-File', str(script)], check=True,
                                capture_output=True, timeout=30, text=True)
        self.assertIn('NEKO_LIVE_SETTINGS_PASSED', result.stdout)
