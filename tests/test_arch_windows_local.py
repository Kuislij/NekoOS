"""Checks on inert plans and evidence. No Windows program runs on the host."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_windows_kit as kit
import arch_windows_local as local


class LocalFiles(unittest.TestCase):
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
        # Synthetic rows exercise only the validator, never contribute to a VM report.
        pinned = local.approved(ROOT)
        fixture = pinned['fixture']
        make = lambda name: kit.digest(name.encode())
        build = dict(controller=pinned['controller'], pinned_at=pinned['pinned_at'], msi_source=make('source'),
                     installers={arch: make(arch + '-msi') for arch in kit.ARCHES})
        ref = dict(fixture=fixture, build=build)
        hashes = pinned['controller']
        base = dict(sources={f: hashes['compat/windows/runner/' + f] for f in local.runner.SOURCES},
                    outputs={'neko-win32.exe': {'sha256': make('bridge')}})
        planner = dict(sources={f: hashes['compat/windows/' + f] for f in local.viewer.SOURCES
                                if not f.startswith('probes/')}, files={'neko': {'sha256': make('neko')}})
        installed = {'session.py': hashes[local.HELPERS['session.py']],
                     'boundary.py': hashes[local.HELPERS['boundary.py']],
                     'fixture.json': make(json.dumps(ref, indent=2) + '\n'),
                     'local-enabled': make('NekoOS offline local application test 1\n')}
        data = dict(schema=1, suite=local.SUITE, boots=['bios', 'uefi'], result='passed',
                    binaries=fixture['binaries'], packages_sha256=make('lock'), system_sha256=make('disk'),
                    execution='NekoOS on QEMU, local Wine, network disabled', remote=False, windows_guest='not-tested',
                    qa_packages={n: sha for n, _, sha in (kit.PACKAGES | kit.DISPLAY_PACKAGES).values()},
                    reference_sha256=make(json.dumps(ref, ensure_ascii=False, indent=2) + '\n'),
                    runner={'base': base, 'with_planner': planner, 'local': {'installed': installed}},
                    events=[], reference_build=build)
        for i, stage in enumerate(('install', 'reopen')):
            profiles = {key: make(key) for key in ('x86', 'x64', 'installed', 'other')}
            edits = []
            for case, arch, book, before, after in local.EXPECTED[stage]:
                edits.append(dict(case=case, arch=arch, book=book, before=before, after=after,
                                  profile=profiles[local.PROFILES[case]], exe=fixture['binaries'][arch]['Leaf.exe'],
                                  note=make(after), processes=2))
            data['events'].append(dict(stage=stage, boot=f'00000000-0000-0000-0000-00000000000{i}',
                profiles=profiles, checks=dict.fromkeys(local.CHECKS[stage], True), previews=list(local.SHOTS[stage]),
                edits=edits, uid=1000, display=':104', runtime='wine 11.18-1', manual_runtime_settings=0,
                refusals=[] if i else ['changed_bytes', 'changed_set', 'damaged_msi', 'manifest', 'missing_isolation',
                                      'missing_package', 'cancel_wizard']))
        return data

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
