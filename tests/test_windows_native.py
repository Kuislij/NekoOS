"""Verify the original x64 probes and their actual Windows results without running either EXE."""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import windows_native as samples


class NativePrograms(unittest.TestCase):
    def test_windows_ntfs_reference_has_the_current_sources_and_expected_bytes(self):
        data = json.loads((ROOT / 'docs/validation/native-windows-2026-12-29.json').read_bytes())
        self.assertEqual((data['suite'], data['environment'], data['filesystem']),
                         (samples.SUITE, 'windows-host', 'NTFS'))
        meta = data['fixture']
        self.assertEqual(set(meta['binaries']), {'x64'})
        self.assertEqual(set(meta['binaries']['x64']), set(samples.NAMES))
        for name in samples.SOURCES:
            local = (ROOT / 'compat/windows/probes' / name).read_bytes()
            self.assertEqual(samples.sha(local), meta['sources'][name])
        cases = samples.scenarios(data['challenge'])
        self.assertEqual(set(data['cases']), {x[0] for x in cases})
        for case, filename, stream, title, document in cases:
            with self.subTest(case=case):
                row = data['cases'][case]
                self.assertEqual(row['program'], 'Append.exe' if title else 'Upper.exe')
                self.assertEqual((row['filename'], row['title']), (filename, title))
                self.assertEqual(bytes.fromhex(row['input_hex']), stream)
                self.assertEqual(row['initial_hex'], document.hex() if document else None)
                self.assertGreater(row['exit'], 255)
                for key, value in samples.observed(*samples.expected(case, stream, document)).items():
                    self.assertEqual(value, row[key])

    def test_challenge_changes_the_stream_and_the_second_document(self):
        a = samples.scenarios('ac' * 16)
        b = samples.scenarios('13' * 16)
        self.assertNotEqual(a[1][2], b[1][2])
        self.assertNotEqual(a[4][4], b[4][4])
        self.assertGreater(len(a[1][2]), 256)
        for bad in ('abc', 'AB' * 16, '  ' * 16, 'aa' * 17):
            with self.assertRaises(ValueError):
                samples.scenarios(bad)


if __name__ == '__main__':
    unittest.main()
