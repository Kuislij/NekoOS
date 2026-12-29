"""The graphical desktop gets output only. Tests and serial sessions stay silent."""
from contextlib import redirect_stderr
from io import StringIO
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_iso
import arch_vm as vm


class Sound(unittest.TestCase):
    def test_headless_commands_never_use_host_sound(self):
        image = Path('/fixture/disc')
        with patch.object(subprocess, 'run') as check:
            for cmd in (vm.qemu_command(image, 'grub', headless=True),
                        arch_iso.qemu_command(image, headless=True),
                        arch_iso.qemu_command(image, test=True)):
                self.assertNotIn('-audiodev', cmd)
            check.assert_not_called()

    def test_pulse_socket_applies_to_both_graphical_engines(self):
        image = Path('/fixture/disc')
        with tempfile.TemporaryDirectory() as name, socket.socket(socket.AF_UNIX) as sock:
            path = str(Path(name) / 'pulse,test')
            sock.bind(path)
            response = subprocess.CompletedProcess([], 0)
            with patch.dict(os.environ, {'PULSE_SERVER': 'unix:' + path}, clear=True), \
                    patch.object(subprocess, 'run', return_value=response) as probe:
                for cmd in (vm.qemu_command(image, 'grub'), arch_iso.qemu_command(image)):
                    backend = cmd[cmd.index('-audiodev') + 1]
                    check = probe.call_args.args[0]
                    self.assertIn(backend, check)
                    self.assertIn('-S', check)
                    self.assertNotIn('-device', check)
                    self.assertNotIn('-drive', check)
                    self.assertEqual(probe.call_args.kwargs['input'], b'quit\n')
                    self.assertEqual(backend, 'pa,server=unix:' + path.replace(',', ',,') + ',id=neko-audio0')
                    self.assertIn('hda-output,audiodev=neko-audio0,bus=neko-hda0.0', cmd)
                    self.assertFalse(any('duplex' in item or 'micro' in item for item in cmd))

    def test_no_remote_or_unusable_output_is_selected(self):
        for pulse in ('tcp:example.invalid', 'unix:relative', 'unix:/no/such/neko-pulse-server'):
            with self.subTest(pulse=pulse), patch.dict(os.environ, {'PULSE_SERVER': pulse}, clear=True), \
                    redirect_stderr(StringIO()) as log, patch.object(subprocess, 'run') as command:
                self.assertEqual(vm.desktop_audio(False), vm.audio_device('none'))
                self.assertIn('без воспроизведения', log.getvalue())
                command.assert_not_called()

    def test_absent_qemu_backend_still_produces_a_bootable_command(self):
        with patch.dict(os.environ, {'PULSE_SERVER': 'unix:/example'}, clear=True), \
                patch.object(Path, 'is_socket', return_value=True), redirect_stderr(StringIO()):
            with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 1)):
                self.assertEqual(vm.desktop_audio(False), vm.audio_device('none'))
            with patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired([], 5)):
                self.assertEqual(vm.desktop_audio(False), vm.audio_device('none'))

    def test_server_list_and_overridden_pipewire_remote_do_not_select_another_endpoint(self):
        controls = ({'PULSE_SERVER': 'unix:/tmp/sock tcp:example.invalid'},
                    {'XDG_RUNTIME_DIR': '/run/user/1000', 'PIPEWIRE_REMOTE': 'foreign'})
        for env in controls:
            with self.subTest(env=env), patch.dict(os.environ, env, clear=True), redirect_stderr(StringIO()), \
                    patch.object(Path, 'is_socket', autospec=True, side_effect=lambda p: 'pulse' not in str(p).lower()), \
                    patch.object(subprocess, 'run') as check:
                self.assertEqual(vm.desktop_audio(False), vm.audio_device('none'))
                check.assert_not_called()

    def test_bad_pulse_does_not_hide_a_working_local_pipewire_socket(self):
        with patch.dict(os.environ, {'XDG_RUNTIME_DIR': '/run/user/1000'}, clear=True), \
                patch.object(Path, 'is_socket', return_value=True), \
                patch.object(subprocess, 'run', side_effect=(subprocess.CompletedProcess([], 1),
                                                             subprocess.CompletedProcess([], 0))):
            self.assertEqual(vm.desktop_audio(False), vm.audio_device('pipewire'))

    def test_distinct_hda_addresses_for_output_comparisons(self):
        cards = [vm.audio_device('none', slot) for slot in (0, 1)]
        for idx in (1, 3, 5):
            self.assertNotEqual(cards[0][idx], cards[1][idx])
        with self.assertRaises(ValueError):
            vm.audio_device('none', 2)
