"""Replay both Xfce logins and reject a partial or mixed Win32 game run."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_windows_games as games

REPORTS = ROOT / 'docs/validation'
TRACE = json.loads((REPORTS / 'windows-games-2026-12-29.json').read_bytes())
REFERENCE = json.loads((REPORTS / 'lantern-windows-2026-12-29.json').read_bytes())


class GameEvidence(unittest.TestCase):
    def reject(self, path, value):
        data = deepcopy(TRACE)
        parent = data
        for key in path[:-1]:
            parent = parent[key]
        parent[path[-1]] = value
        with self.subTest(path=path, value=value), self.assertRaises(RuntimeError):
            games.verify(data, REFERENCE)

    def test_exact_images_and_known_windows_saves(self):
        games.verify(TRACE, REFERENCE)
        self.assertEqual(TRACE['result'], 'passed')
        self.assertEqual(TRACE['reference_build'], REFERENCE['build'])
        self.assertEqual(len(TRACE['events'][1]['plays']), 5)
        for key in ('execution', 'remote', 'windows_guest', 'boots', 'reference_sha256', 'qa_packages'):
            self.reject([key], None)
        self.reject(['binaries', 'x86', 'Setup.exe'], TRACE['binaries']['x64']['Setup.exe'])
        self.reject(['events', 1, 'boot'], TRACE['events'][0]['boot'])
        self.reject(['events', 0, 'archives', 'x86'], 'f' * 64)
        self.reject(['events', 1, 'profiles', 'installed'], TRACE['events'][0]['profiles']['winter'])
        self.reject(['events', 1, 'plays', 2, 'profile'], TRACE['events'][0]['profiles']['winter'])

    def test_no_missing_steps_or_silent_permissions(self):
        for i, stage in enumerate(TRACE['events']):
            prefix = ['events', i]
            self.reject(prefix + ['manual_runtime_settings'], False)
            self.reject(prefix + ['uid'], 0)
            self.reject(prefix + ['previews'], stage['previews'][1:])
            self.reject(prefix + ['plays'], stage['plays'][:-1])
            for name in stage['checks']:
                for value in (False, 1):
                    self.reject(prefix + ['checks', name], value)
            for name in stage['confirmations']:
                self.reject(prefix + ['confirmations', name], bool(stage['confirmations'][name]))
            for j, _ in enumerate(stage['plays']):
                play = prefix + ['plays', j]
                for key in ('local_process', 'private_mounts', 'private_network'):
                    self.reject(play + [key], 1)
                for key in ('save', 'exe'):
                    self.reject(play + [key], '0' * 64)
                for value in (0, True, 90000):
                    self.reject(play + ['control_ms'], value)
                self.reject(play + ['start'], 'unknown')
        self.reject(['events', 1, 'plays', 3, 'save'], TRACE['events'][0]['plays'][2]['save'])

    def test_both_displays_must_fill_the_screen(self):
        path = ['events', 0, 'plays', 1, 'fullscreen']
        self.reject(path, None)
        for key in ('frame', 'private'):
            self.reject(path + [key], [723, 40, 800, 520])
        self.reject(path + ['normal'], TRACE['events'][0]['plays'][1]['fullscreen']['desktop'])


if __name__ == '__main__':
    unittest.main()
