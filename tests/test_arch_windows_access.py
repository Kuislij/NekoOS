"""Replay both desktop boots and require the controls for each permitted and denied action."""
from copy import deepcopy
from pathlib import Path
import json
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_windows_access as access

REPORT = ROOT / 'docs/validation/windows-access-test-2026-12-28.json'
DATA = json.loads(REPORT.read_bytes())
DIGEST = DATA['runner']['permissions']['exe_sha256']


class WindowsAccess(unittest.TestCase):
    def test_exact_expected_and_observed_rights(self):
        access.verify(DATA['events'], DIGEST)
        self.assertEqual(DATA['expected'], dict(granted=access.actors(True), revoked=access.actors(False)))
        self.assertEqual(DATA['boots'], ['bios', 'uefi'])
        self.assertIn('no graphical isolation', DATA['scope'])

    def test_missing_revocation_or_another_exe_is_fatal(self):
        for events, sha in ((DATA['events'][:1], DIGEST), (DATA['events'], '0' * 64)):
            with self.assertRaises(RuntimeError):
                access.verify(events, sha)
        for key in ('increases_denied', 'unchanged', 'outside_controls', 'graphical_allowed'):
            bad = deepcopy(DATA['events'])
            bad[0][key] = not bad[0][key]
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                access.verify(bad, DIGEST)

    def test_malformed_evidence_and_unexpected_details_are_rejected(self):
        for path, key, value in (
                ([], 'uid', 1000.0), ([], 'personal_path', 'unexpected'), ([], 'rows', None),
                (['rows', 0], 'extra', True), (['rows', 0], 'actors', []),
                (['rows', 0, 'actors', 0], 'read', 1), (['rows', 0, 'actors', 1], 'write', 0)):
            bad = deepcopy(DATA['events'])
            node = bad[0]
            for name in path:
                node = node[name]
            node[key] = value
            with self.subTest(path=path, key=key), self.assertRaises(RuntimeError):
                access.verify(bad, DIGEST)

    def test_any_unexpected_access_is_fatal(self):
        for index, event in enumerate(DATA['events']):
            for n, row in enumerate(event['rows']):
                for key in access.CHECKS:
                    bad = deepcopy(DATA['events'])
                    bad[index]['rows'][n][key] = False
                    with self.subTest(stage=index, row=n, key=key), self.assertRaises(RuntimeError):
                        access.verify(bad, DIGEST)
                for role, actor in enumerate(row['actors']):
                    for key in actor:
                        if key == 'actor':
                            continue
                        bad = deepcopy(DATA['events'])
                        bad[index]['rows'][n]['actors'][role][key] = not actor[key]
                        with self.subTest(stage=index, row=n, role=role, key=key), self.assertRaises(RuntimeError):
                            access.verify(bad, DIGEST)


if __name__ == '__main__':
    unittest.main()
