"""Round-trip input measurements under a fixed single compressor workload."""
import json
import statistics
import time

PROBE = 'tools/arch_latency_guest.py'
STAGES = ('idle', 'loaded', 'recovered')
KEYS = '12345678901234567890'


def frame(pipe, expected):
    payload = pipe.readline(65537)
    at = time.monotonic_ns()
    if not payload or len(payload) > 65536:
        raise RuntimeError('Invalid latency frame')
    value = json.loads(payload)
    if value.get('event') == 'failed':
        raise RuntimeError(f"Latency test failed: {value.get('error')}")
    if any(value.get(k) != v for k, v in expected.items()):
        raise RuntimeError('Unexpected latency acknowledgement')
    return value, at


def roundtrips(guest, pipe):
    series = {}
    for stage in STAGES:
        samples = []
        for n, key in enumerate(KEYS):
            frame(pipe, dict(event='ready', stage=stage, index=n))
            before = time.monotonic_ns()
            guest.qmp.execute('human-monitor-command', {'command-line': f'sendkey {key} 35'})
            _, after = frame(pipe, dict(event='ack', stage=stage, index=n))
            samples.append(round((after - before) / 1e6, 3))
        series[stage] = samples
    return series


def receive(guest, pipe, started):
    series = roundtrips(guest, pipe)
    last, _ = frame(pipe, {'event': 'done'})
    guest_result = last['metrics']
    sample = {'guest': guest_result, 'input_roundtrip_ms': series}
    flatten(sample)
    return sample


def flatten(sample, *, online=False):
    guest = sample['guest']
    turns = guest['turns']
    interfaces = guest['interfaces']
    if ((interfaces != ['lo'] if not online else len(interfaces) != 2 or 'lo' not in interfaces)
            or [row['stage'] for row in turns] != list(STAGES)
            or not all(0 <= row['cpu_busy_pct'] <= 100 for row in turns)
            or turns[1]['cpu_busy_pct'] < max(30, turns[0]['cpu_busy_pct'] + 20)):
        raise ValueError('Missing workload or unexpected guest conditions')
    metrics = {}
    for row in turns:
        name = row['stage']
        values = sample['input_roundtrip_ms'][name]
        if (len(values) != len(KEYS) or any(type(x) not in (int, float) or not 0 < x < 10000 for x in values)
                or not 0 < row['window_ms'] <= row['document_ms']):
            raise ValueError('Invalid input series or document check')
        metrics[name + '_input_median_ms'] = statistics.median(values)
        metrics[name + '_input_p95_ms'] = sorted(values)[18]  # 19th of 20, nearest rank.
        metrics[name + '_document_ms'] = row['document_ms']
    return metrics
