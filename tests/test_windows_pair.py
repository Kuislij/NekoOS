"""Verify the Windows observations without running a program or writing a registry key."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import windows_pair as pair


class PairChecks(unittest.TestCase):
    def setUp(self):
        self.ref = json.loads((ROOT / 'docs/validation/pair-windows-2026-12-29.json').read_bytes())

    def test_windows_record_and_sources(self):
        self.assertEqual(self.ref['environment'], 'windows-host')
        self.assertEqual(self.ref['suite'], pair.SUITE)
        self.assertEqual(self.ref['filesystem'], 'NTFS')
        self.assertEqual(self.ref['fixture']['binaries'], {'x64': pair.APPROVED})
        sources = ROOT / 'compat/windows/probes'
        self.assertEqual(self.ref['fixture']['sources'],
                         {name: pair.sha((sources / name).read_bytes()) for name in pair.SOURCES})
        self.assertEqual(pair.compare(self.ref['steps'], self.ref['documents']), 26)

    def test_reject_early_handoff_leaked_signal_and_stale_settings(self):
        source = self.ref['steps']
        for field in ('pending', 'child', 'finished', 'missing', 'before', 'readonly', 'document', 'ack',
                      'scale', 'existing', 'released'):
            with self.subTest(field=field):
                rows = deepcopy(source)
                next(ev for row in rows for ev in row['events'] if ev[0] == field)[1] += 1
                with self.assertRaises(ValueError):
                    pair.compare(rows, self.ref['documents'])
        for rows in (source[:-1], source[:3] + source[4:5] + source[3:4] + source[5:]):
            with self.assertRaises(ValueError):
                pair.compare(rows, self.ref['documents'])

    def test_scope_and_handoff_are_limited_to_the_synthetic_documents(self):
        self.assertEqual(pair.wire('A', 'a1' * 8), 'a1' * 8 + '-A')
        for role, name in (('A', 'b' * 15), ('S', '0' * 15 + '/'), ('A', '0' * 16 + '\n'), ('--', 'a1' * 8)):
            with self.assertRaises(ValueError):
                pair.wire(role, name)
        for i, title in enumerate(pair.TITLES):
            self.assertEqual(pair.packet(i).decode('utf-16-le'), 'Docs\\' + title + '\0')
        for index in (-1, 2, False, 'file.txt'):
            with self.assertRaises(ValueError):
                pair.packet(index)
