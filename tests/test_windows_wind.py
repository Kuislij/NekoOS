"""Wind has independent thresholds for the swap-chain buffer and guest desktop."""
import base64
import copy
import hashlib
from pathlib import Path
import sys
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / 'docs/validation'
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


class WindReference(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reference = ref.decode((EVIDENCE / 'wind-windows-2026-12-30.json').read_bytes())

    def test_windows_reference_includes_hardware_and_warp_with_no_claim_of_display(self):
        checked = ref.validate(self.reference)
        self.assertEqual((checked['launches'], checked['frames'], checked['pixels']), (28, 84, 23100))
        self.assertEqual((checked['intervals'], checked['occluded']), (3360, 2880))
        self.assertFalse(checked['hardware_output'] or checked['played_audio'] or checked['real_alt_tab'])
        self.assertEqual(checked['max_channel_error'], 0)
        for stage, expected in self.reference['png'].items():
            png = (EVIDENCE / f'wind-windows-{stage}-2026-12-30.png').read_bytes()
            self.assertEqual(hashlib.sha256(png).hexdigest(), expected)
            w, h = ref.size(stage, self.reference['display'])
            raw = zlib.decompress(png[41:])
            self.assertEqual(len(raw), (w*3 + 1)*h)
            self.assertEqual(set(raw[::w*3+1]), {0})
            pixels = b''.join(raw[i+1:i+w*3+1] for i in range(0, len(raw), w*3+1))
            self.assertEqual(colors.sample(f'P6\n{w} {h}\n255\n'.encode() + pixels),
                             self.reference['runs']['x64-12-reference']['frames'][stage])

    def test_swapped_api_source_or_bad_reference_fails(self):
        key = 'x86-9-reference'
        for fields, value in [
            (('kit',), '{}'), (('host', 'devices', 0, 'driver'), '1.2.3.4'),
            (('host', 'samples', key, 0, 'save'), 'a'*64), (('host', 'samples', key, 1, 'exe'), 'b'*64),
            (('sources', ref.FIXTURES + 'wind.cpp'), '8'*64), (('runs', key, 'frames', 'input'), flat()),
            (('runs', key, 'frames', 'again', 'sha256'), '2'*64), (('runs', key, 'logs', 1), '{}\n'),
            (('display', 0), 800), (('runs', 'x64-11-reference-nvidia'), self.reference['runs']['x64-11-reference-warp'])
        ]:
            changed = copy.deepcopy(self.reference)
            obj = changed
            for field in fields[:-1]:
                obj = obj[field]
            obj[fields[-1]] = value
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                ref.validate(changed)

    def test_changing_events_even_with_matching_hash_is_detected(self):
        key = 'x64-12-reference'
        for old, new in [
            ('"bits":64', '"bits":32'), ('"api":12', '"api":11'), ('"focus_test":"private"', '"focus_test":"desktop"'),
            ('"losses":1', '"losses":0'), ('"lamp":1', '"lamp":0'), ('"clicks":1', '"clicks":2'),
            ('"save_us":', '"missing":'), ('"audio"', '"silent"'), ('"interval_us":[', '"interval_us":[0,'),
            ('"present":142213121', '"present":-1'), (r'\u0444', r'\u0061'), ('"done"', '"quit"')
        ]:
            changed = copy.deepcopy(self.reference)
            log = changed['runs'][key]['logs'][0]
            self.assertIn(old, log)
            log = log.replace(old, new, 1)
            changed['runs'][key]['logs'][0] = log
            changed['host']['samples'][key][0]['log'] = ref.sha(log.encode())
            with self.subTest(old=old), self.assertRaises(ValueError):
                ref.validate(changed)
