#!/usr/bin/env python3
"""Test Wind in disposable offline VMs or replay observations. No host execution of Windows binaries."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_vm as vm
import arch_wind_report as report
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


def verifier(data):
    if data.get('suite') == 'wind-virgl':
        import arch_wind_virgl_report
        return arch_wind_virgl_report
    return report if data.get('suite') == 'wind-guest' else ref


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--reference', type=Path, metavar='KIT')
    mode.add_argument('--guest', type=Path, metavar='KIT')
    mode.add_argument('--verify', type=Path, metavar='REPORT')
    parser.add_argument('--packages', type=Path, metavar='PRIVATE_CACHE')
    parser.add_argument('--download', action='store_true')
    parser.add_argument('--virgl', action='store_true', help='Use the WSL2 VirGL guest for WineD3D 9 and 11')
    parser.add_argument('--timeout', type=int, help='seconds per guest boot, default 1800')
    parser.add_argument('--measurements', action='store_true', help='show the timing table for a guest report')
    parser.add_argument('--commit')
    args = parser.parse_args()
    if (args.commit is not None or args.measurements) and not args.verify:
        parser.error('--commit and --measurements require --verify')
    if args.virgl and not args.guest:
        parser.error('--virgl requires --guest')
    if args.guest:
        if not args.packages:
            parser.error('--guest requires --packages pointing to a private cache')
        if args.timeout is None:
            args.timeout = 1800
        if not 300 <= args.timeout <= 7200:
            parser.error('--timeout must be between 300 and 7200 seconds')
    elif args.packages or args.download or args.timeout is not None:
        parser.error('--packages, --download and --timeout require --guest')
    try:
        if args.verify:
            result = replay(args.verify, lambda data: verifier(data).validate(data),
                            lambda data: verifier(data).sources(data, args.commit), args.commit is not None)
            if args.measurements:
                data = ref.read(args.verify, 16 * 1024**2)
                require(ref.sha(data) == result['report_sha256'] and result['mode'] == 'guest',
                        'Need the verified guest report')
                for row in report.measurements(ref.decode(data)):
                    print('NEKO_WIND_PAIR', json.dumps(row, sort_keys=True))
        elif args.virgl:
            import arch_wind_virgl
            result = arch_wind_virgl.run(args)
        elif args.guest:
            import arch_wind_vm
            result = arch_wind_vm.run(args)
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
