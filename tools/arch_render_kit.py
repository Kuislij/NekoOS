"""Build a read-only software-rendering test kit. No changes to host or template packages."""
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp

import arch_graphics_audit as audit
from arch_report import require
import arch_snapshot as snapshot
import arch_vm as vm

ROOT = vm.ROOT
MULTILIB = '8aeee8552386b405ce39cf163472085f1035662f7b98c883037480fb88c7b3d3'
# Hash of the complete reviewed plan, including signers and archive + signature
# digests, in the same canonical JSON representation used by verify_plan().
PLAN = '7b861a15d9139a31bb900b8cada1e886d5115801f56acf3276039f420982199d'
NAMES = ('vulkan-swrast', 'lib32-vulkan-swrast', 'lib32-libglvnd', 'lib32-mesa',
         'lib32-sdl3', 'lib32-vulkan-icd-loader')
RESOLVE = r"""set -eu
mkdir -m 700 -p /tmp/db/sync
ln -s /var/lib/pacman/local /tmp/db/local
cp /var/lib/pacman/sync/{core,extra}.db /tmp/db/sync/
cp /run/archives/multilib.db /tmp/db/sync/
cat /etc/pacman.conf >/tmp/conf
printf '\n[multilib]\nInclude = /etc/pacman.d/mirrorlist\n' >> /tmp/conf
fmt=$1
shift
exec pacman --config /tmp/conf --dbpath /tmp/db -Sp --needed --noconfirm --print-format "$fmt" "$@"
"""


def verify_plan(data):
    raw = json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    require(audit.digest(raw) == PLAN, 'Unexpected multilib package set, database, version or signer')


def package_rows(lines, limit):
    rows = {}
    for line in lines.splitlines():
        name, size, version, repo, sha, filename, signature = line.split('|')
        require(snapshot.NAME.fullmatch(name) and not name.startswith(('.', '-')) and name not in rows
                and repo in ('core', 'extra', 'multilib') and snapshot.SHA.fullmatch(sha)
                and 0 < int(size) < limit and snapshot.FILE.fullmatch(filename)
                and filename.startswith(name + '-') and filename.endswith('.pkg.tar.zst'), 'Bad package plan')
        raw = base64.b64decode(signature, validate=True)
        require(64 <= len(raw) <= 8192, 'Missing package signature')
        rows[name] = (dict(version=version, repo=repo, sha256=sha, download=int(size),
                           filename=filename, signature_sha256=audit.digest(raw)), raw)
    return rows


def resolve(lines):
    rows = package_rows(lines, 140 * 1024**2)
    require(set(NAMES) <= rows.keys() and len(rows) == 64
            and sum(p[0]['download'] for p in rows.values()) == 105395850, 'Unexpected dependency closure')
    return rows


def stage(path, urls, digest, limit, cached=None):
    if cached is None:
        snapshot.fetch(path, urls, digest, limit)
    else:
        require(cached.resolve() == cached, 'Unsafe package cache')
        snapshot.verify_file(cached, digest, limit)
        shutil.copyfile(cached, path, follow_symlinks=False)
    snapshot.verify_file(path, digest, limit)


def cached_archive(cache, name, filename):
    """Support the original test cache and the versioned filename in pacman's signed index."""
    if cache is None:
        return None
    require(snapshot.NAME.fullmatch(name) and not name.startswith(('.', '-'))
            and snapshot.FILE.fullmatch(filename) and filename.startswith(name + '-')
            and filename.endswith('.pkg.tar.zst'), 'Unexpected cached package name')
    folder = vm.safe_directory(cache / 'packages')
    legacy = folder / name
    # A bad or dangling legacy entry must fail verification, never fall through.
    return legacy if os.path.lexists(legacy) else folder / filename


def packages(root, folder, cache):
    return multilib_packages(root, folder, cache, NAMES, resolve, verify_plan)


def review_package(root, folder, cache, mirrors, stamp, item):
    name, (entry, signature) = item
    urls = snapshot.package_routes(mirrors, stamp, entry['repo'], name, entry['filename'])
    stage(folder / name, urls, entry['sha256'], entry['download'], cached_archive(cache, name, entry['filename']))
    # Reuse the template's current, read-only pacman keyring inside a private namespace.
    audit.inspect(root, folder, name, entry, signature)
    return name, entry


def multilib_packages(root, folder, cache, names, parse, verify):
    config, repos = audit.pins(root)
    stamp = config['REPOSITORY_SNAPSHOT']
    mirrors = [config['PRIMARY'], config['SECONDARY']]
    db = folder / 'multilib.db'
    stage(db, [f'{m}/repos/{stamp}/multilib/os/x86_64/multilib.db' for m in mirrors],
          MULTILIB, 1024**2, cache / 'sync/multilib.db' if cache else None)
    lines = audit.sandbox(root, folder, '/usr/bin/bash', '-ec', RESOLVE, '--', audit.FORMAT, *names)
    rows = parse(lines.decode())

    def review(item):
        return review_package(root, folder, cache, mirrors, stamp, item)

    with ThreadPoolExecutor(max_workers=3) as pool:
        entries = dict(pool.map(review, rows.items()))
    plan = dict(snapshot=stamp, repos=dict(repos, multilib=MULTILIB), packages=entries)
    verify(plan)
    return plan


def compiler_args(toolchain):
    """Either rustup's installed i686 target or a private, matching Ubuntu cross sysroot."""
    args = ['--target=i686-unknown-linux-gnu']
    if not toolchain:
        return args
    base = vm.safe_directory(toolchain)
    require(base.resolve() == base and base != Path('/') and not str(base).startswith('/mnt/')
            and ',' not in str(base), 'Use a private Linux toolchain directory')
    version = sp.check_output(['rustc', '--version'], text=True, timeout=12).split()[1]
    require(re.fullmatch(r'\d+\.\d+\.\d+', version), 'Unknown Rust compiler version')
    rust = base / ('usr/lib/rust-' + version.rsplit('.', 1)[0])
    libc = base / 'usr/lib/i386-linux-gnu'
    gcc, = base.glob('usr/lib/gcc/i?86-linux-gnu/[0-9]*')
    for folder in (rust / 'lib/rustlib/i686-unknown-linux-gnu/lib', libc, gcc):
        vm.safe_directory(folder)
    for name in (libc / 'crt1.o', gcc / 'libgcc.a'):
        vm.safe_regular(name)
    return args + ['--sysroot=' + str(rust), '-C', 'linker=gcc', '-C', 'link-arg=--sysroot=' + str(base),
                   '-C', 'link-arg=-B' + str(libc), '-C', 'link-arg=-B' + str(gcc),
                   '-L', 'native=' + str(libc), '-L', 'native=' + str(gcc)]


def compile_helper(folder, toolchain):
    binary = folder / 'probe32'
    sp.run(['rustc', '--edition', '2021', '-D', 'warnings', '--remap-path-prefix=' + str(ROOT) + '=.',
            'arch/graphics/probe.rs', *compiler_args(toolchain), '-C', 'opt-level=s', '-C', 'strip=symbols',
            '-C', 'panic=abort', '-o', binary], check=True, cwd=ROOT, timeout=120)
    raw = vm.read_regular(binary)
    require(len(raw) < 16 * 1024**2 and raw[:6] == b'\x7fELF\x01\x01' and raw[18:20] == b'\x03\0',
            'Expected an i686 graphics probe')
    return audit.digest(raw)


def directories(work, root, cache):
    """All destinations are new files inside the temporary test directory."""
    work = vm.safe_directory(work)
    require(os.geteuid() and work.resolve() == work and not str(work).startswith('/mnt/')
            and work.stat().st_uid == os.getuid() and not work.stat().st_mode & 0o077 and not any(work.iterdir()),
            'Need a fresh private Linux directory')
    if cache is not None:
        cache = vm.safe_directory(cache)
        require(cache.resolve() == cache and cache != Path('/') and not str(cache).startswith('/mnt/'),
                'Use a local Linux package cache')
    root = vm.safe_directory(root)
    source, output = work / 'files', work / 'kit'
    source.mkdir(mode=0o700)
    output.mkdir(mode=0o700)
    return source, output, root, cache


def pack(work, source, output, plan):
    """Only move verified pacman packages and signatures into the private ISO staging directory."""
    versions = []
    for name, row in sorted(plan['packages'].items()):
        versions.append(name + ' ' + row['version'])
        for suffix, key in [('', 'sha256'), ('.sig', 'signature_sha256')]:
            path = output / (row['filename'] + suffix)
            (source / (name + suffix)).rename(path)
            require(vm.sha256_file(path) == row[key], 'Changed archive or detached signature')
    (output / 'versions').write_text('\n'.join(versions) + '\n', encoding='ascii')
    path = work / 'render.iso'
    sp.run(['xorriso', '-as', 'mkisofs', '-quiet', '-R', '-V', 'NEKORENDER', '-o', path, output],
           stdin=sp.DEVNULL, check=True, timeout=120)
    return path, vm.safe_regular(path)


def prepare(work, root, cache=None, toolchain=None):
    source, output, root, cache = directories(work, root, cache)
    helper = compile_helper(output, toolchain)
    plan = packages(root, source, cache)
    path, st = pack(work, source, output, plan)
    require(105395850 < st.st_size < 128 * 1024**2, 'Unexpected graphics kit size')
    return path, dict(helper=helper, sha256=vm.sha256_file(path), size=st.st_size, plan=plan)
