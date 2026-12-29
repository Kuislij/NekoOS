#!/usr/bin/env python3
"""Opt-in real mirror check. Seed only a private tmpfs prefix of the verified kernel or Wine package."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import arch_snapshot as snapshot
import arch_windows_kit as kit

KERNEL = ('linux-7.2.7.arch1-1-x86_64.pkg.tar.zst', 168888609,
          '4c922b4be698a85e13647928992d4d099dc5a530915bf82a631c2624784802a4')
WINE = kit.OLDER_PACKAGES['wine-11.17-1']
# Recorded prefixes before the original 600 s (kernel) and 150 s (Wine) timeouts.
SAMPLES = {KERNEL[0]: (KERNEL, 149598208, '2026/09/29', 'core', 'linux'),
           WINE[0]: (WINE, 41631690, kit.OLDER, 'extra', 'wine')}


def run(package, output):
    if package.name not in SAMPLES:
        raise ValueError('Expected the recorded Linux kernel or Wine package')
    entry, prefix, day, repo, name = SAMPLES[package.name]
    filename, size, digest = entry
    routes = snapshot.package_routes(kit.MIRRORS, day, repo, name, filename)
    if output.exists() or output.is_symlink() or package.is_symlink():
        raise ValueError('Choose the exact cached package and a fresh output name')
    snapshot.verify_file(package, digest, size)
    tmp = Path('/dev/shm')
    if (subprocess.check_output(['findmnt', '-rn', '-o', 'FSTYPE', str(tmp)], text=True).strip() != 'tmpfs'
            or shutil.disk_usage(tmp).free < 2 * size):
        raise RuntimeError('Insufficient local tmpfs space')
    calls = []
    actual = snapshot.request
    started = time.monotonic()

    def transfer(work, url, limit, offset):
        index = routes.index(url)
        if not calls:
            if index or offset:
                raise RuntimeError('Expected the initial request')
            with package.open('rb') as source, work.open('xb') as dest:
                remaining = prefix
                while remaining:
                    data = source.read(min(remaining, 1024**2))
                    if not data:
                        raise ValueError('Cached source changed')
                    dest.write(data)
                    remaining -= len(data)
            result = subprocess.CompletedProcess([], 28, '200')
        else:
            result = actual(work, url, limit, offset)
        after = work.lstat().st_size if work.exists() else 0
        calls.append(dict(route=index, simulated=index == 0, offset=offset, http=int(result.stdout),
                          curl=result.returncode, bytes_after=after))
        return result

    with tempfile.TemporaryDirectory(prefix='neko-resume-', dir=tmp) as scratch:
        dest = Path(scratch) / filename
        with patch.object(snapshot, 'request', side_effect=transfer):
            if entry == WINE:
                kit.download(dest.parent, *entry)
            else:
                snapshot.fetch(dest, routes, digest, size)
        snapshot.verify_file(dest, digest, size)
        if (len(calls) < 2 or not stat.S_ISREG(dest.lstat().st_mode) or dest.stat().st_size != size or
                calls[1]['offset'] != prefix):
            raise RuntimeError('Missing continuation attempt')
    summary = dict(schema=1, mode='simulated-prefix-real-mirrors', filename=filename, sha256=digest,
                   size=size, prefix=prefix, routes=routes, attempts=calls, reused_bytes=calls[-1]['offset'],
                   elapsed_seconds=round(time.monotonic() - started, 3),
                   curl=subprocess.check_output(['curl', '-q', '--version'], text=True).split()[1],
                   resolver_sha256=hashlib.sha256(Path(snapshot.__file__).read_bytes()).hexdigest())
    if entry == WINE:
        summary['kit_sha256'] = hashlib.sha256(Path(kit.__file__).read_bytes()).hexdigest()
    with output.open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(summary, stream, indent=2)
        stream.write('\n')
    print(f"NEKO_RESUME_REPLAY verified={size} reused={summary['reused_bytes']}")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('package', type=Path)
    parser.add_argument('output', type=Path)
    options = parser.parse_args()
    run(options.package, options.output)
