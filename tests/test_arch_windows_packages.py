"""Verify the end-to-end installation trace, including negative decisions."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_windows_kit as kit
import arch_windows_packages as suite

REPORT = ROOT / 'docs/validation/windows-packages-2026-12-29.json'
DATA = json.loads(REPORT.read_bytes())


class InstallerEvidence(unittest.TestCase):
    def test_real_installations_include_a_second_offline_boot(self):
        suite.verify(DATA)
        self.assertEqual(DATA['result'], 'passed')
        self.assertEqual(set(DATA['runner']['installers']['inputs']), set(suite.INPUTS))
        self.assertEqual(set(DATA['runner']['installers']['sources']), set(suite.PROBES))

    def test_no_missing_or_duplicate_failure_scenario(self):
        for stage, event in enumerate(DATA['events']):
            for index, name in enumerate(event['checks']):
                record = deepcopy(DATA)
                record['events'][stage]['checks'].pop(index)
                with self.subTest(stage=stage, check=name), self.assertRaises(RuntimeError):
                    suite.verify(record)

    def test_network_and_reference_checks_are_required(self):
        for change in ('remote', 'online', 'new-request', 'wrong-dll', 'unrelated-editor', 'incomplete', 'network'):
            record = deepcopy(DATA)
            if change == 'remote':
                record['remote'] = True
            elif change == 'online':
                record['execution'] = 'Wine with network'
            elif change == 'new-request':
                record['events'][0]['requests'].append(['NekoSupport.dll', 'ok'])
            elif change == 'wrong-dll':
                record['runner']['installers']['media']['NekoSupport.dll']['size'] += 1
            elif change == 'unrelated-editor':
                record['binaries']['x64']['NekoPad.exe'] = 'f' * 64
            elif change == 'incomplete':
                record['boots'].pop()
            else:
                record['events'][0]['requests'][0][1] = 'ok'
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                suite.verify(record)

    def test_no_lost_document_or_false_zero_bytes(self):
        for field, value in (('document', ''), ('current', '1.0'), ('remaining_bytes', False),
                             ('program_bytes', 1), ('cache_bytes', 0), ('remaining_bytes', 5000),
                             ('pending', 'restart'), ('uid', 0)):
            record = deepcopy(DATA)
            record['events'][1][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(RuntimeError):
                suite.verify(record)

    def test_installation_suite_cannot_mix_disks_or_media(self):
        for option in ({'runner': False}, {'profiles': True}, {'desktop': True}, {'rebuild': True},
                       {'access': True}, {'history': 'archive'}, {'window_access': True}, {'archive': 'zip'}):
            options = dict(runner=True, installers=True)
            options.update(option)
            with self.subTest(option=option), self.assertRaisesRegex(RuntimeError, 'Installation tests'):
                kit.medium(None, None, **options)


if __name__ == '__main__':
    unittest.main()
