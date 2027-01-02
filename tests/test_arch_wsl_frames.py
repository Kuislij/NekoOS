"""Replay the private WSL trial. No subprocess, display or driver is needed."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_wsl_frames as lab
from arch_report import replay_bytes
import arch_wsl_report as report

VALIDATION = ROOT / 'docs/validation'


class WSLFrames(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (VALIDATION / 'wsl-opengl-2026-12-31.json').read_bytes()
        cls.data = json.loads(cls.raw)

    def test_no_driver_or_program_is_needed_for_replay(self):
        with patch.object(lab.sp, 'Popen', side_effect=AssertionError('unexpected process')):
            summary = replay_bytes(self.raw, report.validate)
        self.assertFalse(summary['physical_linux'])
        self.assertEqual(summary['runs'], 16)
        self.assertEqual(summary['selected']['nvidia'], 'nvidia')
        self.assertEqual(summary['selected']['intel'], 'intel')
        self.assertFalse(summary['missing_matched'])
        self.assertEqual(summary['submissions']['cpu'], 0)
        self.assertGreater(summary['submissions']['nvidia'], 0)
        self.assertEqual(set(summary['median']), {'cpu', 'nvidia', 'intel'})
        old = json.loads((VALIDATION / 'render-outputs-2026-12-30.json').read_bytes())
        self.assertEqual(old['probe'], self.data['probe'])

    def test_xe_and_prior_helpers_are_bound_to_matching_probe_sources(self):
        names = ('arch/graphics/scene.rs', 'arch/graphics/scene/usage.rs')
        inputs = (*names, 'arch/graphics/probe.rs', report.ui.NVML, *report.ui.WINDOW_INPUTS)
        current = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in inputs}
        self.assertEqual(report.reviewed_helpers(current), report.WINDOW_HELPERS)
        self.assertEqual(report.WINDOW_HELPERS['64'], report.PROBE)
        xe = json.loads((VALIDATION / 'render-return-2027-01-02.json').read_bytes())['sources']
        self.assertEqual(report.reviewed_helpers(xe), report.XE_HELPERS)
        for key in inputs:
            for replacement in (None, 'f' * 64):
                changed = dict(current)
                if replacement:
                    changed[key] = replacement
                else:
                    del changed[key]
                with self.subTest(key=key, replacement=replacement), self.assertRaises(ValueError):
                    report.reviewed_helpers(changed)
        self.assertEqual(report.reviewed_helpers(self.data['sources']), report.LEGACY_HELPERS)
        self.assertNotEqual(report.PROBE, self.data['probe'])
        for name in names:
            altered = deepcopy(self.data)
            altered['sources'][name] = current[name]
            with self.assertRaises(ValueError):
                report.validate(altered)
        altered = deepcopy(self.data)
        altered['probe'] = report.PROBE
        with self.assertRaises(ValueError):
            report.validate(altered)

    def test_only_successful_submissions_on_dxg(self):
        raw = (b'[pid  1234] ioctl(5</dev/dxg>, 0xc180470f, 0x7ab) = 0\n'
               b'ioctl(8</dev/dxg>, 0xc0384734, 0x7ac)    = 0\n'
               b'ioctl(8</dev/dxg>, 0xc0384734, 0x7ad) = -1 EINVAL (Invalid argument)\n'
               b'ioctl(5</dev/dxg>, 0xc180470f, 0x7ae) = 1\n'
               b'ioctl(5</dev/else>, 0xc180470f, 0x7af) = 0\n'
               b'ioctl(5</dev/dxg>, 0xc038470a, 0x7af) = 0\n')
        self.assertEqual(lab.counters(raw), {'submit': 1, 'hardware_queue': 1})
        self.assertEqual(lab.counters(b''), {'submit': 0, 'hardware_queue': 0})

    def test_an_adapter_request_does_not_override_observed_device(self):
        runs = self.data['runs']
        wrong = runs[3]['raw'].replace('D3D12 (NVIDIA', 'D3D12 (Intel')
        for path, value in (
            (('network',), True),
            (('physical_linux',), True),
            (('host_display',), 0),
            (('platform', 'bridge'), {}),
            (('probe',), 'a'*64),
            (('runs', 1, 'post_input'), runs[0]['post_input']),
            (('runs', 2, 'selectors'), runs[3]['selectors']),
            (('runs', 3, 'post_input', 'submit'), True),
            (('runs', 3, 'raw'), wrong),
            (('runs', 3, 'raw'), runs[3]['raw'].replace('pointer', 'synthetic')),
            (('runs', 3, 'display', 'sha256'), 'b'*64),
            (('runs', 4, 'request'), 'intel'),
            (('runs', 5, 'post_input'), runs[2]['post_input']),
            (('runs', 8, 'post_input'), runs[3]['post_input']),
            (('runs', 9, 'raw'), runs[3]['raw']),
            (('runs', -1, 'selectors'), runs[3]['selectors']),
            (('runs',), runs[:-1]),
        ):
            with self.subTest(path=path):
                data = deepcopy(self.data)
                target = data
                for field in path[:-1]:
                    target = target[field]
                target[path[-1]] = value
                with self.assertRaises(ValueError):
                    replay_bytes(json.dumps(data).encode(), report.validate)

    def test_visible_pixels_and_xwd_layout(self):
        png = (VALIDATION / 'wsl-opengl-2026-12-31.png').read_bytes()
        w, h = lab.display.SIZE
        self.assertEqual(struct.unpack_from('>2I', png, 16), (w, h))
        self.assertEqual(png[37:41], b'IDAT')
        stride = 3*w + 1
        raw = zlib.decompressobj().decompress(png[41:-16], stride*h + 1)
        self.assertEqual(len(raw), stride*h)
        self.assertFalse(any(raw[::stride]))
        rgb = b''.join(raw[i+1:i+stride] for i in range(0, len(raw), stride))
        expected = b'P6\n1280 800\n255\n' + rgb
        self.assertEqual(hashlib.sha256(expected).hexdigest(), report.SCANOUT)
        self.assertEqual(lab.render.frame(expected), ((w, h), 416, 274))
        header = struct.pack('>25I', 160, 7, 2, 24, w, h, 0, 0, 32, 0, 32, 32, w*4, 4,
                             0xff0000, 0xff00, 0xff, 8, 256, 256, w, h, 0, 0, 0)
        pixels = bytearray(w*h*4)
        for pos in range(3):
            pixels[pos::4] = rgb[2-pos::3]
        data = header + bytes(60 + 12*256) + pixels
        self.assertEqual(lab.display.decode(data), expected)
        for bad in (b'', data[:-1], data+b'\x00', data[:8]+bytes(4)+data[12:]):
            with self.assertRaises(ValueError):
                lab.display.decode(bad)


if __name__ == '__main__':
    unittest.main()
