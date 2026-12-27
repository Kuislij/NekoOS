"""Replay a recorded desktop check and require all positive and negative controls."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_windows_desktop as desktop

RAW = ROOT / 'docs/validation'
REFERENCE = json.loads((RAW / 'windows-reference-2026-12-28.json').read_bytes())
EVIDENCE = json.loads((RAW / 'windows-viewer-2026-12-28.json').read_bytes())


class DesktopChecks(unittest.TestCase):
    def test_rules_match_exact_native_builds_and_versions(self):
        actual = {}
        for rule in (ROOT / 'compat/windows/runner/qa-rules.tsv').read_text(encoding='utf-8').splitlines():
            sha, arch, title, version, mode, runtime = rule.split('\t')
            self.assertNotIn(sha, actual)
            actual[sha] = (arch, title, version, mode, runtime)
        expected = {}
        for arch in ('x86', 'x64'):
            for binary, title, version, mode in (
                ('Game.exe', 'Orbit Tiles', '1.0', 'portable'),
                ('NekoPad.exe', 'NekoPad', '1.0', 'portable'),
                ('NekoPad2.exe', 'NekoPad', '1.1', 'portable'),
                ('Probe.exe', 'Probe', '1.0', 'console'),
                ('Setup.exe', 'NekoOS Setup', '1.0', 'installer'),
            ):
                sha = REFERENCE['fixture']['binaries'][arch][binary]
                expected[sha] = (arch, title, version, mode, 'wine-11.18-1')
        self.assertEqual(expected, actual)

    def test_original_and_optional_archive(self):
        events = deepcopy(EVIDENCE['events'])
        desktop.verify(events, REFERENCE, True)
        with self.assertRaises(RuntimeError):
            desktop.verify(events, REFERENCE, False)
        for event in events:
            event['archive'] = None
        desktop.verify(events, REFERENCE, False)
        with self.assertRaises(RuntimeError):
            desktop.verify(events, REFERENCE, True)

    def test_missing_session_negative_control_or_save_is_fatal(self):
        events = EVIDENCE['events']
        for bad in (events[:1], events[::-1], events + events):
            with self.assertRaises(RuntimeError):
                desktop.verify(bad, REFERENCE, True)
        for index, event in enumerate(events):
            for name in event:
                if isinstance(event[name], bool):
                    value = False
                elif name in ('game', 'original', 'archive', 'profile'):
                    value = 'app-wrong'
                elif name == 'msi':
                    value = ['x64']
                else:
                    continue
                with self.subTest(stage=index, property=name), self.assertRaises(RuntimeError):
                    bad = deepcopy(events)
                    bad[index][name] = value
                    desktop.verify(bad, REFERENCE, True)

    def test_rejects_changed_archive_before_extracting_anything(self):
        with tempfile.TemporaryDirectory() as name:
            dest = Path(name)
            archive = dest / 'original.zip'
            archive.write_bytes(bytes(384846))
            link = dest / 'link.zip'
            link.symlink_to(archive)
            for path in (link, archive):
                with self.assertRaises(RuntimeError):
                    desktop.legacy(path, dest)
            self.assertEqual(set(dest.iterdir()), {archive, link})


if __name__ == '__main__':
    unittest.main()
