"""Replay must check each input event and each stage, not trust a cached verdict."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_measure as measure
import arch_session as session
import arch_session_report as report
from test_arch_session import sample


def example(link='both', delta=1100):
    rows = []
    for pair, network, profile in session.plan(link, 'immediate', 5):
        for phase in ('fresh', 'reboot'):
            row = sample()
            row.update(pair=pair, network=network, profile=profile, phase=phase)
            extra = 10000 if profile == 'baseline' else 10000 - delta
            row['host_events_ms'] = {key: value + extra for key, value in row['host_events_ms'].items()}
            guest = row['guest']
            guest.update(kernel='qa', versions={'xfce': 'qa'}, display='1280 800', packages_sha256='5' * 64,
                         processes_ms={'lightdm': 1}, window_s=5)
            if network == 'online':
                guest.update(default_route=True, interfaces=['lo', 'eth0'])
            for stage in guest['observations']:
                stage.update(seen_before=70, seen_after=80, wakeup_top={'a': 234})
            rows.append(row)
    machine = dict.fromkeys(report.limits.MACHINE_KEYS, 'fixture')
    machine.update(network=link, memory='1536M', guest_idle_seconds=5)
    return dict(result='passed', scenario='session', format=1, commit='a' * 40, source_dirty=False,
                machine=machine, profiles=['baseline', 'immediate'], pairs=5, samples=rows,
                system_sha256='4' * 64, packages_sha256='5' * 64,
                inputs_sha256=dict.fromkeys(session.INPUTS, '1' * 64),
                summary=session.summary(rows), comparison=session.paired(rows, link, 'immediate', 5))


class SessionReport(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name) / 'series.json'

    def test_public_cli_distinguishes_valid_report_and_decision(self):
        for link, delta, status, code in [('both', 1100, 'gain', 0), ('both', 120, 'blocked', 2),
                                          ('online', 1100, 'exploratory', 3)]:
            self.path.write_text(json.dumps(example(link, delta)))
            out = io.StringIO()
            args = ['session-report', str(self.path)]
            with redirect_stdout(out):
                self.assertEqual(measure.main(args + ['--require-gain', '--json']), code)
            result = json.loads(out.getvalue())
            self.assertEqual(result['decision'], status)
            self.assertEqual(result['boots'], 40 if link == 'both' else 20)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(measure.main(args), 0)

    def test_settled_window_is_separate_and_required_on_every_boot_when_enabled(self):
        data = example()
        data['machine']['settled_delay_seconds'] = 15
        with self.assertRaises(ValueError):
            report.validate(data)
        for row in data['samples']:
            guest = row['guest']
            guest['settled'] = dict(guest['observations'][0], stage='settled', waited_ms=15009)
        data['summary'] = session.summary(data['samples'])
        data['comparison'] = session.paired(data['samples'], 'both', 'immediate', 5)
        actual = report.validate(data)
        self.assertIn('settled_cpu_busy_pct', actual['comparison']['by_phase']['online/reboot'])
        self.assertIn('settled_wakeups_per_s', actual['summary']['offline/fresh/baseline'])
        self.assertIn('через 15 с', report.describe(actual))
        guest['settled']['waited_ms'] = 100
        with self.assertRaises(ValueError):
            report.validate(data)
        guest.pop('settled')
        with self.assertRaises(ValueError):
            session.paired(data['samples'], 'both', 'immediate', 5)

    def test_rejects_partial_inconsistent_or_unverifiable_results(self):
        original = json.dumps(example())
        changes = (lambda d: d.update(result='failed'), lambda d: d.update(source_dirty=True),
                   lambda d: d.update(comparison={'verdict': 'gain'}),
                   lambda d: d['samples'].pop(), lambda d: d['samples'].reverse(),
                   lambda d: d['samples'][0]['input_roundtrip_ms']['loaded'].pop(),
                   lambda d: d['samples'][1]['guest'].update(kernel='other'),
                   lambda d: d['samples'][2]['guest'].update(packages_sha256='0' * 64),
                   lambda d: d['samples'][3]['guest']['observations'][0].update(wakeups=1),
                   lambda d: d['samples'][3]['guest']['observations'][0].update(wakeup_top={'a': 250, 'b': -1}),
                   lambda d: d['samples'][3]['guest']['observations'][0].update(seen_before=True),
                   lambda d: d['samples'][4]['guest']['observations'][0].update(disk_read_bytes=-25),
                   lambda d: d['samples'][5]['guest'].update(default_route=False),
                   lambda d: d['inputs_sha256'].pop('tools/arch_session.py'),
                   lambda d: d['summary']['online/reboot/immediate'].update(input_ms=2))
        for index, change in enumerate(changes):
            data = json.loads(original)
            change(data)
            with self.subTest(index=index), self.assertRaises(ValueError):
                report.validate(data)

    def test_duplicate_keys_and_unavailable_source_cannot_validate(self):
        self.path.write_text('{"format":1,"format":1}')
        with self.assertRaisesRegex(ValueError, 'Повторяющееся'):
            report.inspect(self.path)
        self.path.write_text(json.dumps(example()))
        with patch('arch_report.subprocess.check_output', return_value=b'unexpected file') as read:
            with self.assertRaisesRegex(ValueError, 'входной файл'):
                report.inspect(self.path, True)
            self.assertEqual(read.call_count, 1)
            self.assertEqual(read.call_args.args[0][:3], ['git', 'cat-file', 'blob'])


if __name__ == '__main__':
    unittest.main()
