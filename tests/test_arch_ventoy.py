"""Ventoy QA must not accept physical media or infer the active build from the menu."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT / 'tools'))
import arch_ventoy as vt
import arch_ventoy_stage as stage
from test_arch_live_report import example


def sample():
    disks = example()['internal_gpt']
    base = disks['modes']['uefi-usb']
    files = {key: dict(commit=str(i) * 40, sha256=str(i) * 64, stamp=hex(i + 9)[2:] * 64, size=2048 * i)
             for i, key in enumerate(('recovery', 'testing', 'replacement'), 1)}
    writes = [dict(action=k, recovery=files['recovery']['sha256'], testing=files[v]['sha256'],
                   boot_sha256='0' * 64, poweroff=True) for k, v in [('create', 'testing'), ('replace', 'replacement')]]
    boots = []
    for case, name in zip(vt.CASES, vt.ORDER):
        item = files[name]
        identity = dict(commit=item['commit'], sha256=item['sha256'], source='manifest')
        shots = dict(menu='d' * 64, normal='e' * 64, desktop='f' * 64)
        if name == 'replacement':
            identity.update(stamp=item['stamp'], source='embedded')
            shots['build'] = '8' * 64
        boots.append(dict(case=case, identity=identity, screens=shots, internal=deepcopy(base),
                          poweroff=True, clean_home=True, xfce=True, firmware='uefi', live='overlay', menu='normal'))
    images = dict.fromkeys(vt.vm.IMAGE_NAMES, '9' * 64)
    return dict(schema=1, result='passed', ventoy=stage.VERSION, archive=stage.ARCHIVE,
                physical=False, secure_boot='not-tested', sources=dict.fromkeys(vt.SOURCES, 'a' * 64),
                images=images, after=images.copy(), files=files, fixtures=disks['fixtures'],
                usb=dict(bytes=stage.CAPACITY, table='gpt', filesystem='exfat', names=list(stage.NAMES)),
                writes=writes, boots=boots)


class VentoyReport(unittest.TestCase):
    def test_published_menu_build_panel_and_independent_direct_boot_match(self):
        root = ROOT / 'docs/validation'
        data = json.loads((root / 'ventoy-2026-12-30.json').read_bytes())
        result = vt.validate(data)
        direct = json.loads((root / 'live-build-info-2026-12-30.json').read_bytes())
        self.assertEqual(result['tested_commits'][2], direct['build_info']['modes']['uefi-usb']['commit'])
        self.assertEqual(data['files']['replacement']['sha256'], direct['iso_sha256'])
        self.assertEqual(data['files']['replacement']['stamp'], direct['build_info']['modes']['uefi-usb']['sha256'])
        self.assertEqual([b['identity']['source'] for b in data['boots']],
                         ['manifest', 'manifest', 'embedded', 'manifest'])
        for i, key, label in ((0, 'menu', 'recovery'), (2, 'menu', 'testing'),
                              (2, 'normal', 'normal'), (2, 'build', 'build')):
            image = (root / f'ventoy-{label}-2026-12-30.png').read_bytes()
            self.assertEqual(hashlib.sha256(image).hexdigest(), data['boots'][i]['screens'][key])
            self.assertEqual(image[:8], b'\x89PNG\r\n\x1a\n')
            if key != 'build':
                self.assertEqual([int.from_bytes(image[p:p + 4], 'big') for p in (16, 20)], [1024, 768])

    def test_full_selection_and_readback(self):
        result = vt.validate(sample())
        self.assertEqual((result['boots'], result['gpt_checks'], result['udisks_denials']), (4, 12, 24))
        self.assertEqual(result['tested_commits'], ['1' * 40, '2' * 40, '3' * 40, '1' * 40])
        self.assertIs(result['physical'], False)

    def test_partial_runs_or_inconsistent_builds_are_rejected(self):
        for defect in (
                lambda d: d.update(schema=True), lambda d: d.update(physical=True),
                lambda d: d.update(secure_boot='passed'), lambda d: d.update(archive='8' * 64),
                lambda d: d['files']['replacement'].update(size=2049),
                lambda d: d['files']['replacement'].update(commit='2' * 40),
                lambda d: d['writes'][1].update(boot_sha256='9' * 64),
                lambda d: d['writes'][1].update(recovery='2' * 64),
                lambda d: d['writes'][1].update(testing='2' * 64),
                lambda d: d['boots'].pop(), lambda d: d['boots'].reverse(),
                lambda d: d['boots'][0].update(clean_home=1), lambda d: d['boots'][1].update(xfce=False),
                lambda d: d['boots'][2].update(poweroff=1), lambda d: d['boots'][3].update(firmware='bios'),
                lambda d: d['boots'][0].update(menu='grub2'),
                lambda d: d['boots'][1]['identity'].update(sha256='3' * 64),
                lambda d: d['boots'][1]['identity'].update(commit='4' * 40),
                lambda d: d['boots'][2]['identity'].update(stamp='f' * 64),
                lambda d: d['boots'][2]['identity'].update(source='manifest'),
                lambda d: d['boots'][2]['screens'].pop('build'),
                lambda d: d['boots'][0]['internal']['qmp']['sata'].update(wr_operations=1),
                lambda d: d['boots'][2]['internal']['after_sha256'].update(nvme='0' * 64),
                lambda d: d['boots'][3]['internal']['access'].pop('virtio'),
                lambda d: d['after'].update({'system-template.img': '3' * 64}),
                lambda d: d['sources'].pop('tools/arch_ventoy_stage.py')):
            data = sample()
            defect(data)
            with self.subTest(change=defect), self.assertRaises((ValueError, KeyError)):
                vt.validate(data)

    def test_do_not_guess_a_menu_or_pass_an_untrusted_commit_to_the_guest(self):
        self.assertIsNone(vt.menu_state(b'P6\n'))
        self.assertIsNone(vt.menu_state(b'P6\n1024 768\n255\n' + bytes(3 * 1024 * 768)))
        bad = stage.Bundle(Path('unused'), 'a' * 39 + ';', 'b' * 64, 'c' * 64, 2048)
        with patch.object(vt.ui, 'line') as send, self.assertRaises(ValueError):
            vt.running(None, {'testing': bad})
        send.assert_not_called()


@unittest.skipUnless(sys.platform == 'linux', 'Only Linux stages virtual drives')
class VentoyFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def test_installer_hash_and_guest_only_script(self):
        subprocess.run(['bash', '-n'], input=stage.GUEST, text=True, check=True)
        invalid = self.folder / 'source'
        output = self.folder / 'archive.raw'
        invalid.write_bytes(b'wrong')
        with self.assertRaisesRegex(ValueError, 'length'):
            stage.installer(invalid, output)
        with patch.object(stage, 'ARCHIVE_BYTES', 5):
            with self.assertRaisesRegex(ValueError, 'checksum'):
                stage.installer(invalid, output)
            self.assertFalse(output.exists())
            with patch.object(stage, 'ARCHIVE', hashlib.sha256(b'wrong').hexdigest()):
                stage.installer(invalid, output)
                self.assertEqual(output.read_bytes(), b'wrong' + bytes(507))
                with self.assertRaises(FileExistsError):
                    stage.installer(invalid, output)
        self.assertLess(stage.GUEST.index('test "$(cat /sys/class/dmi/id/product_serial)'),
                        stage.GUEST.index('Ventoy2Disk.sh -i'))
        self.assertEqual(stage.GUEST.count('Ventoy2Disk.sh'), 1)

    def test_no_existing_or_linked_media_even_if_file_is_the_correct_size(self):
        usb = stage.Medium(self.folder)
        usb.check(empty=True)
        with self.assertRaises(FileExistsError):
            stage.Medium(self.folder)
        other = self.folder / 'other'
        usb.path.rename(other)
        usb.path.hardlink_to(other)
        with self.assertRaises(RuntimeError):
            usb.check()
        usb.path.unlink()
        with usb.path.open('xb') as f:
            f.truncate(stage.CAPACITY)
        with self.assertRaises(ValueError):
            usb.check()
        usb.path.unlink()
        usb.path.symlink_to(other)
        with self.assertRaises(RuntimeError):
            usb.check()
        self.assertEqual(other.stat().st_size, stage.CAPACITY)
        with self.assertRaises(RuntimeError):
            stage.attach_readonly('install', Path('/dev/null'))

    def test_only_provisioning_uses_a_host_kernel_and_only_virtual_files_are_writable(self):
        disk = self.folder / 'root.qcow2'
        disk.touch()
        archive = self.folder / 'setup'
        archive.write_bytes(bytes(512))
        medium = stage.Medium(self.folder)
        cmd = stage.writer_command(self.folder, 'grub', disk, medium, {'install': archive})
        self.assertIn('root=/dev/vda3 ', cmd[cmd.index('-append') + 1])
        self.assertEqual(cmd[cmd.index('-nic') + 1], 'none')
        self.assertEqual(sum('readonly=on' in arg and str(archive) in arg for arg in cmd), 1)
        self.assertEqual(sum(medium.serial in arg for arg in cmd), 2)
        with patch.object(vt.vm, 'uefi_firmware', return_value=(self.folder / 'code', self.folder / 'vars')):
            boot, _ = vt.boot_command(medium, self.folder, [])
        self.assertFalse({'-append', '-kernel', '-initrd'} & set(boot))
        self.assertIn('usb-storage,drive=live,removable=on,bootindex=1', boot)
        self.assertEqual(boot[boot.index('-nic') + 1], 'none')
        self.assertFalse(any('file=/dev/' in arg for arg in boot))
        with medium.path.open('r+b') as f:
            f.write(b'already staged')
        with self.assertRaises(ValueError):
            medium.check(empty=True)
