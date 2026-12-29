import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_footprint as space
import arch_measure as measure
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


def paired(job='test-apps'):
    host = example()
    start = 1234567890000
    boots = report.guest_boots(job)
    rows = []
    summary = dict(result='passed', installed_client=True)
    for boot in boots:
        for i, stage in enumerate(boot):
            rows.append(dict(stage=stage, observed_unix_ms=start + 110 + len(rows) * 100,
                             collection_ms=10, uptime_ms=1000 + i * 100, root_bytes=3000,
                             home_bytes=3000, root_free_bytes=2000, home_free_bytes=2000,
                             shared_volume=job not in ('test-update', 'test-update-compact'), block_devices=2,
                             read_bytes=1024, written_bytes=(i+1)*512))
    if job.startswith('iso-test'):
        summary.update(boot_modes=list(report.LIVE))
        if job == 'iso-test-disks':
            summary['internal_gpt'] = {}
    if job == 'test-windows-update':
        summary['events'] = [dict(stage=stage, boot=str(i), guest_storage=rows[2*i:2*i+2])
                             for i, stage in enumerate(report.REVIEW)]
    elif job == 'test-windows-preview-upgrade':
        for row in rows:
            row['shared_volume'] = row['stage'].startswith('baseline-')
        summary['records'] = {name: dict(guest_storage=rows[2*i:2*i+2])
                              for i, name in enumerate(report.PREVIEW_UPGRADE)}
    else:
        summary['guest_storage'] = rows
        if job.startswith('test-windows-preview'):
            summary['local' if job.endswith('-local') else 'games'] = {}
    host.update(job=job, command=['bash', 'os', 'arch', *measure.JOBS[job]], execution_start_unix_ms=start,
                guest_summary_sha256=hashlib.sha256(json.dumps(summary).encode()).hexdigest())
    return host, summary


class GuestReplay(unittest.TestCase):
    def test_signed_package_evidence_binds_both_disks_versions_sources_and_release(self):
        prefix = ROOT / 'docs/validation/space-test-packages-signatures-2026-12-29'
        receipt = prefix.with_name(prefix.name + '-result.json')
        data = json.loads(receipt.read_bytes())
        host = report.validate(json.loads(prefix.with_suffix('.json').read_bytes()))
        host['checked_git'] = False
        report.attach_scenario(host, receipt)
        self.assertEqual(host['scenario_inputs'], len(data['inputs_sha256']))
        for defect in ('home', 'active', 'fixture', 'version', 'unrelated', 'checksum', 'signature', 'release'):
            changed = copy.deepcopy(data)
            cases = changed['cases']
            if defect == 'home':
                del changed['unchanged_sha256_each_trial']['home']
            elif defect == 'active':
                changed['unchanged_sha256_each_trial']['active'] = 'truncated'
            elif defect == 'fixture':
                del changed['inputs_sha256']['tests/fixtures/arch-package-faults.sh']
            elif defect == 'version':
                cases['cache'].update(before='tzdata 1-1', after='tzdata 1-1')
            elif defect == 'unrelated':
                cases['valid']['after'] = 'other 1-2'
            elif defect == 'checksum':
                cases['valid']['verified_sha256'] = 'bad'
            elif defect == 'signature':
                cases['wrong-signature']['rejected'] = 'network'
            else:
                del changed['release']['databases']['core']
            with self.subTest(defect=defect), self.assertRaises(ValueError):
                report.scenario('test-packages', changed)
        host['checked_git'] = True
        with patch.object(report, 'verify_blob', return_value=json.dumps(data['release'])):
            report.attach_scenario(host, receipt)
        different = dict(data['release'], snapshot='2026/10/02')
        with patch.object(report, 'verify_blob', return_value=json.dumps(different)), self.assertRaisesRegex(
                ValueError, 'другой выпуск'):
            report.attach_scenario(host, receipt)

    def test_recorded_retry_and_rollback_require_their_actual_outcomes(self):
        for job, tag, errors in (
            ('test-cache', 'retry', [
                (('bytes_saved_on_retry',), 0),
                (('trials', 'retry', 'reused'), ['firefox']),
                (('trials', 'cut', 'verified', 'mesa'), '0' * 64),
                (('cache_preview', 'owner_uid'), 0),
                (('cleaned', 'allocated_bytes'), 1),
                (('refused_missing_and_wrong_confirmation',), 1),
            ]),
            ('test-update', 'rollback', [
                (('primary_archive_outage_updated',), False),
                (('interrupted_alpm_preserved_active',), False),
                (('unchanged_home_sha256_after_failures',), None),
                (('guarded_manual_rollback', 'bios', 'both_files_verified'), False),
                (('guarded_manual_rollback', 'uefi', 'selected'), 'other'),
            ]),
        ):
            name = ROOT / f'docs/validation/space-{job}-{tag}-2026-12-29'
            host = report.validate(json.loads(name.with_suffix('.json').read_bytes()))
            host['checked_git'] = False
            guest = name.with_name(name.name + '-guest.json')
            report.attach_guest(host, guest)
            self.assertEqual(len(host['guest_points']), 4)
            for path, value in errors:
                data = json.loads(guest.read_bytes())
                item = data
                for key in path[:-1]:
                    item = item[key]
                item[path[-1]] = value
                with self.subTest(path=path), self.assertRaises(ValueError):
                    report.managed_guest(job, data)

    def test_each_scenario_uses_its_own_boot_boundaries(self):
        for job in measure.GUEST_SUMMARIES:
            with self.subTest(job=job):
                host, summary = paired(job)
                rows = report.guest_points(summary, report.validate(host))['points']
                self.assertEqual([x['elapsed_ms'] for x in rows], [110+100*i for i in range(len(rows))])
                self.assertEqual(sum(r['written_since_first_bytes'] is None for r in rows),
                                 len(report.guest_boots(job)))
                if job == 'test-windows-preview-upgrade':
                    self.assertEqual([r['home_free_bytes'] for r in rows], [None] * 2 + [2000] * 8)
                else:
                    shared = job not in ('test-update', 'test-update-compact')
                    self.assertTrue(all((r['home_free_bytes'] is None) == shared for r in rows))
                if job == 'test-apps':
                    self.assertEqual([x['written_since_first_bytes'] for x in rows],
                                     [None, 512, None, 512, None, 512, 1024])

    def test_compression_must_have_actual_compressed_data(self):
        data = json.loads((ROOT / 'docs/validation/space-test-update-rollback-2026-12-29-guest.json').read_bytes())
        data['system_copy'] = dict(method='zstd', virtual_bytes=65536, allocated_bytes=4096,
                                   compressed_logical_bytes=65536)
        self.assertIn('tools/arch_update.py', report.managed_guest('test-update-compact', data))
        with self.assertRaises(ValueError):
            report.managed_guest('test-update', data)
        for value in (0, 131072, True):
            data['system_copy']['compressed_logical_bytes'] = value
            with self.assertRaises(ValueError):
                report.managed_guest('test-update-compact', data)

    def test_preview_requires_the_recorded_entry_and_real_home_boundary(self):
        host, data = paired('test-windows-preview-local')
        data['games'] = {}
        with self.assertRaisesRegex(ValueError, 'сценарий'):
            report.guest_points(data, host)
        host, data = paired('test-windows-preview-upgrade')
        data['records']['restored']['guest_storage'][0]['shared_volume'] = True
        with self.assertRaisesRegex(ValueError, 'профилей'):
            report.guest_points(data, host)

    def test_invalid_times_disks_and_order_do_not_look_like_usable_points(self):
        host, summary = paired()
        for key, wrong in [('shared_volume', False), ('root_bytes', 1500), ('block_devices', 0),
                           ('read_bytes', 500), ('written_bytes', 0), ('home_free_bytes', True),
                           ('observed_unix_ms', host['execution_start_unix_ms'] + 5100),
                           ('observed_unix_ms', host['execution_start_unix_ms'] + 10),
                           ('uptime_ms', 1), ('stage', 'retry-before')]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                altered = copy.deepcopy(summary)
                altered['guest_storage'][1][key] = wrong
                report.guest_points(altered, host)
        summary['guest_storage'].pop()
        with self.assertRaises(ValueError):
            report.guest_points(summary, host)

    def test_missing_counters_keep_free_space_and_unknown_writes(self):
        host, summary = paired('iso-test-disks')
        for s in summary['guest_storage']:
            s.update(block_devices=0, read_bytes=None, written_bytes=None)
        points = report.guest_points(summary, host)['points']
        self.assertEqual(len(points), 8)
        self.assertTrue(all(x['written_since_first_bytes'] is None for x in points))
        del summary['internal_gpt']
        with self.assertRaises(ValueError):
            report.guest_points(summary, host)

    def test_ordinary_entry_point_rejects_replaced_guest_even_if_counters_match(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            trace, guest = folder / 'trace.json', folder / 'summary.json'
            host, summary = paired()
            trace.write_text(json.dumps(host))
            guest.write_bytes(json.dumps(summary).encode())
            command = ['bash', 'os', 'arch', 'measure', 'peak-report', trace, '--guest', guest, '--json']
            result, = json.loads(subprocess.check_output(command, cwd=ROOT, timeout=15))
            self.assertEqual(result['guest_points'][-1]['written_since_first_bytes'], 1024)
            guest.write_bytes(guest.read_bytes() + b'\n')
            rejected = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=15)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn('NEKO_MEASUREMENT_FAILED', rejected.stderr.decode())


class StorageReplay(unittest.TestCase):
    def test_recorded_space_fault_used_the_same_data_for_both_copy_methods(self):
        protected = []
        for suffix, tag, method in [('', 'nospace', 'plain'), ('-compact', 'smaller', 'zstd')]:
            base = ROOT / f'docs/validation/space-test-space{suffix}-{tag}-2026-12-29'
            host = report.validate(json.loads(base.with_suffix('.json').read_bytes()))
            host['checked_git'] = False
            receipt = base.with_name(base.name + '-result.json')
            report.attach_scenario(host, receipt)
            data = json.loads(receipt.read_bytes())
            protected.append(data['confirmed_unchanged_sha256'])
            self.assertEqual(data['system_copy']['method'], method)
            self.assertEqual(data['system_copy']['virtual_bytes'], 32 * 1024**2)
            self.assertEqual(data['copy_budget_bytes'], 2 * 1024**2)
        self.assertEqual(protected[0], protected[1])

    def test_exact_functional_outcome_cannot_be_substituted_for_a_trace_or_guest_counters(self):
        data = dict(result='passed', inputs_sha256={'tools/arch_space_test.py': '0' * 64},
                    preflight_refused=True, activation_refused=True, fallback_removal_refused=True,
                    busy_discard_refused=True, copy_retry_matches=True, phase='failed', filesystem='tmpfs',
                    confirmed_unchanged_sha256=dict(active='a' * 64, previous='b' * 64, document='c' * 64),
                    after_failure_free_bytes=4, copy_budget_bytes=24,
                    errno='ENOSPC', partial_bytes=20, discard_free_change_bytes=20)
        job = 'test-space'
        with tempfile.TemporaryDirectory() as name:
            trace, receipt = (Path(name) / f for f in ('trace.json', 'receipt.json'))
            receipt.write_bytes(json.dumps(data).encode())
            host = dict(example(), command=measure.peak_command(job), job=job,
                        scenario_sha256=hashlib.sha256(receipt.read_bytes()).hexdigest())
            trace.write_bytes(json.dumps(host).encode())
            command = ['bash', 'os', 'arch', 'measure', 'peak-report', trace, '--scenario', receipt, '--json']
            result, = json.loads(subprocess.check_output(command, cwd=ROOT, timeout=15))
            self.assertEqual(result['scenario_inputs'], 1)
            self.assertNotIn('guest_points', result)
            receipt.write_bytes(receipt.read_bytes() + b'\n')
            with self.assertRaises(ValueError):
                report.attach_scenario(result, receipt)
            with self.assertRaises(ValueError):
                report.validate(dict(host, job='build', command=measure.peak_command('build')))
        for defect in ({'copy_retry_matches': 1}, {'activation_refused': False}, {'partial_bytes': 0},
                       {'after_failure_free_bytes': 0}, {'discard_free_change_bytes': 21}, {'copy_budget_bytes': 23},
                       {'confirmed_unchanged_sha256': {'active': 'a' * 64}},
                       {'inputs_sha256': {**data['inputs_sha256'], '../file': '2' * 64}}, {'result': 'running'}):
            with self.subTest(defect=defect), self.assertRaises(ValueError):
                report.scenario(job, dict(data, **defect))
        with self.assertRaises(ValueError):
            report.scenario('test-space-compact', data)
        data['system_copy'] = dict(method='zstd', virtual_bytes=4096, allocated_bytes=1536,
                                   compressed_logical_bytes=2048)
        report.scenario('test-space-compact', data)
        with self.assertRaises(ValueError):
            report.scenario(job, data)

    def test_staging_limit_must_match_the_actual_command(self):
        data = example()
        data.update(job='test-managed-center', guest_timeout_seconds=3600,
                    command=['bash', 'os', 'arch', 'update', 'test-center', '--timeout', '3600'])
        report.validate(data)
        for altered in (None, 0, -1, True, 3200, '3600', ['--help']):
            with self.assertRaises(ValueError):
                report.validate(dict(data, guest_timeout_seconds=altered))
        with self.assertRaises(ValueError):
            report.validate(dict(data, command=data['command'] + ['--confirm']))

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
