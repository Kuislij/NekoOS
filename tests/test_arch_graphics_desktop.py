"""A change in virtual hardware must not masquerade as real GPU acceleration."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import arch_graphics_test as test
import arch_vm as vm


def sample(fw):
    pci, family, driver, module = test.DEVICES[fw]
    card = dict(pci=pci, family=family, driver=driver, module=module, branch='virtual',
                boot_display='yes', model='Virtual graphics')
    row = dict(schema=1, cards=[card], free=400, nvidia_module='-', default_route=False, complete=True,
               gl=dict(renderer='llvmpipe (LLVM 22.1.1, 256 bits)', mode='software', matched=False, pci=None),
               mode='diagnostic', options=[], physical_nvidia_tested=False, can_install=False, live=False,
               kernel='7.2.7-arch1-1', firmware=fw, snapshot='2026/09/29', reasons=['virtual', 'offline'],
               secure_boot='off' if fw == 'uefi' else 'na')
    screens = dict(overview='1' * 64, drivers='2' * 64)
    if fw == 'bios':
        screens['welcome'] = '3' * 64
    return dict(entry='welcome-click' if fw == 'bios' else 'desktop-file', steps=list(test.STEPS),
                screens=screens, before='4' * 64, after='4' * 64, inventory=[row, dict(deepcopy(row), free=311)],
                poweroff=True)


class GraphicsDesktop(unittest.TestCase):
    def setUp(self):
        images = dict.fromkeys(vm.IMAGE_NAMES, '5' * 64)
        self.data = dict(schema=1, sources=dict.fromkeys(test.SOURCES, 'a' * 64), probe='b' * 64,
                         boots=[sample('bios'), sample('uefi')], images=images,
                         after=images.copy(), result='passed')

    def test_virtual_change_offline(self):
        self.assertIs(test.validate(self.data)['physical_nvidia_tested'], False)
        for row in self.data['boots'][1]['inventory']:
            row.update(secure_boot='unknown', reasons=['virtual', 'firmware', 'offline'])
        self.assertEqual(test.validate(self.data)['boots'], 2)

    def test_recorded_gpu_change_and_screen_captures(self):
        root = test.ROOT / 'docs/validation'
        data = json.loads((root / 'graphics-2026-12-30.json').read_bytes())
        self.assertEqual(test.validate(data)['cards'], ['1af4:1050', '1234:1111'])
        for fw, boot in zip(test.DEVICES, data['boots'], strict=True):
            for label, digest in boot['screens'].items():
                image = (root / f'graphics-{fw}-{label}-2026-12-30.png').read_bytes()
                self.assertEqual(hashlib.sha256(image).hexdigest(), digest)

    def test_driver_page_after_opening_the_window_again(self):
        root = test.ROOT / 'docs/validation'
        data = json.loads((root / 'graphics-reopen-2026-12-30.json').read_bytes())
        self.assertEqual(test.validate(data)['cards'], ['1af4:1050', '1234:1111'])
        image = (root / 'graphics-reopen-drivers-2026-12-30.png').read_bytes()
        self.assertEqual(hashlib.sha256(image).hexdigest(), data['boots'][1]['screens']['drivers'])

    def test_no_physical_claims_or_profile_changes(self):
        for change in (
                lambda d: d['boots'][0].update(entry='desktop-file'),
                lambda d: d['boots'][0]['steps'].remove('refresh'),
                lambda d: d['boots'][1].update(after='0' * 64),
                lambda d: d['boots'][1].update(before='0' * 64, after='0' * 64),
                lambda d: d['boots'][1]['screens'].update(drivers='1' * 64),
                lambda d: d['boots'][0].update(poweroff=1),
                lambda d: d['boots'][1].update(inventory=d['boots'][0]['inventory']),
                lambda d: d['after'].update({'system-template.img': 'f' * 64}),
                lambda d: d['sources'].pop('arch/graphics/probe.rs'),
                lambda d: d['sources'].pop('arch/graphics/scene.rs'),
                lambda d: d['sources'].pop(test.OVERLAY + test.PROGRAM + 'frames.py'),
                lambda d: d.update(sources=dict.fromkeys(test.PRE_SCENE, 'a' * 64))):
            data = deepcopy(self.data)
            change(data)
            with self.assertRaises(ValueError):
                test.validate(data)

    def test_incorrect_or_private_output(self):
        for change in (
                lambda r: r.update(physical_nvidia_tested=True),
                lambda r: r.update(can_install=0),
                lambda r: r.update(options=[{'key': 'nvidia'}]),
                lambda r: r.update(reasons=['virtual']),
                lambda r: r['cards'][0].update(driver='virtio-pci'),
                lambda r: r['cards'][0].update(model='0000:03:00.0'),
                lambda r: r['cards'][0].update(bdf='0000:03:00.0'),
                lambda r: r['gl'].update(mode='accelerated'),
                lambda r: r['gl'].update(matched=True),
                lambda r: r['gl'].update(renderer='unknown')):
            data = deepcopy(self.data)
            for row in data['boots'][0]['inventory']:
                change(row)
            with self.assertRaises(ValueError):
                test.validate(data)

    def test_no_disagreement_between_reads(self):
        self.data['boots'][0]['inventory'][1]['cards'][0]['model'] = 'Changed'
        with self.assertRaises(ValueError):
            test.validate(self.data)
