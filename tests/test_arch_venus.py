"""The Venus fixture is an offscreen test on WSL, with both positive and negative controls."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_venus as venus
import arch_venus_report as report
from arch_report import replay_bytes


class Launch(unittest.TestCase):
    def test_isolated_bridge_only_in_second_boot(self):
        with tempfile.TemporaryDirectory() as name, patch.object(venus.vm, 'acceleration',
                return_value=['-accel', 'kvm', '-cpu', 'host']):
            base = Path(name).resolve()
            work = base / 'build/arch/qa/vm'
            work.mkdir(parents=True)
            system = base / 'out/arch/images/system-template.img'
            system.parent.mkdir(parents=True)
            disk, sk, medium = work / 'test.qcow2', work / 'q.sock', work.parent / 'render.iso'
            for path in (system, disk, medium):
                path.write_bytes(b'QA')
            screen = SimpleNamespace(client=lambda: ['--setenv', 'DISPLAY', ':99'])

            def command(gpu):
                with patch.object(venus.vg, 'ROOT', base):
                    return list(map(str, venus.command(screen, gpu, disk, system, sk, 'a'*32,
                                    medium if gpu == 'cpu' else None, observer=base / 'qa', tracer=base / 'strace')))

            with self.assertRaises(ValueError):
                command('nvidia')
            for backend in report.ORDER:
                args = command(backend)
                self.assertIn('--unshare-all', args)
                self.assertIn('--clearenv', args)
                self.assertIn(report.PROFILE['device'], args)
                self.assertIn('llvmpipe', args)
                self.assertEqual(args[args.index('-nic')+1], 'none')
                self.assertNotIn('MESA_VK_DEVICE_SELECT', args)
                self.assertEqual('/dev/dxg' in args, backend == 'dzn')
                self.assertEqual('/run/observer' in args, backend == 'dzn')
                self.assertEqual('/run/dzn_icd.json' in args, backend == 'dzn')
                self.assertEqual(str(medium) in args, backend == 'cpu')
                self.assertIn(str(system), args)
                self.assertEqual(args[args.index(str(system))-1], '--ro-bind')
            self.assertIn('RENDER_SERVER_EXEC_PATH', args)
            self.assertEqual(report.selection('intel')['MESA_VK_DEVICE_SELECT'], '8086:9a68!')
            self.assertEqual(report.selection('nvidia')['MESA_VK_DEVICE_SELECT'], '10de:25a2!')

    def test_script_rejects_an_unreviewed_fixture(self):
        with self.assertRaises(ValueError):
            venus.probe_script(b'not an ELF', 'intel', 'a'*32)


class VenusReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (ROOT / 'docs/validation/venus-2026-12-31.json').read_bytes()
        cls.data = json.loads(cls.raw)

    def test_no_device_or_driver_needed_for_reading(self):
        with patch.object(venus.vg.sp, 'Popen', side_effect=AssertionError('unexpected process')):
            summary = replay_bytes(self.raw, report.validate)
        self.assertTrue(summary['offscreen'])
        self.assertFalse(summary['window_tested'])
        self.assertFalse(summary['physical_linux'])
        self.assertEqual(summary['batches'], [0, 1, 7, 0])
        for bits in (32, 64):
            self.assertIsNone(summary['submissions'][f'cpu{bits}'])
            for vendor in ('intel', 'nvidia'):
                counts = summary['submissions'][vendor + str(bits)]
                self.assertIn(counts, ([0, 1, 7, 0], [0, 2, 7, 0]))

    def test_bad_evidence_fails_closed(self):
        cpu, dzn = self.data['boots']
        runs = dzn['runs']
        for path, value in (
            (('profile', 'surface'), True),
            (('profile', 'physical_linux'), True),
            (('profile', 'network'), True),
            (('profile', 'desktop'), 'd3d12'),
            (('profile', 'device'), 'virtio-vga-gl'),
            (('kit', 'headers', 'signer'), '0' * 40),
            (('kit', 'plan', 'packages', 'lib32-vulkan-virtio', 'sha256'), '0' * 64),
            (('kit', 'bridge', 'packages', 'vulkan-dzn', 'signature_sha256'), '0' * 64),
            (('kit', 'programs', '32'), self.data['kit']['programs']['64']),
            (('after', 'system-template.img'), '0' * 64),
            (('boots', 1, 'boot_id'), cpu['boot_id']),
            (('boots', 1, 'tools', 'server'), '0' * 64),
            (('boots', 1, 'poweroff'), False),
            (('boots', 1, 'exit_code'), False),
            (('boots', 1, 'kit'), cpu['kit']),
            (('boots', 1, 'after'), cpu['before']),
            (('boots', 0, 'runs', 1, 'activity'), runs[0]['activity']),
            (('boots', 1, 'runs', 0, 'bits'), 64),
            (('boots', 1, 'runs', 0, 'selectors'), runs[2]['selectors']),
            (('boots', 1, 'runs', 0, 'selectors', 'VN_PERF'), ''),
            (('boots', 1, 'runs', 0, 'output', 0), runs[1]['output'][0]),
            (('boots', 1, 'runs', 1, 'output', 0), cpu['runs'][1]['output'][0]),
            (('boots', 1, 'runs', 2, 'output', 0), runs[0]['output'][0]),
            (('boots', 1, 'runs', 0, 'output', 3), 'samples\t2\t7\t14336\t1953\t1'),
            (('boots', 1, 'runs', 1, 'activity', 0, 'submit'), 1),
            (('boots', 1, 'runs', 1, 'activity', 1, 'submit'), True),
            (('boots', 1, 'runs', 3, 'activity', 2, 'hardware_queue'), 1),
            (('boots', 1, 'runs', 3, 'activity'), runs[0]['activity']),
            (('boots', 1, 'runs', 3, 'activity', 3, 'hardware_queue'), 1),
            (('boots', 1, 'runs', 3, 'trace'), 'raw ioctl'),
            (('boots', 1, 'runs'), runs[:2]),
        ):
            with self.subTest(path=path):
                data = deepcopy(self.data)
                field = data
                for part in path[:-1]:
                    field = field[part]
                field[path[-1]] = value
                with self.assertRaises(ValueError):
                    replay_bytes(json.dumps(data).encode(), report.validate)


if __name__ == '__main__':
    unittest.main()
