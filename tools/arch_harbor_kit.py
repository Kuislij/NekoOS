"""Pin Wine and the separate demuxer, codec and audio trials for the offline Harbor guest."""
import json
import os
from pathlib import Path
import shutil
import subprocess as sp

import arch_graphics_audit as audit
import arch_harbor_build as build
from arch_render_kit import package_rows
from arch_report import require
import arch_snapshot as snapshot
import arch_vm as vm
from arch_wind_kit import stage
import windows_harbor_report as ref
from windows_tide_report import BINARIES as TIDE

# The desktop already contains h264parse in gst-plugins-bad-libs.
PACKAGES = ('wine', 'gst-plugins-good', 'gst-libav', 'alsa-utils')
PLAN = '1e518eb1cf555f15d12d849c97317f01830ac9ca7fd2dfc64a063f310e383c44'
PHASES = {'wine': 2, 'demux': 11, 'codecs': 1, 'output': 1}
OBSERVERS = ('arch_harbor_guest.py', 'arch_video_desktop_guest.py', 'arch_harbor_audio.py')
STOCK = {
    'i386-windows/winmm.dll': '9bac098e7fa51f7e0d9b3ae4987ed8fd7f90df6c05bf1fc0616f6dd90d775eeb',
    'x86_64-windows/winmm.dll': 'd640929e0894518010446afe32565db1249c1136171448ac3bde1e26299a42d4',
    'i386-windows/winegstreamer.dll': '09487d222ca8937ca88e033b6da9c4e443a3296f58f794c9f8806a9e846c5b4f',
    'x86_64-windows/winegstreamer.dll': 'bbfd2989e0268d4a90b61eff5ca9ae4e528cc023ccf8ddce9bff564dc2b0f6f7',
    'x86_64-unix/winegstreamer.so': 'd396828e1ca1596f108896ebeee268895b7a415f5c17ddd9efbd8b9f47a3082b',
}
PROFILES = {'stock': STOCK, **build.MODULES,
            'reader': {p: build.MODULES['neko' if p in build.READER else 'control'][p] for p in build.PARTS}}


def phase(name):
    if name in ('wine', 'ntsync-autoload'):
        return 'wine'
    return {'gst-libav': 'codecs', 'alsa-utils': 'output'}.get(name, 'demux')


def verify_plan(data):
    raw = json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    require(ref.sha(raw) == PLAN, 'Unexpected Wine, GStreamer or ALSA packages')


def packages(root, folder, cache, download):
    config, repos = audit.pins(root)
    stamp = config['REPOSITORY_SNAPSHOT']
    mirrors = [config['PRIMARY'], config['SECONDARY']]
    raw = audit.sandbox(root, folder, 'pacman', '-Sp', '--needed', '--noconfirm',
                        '--print-format', audit.FORMAT, *PACKAGES)
    rows = package_rows(raw.decode(), 128 * 1024**2)
    require(set(PACKAGES) <= set(rows)
            and all(sum(phase(name) == step for name in rows) == count for step, count in PHASES.items())
            and all(entry['repo'] == 'extra' for entry, _ in rows.values()), 'Unexpected dependency closure')
    result = {}
    for step in PHASES:
        (folder / step).mkdir()
    for name, (entry, signature) in rows.items():
        dest = folder / phase(name)
        urls = snapshot.package_routes(mirrors, stamp, entry['repo'], name, entry['filename'])
        cached = stage(cache, name, entry['download'], urls, entry['sha256'], download)
        shutil.copyfile(cached, dest / name, follow_symlinks=False)
        audit.inspect(root, dest, name, entry, signature)
        for suffix in ('', '.sig'):
            (dest / (name + suffix)).rename(dest / (entry['filename'] + suffix))
        result[name] = entry
    data = dict(snapshot=stamp, repos=repos, packages=result)
    verify_plan(data)
    for step in PHASES:
        versions = ''.join(f"{n} {e['version']}\n" for n, e in sorted(result.items()) if phase(n) == step)
        (folder / step / 'versions').write_text(versions, encoding='ascii')
    return data


def prepare(work, root, kit, cache, modules, tide, download=False):
    from arch_harbor import movie

    for path in (work, root, kit, cache, modules, tide):
        vm.safe_directory(path)
        require(path.resolve() == path and path != Path('/') and not str(path).startswith('/mnt/'),
                'Use a Linux working tree and Linux storage')
    require(os.getuid() and work.stat().st_uid == os.getuid() and not work.stat().st_mode & 0o077
            and not any(work.iterdir()) and cache.stat().st_uid == os.getuid() and not cache.stat().st_mode & 0o077,
            'Use a private working directory and cache')
    original = ref.verify_kit(kit)
    pair = build.published(modules)
    folder = work / 'files'
    folder.mkdir()
    raw = movie(root, folder)
    (folder / 'Lighthouse.mp4').write_bytes(raw)
    plan = packages(root, folder, vm.safe_directory(cache / 'packages', create=download), download)
    for variant, parts in build.MODULES.items():
        for name, digest in parts.items():
            dest = folder / variant / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(modules / variant / name, dest, follow_symlinks=False)
            snapshot.verify_file(dest, digest, 4 * 1024**2)
    for arch, targets in original['binaries'].items():
        (folder / arch).mkdir()
        clock = folder / arch / 'Tide.exe'
        source = vm.safe_directory(tide / arch) / 'Tide.exe'
        snapshot.verify_file(source, TIDE[arch], 1024**2)
        shutil.copyfile(source, clock, follow_symlinks=False)
        snapshot.verify_file(clock, TIDE[arch], 1024**2)
        for name, digest in targets.items():
            dest = folder / arch / name
            shutil.copyfile(kit / arch / 'kit' / name, dest, follow_symlinks=False)
            require(vm.sha256_file(dest) == digest, 'Changed program')
    inputs = {}
    for name in OBSERVERS:
        raw = ref.read(vm.ROOT / 'tools' / name)
        inputs[name] = ref.sha(raw)
        (folder / name).write_bytes(raw)
    files = sorted(p for p in folder.rglob('*') if p.is_file())
    checks = ''.join(f'{vm.sha256_file(p)}  {p.relative_to(folder)}\n' for p in files)
    (folder / 'checksums').write_text(checks, encoding='ascii')
    path = work / 'harbor.iso'
    sp.run(['xorriso', '-as', 'mkisofs', '-quiet', '-R', '-V', 'NEKOHARBOR', '-o', path, folder],
           check=True, timeout=100, stdin=sp.DEVNULL)
    size = vm.safe_regular(path).st_size
    require(87697884 < size < 94*1024**2, 'Unexpected Harbor media size')
    return path, dict(sha256=vm.sha256_file(path), size=size, plan=plan, build=pair, inputs=inputs, clip=ref.MOVIE,
                      checksums=ref.sha(checks.encode('ascii')), binaries=original['binaries'], tide=TIDE)
