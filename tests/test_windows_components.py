"""Replay the static inventory and observations from both offline boots."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import check_windows_components as inspect
import arch_windows_components as suite
import arch_vm as vm

META = json.loads((ROOT / 'docs/validation/components-inventory-2026-12-29.json').read_bytes())


class ComponentEvidence(unittest.TestCase):
    def test_guest_requires_library_results_controls_and_offline_reopen(self):
        import windows_components_report as report
        data = json.loads((ROOT / 'docs/validation/components-guest-2026-12-29.json').read_bytes())
        suite.verify(data)
        self.assertEqual(report.summary(data), dict(suite='neko-components-1', boots=2,
                         events=dict(denied=7, change=12, run=23, phase=4)))
        with self.assertRaises(RuntimeError):
            report.summary(data, check_sources=True)
        sha = '9' * 64
        edited = deepcopy(data)
        edited['inputs']['tools/arch_windows_components.py'] = sha
        with self.assertRaises(RuntimeError):
            suite.verify(edited)
        with self.assertRaises(RuntimeError):
            suite.verify(dict(data, result='running'), current=True)
        complete = dict(data, inputs=suite.sources(ROOT))
        suite.verify(dict(complete, result='running'), current=True)
        complete['inputs'].pop(suite.PLANNER[1])
        with self.assertRaises(RuntimeError):
            suite.verify(complete)
        for key, wrong in [('boot', data['events'][1]['boot']), ('uid', 0), ('runtime', 'unknown')]:
            changed = deepcopy(data)
            changed['events'][-1][key] = wrong
            with self.subTest(field=key), self.assertRaises(RuntimeError):
                suite.verify(changed)
        for key, wrong in [('transfer', 1), ('source', 'offline-qa-media')]:
            changed = deepcopy(data)
            next(r for r in changed['events'] if r.get('slot') == 'c')[key] = wrong
            with self.subTest(field=key), self.assertRaises(RuntimeError):
                suite.verify(changed)
        for case, field, wrong in [('missing', 'win32', 0), ('cross', 'launcher', None),
                                   ('update', 'dll', None), ('manual2', 'lines', []),
                                   ('rollback', 'lines', ['READY']), ('after-damage', 'exe', sha),
                                   ('from-cache', 'profile', 'other')]:
            changed = deepcopy(data)
            next(r for r in changed['events'] if r.get('case') == case)[field] = wrong
            with self.subTest(case=case), self.assertRaises(RuntimeError):
                suite.verify(changed)
        for key, wrong in [('result', 'failed'), ('media', [True, True]), ('network', 'online'),
                           ('events', data['events'][1:]), ('events', list(reversed(data['events'])))]:
            with self.subTest(field=key), self.assertRaises(RuntimeError):
                suite.verify({**data, key: wrong})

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
