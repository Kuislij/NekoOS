"""Verify the boot graph in an unprivileged empty root, including the previous cycle."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
UNITS = ROOT / 'personal/airootfs/etc/systemd/system'
REPORT = ROOT / 'docs/validation/personal-order-2026-12-29.json'


class PersonalOrder(unittest.TestCase):
    @unittest.skipUnless(shutil.which('systemd-analyze'), 'systemd-analyze not installed')
    def test_graphical_target_uses_the_watcher_without_any_dropped_job(self):
        def verify():
            command = ['systemd-analyze', '--root', root, '--man=no', '--generators=no',
                       'verify', 'graphical.target']
            return subprocess.run(command, env={**os.environ, 'LC_ALL': 'C', 'SYSTEMD_COLORS': '0'},
                                  text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=15)

        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            units = root / 'etc/systemd/system'
            units.mkdir(parents=True)
            seat = units / 'neko-seat.service'
            path = units / 'neko-account.path'
            for item in (path, seat, units / 'neko-account.service'):
                shutil.copyfile(UNITS / item.name, item)
            # No program is executed. Provide the paths checked by verify.
            for exe in (root / 'usr/local/lib/nekoos/neko-seat', root / 'usr/bin/flock'):
                exe.parent.mkdir(parents=True, exist_ok=True)
                exe.touch(mode=0o755)
            for target in ('sysinit', 'paths', 'local-fs', 'slices', 'shutdown'):
                (units / f'{target}.target').write_text('[Unit]\nDefaultDependencies=no\n')
            (units / 'basic.target').write_text('[Unit]\nWants=paths.target\nAfter=paths.target\n')
            (units / 'graphical.target').write_text('[Unit]\nWants=basic.target neko-seat.service neko-account.path\n')
            good = verify()
            self.assertEqual(good.returncode, 0, good.stdout)
            self.assertNotIn('ordering cycle', good.stdout.lower())
            # Reintroduce the old edge. Depending on systemd, verify may
            # succeed after dropping either the watcher or the login service.
            seat.write_text(seat.read_text().replace('Requires=neko-account.path\n', '')
                           .replace(' neko-account.path\n', '\n'))
            path.write_text(path.read_text().replace('[Unit]\n',
                            '[Unit]\nRequires=neko-seat.service\nAfter=neko-seat.service\n'))
            failed = verify()
            self.assertIn('ordering cycle', failed.stdout.lower(), failed.stdout)

    def test_the_disposable_guest_reproduced_both_outcomes(self):
        evidence = json.loads(REPORT.read_text())
        self.assertEqual(evidence['result'], 'passed')
        failed = evidence['failure']
        self.assertEqual([row['skipped'] for row in failed['boot_jobs']],
                         ['paths.target/start'] * 5 + ['neko-seat.service/start'])
        self.assertTrue(evidence['private_mount_namespace'])
        self.assertEqual(evidence['analyze_exit'], 0)
        self.assertEqual(evidence['guard_error'], 'BOOT_ORDER')
        self.assertEqual(evidence['steps'], ['accepted', 'refused cycle', 'accepted'])
        self.assertNotEqual(failed['failed_template'], evidence['fixed_template'])
        for unit, before in failed['before'].items():
            file = UNITS / unit
            after = evidence['inputs_sha256'][file.relative_to(ROOT).as_posix()]
            self.assertNotEqual(before, after)
            self.assertEqual(hashlib.sha256(file.read_bytes()).hexdigest(), after)


if __name__ == '__main__':
    unittest.main()
