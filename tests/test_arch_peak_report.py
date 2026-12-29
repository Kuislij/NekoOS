import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_footprint as space
import arch_peak_report as report


def example():
    rows = []
    for t, free, host, actual in ((0, 1000, 300, 10), (3000, 730, 275, 160), (4100, 1070, 290, 10)):
        rows.append([t, free, host, 1000, 500, 0, 3, 10000, actual] + [0, 0] * (len(space.KINDS)-1))
    return dict(format=2, result='passed', returncode=0, command=['bash', 'os', 'arch', 'build'], job='build',
                tag='cold', commit='a' * 40, source_dirty=False, inputs_sha256={k: 'a' * 64 for k in report.INPUTS},
                columns=['elapsed_ms', 'additional_bytes', 'written_bytes'], duration_ms=4100,
                samples=[[0, 0, 0], [3000, 270, 371], [4100, -70, 471]], peak_extra_bytes=270, written_bytes=471,
                linux_end_delta_bytes=-70, windows_before=dict(volume='F:', free_bytes=300, vhdx_allocated_bytes=500),
                windows_after=dict(volume='F:', free_bytes=290, vhdx_allocated_bytes=500),
                windows_delta=dict(free_bytes=-10, vhdx_allocated_bytes=0),
                timeline=dict(columns=space.TIMELINE_COLUMNS.copy(), windows_requested=True,
                              windows_complete=True, samples=rows),
                network=dict(columns=['elapsed_ms', 'received_bytes', 'sent_bytes'], received_bytes=4, sent_bytes=2,
                             samples=[[0, 0, 0], [3000, 2, 1], [4100, 4, 2]]))


class StorageReplay(unittest.TestCase):
    def test_guest_image_size_writes_and_host_are_separate(self):
        data = example()
        result = report.validate(data)
        self.assertEqual(result['peak_extra_bytes'], 270)
        self.assertEqual(result['peak_at_ms'], 3000)
        self.assertEqual(result['written_bytes'], 471)
        self.assertEqual(result['groups']['templates']['peak_logical_bytes'], 10000)
        self.assertEqual(result['groups']['templates']['peak_bytes'], 160)
        self.assertEqual(result['linux_delta_bytes'], -70)
        self.assertEqual(result['windows_delta'], dict(free_bytes=-10, vhdx_allocated_bytes=0))

    def test_missing_counters_are_not_treated_as_zero(self):
        data = example()
        data['timeline']['windows_complete'] = False
        data['timeline']['samples'][1][2:5] = [None] * 3
        data['timeline']['samples'][1][5] = 2
        data['samples'][-1][-1] = data['written_bytes'] = None
        data['network']['samples'][-1][1:] = [None, None]
        data['network']['received_bytes'] = data['network']['sent_bytes'] = None
        result = report.validate(data)
        self.assertFalse(result['windows_complete'])
        self.assertEqual(result['scan_errors'], 2)
        self.assertIsNone(result['received_bytes'])
        self.assertIsNone(result['written_bytes'])

    def test_incomplete_or_inconsistent_measurements_are_refused(self):
        original = example()
        for path, replacement in [
                (('source_dirty',), True), (('result',), 'running'), (('command',), ['bash', 'os', 'arch', 'run']),
                (('windows_after', 'volume'), 'E:'), (('duration_ms',), 200), (('linux_end_delta_bytes',), 0),
                (('samples', 1, 2), 500), (('samples', 1, 2), None), (('samples', 1, 1), 271),
                (('timeline', 'samples', 1, 0), 2222), (('timeline', 'samples', 1, 2), None),
                (('timeline', 'windows_complete'), False), (('timeline', 'columns', 0), 'wrong_unit'),
                (('timeline', 'samples', 0, 5), True), (('network', 'received_bytes'), 22),
                (('network', 'samples', 1, 2), 3), (('network', 'samples', 2, 0), 100)]:
            data = copy.deepcopy(original)
            parent = data
            for key in path[:-1]:
                parent = parent[key]
            parent[path[-1]] = replacement
            with self.subTest(path=path), self.assertRaises(ValueError):
                report.validate(data)

    def test_replay_never_starts_the_measured_job(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / 'sample.json'
            path.write_text(json.dumps(example()))
            result = subprocess.check_output(['bash', 'os', 'arch', 'measure', 'peak-report', '--json', path],
                                             cwd=ROOT, timeout=15)
            row, = json.loads(result)
            self.assertEqual(row['written_bytes'], 471)
            self.assertFalse(row['checked_git'])


if __name__ == '__main__':
    unittest.main()
