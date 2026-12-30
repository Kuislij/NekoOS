#!/usr/bin/env python3
"""Read the Wind Direct3D reference without running an executable on the host."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_vm as vm
from arch_report import replay, require
from arch_update import atomic_json
import windows_wind_pixels as colors
import windows_wind_report as ref


def inputs():
    return {path: vm.sha256_file(vm.ROOT / path) for path in ref.SOURCES}


def reference(base):
    before = inputs()
    kit = vm.safe_directory(base)
    ref.verify_kit(kit)
    folder = vm.safe_directory(kit / 'reference')
    host = ref.decode(ref.read(folder / 'windows.json'))
    nvidia = any(k.endswith('-nvidia') for k in host['samples'])
    runs, images = {}, {}
    for key, *_ in ref.selectors(nvidia):
        source = vm.safe_directory(folder / key)
        require(ref.sha(ref.read(source / 'wind-flight.dat')) == ref.SAVE, 'Changed saved state')
        frames, logs = {}, []
        for n, stages in enumerate((ref.FIRST, ref.NEXT), 1):
            logs.append(ref.read(source / f'wind-{n}.jsonl').decode('ascii'))
            for stage in stages:
                raw = ref.read(source / f'wind-{n}-{stage}.ppm', 192 * 1024**2 + 64)
                frames[stage] = colors.sample(raw)
                if key == 'x64-12-reference' and stage in ('window', 'size', 'back'):
                    images[stage] = colors.png(raw)
        runs[key] = dict(frames=frames, logs=logs)
    require(before == inputs(), 'Changed inputs')
    ref.verify_kit(kit)
    data = dict(schema=1, suite='wind-reference', sources=before,
                kit=ref.read(kit / 'manifest.json').decode('ascii'), host=host, runs=runs,
                display=runs['x64-12-reference']['frames']['full']['size'],
                png={k: ref.sha(v) for k, v in images.items()})
    result = ref.validate(data)
    previews = vm.safe_directory(vm.ROOT / 'out/previews', create=True)
    for stage, raw in images.items():
        dest = previews / f'wind-windows-{stage}.png'
        with tempfile.NamedTemporaryFile(dir=previews, delete=False) as temp:
            temp.write(raw)
        ready = Path(temp.name)
        try:
            if dest.exists() or dest.is_symlink():
                vm.safe_regular(dest, writable=True)
            ready.replace(dest)
        finally:
            ready.unlink(missing_ok=True)
    report = vm.ROOT / 'build/logs/wind-windows.json'
    atomic_json(report, data)
    return dict(result, report_sha256=vm.sha256_file(report))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--reference', type=Path, metavar='KIT')
    mode.add_argument('--verify', type=Path, metavar='REPORT')
    parser.add_argument('--commit')
    args = parser.parse_args()
    if args.commit and not args.verify:
        parser.error('--commit requires --verify')
    try:
        if args.verify:
            result = replay(args.verify, ref.validate, lambda data: ref.sources(data, args.commit), bool(args.commit))
        else:
            result = reference(args.reference)
        print('NEKO_WIND_PASSED', json.dumps(result, sort_keys=True))
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError, RuntimeError,
            subprocess.SubprocessError) as error:
        print(f'NEKO_WIND_FAILED {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
