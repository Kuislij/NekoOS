#!/usr/bin/env python3
"""Prepare a local, pinned Arch repository for disk, ISO runner and live root."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from threading import Event, Lock
from urllib.parse import urlsplit


LOCAL = Path('/run/neko-archive')
CACHE = Path('/var/cache/pacman/pkg')
SHA = re.compile('[0-9a-f]{64}')
NAME = re.compile('[a-zA-Z0-9@_+.-]+')
FILE = re.compile('[a-zA-Z0-9@_+.~:-]+')
FORMAT = 'NEKO_PLAN|%n|%f|%h|%r|%g'
TRANSPORT = {5, 6, 7, 18, 28, 52, 55, 56, 92}


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def verify_file(path, digest, limit):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= limit, f'Invalid archive file: {path.name}')
    if digest is not None:
        require(SHA.fullmatch(digest), 'Invalid SHA-256 pin')
        check = hashlib.sha256()
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                check.update(block)
        require(check.hexdigest() == digest, f'Archive checksum mismatch: {path.name}')


RESUME_MIN = 1024**2


def request(work, url, limit, offset):
    """Continue only a private partial file. Require HTTPS through every redirect."""
    return subprocess.run([
        'curl', '-q', '--silent', '--show-error', '--location', '--fail', '--proto', '=https',
        '--proto-redir', '=https', '--max-redirs', '4', '--connect-timeout', '10', '--max-time', '600',
        '--speed-limit', '1024', '--speed-time', '30', '--max-filesize', str(limit - offset),
        *(['--continue-at', str(offset)] if offset else []),
        '--write-out', '%{response_code}', '--output', str(work), '--', url],
        text=True, capture_output=True, stdin=subprocess.DEVNULL)


def next_offset(work, digest, limit, previous, response, transport_error):
    if digest is None or not os.path.lexists(work):
        return 0
    info = work.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= limit,
            f'Invalid partial download: {work.name}')
    # A missing route (including a 404 with --fail) can leave the partial
    # bytes intact. Never retain error response bodies or a truncated prefix.
    if previous and info.st_size == previous:
        return previous
    if (transport_error and response == ('206' if previous else '200')
            and previous < info.st_size < limit and info.st_size >= RESUME_MIN):
        return info.st_size
    return 0


def fetch(path, urls, digest, limit):
    """Publish only a whole, verified file. Discard partial data at the end of this call."""
    if digest is not None:
        require(SHA.fullmatch(digest), 'Invalid SHA-256 pin')
    if os.path.lexists(path):
        verify_file(path, digest, limit)
        return
    with tempfile.TemporaryDirectory(prefix='.fetch-', dir=path.parent) as tmp:
        work = Path(tmp) / path.name
        failures = []
        offset = 0
        for url in dict.fromkeys(urls):
            target = urlsplit(url)
            require(target.scheme == 'https' and target.hostname and not target.username, 'HTTPS mirror required')
            while True:
                if not offset:
                    work.unlink(missing_ok=True)
                result = request(work, url, limit, offset)
                code = result.stdout.strip()
                remote = f'{target.netloc} {code} curl={result.returncode}'
                if result.returncode == 0 and code == ('206' if offset else '200'):
                    if offset:
                        require(work.lstat().st_size > offset, f'Empty continuation: {path.name}')
                    verify_file(work, digest, limit)
                    work.chmod(0o644)
                    os.link(work, path, follow_symlinks=False)
                    print(f'NEKO_ARCHIVE_FILE {path.name} {target.netloc} attempts={len(failures)+1} '
                          f'resumed_bytes={offset}', flush=True)
                    return
                if offset and ((result.returncode in (33, 63) and code == '200') or
                               (result.returncode == 22 and code == '416')):
                    # Ubuntu 24.04's curl can reject a full 200 body against
                    # the suffix size limit (63) before reporting no range
                    # support (33). Retry once with the original whole-file
                    # cap and hash. A 206 over the suffix cap stays fatal.
                    failures.append(remote)
                    offset = 0
                    continue
                transport = result.returncode in TRANSPORT
                if transport or (result.returncode == 22 and
                        (code in ('404', '408', '410', '429') or re.fullmatch('5[0-9]{2}', code))):
                    failures.append(remote)
                    offset = next_offset(work, digest, limit, offset, code, transport)
                    break
                raise RuntimeError(f'Archive request rejected: {path.name} {remote}')
        raise RuntimeError(f'All archive routes failed for {path.name}: {", ".join(failures)}')


def package_plan(output, repositories=('core', 'extra')):
    result = {}
    for line in output.splitlines():
        if not line.startswith('NEKO_PLAN|'):
            continue  # pacman can include group-selection messages
        _, name, filename, digest, repo, signature = line.split('|')
        require(NAME.fullmatch(name) and name not in ('.', '..') and FILE.fullmatch(filename)
                and filename.startswith(name + '-') and '.pkg.tar.' in filename
                and SHA.fullmatch(digest) and repo in repositories, 'Invalid pinned package entry')
        require(filename not in result, f'Duplicate plan entry: {filename}')
        result[filename] = (name, digest, repo, signature)
    require(result, 'Empty package plan for Arch build')
    return result


def stage_packages(items, stage):
    """Keep up to four transfers in flight, with no pending download queue."""
    cursor = iter(items)
    limit = 4
    stopped = Event()
    gate = Lock()

    def consume():
        try:
            while True:
                # Only choosing the next item requires serialization. One big
                # download should not idle the other three workers.
                with gate:
                    if stopped.is_set():
                        return
                    try:
                        item = next(cursor)
                    except StopIteration:
                        return
                stage(item)
        except BaseException:
            stopped.set()
            raise

    with ThreadPoolExecutor(max_workers=limit) as pool:
        try:
            workers = [pool.submit(consume) for _ in range(limit)]
            for worker in workers:
                worker.result()
        finally:
            # Also stop on Ctrl+C in the calling thread. Already claimed
            # items finish their normal verification and temporary cleanup.
            stopped.set()


def package_routes(mirrors, snapshot, repo, name, filename):
    """Try another host before asking the failed host for the same file."""
    urls = [f'{host}/repos/{snapshot}/{repo}/os/x86_64/{filename}' for host in mirrors]
    urls += [f'{host}/packages/{name[0]}/{name}/{filename}' for host in reversed(mirrors)]
    return urls


def stage_database(path, cache, urls, digest):
    """Reuse an exact pinned database, never let pacman follow a mutable cache path."""
    limit = 32 * 1024**2
    require(path.name in ('core.db', 'extra.db', 'multilib.db') and SHA.fullmatch(digest),
            'Invalid database identity')
    saved = cache / f'nekoos-{digest}-{path.name}'
    cached = os.path.lexists(saved)
    if not cached:
        fetch(saved, urls, digest, limit)
    # Copy the bytes we actually checked, including on the first download.
    # A linked cache entry or a change after lookup must not reach pacman.
    require(stat.S_ISREG(saved.lstat().st_mode), f'Unsafe cached database: {saved.name}')
    with os.fdopen(os.open(saved, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= limit,
                f'Invalid cached database: {saved.name}')
        payload = stream.read(limit + 1)
    require(len(payload) == info.st_size and hashlib.sha256(payload).hexdigest() == digest,
            f'Cached database checksum mismatch: {saved.name}')
    with path.open('xb') as copy:
        copy.write(payload)
        os.fchmod(copy.fileno(), 0o644)
    if cached:
        print(f'NEKO_ARCHIVE_CACHED {path.name} bytes={len(payload)}', flush=True)


def prepare(stage, mirrors, snapshot, pins, profile, names):
    expected = {'core', 'extra', 'multilib'} if profile in ('live-gpu', 'games') else {'core', 'extra'}
    require(profile in ('disk', 'live', 'live-gpu', 'games') and set(pins) == expected
            and all(SHA.fullmatch(pin) for pin in pins.values()), 'Invalid repository pins for this profile')
    require(stage.is_absolute() and stage.resolve() == stage and stage != Path('/'), 'Invalid chroot')
    require(re.fullmatch('[0-9]{4}/[0-9]{2}/[0-9]{2}', snapshot), 'Invalid snapshot date')
    require(names and all(NAME.fullmatch(name) and name not in ('.', '..') for name in names),
            'Invalid package names')
    archive = stage / LOCAL.relative_to('/')
    cache = stage / CACHE.relative_to('/')
    require(archive.parent.resolve() == archive.parent and cache.resolve() == cache and cache.is_dir(),
            'Unsafe archive or package cache')
    archive.mkdir()
    conf = LOCAL / 'pacman.conf'
    config = ('[options]\nArchitecture = auto\nCheckSpace\n'
              'SigLevel = Required TrustedOnly DatabaseOptional\nLocalFileSigLevel = Required\n')
    for repo, digest in pins.items():
        (archive / repo).mkdir()
        urls = [f'{mirror}/repos/{snapshot}/{repo}/os/x86_64/{repo}.db' for mirror in mirrors]
        stage_database(archive / repo / f'{repo}.db', cache, urls, digest)
        config += f'[{repo}]\nServer = file://{LOCAL}/{repo}\n'
    # This file is also used for repeated refreshes inside mkarchiso/pacstrap.
    # No network Server is available to replace a checked database.
    (archive / 'pacman.conf').write_text(config, encoding='ascii')

    def resolve(targets, empty=False):
        command = ['chroot', str(stage), '/usr/bin/pacman', '--config', str(conf), '--noconfirm']
        if empty:
            (archive / 'empty').mkdir()
            command.extend(['--dbpath', str(LOCAL / 'empty')])
        subprocess.run(command + ['-Syy'], check=True)
        plan = command + ['-Sp' if empty else '-Sup', '--needed', '--print-format', FORMAT, *targets]
        return package_plan(subprocess.check_output(plan, text=True), pins)

    if profile in ('disk', 'games'):
        wanted = resolve(names)
    else:
        wanted = resolve(['archiso', 'rsync', 'python'])
        # The runner has the bootstrap installed. The live root starts empty.
        for filename, entry in resolve(names, empty=True).items():
            require(wanted.get(filename, entry) == entry, f'Conflicting ISO package: {filename}')
            wanted[filename] = entry

    def stage_package(item):
        filename, (name, digest, repo, signature) = item
        urls = package_routes(mirrors, snapshot, repo, name, filename)
        package = cache / filename
        fetch(package, urls, digest, 2 * 1024**3)
        proof = cache / (filename + '.sig')
        if signature and signature != '(null)':
            data = base64.b64decode(signature, validate=True)
            require(0 < len(data) <= 1024**2, 'Invalid package signature size')
            if not os.path.lexists(proof):
                with tempfile.TemporaryDirectory(prefix='.proof-', dir=cache) as tmp:
                    work = Path(tmp) / proof.name
                    work.write_bytes(data)
                    os.link(work, proof, follow_symlinks=False)
            verify_file(proof, hashlib.sha256(data).hexdigest(), 1024**2)
        else:
            fetch(proof, [url + '.sig' for url in urls], None, 1024**2)
        for path in (package, proof):
            (archive / repo / path.name).symlink_to(CACHE / path.name)

    print(f'NEKO_ARCHIVE_PLAN {profile} packages={len(wanted)} snapshot={snapshot}', flush=True)
    stage_packages(wanted.items(), stage_package)
    print(f'NEKO_ARCHIVE_READY {profile} packages={len(wanted)}', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('primary')
    parser.add_argument('secondary')
    actions = parser.add_subparsers(dest='operation', required=True)
    base = actions.add_parser('bootstrap')
    base.add_argument('path', type=Path)
    base.add_argument('version')
    base.add_argument('sha256')
    repo = actions.add_parser('prepare')
    repo.add_argument('stage', type=Path)
    repo.add_argument('snapshot')
    repo.add_argument('core')
    repo.add_argument('extra')
    repo.add_argument('--multilib')
    repo.add_argument('profile', choices=('disk', 'live', 'live-gpu', 'games'))
    repo.add_argument('packages', nargs='+')
    args = parser.parse_args()
    mirrors = (args.primary, args.secondary)
    if args.operation == 'bootstrap':
        require(re.fullmatch('[0-9]{4}\\.[0-9]{2}\\.[0-9]{2}', args.version), 'Invalid bootstrap version')
        urls = [f'{mirror}/iso/{args.version}/archlinux-bootstrap-x86_64.tar.zst' for mirror in mirrors]
        fetch(args.path, urls, args.sha256, 512 * 1024**2)
        fetch(Path(str(args.path) + '.sig'), [url + '.sig' for url in urls], None, 1024**2)
    else:
        pins = {'core': args.core, 'extra': args.extra}
        if args.multilib is not None:
            pins['multilib'] = args.multilib
        prepare(args.stage, mirrors, args.snapshot, pins, args.profile, args.packages)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_ARCHIVE_FAILED: {error}')
