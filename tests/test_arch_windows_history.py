"""Separate original binaries, local launches and full reference comparisons."""
import copy
import gzip
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_windows_history as history
import arch_windows_eras as eras
import arch_history_guest as guest


class HistoricMedia(unittest.TestCase):
    def setUp(self):
        self.ref = eras.vm.read_json(eras.REFERENCE)

    def test_exact_media_and_interpreters(self):
        rows = history.specs(ROOT, self.ref)
        self.assertEqual([r['architecture'] for r in rows], ['x86', 'x64', 'x86', 'x86-16'])
        self.assertEqual([r['version'] for r in rows], ['2.5', '3.4.2', '1.5.2', '1.0.1'])
        self.assertEqual(rows[-1]['program'], 'qwpython.exe')
        self.assertEqual(rows[-1]['exe_sha256'], rows[-1]['program_sha256'])
        for row in rows[:-1]:
            self.assertEqual(row['probe_sha256'], self.ref['fixture']['binaries'][row['architecture']]['Probe.exe'])
            for key in ('sha256', 'library_sha256', 'exe_sha256', 'probe_sha256'):
                self.assertRegex(row[key], r'^[0-9a-f]{64}$')

    def test_unreviewed_filename_does_not_reach_the_image(self):
        spec = eras.vm.read_json(ROOT / history.PROGRAMS)
        spec['programs'][0]['material'] = '../other.msi'
        with patch.object(eras.vm, 'read_json', side_effect=[eras.vm.read_json(eras.CATALOG), spec]):
            with self.assertRaises(RuntimeError):
                history.specs(ROOT, self.ref)

    def test_rejects_modified_and_linked_installer(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            item = history.specs(ROOT, self.ref)[0]
            filename = folder / item['material']
            with filename.open('xb') as f:
                f.truncate(item['size'])
            for dest in ('changed', 'link'):
                target = folder / dest
                target.mkdir()
                if dest == 'link':
                    filename.rename(folder / 'actual')
                    filename.symlink_to(folder / 'actual')
                with self.assertRaises(RuntimeError):
                    history.prepare(ROOT, folder, target, self.ref)
                self.assertEqual(list((target / 'historical').iterdir()), [])

    def test_a_real_win16_example_is_not_a_1994_dos_build(self):
        media = eras.vm.read_json(eras.PYTHON_101)['entries']
        self.assertEqual([(i['program'], i['format']) for i in media],
                         [('qwpython.exe', 'win16-ne'), ('16python.exe', 'dos-mz')])
        self.assertNotEqual(media[0]['program_sha256'], media[1]['program_sha256'])
        with tempfile.TemporaryDirectory() as name, patch.object(eras, 'inspect') as inspect:
            root = Path(name)
            with (root / media[0]['material']).open('xb') as f:
                f.truncate(media[0]['size'])
            with self.assertRaises(RuntimeError):
                eras.identify_101(root, None)
            inspect.assert_not_called()

    def test_archive_members_are_bounded_and_exact(self):
        stream = io.BytesIO()
        data = b'NE'
        with zipfile.ZipFile(stream, 'w') as archive:
            archive.writestr('Program.exe', data)
        spec = {'size': len(data), 'sha256': history.digest(data)}
        self.assertEqual(eras.fixed_member(stream.getvalue(), 'Program.exe', spec), data)
        for name, metadata in (('Missing.exe', spec), ('Program.exe', dict(spec, size=1)),
                               ('Program.exe', dict(spec, sha256='0' * 64))):
            with self.assertRaises(RuntimeError):
                eras.fixed_member(stream.getvalue(), name, metadata)

    def test_oldest_interpreter_has_a_distinct_bytes_case(self):
        for install in (True, False):
            ancient = guest.sample(True, install)
            modern = guest.sample(False, install)
            self.assertIn('Record.txt', ancient)
            self.assertNotIn('Record.txt', modern)
            for program in (modern, ancient):
                self.assertTrue(program.isascii())
                self.assertNotIn('import os', program)

    def test_single_session_not_a_reopen_or_uninstall(self):
        with self.assertRaises(RuntimeError):
            history.verify([{}, {}, {}], self.ref)

    def test_quickwin_script_cannot_reuse_first_success_marker(self):
        spec = history.specs(ROOT, self.ref)[-1]
        for stage, name in (('install', 'DONE.TXT'), ('reopen', 'AGAIN.TXT')):
            case = guest.QuickWin(spec, stage)
            code = case.program()
            self.assertTrue(code.isascii())
            self.assertEqual(code.count("open('RECORD.TXT','wb')"), int(stage == 'install'))
            self.assertIn(name, code)
            self.assertIn(guest.octal(guest.EDITED), code)
            self.assertNotIn('assert ', code)
            self.assertEqual(case.exe.name, 'QWPYTHON.EXE')

    def test_quickwin_both_hashes_and_output_bound(self):
        for data in (b'MZ', b'\x00' * (2**20 + 1)):
            payload = gzip.compress(data)
            spec = dict(size=len(payload), sha256=history.digest(payload),
                        program_size=len(data), program_sha256=history.digest(data))
            if len(data) < 2**20:
                self.assertEqual(history.uncompress(payload, spec), data)
            else:
                with self.assertRaises(RuntimeError):
                    history.uncompress(payload, spec)
            for key in ('sha256', 'program_sha256', 'program_size', 'size'):
                modified = dict(spec, **{key: 1 if 'size' in key else '0' * 64})
                with self.assertRaises(RuntimeError):
                    history.uncompress(payload, modified)


    def test_historical_evidence_requires_the_actual_reopen_and_expected_limits(self):
        path = ROOT / 'docs/validation/windows-history-2026-12-29.json'
        report = eras.report_input(path, self.ref)
        summary = eras.vm.read_json(ROOT / 'docs/validation/windows-generations-2026-12-29.json')
        self.assertEqual(summary['evidence']['history'], eras.vm.sha256_file(path))
        self.assertEqual(report['history_suite'], history.SUITE)
        self.assertEqual(report['runner']['history'][history.PROGRAMS], eras.vm.sha256_file(ROOT / history.PROGRAMS))
        self.assertEqual(summary['counts'], {'compared': 1, 'local-only': 3, 'partial': 2,
                                             'original-media-required': 0, 'identified-only': 0})
        self.assertEqual([r['status'] for r in summary['results'][:2]], ['partial', 'partial'])
        for row in summary['results'][:5]:
            self.assertEqual(row['windows_reference'], 'missing')
            self.assertEqual((row['cpu_emulation'], row['windows_guest']), ('not-tested', 'not-tested'))
        events = report['events']
        history.verify(events, self.ref)
        for index, key, value in ((0, 'codes', {'create': 0, 'setup': False, 'edit': 0}),
                                  (4, 'document_sha256', '0' * 64), (5, 'stage', 'install'),
                                  (6, 'uninstalled', True), (6, 'retained', []),
                                  (7, 'unicode_path', True), (7, 'window', 'cmd.exe'),
                                  (7, 'executable', '0' * 64), (7, 'uninstalled', 1)):
            modified = copy.deepcopy(events)
            modified[index][key] = value
            with self.subTest(index=index, key=key), self.assertRaises(RuntimeError):
                history.verify(modified, self.ref)
