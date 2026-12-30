"""The isolated trial must distinguish GPU use, CPU fallback, and missing measurements."""
import copy
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_inventories
import arch_video_bench as bench
import arch_video_report as report
import arch_video_test as trial


class CodecMeasurements(unittest.TestCase):
    def test_cpu_control_has_neither_wsl_files_nor_a_device_nor_host_output(self):
        with tempfile.TemporaryDirectory() as name:
            args = trial.sandbox(Path('/private/image'), Path(name), 'cpu')
        self.assertIn('--unshare-all', args)
        self.assertIn('--clearenv', args)
        self.assertIn('--die-with-parent', args)
        self.assertNotIn('--bind', args)
        self.assertNotIn('--dev-bind', args)
        self.assertNotIn('--ro-overlay', args)
        self.assertNotIn('/dev/dxg', args)
        self.assertNotIn('/usr/lib/wsl/lib', args)
        self.assertEqual(args[args.index('--ro-bind') + 1], '/private/image')
        self.assertEqual(args[-1], 'cpu')
        self.assertEqual(report.BASE, arch_inventories.base.BASE)

    def test_unknown_sensor_data_is_not_counted_as_idle(self):
        self.assertEqual(bench.parse_sample('0, 7, 11.93, 52.40\n'), [0, 7, 11930, 52400])
        self.assertEqual(bench.parse_sample('[Unknown Error], N/A, nan, 9999'), [None] * 4)
        self.assertIsNone(bench.parse_sample('10, 10'))
        self.assertIsNone(report.peak(dict(samples=[[5, 0, None, 1000, None]]), 2))
        self.assertEqual(report.peak(dict(samples=[[5, 0, None, 1000, None]]), 1), 0)

    def test_gpu_energy_excludes_gaps_and_unobserved_endpoints(self):
        data = dict(cpu_us=50000, wall_us=2200000, samples=[
            [120, 0, 4, 10000, 54000], [320, 0, 3, 14000, 54000],
            [520, 0, 4, None, 54000], [720, 0, None, 4000, 52000],
            [1900, 0, 3, 10000, 54000], [2100, 0, 4, 12000, 54000]])
        report.cost(data, True)
        self.assertEqual(report.power(data), dict(observed_j=4.6, covered_ms=400))
        self.assertEqual(report.power(dict(samples=[])), dict(observed_j=None, covered_ms=0))
        for change in (dict(cpu_us=False), dict(wall_us=310000), dict(samples=data['samples'][::-1]),
                       dict(samples=[[20, 1, 200, 1, 1]])):
            with self.assertRaises(ValueError):
                report.cost(dict(data, **change), True)
        with self.assertRaises(ValueError):
            report.cost(data, False)

    def test_raw_frame_comparison_includes_pts_duration_format_and_count(self):
        head = ['#hash: SHA256', '#tb 0: 1/30', '#codec_id 0: rawvideo',
                '#dimensions 0: 1280x720', '#sar 0: 1/1']
        digests = [hashlib.sha256(bytes([i])).hexdigest() for i in range(240)]
        rows = [f'0, {i}, {i}, 1, 1382400, {h}' for i, h in enumerate(digests)]

        def parse(items, fmt='nv12'):
            return bench.frame_hashes(('\n'.join(head + items) + '\n').encode(), fmt)

        self.assertEqual(parse(rows), digests)
        with self.assertRaises(ValueError):
            parse(rows, 'p010le')
        for change in (rows[:-1], list(reversed(rows)),
                       [rows[0].replace('0, 0, 0, 1', '0, 0, 1, 1'), *rows[1:]],
                       [rows[0].replace(digests[0], digests[1]), *rows[1:]]):
            with self.assertRaises(ValueError):
                parse(change)

    def test_stereo_channels_and_lamp_must_follow_the_frame_clock(self):
        item = dict(frame_numbers=bytes(range(240)).hex(),
                    flashes=[n * 30 + f for n in range(8) for f in (15, 16, 17)],
                    pulses=[[n, n % 2, 24058, 28742, 3500] for n in range(8)])
        report.markers(item)
        for pos, bad in ((1, 0), (2, 23000), (3, 29000), (4, 1)):
            changed = copy.deepcopy(item)
            changed['pulses'][1][pos] = bad
            with self.assertRaises(ValueError):
                report.markers(changed)
        for change in (dict(frame_numbers='00' * 240), dict(flashes=item['flashes'][:-1])):
            with self.assertRaises(ValueError):
                report.markers(dict(item, **change))
