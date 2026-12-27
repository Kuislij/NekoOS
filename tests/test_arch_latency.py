"""The input timing protocol must fail if keystrokes or measured load are missing."""
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import arch_benchmark as bench
import arch_latency as latency


def sample():
    return {'phase': 'latency', 'profile': 'nekoos', 'pair': 1,
            'guest': {'interfaces': ['lo'],
                      'turns': [{'stage': stage, 'window_ms': 100, 'document_ms': 250, 'cpu_busy_pct': busy}
                                for stage, busy in zip(latency.STAGES, (4, 55, 7))]},
            'input_roundtrip_ms': {stage: list(range(1, 21)) for stage in latency.STAGES}}


class LatencyTests(unittest.TestCase):
    def test_roundtrip_requires_timestamped_ack_for_each_real_key(self):
        frames = [dict(event=verb, index=i, stage=name) for name in latency.STAGES
                  for i, _ in enumerate(latency.KEYS) for verb in ('ready', 'ack')]
        frames.append(dict(event='done', metrics=sample()['guest']))
        pipe = io.BytesIO(''.join(json.dumps(f) + '\n' for f in frames).encode())
        guest = Mock()
        with patch.object(latency.time, 'monotonic_ns', side_effect=range(0, 1000000000, 2000000)):
            obs = latency.receive(guest, pipe, 0)
        self.assertEqual(obs['input_roundtrip_ms']['loaded'], [2.0] * 20)
        self.assertEqual(guest.qmp.execute.call_count, 60)
        for event in ('ack', 'failed', 'done'):
            invalid = io.BytesIO((json.dumps(dict(event=event, stage='idle', index=0))+'\n').encode())
            with self.assertRaises(RuntimeError):
                latency.receive(guest, invalid, 0)

    def test_median_and_nearest_rank_on_twenty_observations(self):
        raw = sample()
        values = bench.summarize([raw])['nekoos/latency']
        self.assertEqual(values['loaded_input_median_ms']['median'], 10.5)
        self.assertEqual(values['recovered_input_p95_ms']['median'], 19)
        self.assertEqual(values['idle_document_ms']['median'], 250)
        raw['input_roundtrip_ms']['idle'].pop()
        with self.assertRaises(ValueError):
            latency.flatten(raw)

    def test_no_result_if_load_not_present_or_network_visible(self):
        raw = sample()
        raw['guest']['turns'][1]['cpu_busy_pct'] = 8
        with self.assertRaises(ValueError):
            latency.flatten(raw)
        raw = sample()
        raw['guest']['interfaces'].append('eth0')
        with self.assertRaises(ValueError):
            latency.flatten(raw)
