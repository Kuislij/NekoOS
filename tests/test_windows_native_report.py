"""Fault controls for the native experiment. No EXE execution or network access."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import windows_native_report as report

REFERENCE = ROOT / 'docs/validation/native-windows-2026-12-29.json'
CHALLENGE = '40' * 16


def synthetic(reference, mode):
    records = []
    if mode == 'native':
        checks = dict(refused=report.REJECTIONS, ungranted='invisible', symlink='refused', cancellation='pipe-closed',
                      response_before_eof_hex=b'WAIT FOR INPUT\0'.hex())
        records.append(dict(checks=checks))
    for sequence, (item, observed) in enumerate(report.cases(reference, CHALLENGE)):
        row = dict(observed)
        code = row.pop('exit')
        row.update(sequence=sequence, id=item['id'], filename=item['filename'], sha256=report.APPROVED[item['program']],
                   shell=code & 255, first_byte_us=7 if item['id'] == 'stream' else None,
                   elapsed_us=1000 if not sequence else 12, largest_child_kib=2000)
        if mode != 'wine':
            row.update(win32=code)
        if mode == 'native':
            calls = dict(WriteFile=1, ExitProcess=1, ReadFile=1)
            if item['title']:
                calls.update(CreateFileW=2, CloseHandle=2, ReadFile=2, FlushFileBuffers=1)
            row.update(calls=calls, execution=dict(sha256=row['sha256'], text_offset=4096, text_permissions='r-xp',
                       entry_in_file=True, modules=sorted(report.MODULES), pid=1, no_new_privs=True,
                       interfaces='loopback-only'))
        records.append(row)
    records.append(dict(cleaned=True, architecture='x86_64', kernel='7.2.7-arch1-1'))
    return records


class NativeEvidence(unittest.TestCase):
    def setUp(self):
        self.ref = report.read(REFERENCE)
        self.native = synthetic(self.ref, 'native')

    def check(self, data, mode='native'):
        return report.evaluate(self.ref, CHALLENGE, mode, data)

    def test_same_input_keeps_the_three_paths_distinct(self):
        for mode in report.MODES:
            result = self.check(synthetic(self.ref, mode), mode)
            self.assertEqual(result['differences'], [])
            self.assertEqual(result['win32_code'], 'low-byte-only' if mode == 'wine' else 'full')
            self.assertEqual(result['first']['elapsed_us'], 1000)
            self.assertEqual(result['warm_median']['elapsed_us'], 12)
        items = [c[0] for c in report.cases(self.ref, CHALLENGE)]
        self.assertEqual(len(items), 15)
        self.assertNotEqual(items[2]['input_hex'], items[9]['input_hex'])
        self.assertNotEqual(items[5]['initial_hex'], items[10]['initial_hex'])

    def test_pipe_control_uses_the_same_early_response_as_windows(self):
        windows = report.read(REFERENCE.with_name('native-pipe-windows-2026-12-29.json'))
        self.assertEqual(windows['sha256'], report.APPROVED['Upper.exe'])
        self.assertEqual(windows['request_hex'], b'wait for input\0'.hex())
        self.assertEqual(windows['exit'], 0x1200000f)
        self.assertEqual(windows['response_before_eof_hex'], self.native[0]['checks']['response_before_eof_hex'])
        self.native[0]['checks']['response_before_eof_hex'] = ''
        with self.assertRaises(ValueError):
            self.check(self.native)

    def test_truncation_and_stream_or_document_damage_are_visible(self):
        self.native[1]['win32'] &= 255
        self.native[2]['stdout_sha256'] = 'f' * 64
        self.native[5]['document_sha256'] = None
        self.native[7]['stderr_sha256'] = 'b' * 64
        self.assertEqual([x['field'] for x in self.check(self.native)['differences']],
                         ['win32', 'stdout_sha256', 'document_sha256', 'stderr_sha256'])

    def test_unrelated_exe_writable_mapping_and_missing_reopen_fail(self):
        for mutation in [
                lambda rows: rows[1]['execution'].update(text_permissions='rwxp'),
                lambda rows: rows[1]['execution'].update(entry_in_file=False),
                lambda rows: rows[1]['execution']['modules'].append('wine-preloader'),
                lambda rows: rows[2].update(sha256='0' * 64),
                lambda rows: rows[0]['checks'].update(cancellation='completed'),
                lambda rows: rows[5]['calls'].update(CreateFileW=1),
                lambda rows: rows[1].update(first_byte_us=0),
                lambda rows: rows[1].update(largest_child_kib=True),
                lambda rows: rows[2].update(sequence=2),
                lambda rows: rows[4].update(private_path='/home/example'),
                lambda rows: rows.pop()]:
            data = deepcopy(self.native)
            mutation(data)
            with self.assertRaises(ValueError):
                self.check(data)

    def test_stock_wine_never_supplies_a_fabricated_full_status(self):
        events = synthetic(self.ref, 'wine')
        events[0]['win32'] = self.native[1]['win32']
        with self.assertRaises(ValueError):
            self.check(events, 'wine')
        with self.assertRaises(ValueError):
            report.cases(self.ref, self.ref['challenge'])
        self.ref['cases']['stream']['input_hex'] = '00'
        with self.assertRaises(ValueError):
            report.cases(self.ref, CHALLENGE)

    def test_isolated_cli_preserves_the_original_first_run_difference(self):
        source = REFERENCE.with_name('native-guest-new-prefix-2026-12-29.json')
        command = [sys.executable, '-IB', str(ROOT / 'tools/windows_native_report.py'), str(REFERENCE), str(source)]
        child = subprocess.run(command, cwd=ROOT, timeout=10, capture_output=True)
        self.assertEqual(child.returncode, 1, child.stderr)
        self.assertEqual(child.stderr, b'')
        rows = json.loads(child.stdout)
        self.assertFalse(rows['native']['differences'])
        self.assertFalse(rows['neko']['differences'])
        self.assertEqual([(x['sequence'], x['field']) for x in rows['wine']['differences']], [(0, 'stderr_sha256')])

    def test_missing_directory_control_must_reproduce_the_exact_diagnostic(self):
        first = synthetic(self.ref, 'wine')[0]
        fields = ('sha256', 'stdout_sha256', 'shell', 'document_sha256')
        notice = b"wine: created the configuration directory '/tmp/neko-new-a1b_cdef/wine'\n"
        control = dict({k: first[k] for k in fields}, token='a1b_cdef', stderr_sha256=hashlib.sha256(notice).hexdigest())
        report.check_wine_prefix(control, first)
        for change in (dict(token='../etc/x'), dict(token='a1b_cdeg'), dict(sha256='f' * 64),
                       dict(stderr_sha256=first['stderr_sha256']), dict(shell=-1), dict(extra=True),
                       dict(stdout_sha256='0' * 64), dict(stderr_sha256=hashlib.sha256(notice + b'error').hexdigest())):
            with self.subTest(change=change), self.assertRaises(ValueError):
                report.check_wine_prefix(dict(control, **change), first)

    def test_shared_loader_keeps_original_results_and_refusals(self):
        source = REFERENCE.with_name('native-sealed-2026-12-29.json')
        data = report.read(source)
        self.assertIn('compat/windows/native/sealed.rs', data['inputs'])
        self.assertEqual(len(data['controls']), 4)
        self.assertTrue(data['restored'] and data['native_without_wine'])
        for result in report.replay(REFERENCE, source).values():
            self.assertEqual(result['differences'], [])
            self.assertEqual((result['reference_runs'], result['fresh_inputs']), (8, 2))

    def test_guest_observations_and_failed_prefix_probe_cannot_be_interchanged(self):
        source = REFERENCE.with_name('native-guest-2026-12-29.json')
        rows = report.replay(REFERENCE, source)
        self.assertEqual(set(rows), {'wine', 'native', 'neko'})
        for result in rows.values():
            self.assertEqual(result['differences'], [])
        data = report.read(source)
        self.assertEqual(data['schema'], 2)
        self.assertTrue(data['restored'] and data['native_without_wine'])
        self.assertNotEqual(data['events']['wine'][0]['stderr_sha256'],
                            data['wine_prefix_control']['stderr_sha256'])
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / 'summary.json'
            for change in (lambda d: d.pop('wine_prefix_control'),
                           lambda d: d.update(schema=1),
                           lambda d: d.update(native_without_wine=False),
                           lambda d: d.update(restored=False),
                           lambda d: d['events']['wine'][0].update(stderr_sha256=d['wine_prefix_control']['stderr_sha256']),
                           lambda d: d['events']['native'][-1].update(kernel='other'),
                           lambda d: d['comparison']['neko']['warm_median'].update(elapsed_us=1)):
                altered = deepcopy(data)
                change(altered)
                path.write_text(json.dumps(altered), encoding='utf-8')
                with self.assertRaises(ValueError):
                    report.replay(REFERENCE, path)

    def test_bounded_report_and_unique_json_fields(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / 'data'
            for data in (b'{"shell":0,"shell":42}', b' ' * 2**20 + b'{}'):
                path.write_bytes(data)
                with self.assertRaises(ValueError):
                    report.read(path)

    def test_distributed_sources_and_approved_fingerprints_are_consistent(self):
        code = (ROOT / 'compat/windows/native/sealed.rs').read_text(encoding='utf-8')
        for digest in report.APPROVED.values():
            self.assertEqual(code.count(digest), 1)
        self.assertEqual(self.ref['fixture']['binaries']['x64'], report.APPROVED)
        guest = (ROOT / 'tools/arch_native_guest.py').read_text(encoding='utf-8')
        self.assertNotIn('windows_native_report', guest)
        self.assertNotIn('reference.json', guest)

    @unittest.skipUnless(sys.platform == 'linux', 'Linux-only VM wrapper')
    def test_cli_cannot_combine_execution_modes_or_attach_unrelated_control(self):
        for arguments in (['--native', '--trace'], ['--control-x86', 'Trace.exe']):
            cmd = ['bash', 'os', 'arch', 'test-windows', '--kit', 'not-used', *arguments]
            child = subprocess.run(cmd, cwd=ROOT, timeout=10, capture_output=True)
            self.assertEqual(child.returncode, 2)
            self.assertNotIn(b'NEKO_X64_BEGIN', child.stdout)


if __name__ == '__main__':
    unittest.main()
