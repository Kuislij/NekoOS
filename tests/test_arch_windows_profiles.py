"""A successful version switch requires exact files, registries and full Windows outcomes."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_windows_profiles as profiles
import arch_windows_kit as kit
from arch_windows_test import CASES

REFERENCE = ROOT / 'docs/validation/windows-reference-2026-12-28.json'


def example(ref):
    rows = []
    for i, arch in enumerate(kit.ARCHES):
        sample = ref['samples'][arch]
        doc, save = sample['document_sha256'], sample['save_sha256']
        a, b = [dict(system='c' * 64, user='b' * 64, canary=str(k) * 64) for k in (i, i + 2)]
        for stage, version in profiles.RELEASES.items():
            facts = dict(arch=arch, stage=stage)
            cases, documents = {'prepare': (CASES[:12], 1), 'switch': (CASES, 3), 'return': (CASES[12:], 2)}[stage]
            for case in cases:
                expected = sample['cases'][case]
                rows.append(dict(facts, case=case, observed=expected.copy(), shell=expected['exit'] & 255))
            for _ in range(documents):
                rows.append(dict(facts, document_sha256=doc, save_sha256=save))
            rows.append(dict(
                facts, selected='wine-' + version, exact_exit=4660, mode='0700',
                unavailable='wine-' + (profiles.B if version == profiles.A else profiles.A),
                package='wine ' + version + '\nntsync-autoload 1-1', implementation='wine-' + version.rsplit('-', 1)[0],
                font='DejaVu Sans', user_locale='C.UTF-8', drives={'C': 'per-version', 'Z': '/'},
                shared=None if stage == 'prepare' else dict(document=doc, game=save),
                registry=(b if stage == 'switch' else a).copy(), restored=a.copy() if stage == 'return' else None,
                previous={'prepare': None, 'switch': a.copy(), 'return': b.copy()}[stage]))
    return rows


class ProfileChecks(unittest.TestCase):
    def setUp(self):
        self.ref = json.loads(REFERENCE.read_bytes())

    def test_require_all_events(self):
        events = example(self.ref)
        profiles.verify(events, self.ref, CASES)
        for i in range(len(events)):
            with self.assertRaises(RuntimeError):
                profiles.verify(events[:i] + events[i+1:], self.ref, CASES)

    def test_failure_across_switch_and_restoration(self):
        for stage, section, key in [('return', 'previous', 'system'), ('return', 'restored', 'user'),
                                    ('return', 'registry', 'canary'), ('switch', 'shared', 'document'),
                                    ('return', 'shared', 'game'), ('switch', 'previous', 'user')]:
            data = example(self.ref)
            next(e for e in data if e['stage'] == stage and 'selected' in e)[section][key] = 'f' * 64
            with self.assertRaises(RuntimeError):
                profiles.verify(data, self.ref, CASES)

    def test_full_status_and_exact_package_required(self):
        for key in ('package', 'selected', 'font', 'implementation', 'exact_exit', 'unavailable'):
            data = example(self.ref)
            next(e for e in data if e.get('selected'))[key] = ''
            with self.assertRaises(RuntimeError):
                profiles.verify(data, self.ref, CASES)
        data = example(self.ref)
        next(e for e in data if e.get('case') == 'wide')['observed']['exit'] = 52
        with self.assertRaises(RuntimeError):
            profiles.verify(data, self.ref, CASES)

    def test_pinned_packages_and_no_untrusted_version(self):
        for stage, version in profiles.RELEASES.items():
            cmd = profiles.package_command(stage)
            self.assertIn('LocalFileSigLevel = Required TrustedOnly', cmd)
            self.assertIn(f'wine-{version}-x86_64.pkg.tar.zst', cmd)
            self.assertIn('cmp "$HOME/expected-rest"', cmd)
            self.assertNotIn('*.pkg.tar', cmd)
        with self.assertRaises(KeyError):
            profiles.package_command('other')
        with tempfile.TemporaryDirectory() as name, patch.object(kit.subprocess, 'run') as command:
            folder = Path(name)
            poisoned = folder / kit.OLDER_DB[0]
            poisoned.write_bytes(b'wrong database')
            with self.assertRaises(RuntimeError):
                kit.download(folder, *kit.OLDER_DB)
            with self.assertRaises(RuntimeError):
                kit.signatures(poisoned, older=True)
            with self.assertRaises(RuntimeError):
                kit.download(folder, kit.OLDER_DB[0], 14, kit.digest(b'wrong database'))
            command.assert_not_called()
