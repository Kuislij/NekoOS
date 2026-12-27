"""Replay VirtualBox mode hints without touching a real X server."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'live/airootfs/usr/local/lib/nekoos/vbox-display.sh'
HINT = """Virtual-1 connected primary 1280x800+0+0 (normal)
   1920x923 60.00 +
Virtual-2 disconnected
  1280x800 (0x4f) 81.510MHz -HSync +VSync
"""


@unittest.skipUnless(sys.platform == 'linux', 'Live shell helper runs on Linux')
class VBoxDisplayTests(unittest.TestCase):
    def replay(self, query, *, vm='oracle', session='x11', events='', second=None, fail=False):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, body in {
                'systemd-detect-virt': 'echo "$VM"',
                'udevadm': 'printf "%s" "$EVENTS"',
                'xrandr': ('echo "$*" >>calls; if [ "$1" = --query ]; then cat modes; '
                           'if [ -f second ]; then mv second modes; fi; else exit "$FAIL"; fi'),
                'vbox-windows': 'echo "fit $*" >>calls',
            }.items():
                tool = root / name
                tool.write_text('#!/bin/sh\n' + body + '\n')
                tool.chmod(0o755)
            (root / 'modes').write_text(query)
            if second:
                (root / 'second').write_text(second)
            test_script = root / SCRIPT.name
            test_script.write_bytes(SCRIPT.read_bytes())
            env = dict(os.environ, PATH=directory + ':/usr/bin:/bin', DISPLAY=':0',
                       VM=vm, XDG_SESSION_TYPE=session, EVENTS=events, FAIL=str(int(fail)))
            subprocess.run(['bash', test_script], env=env, cwd=root, check=True, timeout=5)
            calls = root / 'calls'
            return calls.read_text().splitlines() if calls.exists() else []

    def test_selects_preferred_even_when_old_mode_disappeared(self):
        for header in ('primary ', ''):
            self.assertEqual(self.replay(HINT.replace('primary ', header)),
                             ['--query', '--output Virtual-1 --preferred'])

    def test_no_override_for_multiple_disabled_or_already_fitted_outputs(self):
        for query in (
            HINT.replace('1280x800+0+0', '1920x923+0+0'),
            HINT.replace('1280x800+0+0', ''),
            HINT.replace('Virtual-1', 'eDP-1'),
            HINT.replace('disconnected', 'connected 1920x1080+1280+0'),
            HINT.replace('60.00 +', '60.00'),
        ):
            with self.subTest(query=query):
                self.assertEqual(self.replay(query), ['--query'])

    def test_ignores_other_hypervisors_hardware_and_wayland(self):
        for vm in ('none', 'kvm', 'qemu', 'vmware'):
            self.assertEqual(self.replay(HINT, vm=vm), [])
        self.assertEqual(self.replay(HINT, session='wayland'), [])

    def test_monitor_responds_once_to_a_hotplug_burst(self):
        query = HINT.replace('1280x800+0+0', '1920x923+0+0')
        self.assertEqual(self.replay(query, events='ACTION=change\n'), ['--query'])
        self.assertEqual(self.replay(query, events='HOTPLUG=1\n' * 3), ['--query', '--query'])

    def test_move_only_after_a_successful_shrink(self):
        smaller = HINT.replace('1920x923', '1024x768')
        change = ['--query', '--output Virtual-1 --preferred']
        self.assertEqual(self.replay(smaller), change + ['fit 1280 800 1024 768'])
        self.assertEqual(self.replay(smaller, fail=True), change)
        wider = HINT.replace('1920x923', '1440x768')
        self.assertEqual(self.replay(wider), change + ['fit 1280 800 1440 768'])

    def test_already_applied_shrink_still_repositions_windows(self):
        large = HINT.replace('1280x800+0+0', '1920x923+0+0')
        small = HINT.replace('1920x923', '1280x800')
        self.assertEqual(self.replay(large, second=small, events='HOTPLUG=1\n' * 2),
                         ['--query', '--query', 'fit 1920 923 1280 800'])
        self.assertEqual(self.replay(small, second=large, events='HOTPLUG=1\n'),
                         ['--query', '--query'])
