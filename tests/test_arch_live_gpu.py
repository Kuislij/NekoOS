"""Replay both ABIs and reject mismatched virtual GPU evidence."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_iso
import arch_live_gpu as gpu


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


class LiveGPU(unittest.TestCase):
    def setUp(self):
        old = json.loads((ROOT / 'docs/validation/render-2026-12-30.json').read_bytes())
        manual, automatic = [entry['measurement'] for entry in old['boots'][1:3]]
        for value in (manual, automatic):
            value['system']['packages'] = gpu.versions()
        system = manual['system']
        helper = system['helpers']['32']
        self.graphics = dict(probe=system['helpers']['64'])
        self.stamp = dict(commit='c' * 40, sha256=digest('stamp'))
        refused = dict(schema=1, interactive=True, requested='nvidia-prime', system=system,
                       cases=[dict(bits=b, api=a, reason='prime-guest', status='unavailable')
                              for b, a in gpu.scenes.CASES], physical_verified=False)
        self.record = dict(sources={k: digest(k) for k in gpu.SOURCES}, probe32=helper,
                           accelerator=system['environment'], automatic=automatic,
                           interactive={'auto': manual, 'nvidia-prime': refused},
                           refusal=dict(refused, interactive=False),
                           installations={mode: dict(packages=gpu.PACKAGES, probe32=helper,
                                                     files=gpu.drivers.FILES[gpu.kit.BASE], extra=dict(gpu.EXTRA))
                                          for mode in arch_iso.MODES},
                           screens={k: digest(k) for k in gpu.scenes.SCREENS + ('prime', 'save')},
                           scanout={k: 9 for k in gpu.scenes.SCREENS[1:-1]},
                           fallback={fw: dict(menu=digest(fw), desktop=digest('desktop'), poweroff=True,
                                              stamp=self.stamp, blacklist=gpu.BLACKLIST) for fw in gpu.FIRMWARES})

        self.record['export_sha256'] = gpu.export_digest(self.stamp, self.record['interactive'])

    def test_virtual_scenes_do_not_certify_an_rtx(self):
        result = gpu.validate(self.record, self.graphics, self.stamp, arch_iso.MODES)
        self.assertEqual((result['software_scenes'], result['timed_frames'], result['signed_files']), (8, 960, 39))
        self.assertFalse(result['gpu_verified'])

    def test_incomplete_or_mixed_runs_are_rejected(self):
        for keys, change in (
                (('probe32',), self.graphics['probe']),
                (('export_sha256',), digest('unrelated report')),
                (('automatic', 'system', 'packages', 'lib32-nvidia-utils'), 'different'),
                (('automatic', 'system', 'environment'), 'none'),
                (('interactive', 'auto', 'cases', 3, 'mode'), 'observed'),
                (('interactive', 'auto', 'cases', 2, 'input'), 'synthetic'),
                (('interactive', 'nvidia-prime', 'requested'), 'auto'),
                (('refusal', 'cases', 1, 'reason'), 'window'),
                (('installations', 'bios-usb', 'files'), digest('other firmware')),
                (('installations', 'uefi-usb', 'extra', 'usr/lib32/libnvidia-ml.so.1'), digest('other NVML')),
                (('fallback', 'uefi', 'blacklist'), 'nomodeset'),
                (('fallback', 'bios', 'stamp'), dict(self.stamp, commit='a'*40)),
                (('scanout', 'vulkan32'), 8), (('screens', 'prime'), digest('results'))):
            data = copy.deepcopy(self.record)
            node = data
            for key in keys[:-1]:
                node = node[key]
            node[keys[-1]] = change
            with self.subTest(keys=keys), self.assertRaises((ValueError, RuntimeError)):
                gpu.validate(data, self.graphics, self.stamp, arch_iso.MODES)
