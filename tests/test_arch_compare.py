"""Repeatable fixtures for the performance gate. These tests never launch a VM."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import arch_compare as gate
import arch_measure


def sample(stamp=1, values=(21000, 20000, 19000, 21000, 20500)):
    machine = dict.fromkeys(gate.MACHINE_KEYS, 'test')
    machine.update(power={'power_source': 'Online', 'power_scheme': 'balanced'}, guest_idle_seconds=6)
    report = {'format': 1, 'profiles': ['nekoos'], 'commit': 'a' * 40, 'scope': 'installed-vm',
              'system_sha256': 'b' * 64, 'packages_sha256': 'c' * 64, 'profile_sha256': 'd' * 64,
              'inputs_sha256': {gate.bench.PROBE: 'e' * 64}, 'pairs': len(values), 'delay_fixture_ms': 0,
              'machine': machine, 'samples': [], 'started_utc': f'2026-02-02T02:02:{stamp:02}+00:00',
              'source_dirty': False, 'result': 'passed', 'snapshot': '2026/01/01'}
    for phase in ('fresh', 'reboot'):
        for index, value in enumerate(values):
            guest = {'desktop': {'shell_ms': 10000, 'input_ms': 13000}, 'interfaces': ['lo'],
                     'kernel': '6.9', 'display': '1280 800', 'packages_sha256': report['packages_sha256'],
                     'versions': {'linux': '6.9-1'},
                     'idle': {'cpu_busy_pct': 0.1, 'memory_used_bytes': 3 * gate.MIB, 'disk_read_bytes': 0,
                              'disk_written_bytes': 0, 'interval_ms': 6000},
                     'applications': [{'application': name, 'launch': n, 'window_ms': 150, 'action_ms': 222}
                                      for name, n in gate.bench.APPLICATIONS]}
            report['samples'].append({'phase': phase, 'profile': 'nekoos', 'pair': index + 1, 'guest': guest,
                                      'host_events_ms': {'shell': 16000, 'input': value},
                                      'qemu_idle': {'cpu_core_pct': 1.5, 'rss_bytes': 12000, 'disk_read_bytes': 0,
                                                    'interval_ms': 6003, 'disk_written_bytes': 2}})
    return report


class CompareTests(unittest.TestCase):
    def test_limit_calculated_before_candidate_and_no_cross_phase_pooling(self):
        upper = gate.compare(sample(), component='boot')
        self.assertEqual(upper['status'], 'limits')
        name = 'fresh/vm_to_input_ms'
        self.assertEqual(upper['metrics'][name]['upper'], 22550)
        later = sample(2)
        for row in later['samples'][:4]:
            row['host_events_ms']['input'] = 25000
        # A stale or forged precomputed summary must not affect the decision.
        later['summary'] = {'nekoos/fresh': {'vm_to_input_ms': {'median': 1}}}
        changed = gate.compare(sample(), later)
        self.assertEqual(changed['status'], 'blocked')
        self.assertEqual(changed['metrics'][name]['over'], 4)
        self.assertEqual(changed['metrics'][name]['upper'], upper['metrics'][name]['upper'])
        self.assertEqual(changed['metrics']['reboot/vm_to_input_ms']['status'], 'pass')
        self.assertEqual(changed['metrics'][name]['candidate']['raw'], [25000]*4 + [20500])
        self.assertEqual(gate.compare(sample(), later, component='idle')['status'], 'pass')
        self.assertEqual(gate.compare(sample(), sample(3))['status'], 'pass')

    def test_jitter_mixed_and_wide_series(self):
        self.assertEqual(gate.compare(sample(), sample(2, (21000, 21500, 22000, 21300, 40000)))['status'], 'pass')
        self.assertEqual(gate.compare(sample(), sample(2, (25000, 25000, 25000, 20900, 21800)))['status'], 'review')
        self.assertEqual(gate.compare(sample(), sample(2, (16000, 16000, 21000, 25000, 26000)))['status'], 'review')

    def test_never_silently_substitute_zero(self):
        for invalid in (None, '', -1, True, float('nan'), float('inf')):
            later = sample(2)
            later['samples'][0]['guest']['idle']['cpu_busy_pct'] = invalid
            result = gate.compare(sample(), later)
            self.assertEqual(result['status'], 'review')
            self.assertFalse(result['metrics'])
        for bad in (sample(2, (20000,)*4), sample(2)):
            if bad['pairs'] == 5:
                bad['samples'].pop()
            self.assertEqual(gate.compare(sample(), bad)['status'], 'review')
        old = sample()
        old['samples'][0]['pair'] = 2
        self.assertEqual(gate.compare(old, sample(2))['status'], 'review')

    def test_host_or_scope_changes_and_unverified_baselines(self):
        for key in ('host_cache', 'guest_cache', 'accel', 'memory', 'machine', 'graphics', 'network', 'cpu_model'):
            later = sample(2)
            later['machine'][key] = 'other'
            self.assertEqual(gate.compare(sample(), later)['status'], 'incompatible')
        battery = sample(2)
        battery['machine']['power']['power_source'] = 'Offline'
        self.assertEqual(gate.compare(sample(), battery)['status'], 'incompatible')
        battery['machine']['power']['power_scheme'] = None
        self.assertEqual(gate.compare(sample(), battery)['status'], 'review')
        for change in (dict(scope='live'), dict(scope='host'), dict(scope='hardware'), dict(source_dirty=True),
                       dict(result='failed'), dict(delay_fixture_ms=1000), dict(profiles=['arch-xfce'])):
            self.assertEqual(gate.compare(dict(sample(), **change), sample(2))['status'], 'review')
        self.assertEqual(gate.compare(sample(), sample())['status'], 'review')
        self.assertEqual(gate.compare(sample(), dict(sample(2), delay_fixture_ms=1))['status'], 'review')

    def test_distinct_early_and_repeat_launches_and_host_and_guest_counters(self):
        later = sample(2)
        for row in later['samples']:
            row['guest']['applications'][-1]['action_ms'] += 500
            row['qemu_idle']['disk_written_bytes'] = 10 * gate.MIB
        v = gate.compare(sample(), later)['metrics']
        self.assertEqual(v['fresh/firefox_repeat_action_ms']['status'], 'blocked')
        self.assertEqual(v['fresh/firefox_first_action_ms']['status'], 'pass')
        self.assertEqual(v['fresh/host_qemu_idle_disk_written_bytes']['status'], 'blocked')
        self.assertEqual(v['fresh/guest_idle_disk_written_bytes']['status'], 'pass')

    def test_latency_uses_separate_boot_population_and_all_twenty_keys(self):
        def loaded(stamp, value):
            report = sample(stamp)
            report.update(scenario='latency', samples=report['samples'][:5])
            report['machine']['workload'] = 'test'
            report['inputs_sha256'][gate.latency.PROBE] = 'f' * 64
            for row in report['samples']:
                row['phase'] = 'latency'
                row['guest']['turns'] = [
                    {'stage': name, 'document_ms': 300, 'window_ms': 200, 'cpu_busy_pct': cpu}
                    for name, cpu in zip(gate.latency.STAGES, (3, 54, 6))]
                row['input_roundtrip_ms'] = {name: [value] * 20 for name in gate.latency.STAGES}
            return report
        self.assertEqual(gate.compare(loaded(1, 3), loaded(2, 4))['status'], 'pass')
        self.assertEqual(gate.compare(loaded(1, 3), loaded(2, 18))['status'], 'blocked')
        self.assertEqual(gate.compare(loaded(1, 3), sample(2))['status'], 'review')
        self.assertEqual(gate.compare(loaded(1, 3), loaded(2, 5), component='boot')['status'], 'review')

    def test_cli_writes_json_and_stops_promotion(self):
        with tempfile.TemporaryDirectory() as work:
            a = Path(work) / 'base.json'
            b = Path(work) / 'candidate.json'
            a.write_text(json.dumps(sample()))
            for case, code in ((sample(2), 0), (sample(2, (30000,)*5), 2), (sample(2, (20000,)), 3)):
                b.write_text(json.dumps(case))
                with contextlib.redirect_stdout(io.StringIO()) as stream:
                    status = arch_measure.main(['compare', str(a), str(b), '--component', 'boot', '--json'])
                doc = json.loads(stream.getvalue())
                self.assertEqual(status, code)
                self.assertEqual(len(doc['candidate_sha256']), 64)
