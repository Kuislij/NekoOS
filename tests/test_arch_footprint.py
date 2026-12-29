"""Replay disk measurements without building anything or touching a live VM."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import arch_footprint as space
import arch_measure as measure
import arch_vm as vm


class SpaceTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        for func in ('commit', 'windows_host'):
            stub = patch.object(measure, func, return_value={})
            stub.start()
            self.addCleanup(stub.stop)

    def sparse(self, name, size):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as f:
            f.write(b'keep')
            f.truncate(size)
        return path

    def test_partial_publication_and_temporary_disks_are_counted_once(self):
        system = self.sparse('out/arch/images/system-template.img', 2**29)
        future = self.sparse('out/arch/.images-new.4Xmb7iwQ/system-template.img', 2**28)
        self.sparse('out/arch/.iso-new.QtZ5A4ab/new.iso', 2**26)
        self.sparse('cache/arch/packages/one.pkg.tar.zst', 2**24)
        self.sparse('build/arch-update/qa-4b50b5ty/gen-a.qcow2', 2**21)
        self.sparse('build/app-zze220u1/app.qcow2', 2**23)
        directory = 'build/k-5_8dqbpn/out/arch/managed/'
        home = self.sparse(directory + 'home.img', 2**30)
        self.sparse(directory + 'downloads-d.img', 2**27)
        os.link(system, home.parent / 'gen-copy.qcow2')
        sizes, _, errors = space.snapshot(self.root)
        self.assertEqual(errors, 0)
        self.assertEqual(sizes['templates'], [2**29 + 2**28, (system.stat().st_blocks + future.stat().st_blocks) * 512])
        for kind, power in (('home', 30), ('system', 21), ('other_disks', 23), ('downloads', 27),
                            ('iso', 26), ('cache', 24)):
            with self.subTest(kind=kind):
                self.assertEqual(sizes[kind][0], 2**power)
                self.assertLess(sizes[kind][1], sizes[kind][0])

    def test_preview_overlays_media_and_test_homes_are_distinguished(self):
        self.sparse('build/wp-1234567a/system.qcow2', 2**21)
        self.sparse('build/wp-1234567a/trust/test.img', 2**19)
        self.sparse('build/wu-1234567b/profiles.img', 2**22)
        self.sparse('build/wu-1234567b/candidate/system.qcow2', 2**20)
        self.sparse('build/wu-1234567b/restored/data.qcow2', 2**18)
        self.sparse('build/wu-1234567b/old/packages/test.img', 2**16)
        self.sparse('build/wu-1234567b/user/data.qcow2', 2**28)
        self.sparse('build/wu-1234567b/new/stage/user.img', 2**28)
        self.sparse('build/wp-1234567a/old/packages/user.img', 2**28)
        sizes, _, errors = space.snapshot(self.root)
        self.assertEqual(errors, 0)
        self.assertEqual(sizes['system'][0], 2**21 + 2**20)
        self.assertEqual(sizes['home'][0], 2**22 + 2**18)
        self.assertEqual(sizes['other_disks'][0], 2**19 + 2**16)

    def test_profiles_links_and_non_qa_paths_are_ignored(self):
        other = self.sparse('out/arch/managed/home.img', 2**27)
        self.sparse('out/arch/personal/gen-a.qcow2', 2**24)
        self.sparse('build/app-user-folder/home.img', 2**23)
        (self.root / 'build/k-12345678').symlink_to(other.parent)
        (self.root / 'cache/arch').mkdir(parents=True)
        (self.root / 'cache/arch/not-a-package').symlink_to(other)
        self.sparse('build/logs/arch-apps-user-name.log', 99)
        sizes, logs, _ = space.snapshot(self.root)
        self.assertFalse(any(sum(pair) for pair in sizes.values()))
        self.assertFalse(logs)
        self.assertEqual(other.stat().st_size, 2**27)

    def test_trial_home_and_windows_data_disks_are_visible_during_copy(self):
        manager = 'build/k-zy97eqa4/'
        self.sparse(manager + 'out/arch/managed/work-gen-a.qcow2', 45000)
        self.sparse('build/win-review-t6b3smyq/baseline/system.qcow2', 56000)
        self.sparse('build/win-review-t6b3smyq/restored/data.img', 67000)
        for stage in ('cold', 'cut', 'retry'):
            self.sparse(manager + f'build/logs/arch-update-prepare-cache-{stage}.log', 50)
        sizes, logs, _ = space.snapshot(self.root)
        self.assertEqual([sizes[k][0] for k in ('home', 'system', 'other_disks')], [45000, 56000, 67000])
        self.assertEqual(set(logs), {f'arch-update-prepare-cache-{s}' for s in ('cold', 'cut', 'retry')})

    def test_host_helper_replies_remain_optional_and_are_not_attributed_to_another_drive(self):
        child = [sys.executable, '-uc', """
import sys,json
for drive in ['F:', 'C:']:
    assert input() == 'sample'
    print(json.dumps(dict(volume=drive, free_bytes=500, vhdx_length_bytes=200, vhdx_allocated_bytes=100)))
"""]
        with space.WindowsSamples(child, 'F:') as reader:
            self.assertEqual(reader.read(), [500, 200, 100])
            self.assertEqual(reader.read(), [None] * 3)
            self.assertEqual(reader.read(), [None] * 3)
        self.assertIsNone(reader.process)

    def test_changes_are_timestamped_without_exporting_paths_or_log_contents(self):
        log = self.sparse('build/logs/arch-apps-bios.log', 10)
        with space.Timeline(self.root, None, None) as trace:
            trace.sample(0)
            log.write_bytes(b'private')
            os.utime(log, ns=(123456789, 123456789))
            trace.sample(3000)
            trace.sample(3050, final=True)
        data = trace.report()
        self.assertEqual(data['first_log_activity_ms'], [[3000, 'arch-apps-bios']])
        self.assertEqual([x[0] for x in data['samples']], [0, 3000, 3050])
        self.assertFalse(data['windows_complete'])
        self.assertNotIn(str(self.root), json.dumps(data))
        self.assertNotIn('private', json.dumps(data))
        for row in data['samples']:
            self.assertEqual(len(row), len(data['columns']))
            self.assertEqual(row[2:5], [None] * 3)

    def test_scenario_must_be_fresh_and_pass_even_when_the_child_exits_zero(self):
        with patch.object(measure, 'counters', return_value=(200, 10)), \
                patch.object(measure, 'windows_command', return_value=None), \
                patch.object(measure.subprocess, 'Popen') as launch:
            proc = launch.return_value.__enter__.return_value
            proc.returncode = 0
            logs = self.root / 'build/logs'
            logs.mkdir(parents=True, exist_ok=True)
            summary = logs / 'arch-managed-apps-summary.json'
            summary.write_bytes(b'{"result":"passed"}')
            with self.assertRaises(RuntimeError):
                measure.peak(self.root, 'test-managed-apps', 'stale')
            proc.wait.side_effect = lambda **kw: summary.write_bytes(b'{"result":"running"}')
            with self.assertRaises(RuntimeError):
                measure.peak(self.root, 'test-managed-apps', 'running')
            proc.wait.side_effect = lambda **kw: summary.write_bytes(b'{"result":"passed","fresh":true}')
            self.assertEqual(measure.peak(self.root, 'test-managed-apps', 'new'), 0)
            self.assertEqual(vm.read_json(logs / 'arch-peak-test-managed-apps-new.json')['scenario_sha256'],
                             vm.sha256_file(summary))

    def test_paired_trace_seals_the_actual_guest_summary_only_after_success(self):
        with patch.object(measure, 'counters', return_value=(200, 10)), \
                patch.object(measure, 'windows_command', return_value=None), \
                patch.object(measure.subprocess, 'Popen') as launch:
            proc = launch.return_value.__enter__.return_value
            proc.returncode = 9
            self.assertEqual(measure.peak(self.root, 'test-cache', 'one'), 9)
            logs = self.root / 'build/logs'
            self.assertNotIn('guest_summary_sha256', vm.read_json(logs / 'arch-peak-test-cache-one.json'))
            proc.returncode = 0
            summary = logs / 'arch-cache-summary.json'
            summary.write_bytes(b'{"result":"passed"}\n')
            with self.assertRaisesRegex(RuntimeError, 'fresh'):
                measure.peak(self.root, 'test-cache', 'reused')
            for label, payload in [('running', b'{"result":"running"}'), ('broken', b'[]'),
                                   ('invalid', b'{"result":"failed","result":"passed"}')]:
                proc.wait.side_effect = lambda **kw: summary.write_bytes(payload)
                with self.assertRaisesRegex(RuntimeError, 'fresh'):
                    measure.peak(self.root, 'test-cache', label)
                record = vm.read_json(logs / f'arch-peak-test-cache-{label}.json')
                self.assertEqual(record['result'], 'unverified')
                self.assertNotIn('guest_summary_sha256', record)
            proc.wait.side_effect = lambda **kw: summary.write_bytes(b'{"result":"passed","fresh":true}')
            self.assertEqual(measure.peak(self.root, 'test-cache', 'two'), 0)
            self.assertEqual(vm.read_json(logs / 'arch-peak-test-cache-two.json')['guest_summary_sha256'],
                             vm.sha256_file(summary))

    def test_guest_receipt_cannot_change_between_read_and_hash(self):
        path = self.root / 'guest.json'
        path.write_text('{"result":"passed"}')
        with patch.object(measure, 'report_stamp', side_effect=[(1, 2, 19, 3, 4), (1, 6, 19, 3, 4)]):
            with self.assertRaisesRegex(RuntimeError, 'changed'):
                measure.fresh_summary(path, None)

    def test_extended_run_has_a_unique_name_and_never_resurrects_restarted_disk_stats(self):
        with patch.object(measure, 'counters', side_effect=[(200, 10), (310, 260), (140, 230), (141, 800)]), \
                patch.object(measure, 'windows_command', return_value=None), \
                patch.object(measure.subprocess, 'Popen') as launch:
            proc = launch.return_value.__enter__.return_value
            proc.returncode = None

            def finish(timeout):
                if proc.wait.call_count < 3:
                    raise measure.subprocess.TimeoutExpired('build', timeout)
                proc.returncode = 0

            proc.wait.side_effect = finish
            self.assertEqual(measure.peak(self.root, 'build', 'cold1'), 0)
            with self.assertRaisesRegex(RuntimeError, 'unused'):
                measure.peak(self.root, 'build', 'cold1')
            with self.assertRaisesRegex(ValueError, 'tag'):
                measure.peak(self.root, 'build', '../cold')
            launch.assert_called_once_with(['bash', 'os', 'arch', 'build'], cwd=self.root)
        record = json.loads((self.root / 'build/logs/arch-peak-build-cold1.json').read_text())
        self.assertEqual(record['format'], 2)
        self.assertEqual(record['result'], 'passed')
        self.assertIsNone(record['written_bytes'])
        self.assertEqual([row[2] for row in record['samples']], [0, 250, None, None])
        self.assertEqual(record['timeline']['samples'][-1][0], record['duration_ms'])


class GuestSpace(unittest.TestCase):
    class Guest:
        def __init__(self, value):
            self.value = value

        def check(self, command, marker):
            self.key = 'NEKO_SPACE_' + marker.split('_')[-1] + ' '
            if self.value is None:
                # Run the exact guest code against a local temporary test system.
                self.serial = subprocess.check_output(['bash', '-c', command], text=True)
            else:
                self.serial = '\n'.join(self.key + value for value in self.value)

        def content(self):
            return self.serial

    def test_exact_probe_emits_only_aggregate_numbers(self):
        if not sys.platform.startswith('linux') or not Path('/sys/block').is_dir():
            self.skipTest('Linux procfs and sysfs required')
        with patch.object(vm, 'STORAGE_PROBE', vm.STORAGE_PROBE.replace('/home/neko', '/')):
            result = vm.guest_storage(self.Guest(None), 'boot')
        self.assertTrue(result['shared_volume'])
        self.assertGreater(result['root_bytes'], 0)
        self.assertEqual(result['root_bytes'], result['home_bytes'])
        self.assertEqual(result['stage'], 'boot')
        self.assertTrue(all(isinstance(value, int) or value is None
                            for name, value in result.items() if name != 'stage'))

    def test_stale_malformed_or_ambiguous_snapshot_is_never_an_empty_disk(self):
        valid = '32 1000 800 2000 0 0 2 512 1024'
        result = vm.guest_storage(self.Guest([valid]), 'end')
        self.assertFalse(result['shared_volume'])
        self.assertEqual(result['home_free_bytes'], 0)
        self.assertEqual(result['written_bytes'], 1024)
        no_devices = vm.guest_storage(self.Guest(['10 80 10 80 10 1 0 0 0']), 'start')
        self.assertIsNone(no_devices['written_bytes'])
        for bad in ([], [valid, valid], ['1 1 1'], [valid + ' 0'], [valid.replace(' 800', ' 1100')],
                    [valid.replace(' 800', ' -1')], [valid.replace(' 0 2', ' 1 2')], [valid[:-1] + '5']):
            with self.subTest(bad=bad), self.assertRaisesRegex(RuntimeError, 'guest space'):
                vm.guest_storage(self.Guest(bad), 'end')


class SpaceEvidence(unittest.TestCase):
    def test_real_copy_exhaustion_preserved_both_roots_and_document(self):
        root = Path(__file__).resolve().parents[1]
        data = json.loads((root / 'docs/validation/space-exhaustion-2026-12-29.json').read_bytes())
        self.assertEqual((data['result'], data['errno'], data['phase']), ('passed', 'ENOSPC', 'failed'))
        self.assertEqual(data['filesystem'], 'tmpfs')
        self.assertIn('tools/arch_update.py', data['inputs_sha256'])
        self.assertIn('tools/arch_space_test.py', data['inputs_sha256'])
        for field in ('activation_refused', 'busy_discard_refused', 'fallback_removal_refused',
                      'preflight_refused', 'copy_retry_matches'):
            self.assertIs(data[field], True)
        originals = data['confirmed_unchanged_sha256']
        self.assertEqual(set(originals), {'active', 'previous', 'document'})
        self.assertEqual(len(set(originals.values())), 3)
        for checksum in originals.values():
            self.assertRegex(checksum, r'^[0-9a-f]{64}$')
        self.assertGreaterEqual(data['after_failure_free_bytes'], 256 * 1024)
        self.assertLess(data['after_failure_free_bytes'], data['copy_budget_bytes'])
        self.assertGreater(data['partial_bytes'], 0)
        self.assertEqual(data['discard_free_change_bytes'], data['partial_bytes'])


if __name__ == '__main__':
    unittest.main()
