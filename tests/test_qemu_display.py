"""Replay Xfwm display events. No interactive X server or virtual guest is needed."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'arch/airootfs/usr/local/lib/nekoos/fit-qemu.sh'


@unittest.skipUnless(sys.platform == 'linux', 'The X11 helper runs on Linux')
class GeometryTests(unittest.TestCase):
    def play(self, *modes, hypervisor='kvm', session='x11', extra='', active='Virtual-1'):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            events = ''.join(f'_NET_DESKTOP_GEOMETRY = {mode}\n' for mode in modes)
            for cmd, script in {
                'systemd-detect-virt': 'echo "$HV"',
                'xprop': 'printf "%s" "$EVENTS"',
                'xrandr': ('read -r geometry < last || exit 1; echo "$ACTIVE connected primary ${geometry}+0+0"; '
                           'echo "$EXTRA"; tail -n +2 last > rest; mv rest last'),
                'fit-windows': 'echo "$*" >> called',
            }.items():
                file = folder / cmd
                file.write_text('#!/bin/sh\n' + script + '\n')
                file.chmod(0o755)
            (folder / 'last').write_text('\n'.join((modes[0].replace(', ', 'x'), modes[-1].replace(', ', 'x'))) + '\n')
            test = folder / SCRIPT.name
            test.write_bytes(SCRIPT.read_bytes())
            env = dict(os.environ, PATH=name + ':/usr/bin:/bin', DISPLAY=':0', XDG_SESSION_TYPE=session,
                       HV=hypervisor, EXTRA=extra, EVENTS=events, ACTIVE=active)
            subprocess.run(['bash', test], cwd=name, check=True, env=env, timeout=5)
            called = folder / 'called'
            return called.read_text().splitlines() if called.exists() else []

    def test_only_on_a_single_qemu_x11_monitor(self):
        for config in ({'hypervisor': 'none'}, {'hypervisor': 'oracle'}, {'session': 'wayland'},
                       {'active': 'eDP-1'}, {'extra': 'Virtual-2 connected 1024x768+1280+0'}):
            with self.subTest(config=config):
                self.assertEqual(self.play('1280, 800', '800, 600', **config), [])

    def test_ignore_growth_repeats_and_bad_values(self):
        for final in ('1280, 800', '1920, 1200', '08, 700', '1; exit, 20', '100000, 700'):
            with self.subTest(final=final):
                self.assertEqual(self.play('1280, 800', final), [])
        self.assertEqual(self.play('800, 600'), [])

    def test_shrink_uses_the_previous_stable_geometry(self):
        for hv in ('qemu', 'kvm'):
            self.assertEqual(self.play('1280, 800', '1024, 768', '800, 600', hypervisor=hv),
                             ['1280 800 800 600'])
            self.assertEqual(self.play('1280, 800', '1440, 768', hypervisor=hv), ['1280 800 1440 768'])
