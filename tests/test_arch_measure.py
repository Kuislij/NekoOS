"""Space reports must not count shared images twice or suggest user data."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import arch_measure as measure


class MeasurementTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        for func in ('commit', 'windows_host'):
            stub = patch.object(measure, func, return_value={})
            stub.start()
            self.addCleanup(stub.stop)

    def write(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'KEEP')
        return path

    def test_sparse_and_shared_disks_do_not_inflate_savings(self):
        template = self.write('out/arch/images/system-template.img')
        with template.open('a+b') as handle:
            handle.truncate(128 * 1024**2)
        overlay = self.write('out/arch/disks/system.qcow2')
        os.link(template, overlay.parent / 'base.img')
        report = measure.inventory(self.root)
        base = report['groups']['system_template']
        ordinary = report['groups']['ordinary_vm']
        self.assertEqual(base['logical_bytes'], 128 * 1024**2)
        self.assertEqual(base['allocated_bytes'], template.stat().st_blocks * 512)
        self.assertEqual(ordinary['shared_bytes'], base['allocated_bytes'])
        self.assertEqual(report['unique_group_bytes'], base['allocated_bytes'] + overlay.stat().st_blocks * 512)
        self.assertEqual(report['review_total_bytes'], 0)
        self.assertEqual(template.stat().st_nlink, 2)

    def test_excludes_links_unknown_files_vm_data_and_the_last_generation(self):
        active, previous = ('gen-' + digit * 32 for digit in '12')
        home = self.write('out/arch/managed/home.img')
        for identifier in (active, previous):
            self.write(f'out/arch/managed/{identifier}.qcow2')
        (home.parent / 'state.json').write_text(json.dumps({'active': active, 'previous': previous}))
        log = self.write('build/logs/arch-apps.log')
        self.write('build/logs/private.log')
        self.write('build/logs/arch-apps.txt')
        os.link(home, log.parent / 'arch-home.log')
        (log.parent / 'arch-session.log').symlink_to(home)
        self.write('out/previews/holiday.png')
        self.write('cache/arch/packages/unrelated.zip')
        cache = self.write('cache/arch/packages/thunar-1-x86_64.pkg.tar.zst')
        report = measure.inventory(self.root)
        self.assertEqual(set(report['managed_breakdown']), {'active', 'previous', 'home'})
        self.assertEqual(report['review_total_bytes'], (log.stat().st_blocks + cache.stat().st_blocks) * 512)
        self.assertEqual(report['groups']['logs']['review_files'], 1)
        self.assertTrue(report['review_only'])
        self.assertEqual(home.read_bytes(), b'KEEP')
        self.assertTrue(cache.exists())
        self.assertIn('без удаления', measure.describe(report))

    def test_never_follows_indirect_artifacts_or_manifest_paths(self):
        outside = self.write('private/arch-doc.log')
        (self.root / 'build').symlink_to(outside.parent, target_is_directory=True)
        state = self.write('out/arch/managed/state.json')
        state.write_text(json.dumps({'active': '../../../private', 'previous': []}))
        report = measure.inventory(self.root)
        self.assertNotIn('active', report['managed_breakdown'])
        self.assertNotIn('previous', report['managed_breakdown'])
        self.assertFalse(report['groups']['logs']['review_files'])
        self.assertEqual(outside.read_bytes(), b'KEEP')

    def test_interface_changes_and_counter_resets_are_not_zero_transfers(self):
        source = self.root / 'dev'
        self.assertIsNone(measure.network_sample(source))
        line = '{}: {} 0 0 0 0 0 0 0 {} 0 0 0 0 0 0 0\n'
        source.write_text('header\nheader\n' + line.format('lo', 100, 100) +
                          line.format('input', 10, 7) + line.format('output', 4, 9))
        start = measure.network_sample(source)
        self.assertEqual(start, {'input': (10, 7), 'output': (4, 9)})
        self.assertEqual(measure.network_delta(start, start), (0, 0))
        self.assertEqual(measure.network_delta(start, {'output': (14, 17), 'input': (12, 8)}), (12, 9))
        for invalid in [None, {}, {'input': (12, 8)}, dict(start, output=(3, 10)), dict(start, input=(11, 0))]:
            self.assertIsNone(measure.network_delta(start, invalid))
        source.write_text('header\nheader\nprivate: malformed\n')
        self.assertIsNone(measure.network_sample(source))

    def test_host_volume_is_separate_from_vhdx_and_missing_values_stay_unknown(self):
        first = dict(volume='F:', free_bytes=500, vhdx_allocated_bytes=100)
        self.assertEqual(measure.host_delta(first, dict(first, free_bytes=400)),
                         dict(free_bytes=-100, vhdx_allocated_bytes=0))
        self.assertEqual(measure.host_delta(first, dict(first, free_bytes=900, vhdx_allocated_bytes=None)),
                         dict(free_bytes=400, vhdx_allocated_bytes=None))
        for missing in (None, {}, dict(first, volume='D:')):
            self.assertIsNone(measure.host_delta(first, missing))

    def test_staging_budget_is_recorded_and_forwarded_only_to_supported_commands(self):
        for job in ('test-managed-apps', 'test-managed-center', 'test-cache', 'test-packages', 'test-update',
                    'test-update-compact'):
            self.assertEqual(measure.peak_command(job, 3600),
                             ['bash', 'os', 'arch', *measure.JOBS[job], '--timeout', '3600'])
        self.assertEqual(measure.peak_command('test-update-compact'),
                         ['bash', 'os', 'arch', 'update', 'test', '--compact'])
        self.assertNotEqual(measure.GUEST_SUMMARIES['test-update'], measure.GUEST_SUMMARIES['test-update-compact'])
        self.assertEqual(measure.peak_command('test-space-compact'),
                         ['bash', 'os', 'arch', 'update', 'test-space', '--compact'])
        self.assertNotEqual(measure.SCENARIO_SUMMARIES['test-space'], measure.SCENARIO_SUMMARIES['test-space-compact'])
        for job in ('build', 'test-apps', 'test-flatpak', 'iso-build', 'test-windows-update'):
            with self.assertRaises(ValueError):
                measure.peak(self.root, job, timeout=3600)
        with patch.object(measure.subprocess, 'Popen') as launch:
            launch.return_value.__enter__.return_value.returncode = 0
            self.assertEqual(measure.peak(self.root, 'test-managed-apps', timeout=3600), 0)
            cmd = ['bash', 'os', 'arch', 'update', 'test-apps', '--timeout', '3600']
            launch.assert_called_once_with(cmd, cwd=self.root)
        data = json.loads((self.root / 'build/logs/arch-peak-test-managed-apps.json').read_text())
        self.assertEqual(data['command'], cmd)
        self.assertEqual(data['guest_timeout_seconds'], 3600)

    def test_peak_does_not_restore_lost_traffic_or_expose_interface_names(self):
        samples = [{'secret': (7, 3)}, None, {'secret': (11, 8)}, {'secret': (17, 18)}]
        with patch.object(measure, 'network_sample', side_effect=samples), \
                patch.object(measure.subprocess, 'Popen') as launch:
            proc = launch.return_value.__enter__.return_value
            proc.returncode = None

            def finish(timeout):
                if proc.wait.call_count < 3:
                    raise measure.subprocess.TimeoutExpired('center', timeout)
                proc.returncode = 0
            proc.wait.side_effect = finish
            self.assertEqual(measure.peak(self.root, 'test-managed-center'), 0)
            launch.assert_called_once_with(['bash', 'os', 'arch', 'update', 'test-center'], cwd=self.root)
        data = (self.root / 'build/logs/arch-peak-test-managed-center.json').read_text()
        self.assertNotIn('secret', data)
        traffic = json.loads(data)['network']
        self.assertIsNone(traffic['received_bytes'])
        self.assertIsNone(traffic['sent_bytes'])
        self.assertEqual([row[1:] for row in traffic['samples'][1:]], [[None, None]] * 3)

    def test_peak_records_transient_growth_and_keeps_failure_visible(self):
        with patch.object(measure, 'counters', side_effect=[(100, 10), (310, 260), (140, 280)]), \
                patch.object(measure, 'network_sample', side_effect=[{'e': (n, 9)} for n in (1, 21, 29)]), \
                patch.object(measure.subprocess, 'Popen') as launch:
            proc = launch.return_value.__enter__.return_value
            proc.returncode = None

            def finish(timeout):
                if proc.wait.call_count == 1:
                    raise measure.subprocess.TimeoutExpired('build', timeout)
                proc.returncode = 9
            proc.wait.side_effect = finish
            self.assertEqual(measure.peak(self.root, 'build'), 9)
            launch.assert_called_once_with(['bash', 'os', 'arch', 'build'], cwd=self.root)
        report = json.loads((self.root / 'build/logs/arch-peak-build.json').read_text())
        self.assertEqual(report['peak_extra_bytes'], 210)
        self.assertEqual(report['written_bytes'], 270)
        self.assertEqual(report['result'], 'failed')
        self.assertEqual(report['samples'][-1][1], 40)
        self.assertEqual(report['linux_end_delta_bytes'], 40)
        self.assertEqual(report['network']['received_bytes'], 28)
        self.assertEqual(report['network']['sent_bytes'], 0)
        with self.assertRaises(ValueError):
            measure.peak(self.root, 'clean-cache')
