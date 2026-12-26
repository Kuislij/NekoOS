#!/usr/bin/env python3
"""Cold boots and interrupted creation on disposable copies of both VM layouts."""
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

import arch_vm as vm


ROOT = vm.ROOT
INPUTS = ('os', 'scripts/arch.sh', 'tools/arch_vm.py', 'tools/arch_persistence_test.py',
          'tools/arch_backup.py')
NOTE = 'NekoOS VM persistence check\n'
DIGEST = hashlib.sha256(NOTE.encode()).hexdigest()
CHECK = r'''
test "$(id -u)" = 1000
test "$(ls /sys/class/net)" = lo
test -O "$HOME/Documents/recovery.txt"
test "$(sha256sum "$HOME/Documents/recovery.txt" | cut -d" " -f1)" = %s
test "$(stat -c %%a "$HOME/Documents/recovery.txt")" = 600
test "$(cat /etc/neko-recovery-check)" = saved
test "$(cat "$HOME/.config/neko-recovery.conf")" = restored
''' % DIGEST


def direct_fixture(directory, verified):
    """Make an ext4-only fallback from the verified GPT without root or mounts."""
    images, hashes, mode = verified
    if mode != 'grub':
        raise RuntimeError('Persistence test requires a verified GPT/GRUB source')
    source = images / 'system-template.img'
    table = json.loads(subprocess.check_output(['sfdisk', '--json', str(source)]))['partitiontable']
    if table['label'] != 'gpt' or table['unit'] != 'sectors':
        raise RuntimeError('Unexpected template partition layout')
    part, = [entry for entry in table['partitions'] if entry.get('name') == 'NekoOS root']
    sector = table['sectorsize']
    directory.mkdir()
    disk = directory / source.name
    subprocess.run(['dd', f'if={source}', f'of={disk}', 'bs=4M', 'conv=sparse,excl',
                    f'skip={part["start"] * sector}B', f'count={part["size"] * sector}B',
                    'status=none'], check=True)
    if disk.stat().st_size != part['size'] * sector:
        raise RuntimeError('Incomplete root partition')
    fstab = directory / 'fstab'
    fstab.write_text('LABEL=NEKO_ARCH_ROOT / ext4 defaults 0 1\n')
    subprocess.run(['debugfs', '-w', disk.name], cwd=directory, text=True,
                   input='rm /etc/fstab\nwrite fstab /etc/fstab\n', check=True, capture_output=True)
    result = subprocess.run(['debugfs', '-R', 'cat /etc/fstab', str(disk)],
                            text=True, capture_output=True, check=True)
    if result.stdout != fstab.read_text():
        raise RuntimeError('Failed to prepare direct-mode fstab')
    subprocess.run(['e2fsck', '-fn', str(disk)], check=True, capture_output=True)
    for name in ('vmlinuz-linux', 'initramfs-linux.img'):
        shutil.copyfile(images / name, directory / name)
        if vm.sha256_file(directory / name) != hashes[name]:
            raise RuntimeError(f'Bad direct-boot fixture: {name}')
    return directory, {**hashes, source.name: vm.sha256_file(disk)}, 'direct'


def checkout(work):
    for name in INPUTS:
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, work / name)


def boot(work, tag, write=False, uefi=False, profile=None):
    command = ['bash', str(work / 'os'), 'arch', 'run', '--headless', '--no-build', '--offline']
    if profile is not None:
        command.extend(['--profile', profile])
    if uefi:
        command.append('--uefi')
    if (work / 'out/arch/images').exists():
        raise RuntimeError('Test checkout must not have a build or template')
    with vm.Guest(command, ROOT / f'build/logs/arch-persistence-{tag}.log', timeout=240) as guest:
        guest.wait('NEKO_ARCH_READY')
        guest.send('stty -echo; set +o history; cd /home/neko')
        if write:
            guest.check(r'''
umask 077
echo 'NekoOS VM persistence check' > "$HOME/Documents/recovery.txt"
echo restored > "$HOME/.config/neko-recovery.conf"
printf 'neko\n' | sudo -S -p '' bash -c 'umask 022; echo saved > /etc/neko-recovery-check'
''', 'NEKO_PERSISTENCE_WROTE_FILES')
        guest.check(CHECK, 'NEKO_PERSISTENCE_MATCH')
        guest.poweroff()


def transfer(work, mode):
    def cli(root, *args):
        result = subprocess.run(['bash', 'os', 'arch', *args], cwd=root,
                                text=True, capture_output=True, timeout=600)
        if result.returncode:
            raise RuntimeError(f'Backup operation {args[0]} failed: {result.stderr}')
        return result.stdout.strip().splitlines()[-1].removeprefix('NEKO_BACKUP_SHA256=')

    original = work / 'out/arch/disks'
    files = ('system.qcow2', 'system.json')
    before = [vm.sha256_file(original / path) for path in files]
    with tempfile.TemporaryDirectory(prefix='transfer-', dir=work.parent) as name:
        backup = Path(name) / 'archive'
        other = Path(name) / 'restored'
        checkout(other)
        digest = cli(work, 'backup', str(backup))
        if not vm.valid_digest(digest):
            raise RuntimeError('Missing backup digest')
        # Hide the old absolute backing path. The destination has no template.
        original.rename(work / 'out/arch/offline')
        if cli(other, 'check-backup', str(backup), '--sha256', digest) != digest:
            raise RuntimeError('Backup check returned a different digest')
        if cli(other, 'restore', str(backup), '--profile', 'copy', '--sha256', digest) != digest:
            raise RuntimeError('Restored the wrong backup')
        boot(other, mode + '-restored', uefi=mode == 'grub', profile='copy')
        if before != [vm.sha256_file(work / 'out/arch/offline' / path) for path in files]:
            raise RuntimeError('Transfer modified the source VM')
    print(f'NEKO_BACKUP_{mode.upper()}_PASSED', flush=True)
    return {'manifest_sha256': digest, 'source_hidden': True, 'source_unchanged': True,
            'no_template': True, 'offline_boot': True, 'user_and_system_settings': True}


def exercise(work, verified):
    checkout(work)
    publish = vm.publish_new

    def interrupt(source, destination):
        if destination.name == 'system.json':
            raise OSError(errno.ENOSPC, 'injected at metadata publication')
        publish(source, destination)

    directory = work / 'out/arch/disks'
    disk = directory / 'system.qcow2'
    try:
        with patch.object(vm, 'publish_new', interrupt):
            vm.prepare_persistent(work, verified)
    except OSError as error:
        if error.errno != errno.ENOSPC or not (directory / 'system.creating.json').exists():
            raise
    else:
        raise RuntimeError('Missed fault injection at system.json')
    original = disk.stat()
    mode = verified[2]
    boot(work, mode + '-recover', write=True)
    if ((directory / 'system.creating.json').exists() or not (directory / 'system.json').exists()
            or not os.path.samestat(original, disk.stat())):
        raise RuntimeError('Recovery did not finish creation on the original disk')
    boot(work, mode + '-repeat', uefi=mode == 'grub')
    if not os.path.samestat(original, disk.stat()):
        raise RuntimeError('Repeat boot replaced the persistent disk')
    print(f'NEKO_PERSISTENCE_{mode.upper()}_PASSED', flush=True)
    return {'recovered_enospc': True, 'same_inode': True, 'offline_repeat': True,
            'backup': transfer(work, mode),
            'second_boot': 'uefi' if mode == 'grub' else 'direct', 'file_sha256': DIGEST}


def main():
    if sys.platform != 'linux' or os.geteuid() == 0 or str(ROOT).startswith('/mnt/'):
        raise RuntimeError('Run in the native Linux checkout as an ordinary user')
    for tool in ('sfdisk', 'dd', 'e2fsck', 'debugfs', 'blkid', 'qemu-system-x86_64', 'qemu-img'):
        if not shutil.which(tool):
            raise RuntimeError(f'Missing persistence test tool: {tool}')
    with vm.file_lock(ROOT / 'build/arch/.test.lock'), vm.file_lock(
            ROOT / 'build/arch/.build.lock', shared=True):
        logs = vm.safe_directory(ROOT / 'build/logs', create=True)
        summary = logs / 'arch-persistence-test-summary.json'
        inputs = {path: vm.sha256_file(ROOT / path) for path in INPUTS}
        verified = vm.verify_images(ROOT)
        with tempfile.TemporaryDirectory(prefix='persistence-', dir=ROOT / 'build') as name:
            folder = Path(name)
            grub = exercise(folder / 'grub', verified)
            direct = exercise(folder / 'direct', direct_fixture(folder / 'fixture', verified))
            if inputs != {path: vm.sha256_file(ROOT / path) for path in INPUTS}:
                raise RuntimeError('Persistence test inputs changed during QA')
            report = {'result': 'passed', 'inputs_sha256': inputs, 'grub': grub, 'direct': direct,
                      'source_template_sha256': verified[1]['system-template.img']}
            vm.write_new_json(folder / 'report.json', report)
            if os.path.lexists(summary):
                vm.safe_regular(summary, writable=True)
            os.replace(folder / 'report.json', summary)
    print('NEKO_PERSISTENCE_TEST_PASSED', flush=True)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_PERSISTENCE_TEST_FAILED: {error}')
