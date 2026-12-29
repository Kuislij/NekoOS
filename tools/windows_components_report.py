"""Recheck the public offline component records without installing a package."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_windows_components as components
import arch_windows_providers as providers
import arch_windows_runner as runner
import arch_vm as vm
from arch_windows_kit import require
from windows_native_report import read


def summary(data, *, check_sources=False):
    if data['suite'] == 'neko-providers-1':
        suite = providers
    else:
        suite = components
    suite.verify(data)
    if check_sources:
        require(suite.sources(vm.ROOT) == data['inputs'], 'Component inputs changed')
        sources = vm.ROOT / 'compat/windows/runner'
        require({name: vm.sha256_file(sources / name) for name in runner.SOURCES} == data['runner']['sources'],
                'Launcher inputs changed')
    counts = dict(Counter(item['kind'] for item in data['events']))
    result = dict(suite=data['suite'], boots=len(data['boots']), events=counts)
    if suite is providers:
        result.update(plans=len(data['preview']['cases']), controls=len(data['preview']['controls']),
                      decisions=data['decisions'])
    return result


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument('report', type=Path)
    p.add_argument('--check-sources', action='store_true', help='also require identical local QA inputs')
    args = p.parse_args()
    try:
        print(json.dumps(summary(read(args.report), check_sources=args.check_sources), indent=2))
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, IndexError, StopIteration) as error:
        sys.exit(f'NEKO_COMPONENT_INVALID {error}')
