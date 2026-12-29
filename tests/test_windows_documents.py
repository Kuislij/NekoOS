import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import windows_documents as documents
import arch_windows_documents as guest


class Reference(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads((ROOT / 'docs/validation/editors-windows-2026-12-29.json').read_bytes())

    def test_checked_sources_and_unchanged_two_builds(self):
        documents.verify(self.data)
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            (path / 'manifest.json').write_text(json.dumps(self.data['fixture']))
            documents.fixture(ROOT, path)
            binary = path / 'x86/kit/Direct.exe'
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b'wrong')
            with self.assertRaises(ValueError):
                documents.editor(path, 'x86', 'Direct.exe')

    def test_reject_different_parent_child_reopen_and_same_bytes_with_wrong_operation(self):
        for key in ('parent_neighbor', 'child_neighbor', 'replaced', 'reopened', 'error'):
            data = copy.deepcopy(self.data)
            data['cases'][0]['status'][key] ^= 1
            with self.subTest(key=key), self.assertRaises(ValueError):
                documents.verify(data)
        data = copy.deepcopy(self.data)
        data['cases'][1]['name'] = data['cases'][0]['name']
        with self.assertRaises(ValueError):
            documents.verify(data)

    def test_only_numeric_fixture_status_can_reach_the_report(self):
        valid = b'DOC1 0 0 0 1 1 1 1 1 1 0\n'
        self.assertEqual(documents.parse(valid), documents.success('Swap.exe'))
        for malformed in (valid + valid, valid[:-1], valid.replace(b'1 1', b'2 1'),
                          valid.replace(b'0\n', b'4294967296\n'), valid + b'private path'):
            with self.assertRaises(ValueError):
                documents.parse(malformed)


class Desktop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads((ROOT / 'docs/validation/editors-guest-2026-12-29.json').read_bytes())

    def test_six_actions_on_the_same_documents_across_three_boots(self):
        guest.verify(self.data)

    def test_denials_replacement_conflict_and_return_are_required(self):
        for case, field, value in (
                ('direct', 'route', 'handler'),
                ('read', 'status.error', 0),
                ('direct', 'status.child_neighbor', 1),
                ('project', 'status.parent_neighbor', 0),
                ('conflict', 'first', 'denied'),
                ('conflict', 'status.replaced', 0),
                ('conflict', 'result', 'saved'),
                ('copy', 'first', 'saved'),
                ('return', 'document', documents.sha(documents.CONTENT)),
                ('return', 'route', 'thunar')):
            data = copy.deepcopy(self.data)
            row = next(e for e in data['events'] if e['case'] == case)
            if field.startswith('status.'):
                row = row['status']
            row[field.split('.')[-1]] = value
            with self.subTest(case=case, field=field), self.assertRaises(RuntimeError):
                guest.verify(data)

    def test_missing_full_volume_check_and_reused_boot_are_rejected(self):
        data = copy.deepcopy(self.data)
        data['checks'][0].remove('enospc')
        with self.assertRaises(RuntimeError):
            guest.verify(data)
        for field in ('boot', 'runtime'):
            data = copy.deepcopy(self.data)
            data['phases'][2][field] = data['phases'][1][field]
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                guest.verify(data)


if __name__ == '__main__':
    unittest.main()
