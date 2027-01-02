"""Verify the sealed graphics profile on a staged root and in the actual desktop session."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess as sp
import sys
import tempfile
import time

GRAPHICS = Path('/usr/local/lib/nekoos/graphics')
LAUNCHER = Path('/usr/local/bin/neko-graphics')
RAMDISK = Path('/boot/initramfs-linux.img')
CASES = ((64, 'opengl'), (64, 'vulkan'), (32, 'opengl'), (32, 'vulkan'))


class Rejected(RuntimeError):
    pass


def require(condition, reason):
    if not condition:
        raise Rejected(reason)


def read(*cmd):
    return sp.check_output(cmd, stdin=sp.DEVNULL, timeout=60, text=True,
                           env={'LC_ALL': 'C', 'PATH': '/usr/bin'}).strip()


def checksum(path, failure):
    try:
        require(path.resolve() == path and stat.S_ISREG(path.lstat().st_mode), failure)
        with path.open('rb') as f:
            return hashlib.file_digest(f, 'sha256').hexdigest()
    except OSError as error:
        raise Rejected(failure) from error


def category(path):
    if '/modules/' in path:
        return 'kernel' if path.endswith('/vmlinuz') else 'module'
    if '/firmware/' in path:
        return 'firmware'
    abi = '32' if path.startswith('usr/lib32/') else '64'
    if '/libnvidia-ml.so.' in path:
        return 'nvml' + abi
    if path.endswith('/dri/libdril_dri.so'):
        return 'intel-dri' + abi
    if '/libgallium-' in path:
        return 'intel-gallium' + abi
    if path.endswith('/nvidia_layers.json'):
        return 'prime-layer'
    if path.startswith('usr/lib32/'):
        return 'library32'
    return 'library64' if path.startswith('usr/lib/') else 'configuration'


def inspect_files(profile, root=Path('/')):
    for name, sha in profile['files'].items():
        require(re.fullmatch(r'usr/(?:[A-Za-z0-9_+.-]+/)*[A-Za-z0-9_+.-]+', name)
                and not any(p in ('.', '..') for p in name.split('/')), 'path')
        problem = category(name)
        path = root / name
        require(checksum(path, problem) == sha, problem)
        if re.search(r'^usr/lib(?:32)?/(?:dri/)?[^/]+\.so(?:\.|$)', name):
            with path.open('rb') as f:
                header = f.read(20)
            bits32 = name.startswith('usr/lib32/')
            require(header[:4] == b'\x7fELF' and header[4:6] == (b'\1\1' if bits32 else b'\2\1')
                    and header[18:20] == (b'\x03\0' if bits32 else b'\x3e\0'), problem)


def package_versions(profile, versions):
    require(all(versions.get(name) == version for name, version in profile['packages'].items()), 'packages')
    driver = profile['version']
    require(all(versions[name].rsplit('-', 1)[0] == driver
                for name in ('nvidia-open', 'nvidia-utils', 'lib32-nvidia-utils')), 'versions')
    for lib in ('mesa', 'vulkan-intel', 'vulkan-icd-loader'):
        # The package release can differ between i686 and x86_64.
        require(versions[lib].rsplit('-', 1)[0] == versions['lib32-' + lib].rsplit('-', 1)[0], 'versions')


def modules(profile):
    kernel = profile['kernel']
    firmware = set()
    for path in profile['files']:
        if not path.endswith('.ko.zst'):
            continue
        name = Path(path).name.removesuffix('.ko.zst')
        info = read('modinfo', '-k', kernel, name)
        attrs = dict(re.findall(r'^(\S+?):\s+(\S+)', info, re.M))
        require(attrs.get('vermagic') == kernel and Path(attrs['filename']).resolve() == Path('/') / path,
                'vermagic')
        if name.startswith('nvidia'):
            require(attrs.get('version') == profile['version'], 'module-version')
        if name == 'nvidia':
            firmware = {'usr/lib/firmware/' + f for f in re.findall(r'^firmware:\s+(\S+)', info, re.M)}
    require(len(firmware) == 4 and firmware == {s for s in profile['files'] if '/firmware/nvidia/' in s},
            'firmware-list')


def library_links(version, root=Path('/')):
    for directory in (root / 'usr/lib', root / 'usr/lib32'):
        for name, suffix in (('libGLX_nvidia', '0'), ('libEGL_nvidia', '0'), ('libnvidia-ml', '1')):
            link = directory / (name + '.so.' + suffix)
            require(link.resolve() == directory / (name + '.so.' + version), 'library-link')
        require((directory / 'dri/iris_dri.so').resolve() == directory / 'dri/libdril_dri.so', 'library-link')
    icd = root / 'usr/share/vulkan/icd.d/nvidia_icd.json'
    require(json.loads(icd.read_bytes())['ICD']['library_path'] == 'libGLX_nvidia.so.0', 'icd')


def verify_tree(profile, tree):
    targets = {s: h for s, h in profile['files'].items()
               if s.endswith('.ko.zst') or s.startswith('usr/lib/firmware/')}
    require(len(targets) == 11, 'initramfs-set')
    for path, digest in targets.items():
        require(checksum(tree / path, 'initramfs-file') == digest, 'initramfs-file')
    modules_root = tree / 'usr/lib/modules'
    require({p.name for p in modules_root.iterdir()} == {profile['kernel']}, 'initramfs-kernel')


def ramdisk(profile):
    # mkinitcpio can split compressed modules and raw firmware across two
    # archives. Extract BOTH, without root, into the disposable staged root.
    before = checksum(RAMDISK, 'initramfs')
    low = pwd.getpwnam('nobody')
    require(low.pw_uid != 0 and low.pw_gid != 0, 'privilege')
    with tempfile.TemporaryDirectory(dir='/var/tmp', prefix='driver-boot-') as name:
        work = Path(name)
        image = work / 'initramfs'
        tree = work / 'tree'
        shutil.copyfile(RAMDISK, image)
        image.chmod(0o400)
        os.chown(image, 0, low.pw_gid)
        image.chmod(0o440)
        tree.mkdir(mode=0o700)
        os.chown(tree, low.pw_uid, low.pw_gid)
        work.chmod(0o711)
        sp.run(['/usr/bin/lsinitcpio', '-x', image], stdin=sp.DEVNULL, stdout=sp.DEVNULL,
               cwd=tree, check=True, timeout=120, env={'PATH': '/usr/bin', 'LC_ALL': 'C', 'HOME': str(tree)},
               user=low.pw_uid, group=low.pw_gid, extra_groups=[])
        verify_tree(profile, tree)
        require(before == checksum(image, 'initramfs') == checksum(RAMDISK, 'initramfs'), 'initramfs-changed')
    return before


def require_group(profile, rows):
    """Match the complete multiset, even if a different device rendered all frames."""
    expected = profile['adapters']
    require(isinstance(expected, list) and 0 < len(expected) <= 64
            and expected == sorted(rows), 'adapters')
    if expected != ['1af4:1050=virtual']:
        require(all(re.fullmatch('8086:(?:9a68|9a60)=intel|10de:[a-f0-9]{4}=615', value)
                    for value in expected), 'adapters')


def inspect_group(profile):
    # Read sysfs through the regular desktop probe, without privileges, a shell,
    # package operations, a display or any caller-supplied paths.
    user = pwd.getpwnam('neko')
    require(user.pw_uid == 1000 and user.pw_gid != 0, 'privilege')
    result = sp.run(['/usr/bin/python3', '-IB', GRAPHICS / 'diagnostics.py', '--driver-group'],
                    stdin=sp.DEVNULL, capture_output=True, timeout=20, text=True, cwd='/',
                    env={'PATH': '/usr/bin', 'LC_ALL': 'C'}, user=user.pw_uid, group=user.pw_gid, extra_groups=[])
    require(result.returncode == 0 and not result.stderr, 'adapters')
    require_group(profile, result.stdout.strip().split(','))


def offload(profile, requirement):
    devices = {value.split('=')[-1] for value in profile['adapters']}
    return requirement == 'nvidia' and devices == {'intel', '615'}


def check_display(profile, system):
    """Keep the internal display usable even if an external monitor survives."""
    import diagnostics
    try:
        outputs = diagnostics.check_outputs(system['cards'], system.get('outputs'))
    except diagnostics.ERRORS as error:
        raise Rejected('display') from error
    require(outputs['complete'] and any(p['state'] == 'active' for p in outputs['ports']), 'display')
    if profile['adapters'] == ['1af4:1050=virtual']:
        require(any(p['kind'] == 'virtual' and p['driver'] == 'virtio_gpu' and p['state'] == 'active'
                    for p in outputs['ports']), 'display')
    elif offload(profile, 'nvidia'):
        # This profile targets the laptop with an Intel-driven internal panel.
        require(any(p['kind'] == 'panel' and p['state'] == 'active' and p['pci'].startswith('8086:')
                    and p['driver'] in ('i915', 'xe') for p in outputs['ports']), 'display')


def check_nvidia(profile, data):
    # Use the same sealed, unprivileged parser as the desktop.
    import frames
    system = data['system']
    require(system['environment'] == 'none' and system['nvidia_module'] == profile['version'], 'acceleration')
    packages = system['packages']
    library = packages.get('nvidia-utils', '')
    require(library.rsplit('-', 1)[0] == profile['version'] and packages.get('lib32-nvidia-utils') == library
            and all(profile['packages'].get(k) == library for k in ('nvidia-utils', 'lib32-nvidia-utils')),
            'acceleration')
    if offload(profile, 'nvidia'):
        require(data.get('requested') == 'nvidia-prime' and frames.prime_blocker(system) is None
                and packages['nvidia-prime'] == profile['packages']['nvidia-prime'], 'acceleration')
    else:
        require('requested' not in data, 'acceleration')
    for row in data['cases']:
        require(frames.on_nvidia(row) and frames.classify(system, row) == 'observed'
                and row['class'] == ('accelerated' if row['api'] == 'opengl' else 'discrete')
                and re.fullmatch(r'10de:[a-f0-9]{4}', row['pci'] or ''), 'acceleration')


def check_renderers(profile, data, requirement):
    """The presence of an Xfce session or an NVIDIA package never satisfies the GPU check."""
    require(requirement in ('frames', 'nvidia'), 'policy')
    system = data['system']
    require(type(data['schema']) is int and data['schema'] == 1 and data['physical_verified'] is False
            and data['interactive'] is False and system['complete'] is True
            and system['kernel'] == profile['kernel'] and system['helpers'].get('32') == profile['probe32'],
            'environment')
    require_group(profile, [c['pci'] + '=' + c['branch'] for c in system['cards']])
    require(system['helpers'].get('64') == profile['inputs']['probe'], 'probe')
    check_display(profile, system)
    require(len(data['cases']) == len(CASES), 'frames')
    for row, (bits, api) in zip(data['cases'], CASES):
        require((row['bits'], row['api']) == (bits, api) and row['status'] == 'passed'
                and row['input'] == 'synthetic' and row['points'] == 27 and row['after'] == [576, 324]
                and len(row['frame_ns']) == 120 and all(type(t) is int and t > 0 for t in row['frame_ns']),
                'frames')
    if requirement == 'nvidia':
        check_nvidia(profile, data)
    else:
        require('requested' not in data, 'unexpected-offload')
    return ','.join(r['mode'] for r in data['cases'])


def automatic(profile, data):
    """Check all ordinary processes, including each ABI, independently of PRIME."""
    import frames
    check_renderers(profile, data, 'frames')
    system = data['system']
    selection = []
    for row in data['cases']:
        require(row['mode'] == 'observed' and frames.classify(system, row) == 'observed', 'automatic')
        # An application can prefer a discrete Vulkan device even with no override.
        # Record its own baseline instead of guessing the GPU from the display cable.
        intel = row['pci'].startswith('8086:') and row['driver'] in ('i915', 'xe')
        require(intel or frames.on_nvidia(row), 'automatic')
        kind = 'integrated' if intel else 'discrete'
        require(row['class'] == ('accelerated' if row['api'] == 'opengl' else kind), 'automatic')
        selection.append((row['pci'], row['driver']))
    return selection


def measure(deadline, prime=False):
    command = [str(LAUNCHER), '--render']
    if prime:
        command.append('--prime')
    remaining = deadline - time.monotonic()
    require(remaining > 0, 'frames')
    response = sp.run(command, stdout=sp.PIPE, check=False, timeout=remaining, stdin=sp.DEVNULL)
    require(response.returncode == 0 and 0 < len(response.stdout) < 65536, 'frames')
    return json.loads(response.stdout)


def desktop(profile, requirement):
    require(os.geteuid() == 1000 and os.uname().release == profile['kernel'], 'kernel')
    # One shared timeout. A slow or failed check cannot extend first-boot recovery.
    deadline = time.monotonic() + 190
    hybrid = offload(profile, requirement)
    if hybrid:
        before = measure(deadline)
        previous = automatic(profile, before)
    data = measure(deadline, hybrid)
    print('NEKO_DRIVER_RENDER', ','.join(r['mode'] for r in data['cases']), flush=True)
    check_renderers(profile, data, requirement)
    if hybrid:
        require(data['system'] == before['system'], 'changed')
        restored = measure(deadline)
        current = automatic(profile, restored)
        require(restored['system'] == before['system'] and current == previous, 'offload-return')
        print('NEKO_DRIVER_OFFLOAD_RETURN', len(current), flush=True)
    print('NEKO_DRIVER_DESKTOP', profile['kernel'], requirement, flush=True)


def main(action, value):
    profile = json.loads((GRAPHICS / 'driver-profile.json').read_bytes())
    require(profile['schema'] == 4 and len(profile['files']) == 43 and profile['version'] == '615.71.09', 'profile')
    require(set(profile['inputs']) == {'probe', 'diagnostics.py', 'catalog.json', 'frames.py', 'window.py',
                                       'renderer.py', 'video.py'} and
            checksum(LAUNCHER, 'inputs') == profile['launcher'], 'inputs')
    for name, digest in profile['inputs'].items():
        require(checksum(GRAPHICS / name, 'inputs') == digest, 'inputs')
    versions = dict(line.split() for line in read('pacman', '-Q').splitlines())
    package_versions(profile, versions)
    inspect_files(profile)
    require(checksum(GRAPHICS / 'probe32', 'probe32') == profile['probe32'], 'probe32')
    library_links(profile['version'])
    if action == 'preflight' and value == profile['plan']:
        require(os.geteuid() == 0, 'privilege')
        inspect_group(profile)
        modules(profile)
        kernel_path = 'usr/lib/modules/' + profile['kernel'] + '/vmlinuz'
        require(checksum(Path('/boot/vmlinuz-linux'), 'kernel') == profile['files'][kernel_path], 'kernel')
        require('/initramfs-linux.img' in Path('/boot/grub/grub.cfg').read_text(), 'grub')
        digest = ramdisk(profile)
        print('NEKO_DRIVER_PREFLIGHT', profile['kernel'], profile['plan'], len(profile['files']), digest, flush=True)
    elif action == 'desktop':
        sys.path.insert(0, str(GRAPHICS))
        desktop(profile, value)
    else:
        raise Rejected('mode')


if __name__ == '__main__':
    try:
        main(*sys.argv[1:])
    except Rejected as error:
        raise SystemExit('NEKO_DRIVER_REFUSED ' + str(error))
    except (OSError, KeyError, TypeError, ValueError, sp.SubprocessError) as error:
        raise SystemExit('NEKO_DRIVER_REFUSED unavailable ' + type(error).__name__)
