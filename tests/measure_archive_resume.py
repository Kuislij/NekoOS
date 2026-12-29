#!/usr/bin/env python3
"""Opt-in real mirror check. Seed only a private tmpfs prefix of the verified test kernel."""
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

FILE = 'linux-7.2.7.arch1-1-x86_64.pkg.tar.zst'
DIGEST = '4c922b4be698a85e13647928992d4d099dc5a530915bf82a631c2624784802a4'
SIZE = 168888609
# Last observed partial length before the 600-second transfer deadline.
PREFIX = 149598208
PRIMARY = 'https://archive.archlinux.org'
SECONDARY = 'https://umea.archive.pkgbuild.com'
REPO = '/repos/2026/09/29/core/os/x86_64/' + FILE
ARCHIVE = '/packages/l/linux/' + FILE
URLS = (PRIMARY + REPO, SECONDARY + REPO, SECONDARY + ARCHIVE, PRIMARY + ARCHIVE)


def run(kernel, output):
    if output.exists() or output.is_symlink() or kernel.name != FILE or kernel.is_symlink():
        raise ValueError('Choose the exact cached package and a fresh output name')
    snapshot.verify_file(kernel, DIGEST, SIZE)
    tmp = Path('/dev/shm')
    if (subprocess.check_output(['findmnt', '-rn', '-o', 'FSTYPE', str(tmp)], text=True).strip() != 'tmpfs'
            or shutil.disk_usage(tmp).free < 2 * SIZE):
        raise RuntimeError('Insufficient local tmpfs space')
    calls = []
    actual = snapshot.request
    started = time.monotonic()

    def transfer(work, url, limit, offset):
        index = URLS.index(url)
        if not calls:
            if index or offset:
                raise RuntimeError('Expected the initial request')
            with kernel.open('rb') as source, work.open('xb') as dest:
                remaining = PREFIX
                while remaining:
                    data = source.read(min(remaining, 1024**2))
                    if not data:
                        raise ValueError('Cached source changed')
                    dest.write(data)
                    remaining -= len(data)
            result = subprocess.CompletedProcess([], 28, '200')
        else:
            result = actual(work, url, limit, offset)
        size = work.lstat().st_size if work.exists() else 0
        calls.append(dict(route=index, simulated=index == 0, offset=offset, http=int(result.stdout),
                          curl=result.returncode, bytes_after=size))
        return result

    with tempfile.TemporaryDirectory(prefix='neko-resume-', dir=tmp) as scratch:
        dest = Path(scratch) / FILE
        with patch.object(snapshot, 'request', side_effect=transfer):
            snapshot.fetch(dest, URLS, DIGEST, SIZE)
        snapshot.verify_file(dest, DIGEST, SIZE)
        if (len(calls) < 2 or not stat.S_ISREG(dest.lstat().st_mode) or dest.stat().st_size != SIZE or
                calls[1]['offset'] != PREFIX):
            raise RuntimeError('Missing continuation attempt')
    summary = dict(schema=1, mode='simulated-prefix-real-mirrors', filename=FILE, sha256=DIGEST,
                   size=SIZE, prefix=PREFIX, routes=URLS, attempts=calls, reused_bytes=calls[-1]['offset'],
                   elapsed_seconds=round(time.monotonic() - started, 3),
                   curl=subprocess.check_output(['curl', '-q', '--version'], text=True).split()[1],
                   resolver_sha256=hashlib.sha256(Path(snapshot.__file__).read_bytes()).hexdigest())
    with output.open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(summary, stream, indent=2)
        stream.write('\n')
    print(f"NEKO_RESUME_REPLAY verified={SIZE} reused={summary['reused_bytes']}")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('kernel', type=Path)
    parser.add_argument('output', type=Path)
    options = parser.parse_args()
    run(options.kernel, options.output)
