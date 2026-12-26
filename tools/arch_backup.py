#!/usr/bin/env python3
"""Export an offline VM as a self-contained raw disk. Restore into a new profile."""
import argparse
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import arch_vm as vm


FILES = {'base': 'system.raw', 'kernel': 'vmlinuz-linux', 'initramfs': 'initramfs-linux.img'}
MANIFEST = 'backup.json'
CHECKSUM = 'backup.sha256'


@contextmanager
def new_directory(path):
    if os.path.lexists(path):
        raise RuntimeError(f'Destination already exists. Choose a new name: {path}')
    vm.safe_directory(path.parent, create=True)
    with tempfile.TemporaryDirectory(prefix='.neko-transfer-', dir=path.parent) as name:
        work = Path(name)
        yield work
        vm.sync_directory(work)
        vm.publish_new(work, path)


def verify_layout(path, mode):
    # Archives never contain a qcow2 to be rebased or a path to another disk.
    # Probe the copied bytes as a filesystem/partition table without mounting.
    with path.open('rb') as stream:
        if stream.read(4) == b'QFI\xfb':
            raise RuntimeError('Expected a raw disk, found a qcow2 header')
    result = subprocess.run(['blkid', '-p', '-o', 'export', str(path)],
                            text=True, capture_output=True)
    expected = 'PTTYPE=gpt' if mode == 'grub' else 'TYPE=ext4'
    if result.returncode or expected not in result.stdout.splitlines():
        raise RuntimeError(f'Raw disk does not match the saved {mode} layout ({expected})')


def copy_checked(source, destination, expected, *, immutable_snapshot=False):
    """Keep long zero regions sparse, reject links and hash bytes during copy."""
    original = vm.safe_regular(source, writable=not immutable_snapshot)
    digest = hashlib.sha256()
    zeros = bytes(1024 * 1024)
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as incoming, destination.open('xb') as outgoing:
        if not os.path.samestat(original, os.fstat(fd)):
            raise RuntimeError(f'File changed during transfer: {source.name}')
        for data in iter(lambda: incoming.read(len(zeros)), b''):
            digest.update(data)
            if data == zeros:
                outgoing.seek(len(data), os.SEEK_CUR)
            else:
                outgoing.write(data)
        outgoing.truncate()
        outgoing.flush()
        os.fsync(outgoing.fileno())
    if digest.hexdigest() != expected or destination.stat().st_size != original.st_size:
        raise RuntimeError(f'Backup checksum failed: {source.name}')


def check_member(path, limit=None):
    info = vm.safe_regular(path, writable=True)
    if not info.st_size or (limit is not None and info.st_size > limit):
        raise RuntimeError(f'Invalid backup file size: {path.name}')


def inspect_backup(source, pin=None, *, destination=None):
    source = vm.safe_directory(source)
    check_member(source / MANIFEST, 8192)
    check_member(source / CHECKSUM, 65)
    data = vm.read_regular(source / MANIFEST)
    digest = hashlib.sha256(data).hexdigest()
    if (vm.read_regular(source / CHECKSUM) != (digest + '\n').encode()
            or pin is not None and pin != digest):
        raise RuntimeError('Backup manifest checksum failed')
    metadata = vm.parse_json(data, MANIFEST)
    if (not isinstance(metadata, dict) or set(metadata) != {'format', 'disk_format', 'bytes', 'record'}
            or metadata['format'] != 'nekoos-vm-1' or metadata['disk_format'] != 'raw'
            or type(metadata['bytes']) is not int or metadata['bytes'] <= 0):
        raise RuntimeError('Unsupported backup format. Expected a complete raw NekoOS VM.')
    record = vm.persistent_record(metadata['record'])
    members = {FILES[key] for key in FILES if key in record}
    if {member.name for member in source.iterdir()} != members | {MANIFEST, CHECKSUM}:
        raise RuntimeError('Incomplete backup or unexpected additional files')
    for member in members:
        check_member(source / member)
    if (source / FILES['base']).stat().st_size != metadata['bytes']:
        raise RuntimeError('Backup raw disk size mismatch')
    for key, name in FILES.items():
        if key not in record:
            continue
        path = source / name
        if destination is None:
            if vm.sha256_file(path) != record[key]:
                raise RuntimeError(f'Backup checksum failed: {name}')
        else:
            local = destination / f'{key}-{record[key]}.img'
            copy_checked(path, local, record[key])
            local.chmod(0o400)
            path = local
        if key == 'base':
            verify_layout(path, record['mode'])
    return record, digest


def backup(root, destination, profile=None):
    directory = vm.safe_directory(vm.profile_path(root, profile))
    destination = Path(destination).absolute()
    if destination == directory or directory in destination.parents:
        raise RuntimeError('Store the backup outside the running VM directory')
    with vm.file_lock(directory / '.run-lock'):
        if os.path.lexists(directory / 'system.creating.json'):
            raise RuntimeError('Complete the interrupted first launch before making a backup')
        with vm.exclusive_image(directory / 'system.qcow2') as fd:
            before = os.fstat(fd)
        disk, mode, kernel, initramfs = vm.prepare_persistent(root, profile=profile)
        record = vm.persistent_record(vm.read_json(directory / 'system.json'))
        with new_directory(destination) as work:
            target = work / FILES['base']
            # qemu-img takes its own read locks. Compare all guest-visible
            # sectors to the flattened image before publishing anything.
            subprocess.run(['qemu-img', 'convert', '-f', 'qcow2', '-O', 'raw',
                            str(disk), str(target)], check=True)
            subprocess.run(['qemu-img', 'compare', '-q', '-f', 'qcow2', '-F', 'raw',
                            str(disk), str(target)], check=True)
            verify_layout(target, mode)
            with target.open('rb') as stream:
                os.fsync(stream.fileno())
            record['base'] = vm.sha256_file(target)
            for key, source in (('kernel', kernel), ('initramfs', initramfs)):
                if source is not None:
                    copy_checked(source, work / FILES[key], record[key], immutable_snapshot=True)
            with vm.exclusive_image(disk) as fd:
                after = os.fstat(fd)
                if (not os.path.samestat(before, after) or before.st_size != after.st_size
                        or before.st_ctime_ns != after.st_ctime_ns or before.st_mtime_ns != after.st_mtime_ns):
                    raise RuntimeError('VM changed during backup. Shut down the guest and retry.')
                vm.write_new_json(work / MANIFEST, {'format': 'nekoos-vm-1', 'disk_format': 'raw',
                                                    'bytes': target.stat().st_size, 'record': record})
                digest = vm.sha256_file(work / MANIFEST)
                with (work / CHECKSUM).open('x') as stream:
                    stream.write(digest + '\n')
                    stream.flush()
                    os.fsync(stream.fileno())
    return digest


def restore(root, source, profile, pin=None):
    if profile is None:
        raise RuntimeError('Restore requires a new profile name')
    destination = vm.profile_path(root, profile)
    with new_directory(destination) as work:
        record, digest = inspect_backup(source, pin, destination=work)
        base = work / f'base-{record["base"]}.img'
        overlay = work / 'system.qcow2'
        vm.create_qcow(overlay, base, relative=True)
        vm.validate_qcow(overlay, base)
        vm.write_new_json(work / 'system.json', record)
    return digest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    for name in ('backup', 'check-backup', 'restore'):
        command = sub.add_parser(name)
        command.add_argument('directory', type=Path)
        if name != 'check-backup':
            command.add_argument('--profile', required=name == 'restore')
        if name != 'backup':
            command.add_argument('--sha256', help='manifest digest saved separately when the backup was made')
    args = parser.parse_args(argv)
    if sys.platform != 'linux' or os.geteuid() == 0 or str(vm.ROOT).startswith('/mnt/'):
        parser.error('run as an ordinary user in the native Linux checkout')
    if '..' in args.directory.parts:
        parser.error('provide a direct path without ..')
    if args.action == 'backup':
        digest = backup(vm.ROOT, args.directory, args.profile)
        print('Резервная копия создана. Сохраните контрольную сумму отдельно от каталога.')
    elif args.action == 'restore':
        digest = restore(vm.ROOT, args.directory, args.profile, args.sha256)
        print(f'Копия восстановлена. Запуск без сети — bash os arch run --profile {args.profile} --offline')
    else:
        _, digest = inspect_backup(args.directory, args.sha256)
        print('Проверены состав, тип диска и контрольные суммы.')
    print(f'NEKO_BACKUP_SHA256={digest}')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_BACKUP_FAILED: {error}')
