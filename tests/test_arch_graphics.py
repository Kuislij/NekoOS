"""Synthetic display hardware, package plans, and memory-only refusal checks."""
import base64
from copy import deepcopy
import hashlib
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

LIB = Path(__file__).resolve().parents[1] / 'arch/airootfs/usr/local/lib/nekoos/graphics'
sys.path.insert(0, str(LIB))
import diagnostics as gpu
import renderer

HYBRID = """system\t7.2.7-arch1-1\tuefi\toff\ttrue\t-\ttrue
card\t8086:9a68\tTiger Lake\tintel\tUHD\ti915\ti915\tyes
card\t10de:25a2\tAmpere\t615\tRTX 3050 Mobile\t-\t-\tno
option\tnvidia\tlinux-firmware-intel vulkan-intel nvidia-open nvidia-utils nvidia-prime
option\tnouveau\tlinux-firmware-intel vulkan-intel linux-firmware-nvidia vulkan-nouveau
"""
VIRTUAL = """system\t7.2.7-arch1-1\tbios\tna\tfalse\t-\ttrue
card\t1af4:1050\tvirtio\tvirtual\tGPU\tvirtio_gpu\tvirtio_gpu\tyes
"""


class Outputs(unittest.TestCase):
    def test_internal_panel_matches_driver_not_boot_order(self):
        state, _ = gpu.inventory(HYBRID)
        raw = 'outputs1\ttrue\nport\t8086:9a68\ti915\tpanel\tactive\n'
        with patch.object(gpu, 'command', return_value=raw) as call:
            data = gpu.read_outputs(state['cards'])
            call.assert_called_once_with(gpu.HERE / 'probe', '--outputs', deadline=3)
            self.assertEqual(gpu.output_label(data), 'Встроенный экран → Intel 8086:9a68')
            self.assertFalse(gpu.read_outputs(state['cards'] * 2)['complete'])
        for bad in (raw.replace('i915', 'xe'), raw.replace('panel', 'EDID-XXX'), raw.replace('active', 'On'),
                    raw.replace('8086:9a68', '10de:25a2'), raw.replace('true', 'false'), 'outputs1\ttrue\nextra',
                    raw + raw.split('\n')[1] * 64, 'outputs1\tfalse\n', ''):
            with self.subTest(data=bad[:25]), patch.object(gpu, 'command', return_value=bad):
                self.assertEqual(gpu.read_outputs(state['cards']), dict(complete=False, ports=[]))
        with patch.object(gpu, 'command', side_effect=subprocess.TimeoutExpired('probe', 3)):
            self.assertFalse(gpu.read_outputs(state['cards'])['complete'])


class Plans(unittest.TestCase):
    def setUp(self):
        self.local = dict(gpu.CATALOG['base'])
        self.plan = lambda s: s
        self.rules = ['PackageRequired', 'PackageTrustedOnly', 'DatabaseOptional', 'DatabaseTrustedOnly']
        self.repo = ''
        self.signatures = {}
        # Fixture-only metadata. Release catalogue generation uses the Arch trust database.
        catalog = deepcopy(gpu.CATALOG)
        for name, row in catalog['packages'].items():
            payload = name.encode() * 20
            self.signatures[name] = base64.b64encode(payload).decode()
            row['signature_sha256'] = hashlib.sha256(payload).hexdigest()
        substitute = patch.object(gpu, 'CATALOG', catalog)
        substitute.start()
        self.addCleanup(substitute.stop)

    def cli(self, command, *args):
        if command == '/usr/bin/pacman-conf':
            if args == ('-l',):
                return 'core\nextra\n'
            if args[0] == 'RootDir':
                return 'RootDir = /\nDBPath = /var/lib/pacman/\nGPGDir = /etc/pacman.d/gnupg/\n'
            return self.repo if '-r' in args else '\n'.join(self.rules)
        self.assertEqual(command, '/usr/bin/pacman')
        if args == ('-Q',):
            return '\n'.join(k + ' ' + v for k, v in self.local.items())
        self.assertEqual(args[:4], ('-Sp', '--needed', '--print-format', gpu.FORMAT))
        rows = []
        for n in sorted(gpu.closure(args[4:]) - self.local.keys()):
            p = gpu.CATALOG['packages'][n]
            rows.append('|'.join((n, str(p['download']), p['version'], p['repo'], p['sha256'],
                                  p['filename'], self.signatures[n])))
        return self.plan('\n'.join(rows))

    def check(self, text=HYBRID, free=10**10, live=False, verify=lambda: None):
        return gpu.compare(*gpu.inventory(text), free, live, self.cli, verify)

    def test_comparison_and_unchanged_repetition(self):
        before = self.local.copy()
        issues, plans = self.check()
        self.assertEqual(issues, [])
        self.assertEqual([(p['key'], len(p['packages']), p['download'], p['installed']) for p in plans],
                         [('nvidia', 13, 485696413, 1196073587), ('nouveau', 7, 251802305, 316047348)])
        self.assertEqual(self.check(), (issues, plans))
        self.assertEqual(before, self.local)
        self.local['linux-firmware-intel'] = gpu.CATALOG['packages']['linux-firmware-intel']['version']
        self.assertEqual(self.check()[1][1]['download'], 251802305 - 139959864)
        self.assertEqual(self.check(free=1000)[1][0]['restrictions'], ['space'])
        self.assertIn('switch', self.check(HYBRID.replace('Mobile\t-', 'Mobile\tnouveau'))[1][0]['restrictions'])

    def test_fail_closed_and_never_request_privileges(self):
        self.assertIn('offline', self.check(HYBRID.replace('\toff\ttrue', '\toff\tfalse'))[0])
        self.assertIn('secure', self.check(HYBRID.replace('\toff\t', '\ton\t'))[0])
        self.assertIn('firmware', self.check(HYBRID.replace('\toff\t', '\tunknown\t'))[0])
        self.assertIn('live', self.check(live=True)[0])
        for old, new, reason in [('615', '580', 'legacy'), ('615', 'unknown', 'unknown'),
                                 ('7.2.7', '7.2.8', 'kernel'), ('\t-\ttrue', '\t570\ttrue', 'external')]:
            self.assertEqual(self.check(HYBRID.replace(old, new)), ([reason], []))
        with self.assertRaises(gpu.Blocked):
            self.check(HYBRID.replace('nvidia-prime', '--refresh'))
        self.local['mesa'] = 'another'
        self.assertEqual(self.check(), (['base'], []))

    def test_mixed_nvidia_blocks_every_plan_before_pacman(self):
        for pci, family, branch in [('10de:1b80', 'Pascal', '580'), ('10de:1180', 'Kepler', '470')]:
            older = f'card\t{pci}\t{family}\t{branch}\tOther\t-\t-\tno\n'
            with self.subTest(pci=pci):
                state, options = gpu.inventory(HYBRID + older)
                self.assertEqual(gpu.compare(state, options, 10**10, False, self.fail, self.fail),
                                 (['branch-conflict'], []))
                with self.assertRaisesRegex(gpu.Blocked, '^branch-conflict$'):
                    gpu.driver_group(state)

    def test_bound_inventory_counts_duplicate_boards_and_fails_on_change(self):
        state, _ = gpu.inventory(HYBRID)
        expected = ['10de:25a2=615', '8086:9a68=intel']
        self.assertEqual(gpu.driver_group(state), expected)
        self.assertEqual(gpu.driver_group(dict(state, cards=state['cards'][::-1])), expected)
        state['cards'].append(state['cards'][1])
        self.assertEqual(gpu.driver_group(state), [expected[0], *expected])
        for bad in (dict(state, complete=False), dict(state, cards=[]),
                    dict(state, cards=[dict(pci='10de:ffff', branch='unknown')]),
                    dict(state, cards=[dict(pci='10de:1b80', branch='580')]),
                    dict(state, cards=state['cards'] + [dict(pci='1af4:1050', branch='virtual')])):
            with self.subTest(bad=bad), self.assertRaises(gpu.Blocked):
                gpu.driver_group(bad)
        with patch.object(gpu, 'command', side_effect=[HYBRID, HYBRID]):
            self.assertEqual(gpu.capture_group(), ','.join(expected))
        with patch.object(gpu, 'command', side_effect=[HYBRID, HYBRID.replace('25a2', '2684')]):
            with self.assertRaisesRegex(gpu.Blocked, '^changed$'):
                gpu.capture_group()

    def test_missing_signature_dependency_hash_and_downgraded_policy(self):
        with patch.dict(self.signatures, {'nvidia-utils': ''}):
            self.assertEqual(self.check(), (['signature'], []))
        with patch.dict(self.signatures, {'nvidia-open': self.signatures['nvidia-utils']}):
            self.assertEqual(self.check(), (['signature'], []))
        self.repo = 'PackageOptional\nPackageTrustedOnly\n'
        self.assertEqual(self.check(), (['policy'], []))
        self.repo = ''
        self.plan = lambda s: '\n'.join(s.splitlines()[1:])
        self.assertEqual(self.check(), (['missing'], []))
        self.plan = lambda s: s.replace(gpu.CATALOG['packages']['egl-gbm']['sha256'], 'a' * 64)
        self.assertEqual(self.check(), (['package'], []))
        self.rules[1] = 'PackageTrustAll'
        self.assertEqual(self.check(), (['policy'], []))

    def test_changed_during_resolution_discards_both_options(self):
        calls = []

        def refresh():
            calls.append(1)
            if len(calls) == 2:
                raise gpu.Blocked('snapshot')

        self.assertEqual(self.check(verify=refresh), (['snapshot'], []))

    def test_renderer_unavailable_and_card_changed(self):
        result = subprocess.TimeoutExpired('GL', 7)
        with patch.object(gpu, 'command', side_effect=result):
            self.assertEqual(gpu.render(), gpu.UNKNOWN)
        original = 'Adapter 0000:01:00.0 GPU-11223344-2222-3333-4444-123456789012'
        self.assertEqual(renderer.name(original), 'Adapter')
        with patch.object(gpu, 'render', return_value=dict(gpu.UNKNOWN)), \
                patch.object(gpu, 'command', side_effect=[VIRTUAL, HYBRID]):
            state = gpu.collect()
        self.assertEqual(state['reasons'], ['changed'])
        self.assertFalse(state['can_install'])
        self.assertFalse(state['physical_nvidia_tested'])

    def test_virtual_display_never_uses_package_manager_or_claims_physical_gpu(self):
        with patch.object(gpu, 'render', return_value=dict(mode='software', renderer='llvmpipe', pci=None)), \
                patch.object(gpu, 'command', side_effect=[VIRTUAL, VIRTUAL]):
            state = gpu.collect()
        self.assertEqual(state['mode'], 'diagnostic')
        self.assertIn('virtual', state['reasons'])
        self.assertEqual(state['options'], [])
        self.assertFalse(state['gl']['matched'])
        self.assertFalse(state['physical_nvidia_tested'])


if __name__ == '__main__':
    unittest.main()
