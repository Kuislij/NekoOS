"""Replay the captured Windows run without executing any binaries."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_windows_trace as host
import windows_trace as trace

REPORT = ROOT / 'docs/validation/trace-windows-2026-12-29.json'


class Compare(unittest.TestCase):
    def setUp(self):
        self.before = trace.read(REPORT)
        self.after = copy.deepcopy(self.before)
        self.events = self.after['runs'][0]['events']

    def compare(self):
        return trace.compare(self.before, self.after)

    def step(self, key):
        return next(v for v in self.events if v[0] == key)

    def test_reference_is_complete_and_matches_the_fixture(self):
        self.assertEqual(self.compare(), dict(status='match', events=936, runs=12))
        meta = self.before['fixture']
        for name in trace.SOURCES:
            self.assertEqual(trace.sha((ROOT / 'compat/windows/probes' / name).read_bytes()), meta['sources'][name])
        for item in self.before['runs']:
            self.assertEqual(item['final'], [2, 0] * 5)
        self.assertEqual(self.step('read.replace')[1:], [0, 32])
        self.assertEqual(self.step('delete.replace')[1:], [1, 0])
        self.assertEqual(self.step('delete.held_bytes')[1:], [1, 0])
        self.assertEqual(self.step('delete.path_bytes')[1:], [2, 0])

    def test_offline_guest_reports_reproduce_all_three_comparisons(self):
        def path(mode):
            return REPORT.with_name(f'trace-{mode}-2026-12-29.json')

        summary = trace.read(path('summary'))
        self.assertEqual((summary['suite'], summary['network'], summary['result']),
                         (trace.SUITE, 'none', 'match'))
        names = ('windows', 'wine', 'neko')
        self.assertEqual(summary['reports'], {k: trace.sha(path(k).read_bytes()) for k in names})
        ref, stock, integrated = (trace.read(path(k)) for k in names)
        self.assertEqual([x['environment'] for x in (ref, stock, integrated)],
                         ['windows-host', 'wine', 'neko'])
        replay = dict(wine=trace.compare(ref, stock), neko=trace.compare(ref, integrated),
                      neko_vs_wine=trace.compare(stock, integrated))
        self.assertEqual(summary['comparison'], replay)
        for result in replay.values():
            self.assertEqual(result, dict(status='match', events=936, runs=12))

    def test_first_error_is_visible_even_with_equal_bytes_and_later_failures(self):
        self.step('read.replace')[2] = 5
        self.step('sync.priority')[1] = 1
        self.assertEqual(self.compare(), dict(status='different', arch='x86', round=1,
                         step='read.replace', expected=['read.replace', 0, 32],
                         observed=['read.replace', 0, 5], same_final_bytes=True))

    def test_real_race_order_is_allowed_but_a_guaranteed_priority_is_not(self):
        i = trace.ORDER.index('sync.left')
        self.events[i], self.events[i+1] = self.events[i+1], self.events[i]
        self.step('sync.first')[1] ^= 1
        self.assertEqual(self.compare()['status'], 'match')
        self.step('sync.priority')[1] = 1
        self.assertEqual(self.compare()['step'], 'sync.priority')
        self.step('sync.first')[1] = 258
        self.assertEqual(self.compare()['step'], 'sync.first')

    def test_another_exe_is_not_comparable(self):
        self.after['fixture']['binaries']['x64']['Trace.exe'] = '0' * 64
        self.assertEqual(self.compare()['status'], 'incomparable')
        self.assertEqual(self.compare()['arch'], 'x64')

    def test_missing_event_duplicate_and_wider_reordering_fail_closed(self):
        at = trace.ORDER.index('sync.release')
        removed = self.events.pop(at)
        self.assertEqual(self.compare()['status'], 'incomplete')
        self.assertEqual(self.compare()['step'], 'sync.release')
        self.events.insert(at, removed)
        self.events.insert(at, removed)
        self.assertEqual(self.compare()['status'], 'incomplete')
        self.events.pop(at)
        self.events[at], self.events[at+1] = self.events[at+1], self.events[at]
        self.assertEqual(self.compare()['status'], 'incomplete')

    def test_final_bytes_independently_rechecked(self):
        self.after['runs'][-1]['final'][0] = 1
        result = self.compare()
        self.assertEqual((result['status'], result['arch'], result['round'], result['step']),
                         ('different', 'x64', 6, 'final'))

    def test_invalid_or_private_fields_and_ambiguous_values_are_refused(self):
        for key, value in (('path', '/home/private'), ('schema', True), ('platform', 'C:\\private'),
                           ('runs', self.after['runs'][:-1])):
            with self.subTest(key=key), self.assertRaises(ValueError):
                trace.check_report({**self.after, key: value})
        for value in (True, 'private', -1, 2**32, 0.0):
            self.step('exclusive.hold')[2] = value
            with self.assertRaises(ValueError):
                self.compare()
        self.step('exclusive.hold')[2] = 0
        self.events[0][0] = '/home/private'
        with self.assertRaises(ValueError):
            self.compare()

    def test_cli_returns_a_machine_readable_first_difference(self):
        with tempfile.TemporaryDirectory() as name:
            data = Path(name) / 'other.json'
            cmd = [sys.executable, '-IB', str(ROOT / 'tools/windows_trace.py'), 'compare', str(REPORT), str(data)]
            self.step('sync.alive')[1] = 37
            data.write_text(json.dumps(self.after))
            result = subprocess.run(cmd, text=True, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(json.loads(result.stdout)['step'], 'sync.alive')
            self.events.pop(0)
            data.write_text(json.dumps(self.after))
            self.assertEqual(subprocess.run(cmd, capture_output=True, timeout=10).returncode, 2)
            data.write_text('{"schema":1,"schema":1}')
            with self.assertRaisesRegex(ValueError, 'Повторяющийся'):
                trace.read(data)

    def test_guest_output_cannot_omit_a_run_or_mix_runtimes(self):
        class Fake:
            lines = ['NEKO_TRACE_RUNTIME wine wine-11.18', 'NEKO_TRACE_EVENT neko {}']

            def content(self):
                return '\n'.join(self.lines)

            def check(self, script, token):
                assert '--repetitions 6' in script and token.endswith('_WINE')

        guest = Fake()
        guest.lines.extend('NEKO_TRACE_EVENT wine ' + json.dumps(r) for r in self.before['runs'])
        self.assertEqual(host.collect(guest, 'wine', self.before)['runs'], self.before['runs'])
        guest.lines.pop()
        with self.assertRaises(ValueError):
            host.collect(guest, 'wine', self.before)


if __name__ == '__main__':
    unittest.main()
