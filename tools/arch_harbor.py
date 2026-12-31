#!/usr/bin/env python3
"""Run the Harbor Windows, Wine and NekoOS media trials or replay their measurements."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zlib

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_graphics_audit as audit
from arch_report import replay_bytes, require
from arch_update import atomic_json
import arch_vm as vm
import windows_harbor_report as report

GENERATOR = """from pathlib import Path
import sys, tempfile, threading
sys.path.insert(0, '/usr/local/lib/nekoos/graphics')
import video
with tempfile.TemporaryDirectory() as d:
    p = Path(d)
    video.raw(p, threading.Event())
    movie = video.encode(p, 'h264', threading.Event())
    sys.stdout.buffer.write(movie.read_bytes())
"""


def movie(root, folder):
    data = audit.sandbox(root, folder, 'python3', '-IB', '-c', GENERATOR, timeout=200)
    require(report.sha(data) == report.MOVIE and len(data) == 1134388, 'Wrong Lighthouse clip')
    return data


def clip():
    root = vm.ROOT
    require(sys.platform == 'linux' and os.geteuid() and root.resolve() == root
            and not str(root).startswith('/mnt/'), 'Run as a regular Linux user in Linux storage')
    arch = vm.safe_directory(root / 'build/arch')
    target = arch / 'Lighthouse.mp4'
    with vm.file_lock(arch / '.build.lock', shared=True):
        if not os.path.lexists(target):
            with tempfile.TemporaryDirectory(dir=arch) as d:
                raw = movie(vm.safe_directory(arch / 'rootfs'), Path(d))
            with target.open('xb') as f:
                f.write(raw)
        require(report.sha(report.read(target, 2 * 1024**2)) == report.MOVIE, 'Existing movie differs')
    return dict(mode='source', clip=report.MOVIE, path=str(target.relative_to(root)))


def reference(base):
    sources = {p: vm.sha256_file(vm.ROOT / p) for p in report.SOURCES}
    kit = vm.safe_directory(base)
    report.verify_kit(kit)
    folder = vm.safe_directory(kit / 'reference')
    host = report.decode(report.read(folder / 'windows.json'))
    logs = {}
    for key, _, _ in report.cases():
        source = vm.safe_directory(folder / key)
        require(report.sha(report.read(source / 'Lighthouse.mp4', 2 * 1024**2)) == report.MOVIE
                and report.sha(report.read(source / 'pier.sav')) == report.saved(1), 'Wrong MP4 or saved action')
        logs[key] = report.read(source / 'harbor.jsonl', 256 * 1024).decode('ascii')
    data = dict(schema=1, suite='harbor-reference', sources=sources,
                kit=report.read(kit / 'manifest.json').decode('ascii'), host=host, logs=logs)
    result = report.validate(data)
    report.verify_kit(kit)
    require(sources == {p: vm.sha256_file(vm.ROOT / p) for p in report.SOURCES}, 'Changed inputs')
    path = vm.ROOT / 'build/logs/harbor-windows.json'
    atomic_json(path, data)
    return dict(result, report_sha256=vm.sha256_file(path))


def unpack(raw, limit):
    """Accept exactly one complete gzip member, including a valid trailer."""
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        body = decoder.decompress(raw, limit + 1)
    except zlib.error as exc:
        raise ValueError('Invalid compressed Harbor report') from exc
    require(len(body) <= limit and decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail,
            'Incomplete, oversized or concatenated Harbor report')
    return body


def verify(path, commit):
    def select(data):
        require(type(data) is dict, 'Invalid Harbor report')
        if data.get('suite') == 'harbor-guest':
            import arch_harbor_report
            return arch_harbor_report
        return report

    limit = 16 * 1024**2
    stored = report.read(path, limit)
    compressed = path.suffix == '.gz'
    raw = unpack(stored, limit) if compressed else stored
    result = replay_bytes(raw, lambda data: select(data).validate(data),
                          lambda data: select(data).sources(data, commit), commit is not None)
    if compressed:
        result['compressed_sha256'] = report.sha(stored)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--clip', action='store_true')
    mode.add_argument('--reference', type=Path, metavar='KIT')
    mode.add_argument('--build-modules', type=Path, metavar='NEW_DIR')
    mode.add_argument('--guest', type=Path, metavar='HARBOR_KIT')
    mode.add_argument('--verify', type=Path, metavar='REPORT')
    parser.add_argument('--tide', type=Path, metavar='TIDE_KIT')
    parser.add_argument('--modules', type=Path, metavar='MODULES_DIR')
    parser.add_argument('--timeout', type=int, help='maximum seconds per boot')
    parser.add_argument('--cache', type=Path, metavar='PRIVATE_DIR')
    parser.add_argument('--download', action='store_true')
    parser.add_argument('--commit')
    args = parser.parse_args()
    if args.commit is not None and not args.verify:
        parser.error('--commit requires --verify')
    if bool(args.build_modules or args.guest) != bool(args.cache) or (args.download and not args.cache):
        parser.error('Use --build-modules or --guest with --cache and optional --download')
    if args.guest:
        if not args.modules or not args.tide:
            parser.error('--guest requires --modules and --tide')
        if args.timeout is None:
            args.timeout = 1200
        if not 120 <= args.timeout <= 3600:
            parser.error('Use a timeout of 120 to 3600 seconds')
    elif args.modules or args.tide or args.timeout is not None:
        parser.error('Use --modules, --tide and --timeout with --guest')
    try:
        if args.verify:
            result = verify(args.verify, args.commit)
        elif args.guest:
            import arch_harbor_vm

            result = arch_harbor_vm.run(args)
        elif args.clip:
            result = clip()
        elif args.build_modules:
            import arch_harbor_build as build

            result = build.publish(args.build_modules, args.cache, args.download)
        else:
            result = reference(args.reference)
        if result.get('failures'):
            print('NEKO_HARBOR_OBSERVED', json.dumps(result, sort_keys=True))
            return 2
        print('NEKO_HARBOR_PASSED', json.dumps(result, sort_keys=True))
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError, RuntimeError,
            subprocess.SubprocessError) as error:
        print(f'NEKO_HARBOR_FAILED {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
