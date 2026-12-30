"""Wind has independent thresholds for the swap-chain buffer and guest desktop."""
import base64
import hashlib
from pathlib import Path
import sys
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import windows_wind_pixels as colors
import windows_wind_report as ref


def flat(lamp=False, screen=False):
    data = b''.join(bytes.fromhex('53e3ad' if lamp and k == 'lamp' else c)*25 for k, _, _, c in colors.POINTS)
    return dict(patches=base64.b64encode(data).decode(), size=[1280, 800] if screen else [640, 360],
                area=[80, 90, 640, 360] if screen else [0, 0, 640, 360], sha256='d' * 64)


def adjust(evidence, *deltas):
    raw = bytearray(base64.b64decode(evidence['patches']))
    for k, offset, delta in deltas:
        index = [row[0] for row in colors.POINTS].index(k)*75 + offset
        raw[index] += delta
    return dict(evidence, patches=base64.b64encode(raw).decode())


class WindPixels(unittest.TestCase):
    def test_exact_back_buffer_thresholds_and_comparison_to_windows(self):
        image = adjust(flat(), ('near', 0, 2), ('haze', 74, 3))
        self.assertEqual(colors.compare(image, [640, 360], False), dict(max_channel_error=3, outliers=0))
        for key in ('near', 'haze'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                colors.compare(adjust(image, (key, 0 if key == 'near' else 74, 1)), [640, 360], False)
        with self.assertRaisesRegex(ValueError, 'near'):
            colors.compare(image, [640, 360], False, reference=adjust(flat(), ('near', 0, -1)))
        with self.assertRaisesRegex(ValueError, 'lamp'):
            colors.compare(image, [640, 360], True)

    def test_guest_tolerance_is_per_patch_not_an_average(self):
        image = adjust(flat(True, True), ('sky', 0, 13), ('far', 74, 20), ('far', 10, 12))
        self.assertEqual(colors.compare(image, [640, 360], True, screen=True)['outliers'], 2)
        with self.assertRaisesRegex(ValueError, 'far'):
            colors.compare(adjust(image, ('far', 10, 1)), [640, 360], True, screen=True)
        for area in ([641, 90, 640, 360], [-1, 0, 640, 360], [False, 0, 640, 360], [0, 0, 641, 360]):
            with self.subTest(area=area), self.assertRaises(ValueError):
                colors.compare(dict(image, area=area), [640, 360], True, screen=True)
        with self.assertRaises(ValueError):
            colors.compare(dict(image, patches=image['patches'][:-4]), [640, 360], True, screen=True)

    def test_screen_coordinate_scaling_and_lossless_record(self):
        raw = bytearray(1280*800*3)
        for _, x, y, value in colors.POINTS:
            for yy in range(40 + y*4-2, 40 + y*4+3):
                pos = (yy*1280 + x*4-2)*3
                raw[pos:pos+15] = bytes.fromhex(value)*5
        ppm = b'P6\n1280 800\n255\n' + raw
        self.assertEqual(colors.compare(colors.sample(ppm), [1280, 800], False, screen=True)['max_channel_error'], 0)
        png = colors.png(ppm)
        self.assertEqual(png[:8], b'\x89PNG\r\n\x1a\n')
        self.assertEqual(zlib.decompress(png[41:]), b''.join(b'\0' + raw[i:i+3840] for i in range(0, len(raw), 3840)))
        for broken in (ppm[:-1], ppm + b' ', ppm.replace(b'255', b'127', 1), b'P6\n640 360\n255\n'):
            with self.assertRaises(ValueError):
                colors.sample(broken)

    def test_controlled_build_without_executing_binary_data(self):
        self.assertEqual(set(ref.ARCH), {'x86', 'x64'})
        self.assertEqual(len(list(ref.selectors(False))), 10)
        self.assertEqual(len(list(ref.selectors(True))), 14)
        self.assertEqual(len(ref.SOURCES), len(set(ref.SOURCES)))
        self.assertEqual(ref.SAVE, hashlib.sha256(b'Wind1:lamp=1;right=1\n').hexdigest())
        with self.assertRaises(ValueError):
            ref.manifest(b'{}')
        with self.assertRaises(ValueError):
            ref.decode(b'{"kind":"frame","kind":"done"}')
