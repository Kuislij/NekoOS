"""The offline test allowlist is separate from application declarations."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_windows_kit as kit
import arch_windows_providers as providers
import check_windows_providers as review
import windows_components_report as report


class Providers(unittest.TestCase):
    def test_guest_requires_reboot_refusal_restoration_and_correct_outputs(self):
        data = report.read(ROOT / 'docs/validation/providers-guest-2026-12-29.json')
        summary = report.summary(data)
        self.assertEqual(summary['events'], dict(provider=10, phase=4))
        self.assertEqual((summary['boots'], summary['plans'], summary['controls']), (2, 8, 7))
        for field, wrong in [('schema', True), ('media', [True, True]), ('media', [1, 0]),
                             ('boots', ['bios', 'bios']), ('network', 'connected'), ('result', 'failed'),
                             ('decisions', data['decisions'][1:]), ('decisions', data['decisions'][:-1]),
                             ('verified', {}), ('events', data['events'][:-1])]:
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                report.summary(dict(data, **{field: wrong}))
        for case, field, wrong in [
                ('absent', 'output', ['3']), ('x86', 'output', ['OPENED', 'WORDS 4 COMPONENT 2 BITS 64']),
                ('x64', 'exe', '0' * 64), ('plain', 'runtime', 'wine-mono'), ('managed', 'output', ['2']),
                ('empty', 'output', []), ('plain-again', 'status', {}), ('reopen', 'output', ['0']),
                ('unavailable', 'status', {}), ('after', 'runtime', 'wine-mono')]:
            changed = deepcopy(data)
            next(r for r in changed['events'] if r.get('case') == case)[field] = wrong
            with self.subTest(case=case), self.assertRaises(RuntimeError):
                report.summary(changed)
        for field, wrong in [('boot', data['events'][-1]['boot']), ('uid', 0), ('runtime', 'other')]:
            changed = deepcopy(data)
            next(e for e in changed['events'] if e['kind'] == 'phase')[field] = wrong
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                report.summary(changed)
        changed = deepcopy(data)
        changed['preview']['cases'][0]['costs']['wine']['bytes'] -= 1
        with self.assertRaises(RuntimeError):
            report.summary(changed)
        changed = deepcopy(data)
        changed['preview']['controls'].pop()
        with self.assertRaises(RuntimeError):
            report.summary(changed)
        changed = deepcopy(data)
        changed['runner']['sources']['runtime.rs'] = 'f' * 64
        with self.assertRaises(RuntimeError):
            report.summary(changed, check_sources=True)

    def test_sizes_are_per_alternative_and_shared_packages_count_once(self):
        data = review.catalog(ROOT)
        plans = {p['case']: p for p in review.expected(data)}
        for cpu in ('x86', 'x64'):
            selected = plans[cpu]['costs']
            self.assertEqual(selected['wine'], dict(files=review.WINE, bytes=81036153))
            entry = 'vc14-' + cpu
            self.assertEqual(selected[entry]['files'], [entry])
            self.assertEqual(set(selected), {'wine', entry})
            self.assertEqual(data['packages'][entry]['architecture'], cpu)
        self.assertEqual(plans['framework']['costs']['wine-mono'], dict(files=review.MONO, bytes=127341308))
        self.assertEqual(set(plans['desktop']['costs']), {'net10-desktop-x64'})
        for name in ('unsupported', 'explicit', 'clr-only', 'mismatch'):
            self.assertEqual(plans[name]['costs'], {})

    def test_static_catalog_cannot_change_download_allowlist(self):
        data = review.catalog(ROOT)
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            file = folder / review.RUNTIMES
            file.parent.mkdir(parents=True)
            for field, value in [('digest', '0' * 64), ('algorithm', 'none'), ('bytes', 1),
                                 ('origin', 'vc'), ('version', 'latest'), ('url', 'https://example.invalid')]:
                changed = deepcopy(data)
                changed['packages']['wine-mono'][field] = value
                file.write_text(json.dumps(changed))
                with self.subTest(field=field), self.assertRaises(RuntimeError):
                    review.catalog(folder)
            with self.assertRaisesRegex(RuntimeError, 'Unreviewed'):
                kit.download(folder, 'random.dll', 100, '0' * 64)
        for group in ('older', 'compiler', 'display', 'seamless'):
            with self.subTest(group=group), self.assertRaises(RuntimeError):
                kit.signatures(None, mono=True, **{group: True})
        self.assertEqual(kit.package_set(), kit.PACKAGES)
        self.assertFalse(kit.PACKAGES.keys() & kit.MONO_PACKAGES.keys())

    def test_windows_installers_are_not_part_of_the_offline_medium(self):
        self.assertEqual(set(providers.EXTRA), {'wine-11.18-1', 'ntsync-autoload-1-1', 'wine-mono-11.3.0-1'})
        self.assertTrue(all(name.endswith('.pkg.tar.zst') for name, _, _ in providers.EXTRA.values()))
        self.assertEqual(len(review.CLIENTS), len(set(review.CLIENTS)))
        self.assertIn('Required TrustedOnly', __import__('arch_windows_test').INSTALL)
        self.assertIn('invalid or corrupted package', providers.INSTALL)


if __name__ == '__main__':
    unittest.main()
