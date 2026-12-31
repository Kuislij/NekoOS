"""Control the actual screen, not just a synthetic Windows adapter string or the back buffer."""
import base64
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_wind_guest as guest
import arch_wind_virgl_report as report
from arch_report import object_fields


class WineTrace(unittest.TestCase):
    TRACE = r'''0020:0024:trace:loaddll:build_module Loaded L"Z:\\a\\Wind9.exe" at 0000000140000000: native
0020:0024:trace:loaddll:build_module Loaded L"C:\\windows\\system32\\wined3d.dll" at 0000: builtin
0020:0038:trace:loaddll:build_module Loaded L"C:\\windows\\system32\\opengl32.dll" at 0000: builtin
0020:0024:trace:d3d:wined3d_adapter_init_gl_caps GL_VENDOR: "Mesa".
0020:0024:trace:d3d:wined3d_adapter_init_gl_caps GL_VERSION: "4.1 (Core Profile) Mesa 26.2.3-arch1.1".
0020:0038:trace:d3d:wined3d_adapter_init_gl_caps GL_RENDERER: "virgl (D3D12 (Intel(R) UHD Graphics))".
0020:0024:trace:d3d:wined3d_driver_info_init GPU maximum feature level 0xa100.
0020:0024:trace:d3d:wined3d_state_create Selected feature level WINED3D_FEATURE_LEVEL_9_3.
00d8:00da:trace:d3d:wined3d_adapter_init_gl_caps GL_RENDERER: "llvmpipe".
'''

    def test_only_the_process_that_loaded_the_exe_can_describe_the_device(self):
        info = guest.gl_driver(self.TRACE, '9')
        self.assertEqual(report.gl_device(info, 'intel', '9')['pci'], '1af4:1010')
        for change in (self.TRACE.replace('0020:0038:', '00fc:0038:'),
                       self.TRACE.replace('00d8:', '0020:'),
                       self.TRACE.replace('Wind9.exe', 'Wind11.exe'),
                       self.TRACE.replace('opengl32.dll', 'winevulkan.dll')):
            with self.assertRaises(ValueError):
                guest.gl_driver(change, '9')

    def test_wine_and_dxvk_do_not_inherit_the_graphics_workaround(self):
        for mode in ('wine', 'translated'):
            env = guest.environment(mode, '9', Path('/tmp'))
            self.assertNotIn('MESA_EXTENSION_OVERRIDE', env)
            self.assertEqual(env['WINEDEBUG'], '-all,+loaddll')


class Playback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = ROOT / 'docs/validation/wind-virgl-2026-12-31.json'
        cls.data = json.loads(path.read_bytes(), object_pairs_hook=object_fields)

    def test_supported_and_blocked_cases_have_separate_denominators(self):
        output = report.validate(self.data)
        self.assertEqual(output['completed_pairs'], 6)
        self.assertEqual(output['intervals'], 1440)
        self.assertEqual(output['frames'], 36)
        self.assertEqual(output['blocked'], [['intel', 'wine-x64-11'], ['intel', 'wine-x86-11']])
        self.assertEqual(output['color_retries'], [['intel', 'wine-x64-9'], ['intel', 'wine-x86-9']])
        self.assertFalse(output['physical_linux'])

    def check_rejected(self, changes):
        for path, replacement in changes:
            with self.subTest(path=path):
                data = deepcopy(self.data)
                field = data
                for item in path[:-1]:
                    field = field[item]
                field[path[-1]] = replacement
                with self.assertRaises(ValueError):
                    report.validate(data)

    def test_reject_substitution_aliases_and_unobserved_hardware(self):
        first = ('boots', 0, 'cases', 0)
        last = ('boots', 1, 'cases', 3)
        self.check_rejected([
            (('profile', 'physical_linux'), True),
            (('boots', 1, 'gpu'), 'intel'),
            (('boots', 1, 'poweroff'), False),
            (('boots', 0, 'seat_stopped'), False),
            (('boots', 1, 'initial_system', 'packages'), '3'*64),
            (('boots', 1, 'system', 'kernel'), '7.2.6-arch1-1'),
            (('boots', 0, 'exit_code'), 1),
            (('boots', 0, 'guest', 'opengl', 'renderer'), 'NVIDIA GeForce RTX 3050'),
            (first + ('owners', 'window', 'nodes'), []),
            (first + ('owners', 'full', 'exe'), '/usr/bin/python'),
            (last + ('runs', 1, 'graphics', 'driver', 'renderer'), 'virgl (D3D12 (Intel(R) UHD Graphics))'),
            (last + ('runs', 0, 'trial', 'launch', 'files', 'Wind11.exe'), '1'*64),
            (last + ('runs', 0, 'trial', 'exit', 'implementation', 'loader'), ['dxgi.dll:native']),
            (last + ('runs', 1, 'trial', 'exit', 'save'), '2'*64),
        ])

    def test_no_retry_for_missing_frames_arbitrary_corruption_or_global_override(self):
        first = ('boots', 0, 'cases', 0)
        original = self.data['boots'][0]['cases'][0]['control']
        patch = bytearray(base64.b64decode(original['view']['screen']['patches']))
        patch[-1] ^= 0x7f
        self.check_rejected([
            (first + ('control', 'view', 'screen', 'patches'), base64.b64encode(patch).decode('ascii')),
            (first + ('control', 'stopped', 'buffer', 'patches'), original['view']['screen']['patches']),
            (first + ('control', 'stopped', 'override'), report.LINEAR),
            (first + ('runs', 0, 'graphics', 'override'), None),
            (first + ('runs', 1, 'trial', 'views', 'again', 'screen', 'patches'), original['view']['screen']['patches']),
            (('boots', 1, 'cases', 0, 'runs', 0, 'graphics', 'override'), report.LINEAR),
        ])

    def test_unsupported_is_specific_to_a_measured_limit(self):
        block = ('boots', 0, 'cases', 2)
        self.check_rejected([
            (block + ('control', 'stopped', 'error'), 'input timeout'),
            (block + ('control', 'stopped', 'driver', 'maximum'), '0xb100'),
            (block + ('control', 'stopped', 'driver', 'selected'), '11'),
            (block + ('control', 'stopped', 'exit', 'code'), 0),
            (block + ('runs',), [{}]),
            (('boots', 1, 'cases', 2, 'runs'), []),
        ])
