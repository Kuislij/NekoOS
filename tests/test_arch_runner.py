"""Verify the shell boundary and check the self-contained Rust test suite when available."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_windows_test as runner

SOURCE = ROOT / 'compat/windows/runner'
REFERENCE = ROOT / 'docs/validation/windows-reference-2026-12-28.json'


def example(ref):
    events = []
    for arch in ('x86', 'x64'):
        samples = ref['samples'][arch]
        events.append(dict(arch=arch, profile='run-' + arch, archive_extracted=True, executable_bit=False))
        events.extend(dict(arch=arch, case=k, observed=v.copy(), shell=v['exit'] & 255)
                      for k, v in samples['cases'].items())
        for _ in range(3):
            events.append(dict(arch=arch, document_sha256=samples['document_sha256'],
                               save_sha256=samples['save_sha256']))
    events.append(dict(arch='x64', mapped_path=True, redirected=True, blocked_env=True,
                       unavailable=True, existing_status_preserved=True, invalid_exe={'kind': 'launch-error'},
                       reserved_exit=125, large_exit=0x80000007))
    for label, rc in (('timeout', 124), ('ctrl-c', 130)):
        events.append(dict(arch='x64', lifecycle=label, status={'shell': rc}, child_released=True))
    events.append(dict(arch='x64', terminal_sha256=ref['samples']['x64']['document_sha256'], real_keyboard=True))
    events.append(dict(arch='x64', mime='application/x-ms-dos-executable', direct_denied=True,
                       association_used=True, association_restored=True))
    return events


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.ref = json.loads(REFERENCE.read_bytes())

    def test_require_complete_comparison(self):
        data = example(self.ref)
        runner.verify_runner(data, self.ref)
        for i in range(len(data)):
            with self.assertRaises(RuntimeError):
                runner.verify_runner(data[:i] + data[i+1:], self.ref)

    def test_wrong_exit_and_live_child_are_failures(self):
        for name, key, wrong in [('wide', 'shell', 0), ('wide', 'observed', {'exit': 52}),
                                 ('ctrl-c', 'child_released', False), ('timeout', 'status', {'shell': 0})]:
            events = example(self.ref)
            row = next(e for e in events if e.get('case', e.get('lifecycle')) == name)
            row[key] = wrong
            with self.assertRaises(RuntimeError):
                runner.verify_runner(events, self.ref)


@unittest.skipUnless(sys.platform == 'linux' and shutil.which('rustc'), 'Linux Rust toolchain unavailable')
class NativeRunnerTests(unittest.TestCase):
    def test_rust_contract_and_explicit_missing_runtime(self):
        version = subprocess.check_output(['rustc', '--version'], text=True, timeout=10)
        match = re.match(r'rustc ([0-9]+)\.([0-9]+)', version)
        if not match or tuple(map(int, match.groups())) < (1, 89):
            self.skipTest('rustc 1.89 or newer required')
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            cmd = ['rustc', '--edition=2024', '-D', 'warnings', str(SOURCE / 'main.rs')]
            subprocess.run([*cmd, '--test', '-o', 'checks'], cwd=folder, check=True, timeout=60)
            subprocess.run(['./checks'], check=True, cwd=folder, capture_output=True, timeout=10)
            subprocess.run([*cmd, '-o', 'neko'], cwd=folder, check=True, timeout=60)
            self.assertIn('--path-arg', subprocess.check_output(['./neko', '--help'], cwd=folder, text=True))
            if os.getuid() != 0:
                args = ['./neko', 'run', '--status', 'result', '--runtime', 'unavailable', 'test.exe']
                result = subprocess.run(args, cwd=folder, input=b'', capture_output=True, timeout=8)
                self.assertEqual((result.returncode, result.stdout), (125, b''))
                self.assertEqual(json.loads((folder / 'result').read_bytes()),
                                 dict(schema=1, kind='unavailable', shell=125, win32=None))
                (folder / 'result').write_bytes(b'preserve me')
                repeated = subprocess.run(args, cwd=folder, input=b'', capture_output=True, timeout=8)
                self.assertEqual(repeated.returncode, 125)
                self.assertEqual((folder / 'result').read_bytes(), b'preserve me')
