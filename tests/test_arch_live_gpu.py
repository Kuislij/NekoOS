"""Replay both ABIs and reject mismatched virtual GPU evidence."""
import copy
import hashlib
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest import mock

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
            value['system']['outputs'] = copy.deepcopy(gpu.scenes.VIRTIO_OUTPUTS)
        system = manual['system']
        helper = system['helpers']['32']
        self.graphics = dict(probe=system['helpers']['64'], sources={gpu.ui.OUTPUTS: digest('connector probe')})
        self.frames = gpu.ui.OVERLAY + gpu.ui.PROGRAM + 'frames.py'
        self.graphics['sources'][self.frames] = '34b0ca056c15cd66370b30b33c0b79a9f44d7d93b9696df5b95e67ce5d18a3d0'
        self.stamp = dict(commit='c' * 40, sha256=digest('stamp'))
        refused = dict(schema=1, interactive=True, requested='nvidia-prime', system=system,
                       cases=[dict(bits=b, api=a, reason='prime-guest', status='unavailable')
                              for b, a in gpu.scenes.CASES], physical_verified=False)
        images = {'vmlinuz-linux': gpu.VMLINUZ, 'initramfs-linux.img': digest('initrd')}
        self.record = dict(boot=dict(efi=images, iso=images.copy(), early=gpu.INIT_FILES),
                           sources={k: digest(k) for k in gpu.SOURCES}, probe32=helper,
                           accelerator=system['environment'], automatic=automatic,
                           interactive={'auto': manual, 'nvidia-prime': refused},
                           refusal=dict(refused, interactive=False),
                           installations={mode: dict(packages=gpu.PACKAGES, probe32=helper,
                                                     files=gpu.drivers.FILES[gpu.kit.BASE], extra=dict(gpu.EXTRA))
                                          for mode in arch_iso.MODES},
                           screens={k: digest(k) for k in gpu.scenes.SCREENS + ('prime', 'save', 'save-usb')},
                           scanout={k: 9 for k in gpu.scenes.SCREENS[1:-1]},
                           fallback={fw: dict(menu=digest(fw), desktop=digest('desktop'), poweroff=True,
                                              stamp=self.stamp, blacklist=gpu.BLACKLIST) for fw in gpu.FIRMWARES})

        self.record['export_sha256'] = gpu.export_digest(self.stamp, self.record['interactive'])
        self.record['usb'] = {'frames.json': self.record['export_sha256'], 'before.txt': gpu.SENTINEL_SHA}

    def test_signed_boot_files_match_the_reviewed_driver_trial(self):
        ref = json.loads((ROOT / 'docs/validation/driver-update-2026-12-30.json').read_bytes())
        files = ref['kit']['profiles'][gpu.kit.BASE]['files']
        self.assertEqual(gpu.VMLINUZ, files[f'usr/lib/modules/{gpu.KERNEL}/vmlinuz'])
        early = {name: files[name] for name in gpu.EARLY}
        self.assertEqual(len(early), 11)
        self.assertEqual(gpu.INIT_FILES, hashlib.sha256(gpu.kit.encode(early)).hexdigest())

    def test_hybrid_mbr_has_exactly_one_bounded_efi_partition(self):
        sector = bytearray(512)
        sector[510:] = b'\x55\xaa'
        sector[466] = 0xef
        struct.pack_into('<II', sector, 470, 103, 27)
        self.assertEqual(gpu.efi_offset(sector, 130 * 512), 103 * 512)
        extra = sector.copy()
        extra[450] = 0xef
        for data, size in ((sector, 130 * 512 - 1), (extra, 130 * 512), (sector[:500], 0),
                           (bytes(510) + b'\x55\xaa', 100 * 512)):
            with self.assertRaises(ValueError):
                gpu.efi_offset(data, size)

    def test_fallback_prepares_an_isolated_qmp_socket_before_boot(self):
        with tempfile.TemporaryDirectory() as work, mock.patch.object(
                arch_iso, 'qemu_command', side_effect=RuntimeError('test stop')) as command:
            with self.assertRaisesRegex(RuntimeError, 'test stop'):
                gpu.fallback('test.iso', work, None, None, True, 900, self.stamp)
            iso, hidden, usb, firmware, socket = command.call_args.args
            self.assertEqual((iso, hidden, usb, firmware), ('test.iso', True, True, None))
            self.assertEqual(socket.parent.parent, Path(work))
            self.assertFalse(socket.parent.exists())

    def test_virtual_scenes_do_not_certify_an_rtx(self):
        result = gpu.validate(self.record, self.graphics, self.stamp, arch_iso.MODES)
        self.assertEqual((result['software_scenes'], result['timed_frames'], result['signed_files']), (8, 960, 39))
        self.assertFalse(result['gpu_verified'])

    def test_return_needs_new_frame_times_screen_and_usb_export(self):
        self.graphics['sources'][self.frames] = digest('new frame comparison')
        with self.assertRaises(ValueError):
            gpu.validate(self.record, self.graphics, self.stamp, arch_iso.MODES)
        runs = self.record['interactive']
        last = runs['return'] = copy.deepcopy(runs['auto'])
        for row in last['cases']:
            row['frame_ns'].reverse()
        self.record['screens']['return'] = digest('returned')
        for name in gpu.scenes.SCREENS[1:-1]:
            self.record['screens']['return-' + name] = digest('screen after ' + name)
            self.record['scanout']['return-' + name] = 9
        self.record['export_sha256'] = self.record['usb']['frames.json'] = gpu.export_digest(self.stamp, runs)
        result = gpu.validate(self.record, self.graphics, self.stamp, arch_iso.MODES)
        self.assertEqual((result['software_scenes'], result['timed_frames']), (12, 1440))
        self.assertFalse(result['gpu_verified'])
        for change in (
                lambda d: d['scanout'].update({'return-opengl32': 8}),
                lambda d: d['screens'].pop('return'),
                lambda d: d['usb'].update({'frames.json': digest('prior export')})):
            wrong = copy.deepcopy(self.record)
            change(wrong)
            with self.assertRaises(ValueError):
                gpu.validate(wrong, self.graphics, self.stamp, arch_iso.MODES)
        last['cases'][0] = runs['auto']['cases'][0]
        self.record['export_sha256'] = self.record['usb']['frames.json'] = gpu.export_digest(self.stamp, runs)
        with self.assertRaisesRegex(ValueError, 'Reused initial frame times'):
            gpu.validate(self.record, self.graphics, self.stamp, arch_iso.MODES)

    def test_incomplete_or_mixed_runs_are_rejected(self):
        for keys, change in (
                (('boot', 'early'), digest('omitted NVIDIA')),
                (('boot', 'iso', 'vmlinuz-linux'), digest('other kernel')),
                (('boot', 'efi', 'initramfs-linux.img'), digest('different EFI')),
                (('probe32',), self.graphics['probe']),
                (('export_sha256',), digest('unrelated report')),
                (('usb', 'before.txt'), digest('overwritten')),
                (('usb', 'frames.json'), digest('bad copy')),
                (('automatic', 'system', 'packages', 'lib32-nvidia-utils'), 'different'),
                (('automatic', 'system', 'environment'), 'none'),
                (('automatic', 'system', 'outputs', 'ports', 0, 'state'), 'off'),
                (('interactive', 'auto', 'system', 'outputs', 'ports', 0, 'kind'), 'panel'),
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
