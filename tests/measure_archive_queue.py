"""Replay two fixed synthetic response schedules through the cache and checksum path."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import arch_snapshot as archive


def groups(items, stage):
    # arch_snapshot.prepare at 04f6c3a, before removing the 16-item barrier.
    with ThreadPoolExecutor(max_workers=4) as pool:
        items = list(items)
        for start in range(0, len(items), 16):
            list(pool.map(stage, items[start:start + 16]))


def run(method, delays):
    gate = threading.Lock()
    pending, peak = 0, 0
    received = set()
    payloads = {str(i): bytes([i]) * 4096 for i in range(len(delays))}
    digests = {name: hashlib.sha256(data).hexdigest() for name, data in payloads.items()}
    with tempfile.TemporaryDirectory(prefix='neko-fetch-') as name:
        work = Path(name)

        def fake_curl(command, **_):
            nonlocal pending, peak
            path = Path(command[command.index('--output') + 1])
            with gate:
                if command[0] != 'curl' or path.name in received or command[-1] != 'https://test.invalid/' + path.name:
                    raise RuntimeError('Unexpected transfer')
                received.add(path.name)
                pending += 1
                peak = max(peak, pending)
            time.sleep(delays[int(path.name)]/1000)
            path.write_bytes(payloads[path.name])
            with gate:
                pending -= 1
            return subprocess.CompletedProcess(command, 0, '200')

        def fetch(filename):
            archive.fetch(work / filename, ['https://test.invalid/' + filename], digests[filename], 4096)

        with patch.object(archive.subprocess, 'run', new=fake_curl), redirect_stdout(io.StringIO()):
            start = time.monotonic_ns()
            method(payloads, fetch)
            elapsed = time.monotonic_ns() - start
        if peak > 4 or pending or received != set(payloads) or {p.name: p.read_bytes() for p in work.iterdir()} != payloads:
            raise RuntimeError('Different cache contents, concurrency or incomplete transfer')
        return dict(ms=round(elapsed/10**6, 3), peak=peak)


def series(delays):
    methods = [('groups', groups), ('queue', archive.stage_packages)]
    rows = []
    for i in range(6):
        order = methods if i % 2 == 0 else methods[::-1]
        rows.append({key: run(fn, delays) for key, fn in order})
    medians = {k: round(statistics.median(r[k]['ms'] for r in rows), 3) for k, _ in methods}
    return dict(delays_ms=delays, bytes_per_file=4096, rows=rows, medians_ms=medians,
                faster=sum(row['queue']['ms'] < row['groups']['ms'] for row in rows))


if __name__ == '__main__':
    print(json.dumps(dict(scope='Synthetic curl times. Real worker pool, file publication, SHA-256. No network.',
                          uniform=series([6] * 64), mixed=series(([6] * 15 + [80]) * 4)), indent=2))
