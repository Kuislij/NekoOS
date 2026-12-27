"""Benchmark protocol and statistics without starting a guest."""
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import arch_benchmark as bench


def result(value):
    return {'profile': 'nekoos', 'phase': 'fresh',
            'host_events_ms': {'shell': 10, 'input': value},
            'qemu_idle': {'cpu_core_pct': 1.5, 'rss_bytes': 12000, 'disk_read_bytes': 1, 'disk_written_bytes': 2},
            'guest': {'desktop': {'shell_ms': 5, 'input_ms': 9}, 'interfaces': ['lo'],
                      'idle': {'cpu_busy_pct': 0.3, 'memory_used_bytes': 3000, 'disk_read_bytes': 3,
                               'disk_written_bytes': 4},
                      'applications': [{'application': name, 'launch': n, 'window_ms': 20, 'action_ms': 22}
                                       for name in ('thunar', 'mousepad', 'firefox') for n in (1, 2)]}}


def messages(events):
    stream = io.BytesIO()
    for event in events:
        stream.write((json.dumps({'event': event, 'metrics': result(42)['guest']}) + '\n').encode())
    stream.seek(0)
    return stream


class BenchmarkTests(unittest.TestCase):
    def test_countdown_keeps_pairs_in_order_and_rejects_missing_or_noisy_proof(self):
        samples = []
        for phase in ('fresh', 'reboot'):
            for n, offset in enumerate((2200, 1800, 2300, 2100, 1900), 1):
                samples.append(dict(result(16000), pair=n, phase=phase))
                samples.append(dict(result(16000 + offset), profile='nekoos-3s', pair=n, phase=phase))
        pairs = bench.paired_results(list(reversed(samples)))
        self.assertTrue(pairs['fresh/vm_to_input_ms']['consistent_gain'])
        self.assertFalse(pairs['reboot/guest_input_ms']['consistent_gain'])
        self.assertEqual(pairs['fresh/vm_to_input_ms']['savings_ms'], [2200, 1800, 2300, 2100, 1900])
        samples[0]['host_events_ms']['input'] = 25000
        samples[2]['host_events_ms']['input'] = 30000
        self.assertFalse(bench.paired_results(samples)['fresh/vm_to_input_ms']['consistent_gain'])
        with self.assertRaises(ValueError):
            bench.paired_results(samples[:-1])

    def test_summary_separates_profiles_boot_phases_and_clocks(self):
        rows = [result(n) for n in (20, 40, 35, 91, 28)]
        rows.append(dict(result(99), profile='arch-xfce'))
        rows.append(dict(result(72), phase='reboot'))
        summary = bench.summarize(rows)
        self.assertEqual(len(summary), 3)
        metrics = summary['nekoos/fresh']
        self.assertEqual(metrics['vm_to_input_ms'], {'min': 20, 'max': 91, 'n': 5, 'median': 35, 'mad': 7})
        self.assertEqual(metrics['guest_input_ms']['median'], 9)
        self.assertEqual(metrics['before_guest_estimate_ms']['median'], 5)
        self.assertNotIn('autostart_thunar_ms', metrics)
        self.assertEqual(metrics['guest_idle_cpu_busy_pct']['median'], 0.3)
        self.assertEqual(metrics['host_qemu_idle_cpu_core_pct']['median'], 1.5)
        self.assertEqual(metrics['firefox_repeat_action_ms']['n'], 5)
        self.assertEqual(metrics['mousepad_first_window_ms']['n'], 5)

    def test_idle_process_interval_uses_per_core_cpu_and_counts_block_bytes(self):
        a = dict(at=0, ticks=100, rss=200, read=100, write=300)
        b = dict(at=2_000_000_000, ticks=320, rss=500, read=120, write=370)
        with patch.object(bench.os, 'sysconf', return_value=100):
            self.assertEqual(bench.host_interval(a, b), {'interval_ms': 2000, 'cpu_core_pct': 110.0,
                                                         'rss_bytes': 500, 'disk_read_bytes': 20,
                                                         'disk_written_bytes': 70})

    def test_missing_and_replayed_input_events_do_not_produce_results(self):
        guest = Mock(deadline=float('inf'))
        for series in (['input', 'input'], ['keyboard', 'keyboard'], ['idle_end'], ['shell', 'done'], ['bad'], []):
            with self.subTest(events=series), self.assertRaises(RuntimeError):
                bench.receive(guest, messages(series), 0)

    def test_hardware_key_only_follows_the_ready_terminal(self):
        guest = Mock(deadline=float('inf'))
        frames = messages(bench.EVENTS)
        with patch.object(bench, 'host_stats'), patch.object(bench, 'host_interval', return_value={'interval_ms': 5000}):
            sample = bench.receive(guest, frames, 0)
        guest.qmp.execute.assert_called_once_with('human-monitor-command', {'command-line': 'sendkey 7 60'})
        self.assertEqual(sample['qemu_idle']['interval_ms'], 5000)

    def test_requires_a_named_report_grub_and_bounded_runs(self):
        for profile, count, tag, delay in (('custom', 1, 'a', 0), ('nekoos', 0, 'a', 0),
                                           ('nekoos', 2, '../x', 0), ('nekoos', 2, 'a', -1)):
            with self.assertRaises(ValueError):
                bench.run(Path('/unused'), None, profile, count, tag, delay)
        with self.assertRaisesRegex(RuntimeError, 'GRUB'):
            bench.run(Path('/unused'), (None, {}, 'direct'), 'nekoos', 1, 'test')
