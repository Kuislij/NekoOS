"""Replay the source-only component inventory. Binaries do not ship in this tree."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import check_windows_components as inspect
import arch_vm as vm

META = json.loads((ROOT / 'docs/validation/components-inventory-2026-12-29.json').read_bytes())


class ComponentEvidence(unittest.TestCase):
    def test_build_inputs_and_results(self):
        inspect.check_inventory(META)
        for name, sha in META['fixture']['sources'].items():
            self.assertEqual(vm.sha256_file(ROOT / inspect.SRC / 'fixtures' / name), sha)
        hashes = META['fixture']['outputs']
        self.assertEqual(len(set(hashes[f'{a}/v{v}/NoteMath.dll'] for a in ('x86', 'x64') for v in (1, 2))), 4)

    def test_no_hidden_installation_or_ambiguous_platform(self):
        for path, replacement in (
            (('executed',), True), (('install_allowed',), True), (('provider',), 'unknown'),
            (('network',), True), (('download_bytes',), 0), (('images', 0, 'architecture'), 'anycpu'),
            (('images', 0, 'imports'), []), (('images', 1, 'requirements'), [])):
            data = deepcopy(META)
            item = data['inspections']['x86']
            for key in path[:-1]:
                item = item[key]
            item[path[-1]] = replacement
            with self.subTest(path=path), self.assertRaises(RuntimeError):
                inspect.check_inventory(data)

    def test_clr_and_same_name_are_not_proof(self):
        for branch, other in [('clr-only', 'managed'), ('mixed', 'mismatch')]:
            data = deepcopy(META)
            data['inspections'][branch] = data['inspections'][other]
            with self.subTest(branch=branch), self.assertRaises(RuntimeError):
                inspect.check_inventory(data)


if __name__ == '__main__':
    unittest.main()
