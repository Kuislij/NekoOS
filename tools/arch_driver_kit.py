"""Assemble the two signed Intel/NVIDIA stacks on a read-only medium for disposable update trials."""
from concurrent.futures import ThreadPoolExecutor
import gzip
import json
from pathlib import Path
import re
import subprocess as sp
import tempfile

import arch_graphics_audit as audit
from arch_report import require
import arch_render_kit as render
import arch_snapshot as snapshot
import arch_vm as vm

ROOT = vm.ROOT
BASE, NEXT = '2026/09/29', '2026/10/02'
COMMON = '615.71.09'
# Full plans are independently pinned, including the resolved upgrades, signers,
# detached signatures, repository digests and the unchanged graphics libraries.
PROFILES = {
    BASE: dict(kernel='7.2.7-arch1-1', linux='7.2.7.arch1-1', module='615.71.09-4',
               multilib='8aeee8552386b405ce39cf163472085f1035662f7b98c883037480fb88c7b3d3',
               plan='0b294b097cd8ab38d21fd3679ff686162955e66e78c0404954e3e7bee77ebe33',
               packages=83, download=902868720),
    NEXT: dict(kernel='7.2.8-arch1-2', linux='7.2.8.arch1-2', module='615.71.09-6',
               multilib='8595b5088c9ac1c3177cb2acd5fa3c7e68717952ea2f3f0e3e5e99f1dc79c3fc',
               plan='8f7cbe19d214d0d4f4eecca4ed3f63bfc1f212d642644a978ddce24a8dd7b2e5',
               packages=100, download=1065011540),
}
TARGETS = ('linux mkinitcpio nvidia-open nvidia-utils lib32-nvidia-utils nvidia-prime vulkan-intel '
           'lib32-vulkan-intel linux-firmware-intel mesa lib32-mesa libglvnd lib32-libglvnd vulkan-icd-loader '
           'lib32-vulkan-icd-loader sdl3 lib32-sdl3 vulkan-swrast lib32-vulkan-swrast').split()
RESOLVE = r"""set -eu
mkdir -m 700 -p /tmp/db/sync
ln -s /var/lib/pacman/local /tmp/db/local
cp /run/archives/{core,extra,multilib}.db /tmp/db/sync/
cat /etc/pacman.conf >/tmp/conf
printf '\n[multilib]\nInclude = /etc/pacman.d/mirrorlist\n' >> /tmp/conf
fmt=$1
shift
exec pacman --config /tmp/conf --dbpath /tmp/db -Sup --noconfirm --print-format "$fmt" "$@"
"""


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('ascii')


def validate(plan, stamp):
    expected = PROFILES[stamp]
    require(audit.digest(encode(plan)) == expected['plan'], 'Unapproved driver transaction')
    return expected


def plan_rows(root, directory, stamp):
    raw = audit.sandbox(root, directory, 'bash', '-ec', RESOLVE, '--', audit.FORMAT, *TARGETS)
    rows = render.package_rows(raw.decode('ascii'), 512 * 1024**2)
    profile = PROFILES[stamp]
    require(len(rows) == profile['packages'] and set(TARGETS) <= rows.keys()
            and sum(row[0]['download'] for row in rows.values()) == profile['download']
            and rows['linux'][0]['version'] == profile['linux']
            and rows['nvidia-open'][0]['version'] == profile['module']
            and rows['nvidia-utils'][0]['version'] == rows['lib32-nvidia-utils'][0]['version'] == COMMON + '-1',
            'Incomplete graphics profile or kernel/module/ABI mismatch')
    return rows


def tracked(kernel):
    """Paths whose installed bytes must match the signed package MTREE."""
    base = f'usr/lib/modules/{kernel}/'
    result = {
        'linux': [base + 'vmlinuz', base + 'kernel/drivers/gpu/drm/i915/i915.ko.zst',
                  base + 'kernel/drivers/gpu/drm/virtio/virtio-gpu.ko.zst'],
        'nvidia-open': [base + 'extramodules/nvidia' + s + '.ko.zst' for s in ('', '-drm', '-modeset', '-uvm')],
        'nvidia-prime': ['usr/bin/prime-run'],
        'linux-firmware-intel': ['usr/lib/firmware/i915/tgl_dmc_ver2_12.bin.zst'],
    }
    for prefix, folder in (('', 'usr/lib/'), ('lib32-', 'usr/lib32/')):
        result[prefix + 'nvidia-utils'] = [folder + s + '.so.' + COMMON
                                          for s in ('libGLX_nvidia', 'libEGL_nvidia', 'libnvidia-glcore',
                                                    'libnvidia-eglcore', 'libnvidia-gpucomp')]
        result[prefix + 'vulkan-intel'] = [folder + 'libvulkan_intel.so']
        result[prefix + 'mesa'] = [folder + 'libGLX_mesa.so.0.0.0']
        result[prefix + 'libglvnd'] = [folder + 'libGLX.so.0.0.0', folder + 'libGLdispatch.so.0.0.0']
        result[prefix + 'vulkan-icd-loader'] = [folder + 'libvulkan.so.1.4.357']
    result['vulkan-intel'].append('usr/share/vulkan/icd.d/intel_icd.json')
    result['nvidia-utils'] += ['usr/share/vulkan/icd.d/nvidia_icd.json',
                               'usr/share/X11/xorg.conf.d/10-nvidia-drm-outputclass.conf']
    result['nvidia-utils'] += [f'usr/lib/firmware/nvidia/{COMMON}/{name}_{family}.bin'
                               for name in ('gsp', 'ucodes') for family in ('ga10x', 'tu10x')]
    return result


def update_files(stamp):
    """Inspect both halves of PRIME, including code loaded through Mesa's DRI shim."""
    result = tracked(PROFILES[stamp]['kernel'])
    # These are regular files in the exact signed Mesa builds. The iris and
    # NVML symlinks are checked separately on the installed candidate.
    release = {BASE: '1', NEXT: '2'}[stamp]
    for prefix, folder in (('', 'usr/lib/'), ('lib32-', 'usr/lib32/')):
        result[prefix + 'nvidia-utils'].append(folder + 'libnvidia-ml.so.' + COMMON)
        result[prefix + 'mesa'] += [folder + 'dri/libdril_dri.so',
                                    folder + f'libgallium-26.2.3-arch1.{release}.so']
    result['nvidia-utils'].append('usr/share/vulkan/implicit_layer.d/nvidia_layers.json')
    return result


def file_digests(mtree, paths):
    result = {}
    for line in mtree.decode('utf-8').splitlines():
        path, _, rest = line.partition(' ')
        if not path.startswith('./') or path[2:] not in paths:
            continue
        match = re.search(r'(?:^| )sha256digest=([a-f0-9]{64})(?= |$)', rest)
        require(match and path[2:] not in result, 'Missing or duplicate signed file digest')
        result[path[2:]] = match.group(1)
    require(set(result) == set(paths), 'Missing signed file: ' + ', '.join(sorted(set(paths) - set(result))))
    return result


def databases(root, output, cache):
    config, old = audit.pins(root)
    mirrors = (config['PRIMARY'], config['SECONDARY'])
    target = vm.read_json(ROOT / 'arch/releases/qa-kernel.json')
    require(target['snapshot'] == NEXT and config['REPOSITORY_SNAPSHOT'] == BASE
            and set(target['databases']) == {'core', 'extra'}, 'Unexpected kernel fixture')
    plans, unique = {}, {}
    for stamp, repos in ((BASE, old), (NEXT, target['databases'])):
        directory = output / stamp.replace('/', '-')
        directory.mkdir(mode=0o700)
        pins = dict(repos, multilib=PROFILES[stamp]['multilib'])
        for repo, digest in pins.items():
            db = f'{repo}.db'
            urls = [f'{m}/repos/{stamp}/{repo}/os/x86_64/{db}' for m in mirrors]
            source = cache / directory.name / db if cache else None
            if stamp == BASE and repo != 'multilib':
                source = root / 'var/lib/pacman/sync' / db
            render.stage(directory / db, urls, digest, 32 * 1024**2, source)
        rows = plan_rows(root, directory, stamp)
        entries = {}
        for name, (entry, signature) in rows.items():
            item = unique.setdefault(entry['sha256'], (stamp, name, entry, signature))
            require(item[1:] == (name, entry, signature), 'Inconsistent archive between releases')
            entries[name] = item[2]
        plans[stamp] = dict(repos=pins, snapshot=stamp, packages=entries)
    require(len(unique) == 113 and sum(v[2]['download'] for v in unique.values()) == 1334319995,
            'Unexpected combined archive set')
    return mirrors, plans, unique


def signed_archives(root, work, output, cache, mirrors, unique):
    packages = output / 'packages'
    packages.mkdir(mode=0o700)

    def verify(item):
        sha, (stamp, name, entry, signature) = item
        filename = entry['filename']
        routes = snapshot.package_routes(mirrors, stamp, entry['repo'], name, filename)
        source = cache / 'packages' / sha if cache else None
        with tempfile.TemporaryDirectory(dir=work, prefix='signed-') as name_dir:
            folder = Path(name_dir)
            render.stage(folder / name, routes, sha, entry['download'], source)
            audit.inspect(root, folder, name, entry, signature)
            tracked_files = update_files(stamp).get(name)
            hashes = {}
            if tracked_files:
                mtree = audit.sandbox(root, folder, 'bsdtar', '-xOf', name, '.MTREE')
                hashes = file_digests(gzip.decompress(mtree), tracked_files)
            for suffix, key in (('', 'sha256'), ('.sig', 'signature_sha256')):
                target = packages / (filename + suffix)
                require(not target.exists(), 'Repeated filename with a different digest')
                (folder / (name + suffix)).rename(target)
                require(vm.sha256_file(target) == entry[key], 'Changed driver package or signature')
            return sha, hashes

    names = {p['filename'] for _, _, p, _ in unique.values()}
    require(len(names) == len(unique), 'Conflicting package versions')
    with ThreadPoolExecutor(max_workers=2) as pool:
        return dict(pool.map(verify, unique.items()))


def prepare(work, root, cache=None, toolchain=None):
    """Use a new private work directory. All input paths are read-only."""
    work = vm.safe_directory(work)
    if cache is not None:
        cache = vm.safe_directory(cache)
        require(cache != Path('/') and not str(cache).startswith('/mnt/'), 'Use a private Linux cache')
    root = vm.safe_directory(root)
    image = work / 'drivers.iso'
    require(not image.exists() and not image.is_symlink(), 'Existing driver medium')
    destination = work / 'bundle'
    destination.mkdir(mode=0o700)
    mirrors, plans, unique = databases(root, destination, cache)
    files = signed_archives(root, work, destination, cache, mirrors, unique)
    helper = render.compile_helper(destination, toolchain)
    profiles = {}
    for stamp, plan in plans.items():
        spec = validate(plan, stamp)
        folder = destination / stamp.replace('/', '-')
        (folder / 'plan.json').write_bytes(encode(plan))
        hashes = {path: h for row in plan['packages'].values() for path, h in files[row['sha256']].items()}
        require(set(hashes) == {path for paths in update_files(stamp).values() for path in paths},
                'Boot verification set differs from signed files')
        profiles[stamp] = dict(schema=1, snapshot=stamp, plan=spec['plan'], kernel=spec['kernel'],
                               version=COMMON, files=hashes, repos=plan['repos'], probe32=helper,
                               packages={name: row['version'] for name, row in plan['packages'].items()})
        (folder / 'profile.json').write_bytes(encode(profiles[stamp]))
    sp.run(['xorriso', '-as', 'mkisofs', '-quiet', '-R', '-V', 'NEKODRIVER', '-o', image, destination],
           stdin=sp.DEVNULL, check=True, timeout=160)
    size = vm.safe_regular(image).st_size
    require(1334319995 < size < 1400 * 1024**2, 'Unexpected driver kit size')
    return image, dict(size=size, sha256=vm.sha256_file(image), plans=plans, profiles=profiles)
