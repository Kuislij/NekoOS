"""Exercise the desktop evidence checker against genuine QA traces and altered copies."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_windows_integration as integration
import arch_windows_packages as packages

REPORTS = ROOT / 'docs/validation'
TRACE = json.loads((REPORTS / 'windows-integration-2026-12-29.json').read_bytes())


class DesktopEvidence(unittest.TestCase):
    def test_installer_and_desktop_use_the_same_reference_editors(self):
        other = json.loads((REPORTS / 'windows-frame-packages-2026-12-29.json').read_bytes())
        integration.verify(TRACE)
        packages.verify(other)
        for data in (TRACE, other):
            self.assertEqual(data['result'], 'passed')
            for key in ('reference_sha256', 'packages_sha256', 'binaries'):
                self.assertEqual(data[key], TRACE[key])
        self.assertEqual(TRACE['runner']['installers']['editors'], other['runner']['installers']['editors'])
        self.assertEqual(set(TRACE['runner']['integration']),
                         {'arch_integration_guest.py', 'arch_windows_integration.py'})

    def test_every_check_and_preview_is_required(self):
        for i, stage in enumerate(TRACE['events']):
            for label in stage['previews']:
                data = deepcopy(TRACE)
                data['events'][i]['previews'].remove(label)
                with self.subTest(preview=label), self.assertRaises(RuntimeError):
                    integration.verify(data)
            for check in stage.get('checks', {}):
                for value in (False, 1, None):
                    data = deepcopy(TRACE)
                    data['events'][i]['checks'][check] = value
                    with self.subTest(check=check, value=value), self.assertRaises(RuntimeError):
                        integration.verify(data)

    def test_restore_cannot_be_simulated_by_unchanged_defaults(self):
        for i, field, value in ((0, 'writes', True), (0, 'refused', False), (1, 'uid', 0),
                                (1, 'previous', TRACE['events'][1]['selected']),
                                (1, 'selected', TRACE['events'][1]['previous']),
                                (1, 'sources', {}), (1, 'versions', ['1.0', '1.1']),
                                (1, 'requests', []), (2, 'associations', ['exe', 'msi']),
                                (2, 'restored', TRACE['events'][1]['selected']),
                                (2, 'versions', ['1.1', '1.0', None, '1.0']), (2, 'document', '')):
            data = deepcopy(TRACE)
            data['events'][i][field] = value
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                integration.verify(data)

    def test_reject_remote_execution_and_unrelated_binaries(self):
        for field in ('execution', 'remote', 'windows_guest', 'boots', 'qa_packages', 'reference'):
            data = deepcopy(TRACE)
            if field == 'reference':
                data['binaries']['x64']['NekoPad.exe'] = 'f' * 64
            else:
                data[field] = None
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                integration.verify(data)


if __name__ == '__main__':
    unittest.main()
