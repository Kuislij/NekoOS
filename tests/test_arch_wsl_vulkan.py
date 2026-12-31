"""Vulkan on WSL: device selection, provenance and isolation. Offline replay only."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from arch_report import replay_bytes
import arch_wsl_vulkan as vk
import arch_wsl_vulkan_report as report


class WSLVulkan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (ROOT / 'docs/validation/wsl-vulkan-2026-12-31.json').read_bytes()
        cls.data = json.loads(cls.raw)

    def test_scoped_replay(self):
        with patch.object(vk.sp, 'Popen', side_effect=AssertionError('unexpected command')):
            result = replay_bytes(self.raw, report.validate)
        self.assertEqual((result['bits'], result['api'], result['runs']), (64, 'vulkan', 15))
        self.assertTrue(result['testing_only'])
        for key in ('guest_vulkan_tested', 'physical_linux', 'missing_matched'):
            self.assertFalse(result[key])
        self.assertEqual(result['submissions']['cpu'], 0)
        for key in ('intel', 'nvidia'):
            self.assertGreater(result['submissions'][key], 0)
            self.assertEqual(result['selected'][key], key)
        self.assertIn(result['selected']['missing'], report.wsl.GPU)
        self.assertEqual(set(result['median']), {'cpu', 'intel', 'nvidia'})

    def test_reject_false_device_and_unproven_evidence(self):
        runs = self.data['runs']
        for path, value in (
            (('overlay', 'packages', 'vulkan-dzn', 'signer'), '0' * 40),
            (('platform', 'bridge', 'libdxcore.so'), None),
            (('physical_linux',), True),
            (('network',), True),
            (('inventory', 'automatic', 'devices'), self.data['inventory']['intel']['devices']),
            (('inventory', 'nvidia', 'testing_only'), False),
            (('inventory', 'intel', 'devices', 0, 'driver'), 'llvmpipe'),
            (('inventory', 'nvidia', 'devices', 0, 'vendor'), '0x8086'),
            (('inventory', 'cpu', 'devices', 0, 'extensions', 'VK_KHR_swapchain'), 1),
            (('inventory', 'intel', 'devices', 0, 'deviceUUID'), 'private'),
            (('runs', 1, 'raw'), runs[1]['raw'].replace('8086:9a68', '10de:25a2')),
            (('runs', 1, 'selectors'), runs[2]['selectors']),
            (('runs', 1, 'post_input'), runs[4]['post_input']),
            (('runs', 3, 'selectors', 'MESA_VK_DEVICE_SELECT'), '10de:25a2!'),
            (('runs', 4, 'post_input'), runs[1]['post_input']),
            (('runs', 5, 'post_input'), runs[4]['post_input']),
            (('runs', 7, 'display', 'sha256'), report.wsl.SCANOUT),
            (('runs', 8, 'raw'), runs[2]['raw']),
            (('runs', 9, 'raw'), runs[9]['raw'].replace('vulkan', 'opengl')),
            (('runs', 10, 'raw'), runs[10]['raw'].replace('keyboard', 'pointer')),
            (('runs', 11, 'raw'), runs[11]['raw'].replace('scene1\t64', 'scene1\t32')),
        ):
            with self.subTest(path=path):
                data = deepcopy(self.data)
                field = data
                for part in path[:-1]:
                    field = field[part]
                field[path[-1]] = value
                with self.assertRaises(ValueError):
                    replay_bytes(json.dumps(data).encode(), report.validate)

    def test_properties_are_minimized_and_checked(self):
        raw = b"""VK_KHR_xcb_surface : extension revision 1
GPU0:
  apiVersion = 1.2.354 (4202850)
  vendorID = 0x8086
  deviceID = 0x9a68
  deviceName = Microsoft Direct3D12 (Intel(R) UHD Graphics)
  deviceUUID = secret
  deviceType = PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU
  driverID = DRIVER_ID_MESA_DOZEN
  driverName = Dozen
  VK_KHR_swapchain : extension revision 70
  VK_KHR_external_memory_fd : extension revision 1
"""
        err = report.WARNING.encode() + b'\n'
        facts = report.inventory(raw, err)
        self.assertNotIn('secret', json.dumps(facts))
        self.assertEqual(report.check_device(facts['devices'][0]), 'intel')
        for text, diagnostic in ((raw, b'surprise'), (raw + b'  vendorID = 0x10de\n', err),
                                 (raw.replace(b'GPU0:', b'GPU2:'), err), (raw.replace(b'xcb', b'other'), err)):
            with self.assertRaises(ValueError):
                report.inventory(text, diagnostic)


if __name__ == '__main__':
    unittest.main()
