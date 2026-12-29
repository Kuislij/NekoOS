import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import windows_documents as documents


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


if __name__ == '__main__':
    unittest.main()
