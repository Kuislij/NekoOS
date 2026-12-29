"""Replay the source-only component inventory. Binaries do not ship in this tree."""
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
        catalog = json.loads((ROOT / inspect.CATALOG).read_bytes())
        sha = '9' * 64
        # Construct only a unit-test input for the validator. It is never a VM report.
        data = dict(schema=1, suite=catalog['fixture']['suite'], result='passed',
                    catalog=vm.sha256_file(ROOT / inspect.CATALOG), network='none',
                    boots=['bios', 'uefi'], media=[True, False], packages_sha256=sha, system_sha256=sha,
                    inputs=suite.sources(ROOT), worker=sha, runner={'outputs': {
                        'neko': {'sha256': sha}, 'neko-win32.exe': {'sha256': sha}}},
                    qa_packages={n: h for n, _, h in suite.kit.PACKAGES.values()})
        rows = suite.expected(catalog)
        last = next(i for i, row in enumerate(rows) if row.get('case') == 'reopen')

        def finish(phase):
            return dict(kind='phase', name=phase, uid=1000, runtime='wine 11.18-1',
                        boot='00000000-0000-0000-0000-00000000000' + ('1' if phase == 'reopen' else '0'))

        data['events'] = [rows[0], finish('space'), *rows[1:4], finish('bad-media'), *rows[4:last],
                          finish('install'), *rows[last:], finish('reopen')]
        suite.verify(data)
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
