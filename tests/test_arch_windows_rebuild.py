"""Validate native artifact identity, compiler removal and benchmark controls."""
from copy import deepcopy
from pathlib import Path
import json
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_windows_desktop as desktop
import arch_windows_kit as kit
import arch_windows_rebuild as native
import arch_setup_compare as paired

REPORT = ROOT / 'docs/validation/windows-native-viewer-2026-12-28.json'
DATA = json.loads(REPORT.read_bytes())
SETUP = json.loads((REPORT.parent / 'windows-native-setup-2026-12-29.json').read_bytes())
GAMES = json.loads((REPORT.parent / 'windows-native-games-2026-12-29.json').read_bytes())
REFERENCE = json.loads((REPORT.parent / 'windows-reference-2026-12-28.json').read_bytes())


class NativeBuild(unittest.TestCase):
    def test_paired_runs_use_the_two_reviewed_executables(self):
        bench = json.loads((REPORT.parent / 'windows-setup-comparison-2026-12-29.json').read_bytes())
        self.assertEqual(bench['result'], 'passed')
        self.assertEqual(bench['binaries'], [report['native'][0]['planner'] for report in (DATA, SETUP)])
        self.assertEqual(bench['system_sha256'], SETUP['system_sha256'])
        self.assertEqual(bench['pairs_per_case'], paired.PAIRS)
        self.assertIs(bench['network'], False)
        self.assertEqual(paired.summarize(bench['samples']), bench['medians'])
        for invalid in ([], [[1, 2]], [[True, 20], [3, 5]], [[10, 0], [3, 5]]):
            samples = deepcopy(bench['samples'])
            samples[0]['pairs'][0] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(RuntimeError):
                paired.summarize(samples)

    def test_artifacts_match_signed_package_pins_and_desktop(self):
        added = {'runner/packages.rs', 'runner/setup.rs', 'runner/store.rs'}
        games = {'runner/games.rs', 'runner/game_tree.rs'}
        local = {'runner/local.rs'}
        self.assertTrue(games | local <= set(native.FILES) & set(desktop.SOURCES))
        # These three archived rebuilds predate the optional local file viewer.
        games_sources = set(native.FILES) - local
        setup_sources = games_sources - games
        for report, modules in ((DATA, setup_sources - added), (SETUP, setup_sources), (GAMES, games_sources)):
            native.verify(report['native'])
            desktop.verify(report['events'], REFERENCE, True)
            before = report['runner']['native_source']
            self.assertEqual(before['packages'], {name: sha for name, _, sha in kit.BUILD_PACKAGES.values()})
            self.assertEqual(set(before['inputs']), modules)
            self.assertEqual(report['boots'], ['bios', 'uefi'])
            self.assertEqual(report['result'], 'passed')
        for report, files in ((SETUP, added), (GAMES, added | games)):
            current = report['runner']['native_source']['inputs']
            self.assertTrue(files <= current.keys())
            for name in files:
                self.assertEqual(current[name], report['runner']['with_planner']['sources'][name])
        tested = json.loads((REPORT.parent / 'windows-games-2026-12-29.json').read_bytes())
        for name in games:
            self.assertEqual(current[name], tested['runner']['with_planner']['sources'][name])

    def test_incomplete_pairs_unremoved_compiler_or_floor_rss_is_invalid(self):
        samples = DATA['native']
        for field, value in (('planner_sha256', '0' * 64), ('compiler_removed', False),
                             ('base', samples[1]['base'][1:]), ('fork_kib', 1000000),
                             ('planner', [[1, 0]] * 10)):
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                bad = deepcopy(samples)
                bad[1][field] = value
                native.verify(bad)

    def test_build_rejects_mixed_archive_dates_and_root(self):
        with self.assertRaisesRegex(RuntimeError, 'pinned'):
            kit.signatures(REPORT, older=True, compiler=True)
        for key, value in (('uid', 0), ('offline', False), ('rustc', 'unknown')):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                bad = deepcopy(DATA['native'])
                bad[0][key] = value
                native.verify(bad)


if __name__ == '__main__':
    unittest.main()
