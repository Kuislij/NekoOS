"""Checks on inert plans and evidence. No Windows program runs on the host."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_windows_kit as kit
import arch_windows_local as local
import arch_packages_guest as exercise


class LocalFiles(unittest.TestCase):
    def test_require_the_expected_nested_window_for_each_delivery(self):
        for packaged, title, child, valid in (
                (True, 'NekoOS', '2', True), (False, 'NekoOS QA Project', '2', True),
                (True, 'NekoOS QA Project', '2', False), (False, 'NekoOS', '2', False),
                (True, 'NekoOS', '1', False), (True, 'Программа Windows', '2', False)):
            with self.subTest(packaged=packaged, title=title, child=child), patch.object(
                    exercise, 'x', side_effect=['1', '', '1', child, title]), patch.object(exercise.time, 'sleep'):
                if valid:
                    self.assertEqual(exercise.focus_frame(packaged=packaged), '1')
                else:
                    with self.assertRaisesRegex(RuntimeError, 'Focus was not delivered'):
                        exercise.focus_frame(packaged=packaged)

    def test_require_the_two_private_msi_processes_before_reboot(self):
        wizard = 'NEKO_LOCAL_MSI private wizard'
        direct = 'NEKO_LOCAL_MSI private direct'
        local.msi_observations(wizard + '\n' + direct, 'install')
        local.msi_observations('', 'reopen')
        for log in ('', wizard, direct, wizard + '\n' + wizard, direct + '\n' + wizard,
                    wizard.replace('private', 'unknown') + '\n' + direct):
            with self.subTest(log=log), self.assertRaises(RuntimeError):
                local.msi_observations(log, 'install')
        with self.assertRaises(RuntimeError):
            local.msi_observations(direct, 'reopen')

    def test_exclusive_qa_medium(self):
        for other in ('profiles', 'desktop', 'games', 'access', 'window_access',
                      'history', 'rebuild', 'installers', 'integration', 'review'):
            with self.subTest(other=other), self.assertRaisesRegex(RuntimeError, 'separate offline'):
                kit.medium(None, None, runner=True, local=True, **{other: True})
        with self.assertRaises(RuntimeError):
            kit.medium(None, None, local=True)

    def test_kit_cannot_supply_a_replacement_executable(self):
        pinned = local.approved(ROOT)
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            src = path / 'input'
            src.mkdir()
            spec = deepcopy(pinned['fixture'])
            manifest = src / 'manifest.json'
            spec['binaries']['x64']['Leaf.exe'] = 'a' * 64
            manifest.write_text(json.dumps(spec))
            with self.assertRaisesRegex(RuntimeError, 'original test kit'):
                local.prepare_images(src, path)
            self.assertFalse((path / 'local').exists())
            manifest.write_text(json.dumps(pinned['fixture']))
            for arch in kit.ARCHES:
                target = src / arch / 'kit'
                target.mkdir(parents=True)
                for file in ('Leaf.exe', 'Wizard.exe'):
                    (target / file).write_bytes(b'different')
            with self.assertRaisesRegex(RuntimeError, 'Unexpected executable'):
                local.prepare_images(src, path)

    def test_replay_does_not_replace_the_frozen_controller(self):
        baseline = self.example()['reference_build']
        self.assertEqual(local.pinned_inputs(ROOT, baseline['controller'])['pinned_at'], local.FROZEN)
        current = local.approved(ROOT)
        mono = baseline['controller'] | local.REPLAYS['replay-wine-mono-1']
        self.assertEqual(local.pinned_inputs(ROOT, mono)['pinned_at'], 'replay-wine-mono-1')
        previous = baseline['controller'] | local.REPLAYS['replay-desktop-1']
        self.assertEqual(local.pinned_inputs(ROOT, previous)['pinned_at'], 'replay-desktop-1')
        portable = baseline['controller'] | local.REPLAYS['replay-portable-1']
        self.assertEqual(local.pinned_inputs(ROOT, portable)['pinned_at'], 'replay-portable-1')
        documents = baseline['controller'] | local.REPLAYS['replay-documents-1']
        self.assertEqual(local.pinned_inputs(ROOT, documents)['pinned_at'], 'replay-documents-1')
        glx = baseline['controller'] | local.REPLAYS['replay-glx-1']
        self.assertEqual(local.pinned_inputs(ROOT, glx)['pinned_at'], 'replay-glx-1')
        self.assertEqual(current['pinned_at'], 'replay-workarea-1')
        self.assertEqual({k for k in glx if glx[k] != current['controller'][k]}, {'compat/windows/runner/frame.c'})
        self.assertEqual({k for k in documents if documents[k] != glx[k]},
                         {'compat/windows/runner/frame.c', 'compat/windows/runner/runtime.rs'})
        self.assertEqual({k for k in portable if portable[k] != documents[k]},
                         {'compat/windows/runner/' + name for name in ('frame.c', 'games.rs', 'local.rs')})
        self.assertEqual({k for k in previous if previous[k] != portable[k]},
                         {'compat/windows/runner/games.rs', 'compat/windows/runner/game_tree.rs'})
        changed = {p for p, sha in current['controller'].items() if baseline['controller'][p] != sha}
        changed_files = ('cli.rs', 'runtime.rs', 'frame.c', 'games-ui.c', 'games.rs', 'install-ui.c',
                         'local.rs', 'main.rs', 'open.c', 'packages.rs', 'store.rs', 'viewer.h', 'game_tree.rs')
        self.assertEqual(changed, {'compat/windows/Cargo.toml'} |
                         {'compat/windows/runner/' + name for name in changed_files})
        invalid = dict(current['controller'])
        invalid['compat/windows/runner/main.rs'] = '0' * 64
        with self.assertRaises(RuntimeError):
            local.pinned_inputs(ROOT, invalid)
        for field in ('controller', 'pinned_at'):
            data = self.example()
            data['reference_build'][field] = current[field]
            with self.assertRaises(RuntimeError):
                local.verify(data)

    def test_frozen_sources_match_both_runner_inputs(self):
        files = local.approved(ROOT)['controller']
        self.assertIn('compat/windows/runner/local.rs', files)
        self.assertIn('compat/windows/runner/main.rs', files)
        self.assertIn('tools/arch_window_access_guest.py', files)
        self.assertIn('compat/windows/runner/session.py', files)
        self.assertNotIn('tools/arch_local_guest.py', files)
        self.assertNotIn('compat/windows/probes/local/leaf.c', files)

    @staticmethod
    def example():
        return json.loads((ROOT / 'docs/validation/local-guest-2026-12-29.json').read_bytes())

    def test_first_attempt_missing_the_child_is_not_evidence(self):
        failed = json.loads((ROOT / 'docs/validation/local-guest-first-2026-12-29.json').read_bytes())
        self.assertEqual(failed['result'], 'failed')
        self.assertEqual(failed['failure']['steps'][-1], 'NEKO_LOCAL_SHOT wizard')
        self.assertEqual(failed['binaries'], self.example()['binaries'])
        self.assertEqual(failed['reference_build']['controller'], self.example()['reference_build']['controller'])
        with self.assertRaises(RuntimeError):
            local.verify(failed)

    def test_independent_inputs_reboot_negative_cases_child_and_shared_document_are_mandatory(self):
        example = self.example()
        local.verify(example)
        for path, replacement in (
            (('result',), 'running'), (('remote',), True), (('boots',), ['bios']),
            (('runner', 'base', 'sources', 'main.rs'), '0' * 64),
            (('runner', 'local', 'installed', 'session.py'), '1' * 64),
            (('reference_build', 'installers', 'x86'), '2' * 64),
            (('events', 0, 'checks', 'private_clipboard'), False),
            (('events', 0, 'checks', 'missing_isolation'), 1),
            (('events', 0, 'checks', 'wizard_msi'), False),
            (('events', 0, 'refusals'), []), (('events', 1, 'previews'), []),
            (('events', 1, 'boot'), example['events'][0]['boot']),
            (('events', 1, 'profiles', 'installed'), example['events'][0]['profiles']['other']),
            (('events', 1, 'edits', 0, 'processes'), 1),
            (('events', 1, 'edits', 1, 'before'), ''),
            (('events', 1, 'edits', 2, 'profile'), example['events'][0]['profiles']['x86']),
            (('events', 1, 'edits', 3, 'note'), 'a' * 64),
            (('events', 1, 'manual_runtime_settings'), False),
        ):
            value = deepcopy(example)
            node = value
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = replacement
            with self.subTest(path=path), self.assertRaises(RuntimeError):
                local.verify(value)


if __name__ == '__main__':
    unittest.main()
