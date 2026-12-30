"""Verify the offline Windows PCI inventory without requiring physical hardware."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_graphics_compare as check

CATALOG = json.loads((check.audit.OUT / 'catalog.json').read_bytes())
KERNEL = CATALOG['module']['kernel']
TEMPLATE = os.environ.get('NEKO_TEST_GRAPHICS_ROOT')


class PCIReplay(unittest.TestCase):
    def test_only_model_codes_and_no_physical_details(self):
        for pairs in ([], ['10de:25a2'] * 17, [None], ['8086:9A68'], ['10de:25a2\n'], ['15ad:0405:0'],
                      [r'PCI\VEN_10DE&DEV_25A2&SUBSYS_12345678\private'], ['0000:01:00.0'], ['../x']):
            with self.subTest(pairs=pairs), self.assertRaises(RuntimeError):
                check.checked(pairs)

    def test_two_identical_cards_are_kept_without_exposing_real_paths(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            check.fixture(folder, ['10de:25a2'] * 2, KERNEL)
            expected = {'proc/sys/kernel/osrelease'}
            for i in (0, 1):
                prefix = f'sys/bus/pci/devices/{i}'
                expected.update(f'{prefix}/{key}' for key in ('class', 'vendor', 'device'))
                self.assertEqual((folder / prefix / 'device').read_text(), '0x25a2\n')
            self.assertEqual({str(p.relative_to(folder)) for p in folder.rglob('*') if p.is_file()}, expected)
            with patch.object(check.subprocess, 'run') as run:
                run.return_value.stdout = b'{}'
                check.observe('/template', folder)
                args = run.call_args.args[0]
                self.assertEqual(args[-2:], ['/usr/local/bin/neko-graphics', '--json'])
                self.assertIn('--unshare-all', args)
                self.assertEqual(args[args.index('--ro-bind'):][:3], ['--ro-bind', '/template', '/'])
                for path in ('/proc', '/sys'):
                    self.assertEqual(args[args.index(path) - 2:args.index(path)], ['--ro-bind', folder / path[1:]])
                self.assertFalse(set(args) & {'--proc', '--bind', '--dev-bind'})

    def test_deny_partial_unsupported_and_active_results(self):
        pci = '10de:ffff'
        card = dict(pci=pci, family='unknown', branch='unknown', model='-', driver='-', module='-',
                    boot_display='unknown', serial='discard-me')
        row = dict(schema=1, mode='diagnostic', can_install=False, physical_nvidia_tested=False, live=False,
                   default_route=False, secure_boot='unknown', kernel=KERNEL, snapshot=CATALOG['snapshot'],
                   nvidia_module='-', complete=True, cards=[card], reasons=['unknown', 'firmware', 'offline'],
                   options=[], gl=dict(mode='unknown', renderer=None, pci=None, matched=False))
        self.assertNotIn('discard-me', json.dumps(check.summary(row, [pci], CATALOG)))
        for change in (dict(can_install=0), dict(physical_nvidia_tested=True), dict(complete=False),
                       dict(options=[dict(key='nvidia')]), dict(secure_boot='off'), dict(default_route=True),
                       dict(reasons=['offline', 'firmware']), dict(cards=[dict(card, pci='10de:25a2')]),
                       dict(cards=[dict(card, driver='nvidia')]), dict(gl=dict(row['gl'], mode='software'))):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                check.summary(dict(row, **change), [pci], CATALOG)

    def test_recorded_host_model_codes_do_not_claim_linux_hardware_tests(self):
        report = json.loads((ROOT / 'docs/validation/graphics-host-pci-2026-12-30.json').read_bytes())
        self.assertEqual((report['source'], report['scope'], report['reads']),
                         ('Win32_VideoController', 'pci-id-replay', 2))
        self.assertEqual([(c['pci'], c['family'], c['branch']) for c in report['cards']],
                         [('10de:25a2', 'Ampere', '615'), ('8086:9a68', 'Tiger Lake', 'intel')])
        for card in report['cards']:
            self.assertEqual(set(card), {'pci', 'model', 'family', 'branch'})
        self.assertIs(report['physical_linux_tested'], False)
        self.assertIs(report['can_install'], False)
        self.assertEqual(report['gl'], 'unknown')
        self.assertEqual(report['reasons'], ['firmware', 'offline'])
        self.assertEqual([(p['key'], p['count'], p['download'], p['installed']) for p in report['plans']],
                         [('nvidia', 13, 485696413, 1196073587), ('nouveau', 7, 251802305, 316047348)])

    @unittest.skipUnless(TEMPLATE, 'Requires a complete Arch template with the graphics command')
    def test_driver_preflight_uses_the_installed_probe_and_keeps_multiplicity(self):
        for ids, expected in (
                ('8086:9a68 10de:25a2', '10de:25a2=615,8086:9a68=intel'),
                ('10de:25a2 10de:25a2', '10de:25a2=615,10de:25a2=615'),
                ('10de:1b80 10de:25a2', 'NEKO_DRIVER_REFUSED branch-conflict'),
                ('8086:9a68 10de:1180 10de:1b80', 'NEKO_DRIVER_REFUSED branch-conflict'),
                ('10de:1b80', 'NEKO_DRIVER_REFUSED uncovered-card'),
                ('10de:ffff', 'NEKO_DRIVER_REFUSED uncovered-card'),
                ('1af4:1050', '1af4:1050=virtual')):
            with self.subTest(ids=ids), tempfile.TemporaryDirectory() as work:
                check.fixture(Path(work), ids.split(), KERNEL)
                cmd = check.sandbox(Path(TEMPLATE), Path(work)) + [
                    '/usr/bin/python3', '-IB', '/usr/local/lib/nekoos/graphics/diagnostics.py', '--driver-group']
                result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
                failure = expected.startswith('NEKO_')
                self.assertEqual(result.returncode, 1 if failure else 0, result.stderr)
                self.assertEqual(result.stderr.strip(), expected if failure else '')
                self.assertEqual(result.stdout.strip(), '' if failure else expected)

    @unittest.skipUnless(TEMPLATE, 'Requires a complete Arch template with the graphics command')
    def test_installed_command_and_real_pacman_plans(self):
        for ids, families, plans in (
                ('8086:9a68', ['Tiger Lake'], ['mesa']),
                ('1002:1681', ['Rembrandt'], ['mesa']),
                ('1002:1636 10de:1e04', ['Renoir', 'Turing'], ['nvidia', 'nouveau']),
                ('8086:9a68 10de:25a2', ['Tiger Lake', 'Ampere'], ['nvidia', 'nouveau']),
                ('10de:2684', ['Ada Lovelace'], ['nvidia', 'nouveau']),
                ('10de:2b85', ['Blackwell'], ['nvidia', 'nouveau']),
                ('10de:0fc6', ['Kepler'], []),
                ('10de:1340', ['Maxwell'], []),
                ('10de:15f0', ['Pascal'], []),
                ('10de:1d81', ['Volta'], []),
                ('10de:1b80 10de:25a2', ['Pascal', 'Ampere'], []),
                ('10de:1180 10de:1b80', ['Kepler', 'Pascal'], []),
                ('10de:1180 10de:25a2 8086:9a68', ['Kepler', 'Ampere', 'Tiger Lake'], []),
                ('15ad:0405', ['vmware'], []),
                ('8086:9a68 10de:ffff', ['Tiger Lake', 'unknown'], [])):
            with self.subTest(ids=ids):
                result = check.compare(Path(TEMPLATE), ids.split())
                self.assertEqual(result['reads'], 2)
                self.assertCountEqual([c['family'] for c in result['cards']], families)
                self.assertEqual([p['key'] for p in result['plans']], plans)
                for plan in result['plans']:
                    self.assertEqual('nvidia-prime' in plan['targets'],
                                     len(families) > 1 and plan['key'] == 'nvidia')
                    self.assertGreater(plan['download'], 0)
                    self.assertGreater(plan['installed'], 0)
