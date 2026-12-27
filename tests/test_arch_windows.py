"""The offline Win32 comparison must retain non-matches and reject partial evidence."""
import copy
import hashlib
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_windows_kit as kit
import arch_windows_test as runner

REFERENCE = ROOT / 'docs/validation/windows-reference-2026-12-28.json'


def records(ref):
    events = []
    for arch in kit.ARCHES:
        sample = ref['samples'][arch]
        events.append(dict(arch=arch, runtime='fixture', archive_extracted=True, executable_bit=False))
        for name in runner.CASES:
            events.append(dict(arch=arch, case=name, observed=sample['cases'][name].copy()))
        for _ in range(4 if arch == 'x64' else 3):
            events.append({key: value for key, value in sample.items() if key.endswith('_sha256')} | dict(arch=arch))
    events.extend(dict(arch='x64', window=b) for b in ('NekoPad.exe', 'Game.exe'))
    return events


def pe(arch):
    data = bytearray(512)
    data[:2] = b'MZ'
    struct.pack_into('<I', data, 60, 128)
    machine, magic = kit.ARCHES[arch]
    struct.pack_into('<4sHH', data, 128, b'PE\0\0', machine, 3)
    struct.pack_into('<HHH', data, 148, 224, 2, magic)
    struct.pack_into('<H', data, 220, 3)
    return data


class WindowsTests(unittest.TestCase):
    def setUp(self):
        self.ref = json.loads(REFERENCE.read_bytes())
        self.events = records(self.ref)

    def test_native_reference_uses_checked_in_sources(self):
        self.assertEqual(self.ref['environment'], 'windows-host')
        self.assertEqual(self.ref['suite'], kit.SUITE)
        self.assertEqual(self.ref['result'], 'passed')
        for src in kit.SOURCES:
            data = (ROOT / 'compat/windows/probes' / src).read_bytes()
            self.assertEqual(self.ref['fixture']['sources'][src], hashlib.sha256(data).hexdigest())
        self.assertEqual(self.ref['samples']['x86'], self.ref['samples']['x64'])
        self.assertEqual(self.ref['payload_sha256'], kit.digest(bytes(range(256)) * 4))
        for arch in kit.ARCHES:
            self.assertEqual(set(self.ref['fixture']['binaries'][arch]), set(kit.PROGRAMS))
            self.assertEqual(self.ref['samples'][arch]['cases']['wide']['exit'], 4660)
        self.assertEqual(runner.evaluate(self.events, self.ref), (32, []))

    def test_wide_exit_and_binary_mismatch_are_distinct(self):
        for item in self.events:
            if item.get('case') == 'wide':
                item['observed']['exit'] = 52
            if item.get('case') == 'binary' and item['arch'] == 'x86':
                item['observed']['stdout'] = kit.digest(b'')
        count, diffs = runner.evaluate(self.events, self.ref)
        self.assertEqual(count, 29)
        self.assertEqual([x['reason'] for x in diffs], ['unexplained', 'low-byte', 'low-byte'])

    def test_missing_cases_repetition_window_and_document(self):
        for bad in (self.events[:-1], self.events[1:], self.events[:3] + self.events[2:],
                    self.events[:2] + self.events[3:]):
            with self.assertRaises(RuntimeError):
                runner.evaluate(bad, self.ref)
        changed = copy.deepcopy(self.events)
        next(e for e in changed if 'document_sha256' in e)['document_sha256'] = '0' * 64
        with self.assertRaises(RuntimeError):
            runner.evaluate(changed, self.ref)

    def test_pe_rejects_mismatched_target_truncation_and_dll(self):
        for arch in kit.ARCHES:
            original = pe(arch)
            kit.check_pe(original, arch, 'Probe.exe')
            with self.assertRaises(RuntimeError):
                kit.check_pe(original, arch, 'NekoPad.exe')
            with self.assertRaises(RuntimeError):
                kit.check_pe(original, 'x64' if arch == 'x86' else 'x86', 'Probe.exe')
            for n in (0, 63, 180, 408):
                with self.assertRaises(RuntimeError):
                    kit.check_pe(original[:n], arch, 'Probe.exe')
            for offset, value in ((60, 0xffff), (134, 97), (150, 0x2002), (152, 0)):
                data = original.copy()
                struct.pack_into('<H', data, offset, value)
                with self.assertRaises(RuntimeError):
                    kit.check_pe(data, arch, 'Probe.exe')

    def test_corrupt_packages_do_not_trigger_fallback_or_install(self):
        with tempfile.TemporaryDirectory() as name, patch.object(kit.subprocess, 'run') as command:
            folder = Path(name)
            pkg, size, sha = kit.PACKAGES['ntsync-autoload-1-1']
            (folder / pkg).write_bytes(b'x' * size)
            with self.assertRaises(RuntimeError):
                kit.download(folder, pkg, size, sha)
            with self.assertRaises(RuntimeError):
                kit.download(folder, '../other', size, sha)
            with self.assertRaises(RuntimeError):
                kit.signatures(folder / pkg)
            command.assert_not_called()


if __name__ == '__main__':
    unittest.main()
