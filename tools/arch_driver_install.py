"""Guest-only staging for an offline disposable GPU update. Never use on a host."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import tempfile

DEV = '/dev/vdc'
HERE = Path('/usr/local/lib/nekoos/graphics')
ENV = {'LC_ALL': 'C', 'PATH': '/usr/bin:/usr/sbin', 'HOME': '/root'}


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def call(*args, timeout=90, output=False):
    run = sp.run(args, check=True, timeout=timeout, stdin=sp.DEVNULL,
                 stdout=sp.PIPE if output else None, env=ENV, text=True)
    return run.stdout.strip() if output else None


def read(*args):
    return call(*args, output=True)


def digest(path):
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def isolated(token, medium):
    require(os.geteuid() == 0 and re.fullmatch('[a-f0-9]{32}', token)
            and re.fullmatch('[a-f0-9]{64}', medium), 'Invalid staging token')
    dmi = Path('/sys/class/dmi/id')
    require((dmi / 'product_name').read_text().strip() == 'NekoDriverQA'
            and (dmi / 'product_serial').read_text().strip() == token
            and read('systemd-detect-virt') in ('kvm', 'qemu')
            and not Path('/usr/share/nekoos/live-mode').exists()
            and set(os.listdir('/sys/class/net')) == {'lo'}, 'Not the offline QA guest')
    require(read('findmnt', '-rn', '-o', 'SOURCE', '/') == '/dev/vda3'
            and read('findmnt', '-rn', '-o', 'SOURCE', '/home') == '/dev/vdb'
            and read('blkid', '-s', 'LABEL', '-o', 'value', '/dev/vdb') == 'NEKO_HOME'
            and read('blockdev', '--getro', DEV) == '1'
            and read('blkid', '-s', 'LABEL', '-o', 'value', DEV) == 'NEKODRIVER'
            and digest(DEV) == medium, 'Incorrect disks or changed package medium')


def verify(directory, stamp, plan_sha, profile_sha):
    folder = directory / stamp.replace('/', '-')
    files = folder / 'plan.json', folder / 'profile.json'
    require([digest(f) for f in files] == [plan_sha, profile_sha], 'Changed driver plan or file list')
    plan, profile = (json.loads(f.read_bytes()) for f in files)
    require(profile['plan'] == plan_sha and profile['snapshot'] == stamp == plan['snapshot']
            and profile['repos'] == plan['repos'] and set(profile['repos']) == {'core', 'extra', 'multilib'}
            and profile['packages'] == {n: p['version'] for n, p in plan['packages'].items()}
            and digest(directory / 'probe32') == profile['probe32'], 'Mixed driver plans')
    for repo, sha in profile['repos'].items():
        require(digest(folder / f'{repo}.db') == sha, 'Changed package index')
    paths = []
    for row in plan['packages'].values():
        file = row['filename']
        require(Path(file).name == file and file.endswith('.pkg.tar.zst'), 'Bad package name')
        package = directory / 'packages' / file
        require(digest(package) == row['sha256']
                and digest(str(package) + '.sig') == row['signature_sha256'], 'Changed package or signature')
        paths.append(str(package))
    require(sorted(read('pacman-conf', 'LocalFileSigLevel').split()) == ['PackageRequired', 'PackageTrustedOnly'],
            'Local package signatures must be trusted')
    return profile, paths


def installed():
    return dict(line.split() for line in read('pacman', '-Q').splitlines())


def apply(directory, stamp, profile, paths):
    before = installed()
    folder = directory / stamp.replace('/', '-')
    call('systemctl', 'stop', 'lightdm.service')
    for repo in profile['repos']:
        call('install', '-m0644', folder / (repo + '.db'), '/var/lib/pacman/sync/')
    # Enabling multilib in this ephemeral comparison does not enable it for
    # future transactions. No mirror and no package source other than the DVD.
    with tempfile.TemporaryDirectory(dir='/run') as work:
        config = Path(work) / 'pacman.conf'
        config.write_text('[options]\nArchitecture = x86_64\nSigLevel = Required TrustedOnly DatabaseOptional\n'
                          'LocalFileSigLevel = Required TrustedOnly\n' +
                          ''.join(f'[{repo}]\nServer = file://{directory}/packages\n'
                                  for repo in ('core', 'extra', 'multilib')))
        expected = {**before, **profile['packages']}
        repo = read('pacman', '--config', config, '-Sl')
        versions = {line.split()[1]: line.split()[2] for line in repo.splitlines()}
        require(all(versions.get(n) == v for n, v in expected.items()), 'Unexpected package or partial upgrade')
        call('pacman', '--config', config, '-U', '--needed', '--noconfirm', *paths, timeout=450)
        require(installed() == expected, 'Unexpected transaction result')
    call('install', '-m0755', directory / 'probe32', HERE / 'probe32')
    drop = Path('/etc/mkinitcpio.conf.d/90-neko-driver-qa.conf')
    drop.parent.mkdir(exist_ok=True)
    setting = 'MODULES+=(i915 nvidia nvidia_modeset nvidia_uvm nvidia_drm)\n'
    if os.path.lexists(drop):
        require(not drop.is_symlink() and drop.read_text() == setting, 'Existing driver configuration')
    else:
        with drop.open('x') as out:
            out.write(setting)
    call('mkinitcpio', '-P', timeout=360)
    call('grub-mkconfig', '-o', '/boot/grub/grub.cfg')
    Path('/usr/share/nekoos/managed-release').write_text(f'snapshot={stamp}\nchannel=testing\n')
    Path('/usr/share/nekoos/managed-packages.lock').write_text(read('pacman', '-Q') + '\n')
    print('NEKO_DRIVERS_INSTALLED', stamp, profile['kernel'], len(paths), len(expected), flush=True)


def main(token, medium, stamp, plan_sha, profile_sha):
    require(stamp in ('2026/09/29', '2026/10/02'), 'Unknown test release')
    isolated(token, medium)
    require(shutil.disk_usage('/').free >= 3 * 1024**3, 'Insufficient space on private root')
    with tempfile.TemporaryDirectory(dir='/run') as folder:
        call('mount', '-t', 'iso9660', '-o', 'ro,nosuid,nodev,noexec', DEV, folder)
        try:
            profile, paths = verify(Path(folder), stamp, plan_sha, profile_sha)
            print('NEKO_DRIVER_PLAN', profile['plan'], flush=True)
            apply(Path(folder), stamp, profile, paths)
        finally:
            call('umount', folder)


if __name__ == '__main__':
    main(*sys.argv[1:])
