"""Controls for the signed dual-ABI GPU profile and the boot gate."""
import base64
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_driver_kit as kit
import arch_render_kit as render


class DriverKits(unittest.TestCase):
    def test_require_the_four_modules_both_abis_and_integrated_graphics_per_kernel(self):
        for stamp in (kit.BASE, kit.NEXT):
            kernel = kit.PROFILES[stamp]['kernel']
            files = kit.tracked(kernel)
            self.assertEqual(len(files['nvidia-open']), 4)
            self.assertEqual(len([s for s in files['nvidia-utils'] if '/firmware/' in s]), 4)
            self.assertTrue(all('/' + kernel + '/' in s for s in files['linux'] + files['nvidia-open']))
            self.assertTrue(any('/i915.ko.' in s for s in files['linux']))
            for name in ('nvidia-utils', 'mesa', 'vulkan-intel', 'libglvnd', 'vulkan-icd-loader'):
                paths = ['usr/lib32/' + p.removeprefix('usr/lib/') for p in files[name]
                         if p.startswith('usr/lib/') and '/firmware/' not in p]
                self.assertEqual(files['lib32-' + name], paths)
            with self.assertRaises(ValueError):
                kit.validate(dict(snapshot=stamp, packages={}, repos={}), stamp)

    def test_signed_tree_rejects_missing_or_ambiguous_checksums(self):
        raw = b'./usr/lib/libGLX.so.0.0.0 time=123 size=42 sha256digest=' + b'c'*64 + b'\n'
        name = 'usr/lib/libGLX.so.0.0.0'
        self.assertEqual(kit.file_digests(raw, [name]), {name: 'c'*64})
        for bad in (raw[:-3], raw + raw, raw.replace(b'/lib/', b'/lib32/'),
                    raw.replace(b'sha256digest=', b'other='), raw.replace(b'./usr/', b'/usr/')):
            with self.assertRaises(ValueError):
                kit.file_digests(bad, [name])

    def test_large_driver_takes_a_separate_bound_and_the_frame_kit_stays_small(self):
        signature = base64.b64encode(b'a'*128).decode('ascii')
        line = f'nvidia-utils|329970574|615.71.09-1|extra|{"e"*64}|nvidia-utils-1.pkg.tar.zst|{signature}'
        table = render.package_rows(line, 512 * 1024**2)
        self.assertEqual(table['nvidia-utils'][0]['download'], 329970574)
        with self.assertRaises(ValueError):
            render.resolve(line)
        for bad in (line + '\n' + line, line.replace('extra', 'unverified'), line.replace('329970574', '536870912'),
                    line.replace('nvidia-utils-1.', '../nvidia-utils-1.'), line.replace(signature, 'AAAA')):
            with self.assertRaises(ValueError):
                render.package_rows(bad, 512 * 1024**2)

    def test_existing_medium_is_preserved(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            image = path / 'drivers.iso'
            image.write_bytes(b'keep')
            with self.assertRaises(ValueError):
                kit.prepare(path, path)
            self.assertEqual(image.read_bytes(), b'keep')
