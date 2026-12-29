"""Replay the private display QA and summarize its two local input paths."""
import argparse
import json
from pathlib import Path
from statistics import median
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_windows_seamless as windows
from arch_windows_kit import require
from windows_native_report import read


def summary(data, *, check_sources=False):
    windows.verify(data)
    if check_sources:
        require(windows.sources(windows.vm.ROOT) == data['inputs'], 'Desktop inputs changed')
    result = {}
    for mode in ('separate', 'windows'):
        runs = [row for row in data['samples'] if row['mode'] == mode]
        responses = sorted(value for row in runs for value in row['events_us'])
        # Nearest rank over all measured keys. Every run contributes equally.
        p95 = (95 * len(responses) + 99) // 100
        result[mode] = dict(
            runs=len(runs), events=len(responses),
            median_us=median(responses), p95_us=responses[p95 - 1],
            run_medians_us=[median(row['events_us']) for row in runs],
            idle_median_bytes=median(median(row['memory']) for row in runs),
            peak_median_bytes=median(row['peak'] for row in runs),
            idle_median_core_pct=round(median(100 * row['cpu_us'] / row['elapsed_us'] for row in runs), 3))
    return result


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument('report', type=Path)
    p.add_argument('--check-sources', action='store_true', help='also require identical local QA inputs')
    args = p.parse_args()
    try:
        result = summary(read(args.report), check_sources=args.check_sources)
        print(json.dumps(result, indent=2))
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, IndexError) as error:
        sys.exit(f'NEKO_WINDOW_INVALID {error}')
