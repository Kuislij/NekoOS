"""Bounded package storage. Only the staging guest mounts this filesystem."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import uuid

import arch_vm as vm


CAPACITY = 1024**3
LABEL = 'NEKO_DOWNLOADS'


class Changed(RuntimeError):
    """The cache no longer matches the image presented for approval."""


def confirmation(image, fd):
    """Bind the cleanup decision to one reviewed file, including its allocation.

    This is a stale-plan check. Ownership, file locks and filesystem identity
    still have to be checked independently on both sides of the prompt.
    """
    info = os.fstat(fd)
    identity = (image.name, info.st_dev, info.st_ino, info.st_uid, info.st_size,
                info.st_blocks, info.st_mtime_ns, info.st_ctime_ns)
    return hashlib.sha256(repr(identity).encode('ascii')).hexdigest()


class DownloadCache:
    def __init__(self, directory):
        self.directory = vm.safe_directory(directory)

    def find(self):
        items = list(self.directory.glob('downloads-*.img'))
        if not items:
            return None
        if len(items) != 1 or not re.fullmatch('downloads-[0-9a-f]{32}\\.img', items[0].name):
            raise RuntimeError('Unrecognized download images. Inspect them before using the package cache.')
        return items[0]

    @contextmanager
    def locked(self, image):
        with vm.exclusive_image(image) as fd:
            info = os.fstat(fd)
            identifier = str(uuid.UUID(hex=image.stem.removeprefix('downloads-')))
            if info.st_size != CAPACITY or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise RuntimeError('Unexpected cache size, owner or permissions')
            probe = subprocess.run(['blkid', '-p', '-o', 'export', str(image)], capture_output=True,
                                   text=True, timeout=15)
            attrs = dict(line.split('=', 1) for line in probe.stdout.splitlines() if '=' in line)
            if (probe.returncode or attrs.get('TYPE') != 'ext4' or attrs.get('UUID') != identifier
                    or attrs.get('LABEL') != LABEL):
                raise RuntimeError('Unrecognized cache filesystem. Preserving the image.')
            vm.verify_locked_path(image, fd)
            yield fd, identifier, info.st_blocks * 512

    def prepare(self):
        image = self.find()
        if image is None:
            identifier = uuid.uuid4()
            image = self.directory / f'downloads-{identifier.hex}.img'
            with tempfile.TemporaryDirectory(prefix='.cache-init-', dir=self.directory) as tmp:
                work = Path(tmp) / 'new.img'
                with work.open('xb') as stream:
                    work.chmod(0o600)
                    stream.truncate(CAPACITY)
                    subprocess.run(['mkfs.ext4', '-q', '-F', '-m', '0', '-L', LABEL,
                                    '-U', str(identifier), str(work)], check=True)
                    os.fsync(stream.fileno())
                vm.publish_new(work, image)
        with self.locked(image) as (_, identifier, _):
            return image, identifier

    def plan(self, pending, *, trial=False):
        image = self.find()
        result = {'capacity_bytes': CAPACITY, 'allocated_bytes': 0, 'file': None, 'owner_uid': None,
                  'confirmation': None, 'estimated_reclaim_bytes': 0,
                  'blocked_by_candidate': pending, 'blocked_by_trial': trial, 'can_clean': False}
        if image is not None:
            with self.locked(image) as (fd, _, allocated):
                result.update(allocated_bytes=allocated, file=image.name, owner_uid=os.fstat(fd).st_uid,
                              can_clean=not (pending or trial))
                if result['can_clean']:
                    result.update(confirmation=confirmation(image, fd), estimated_reclaim_bytes=allocated)
        return result

    def clean(self, pending, reviewed=None, *, trial=False):
        if pending:
            raise RuntimeError('Preserving downloads while a candidate exists. Finish or discard it first.')
        if trial:
            raise RuntimeError('Preserving downloads until the first boot of the selected system is confirmed.')
        image = self.find()
        if image is None:
            return {'removed': None, 'allocated_bytes': 0}
        with self.locked(image) as (fd, _, allocated):
            if not reviewed:
                raise RuntimeError('Review cache-plan first, then pass clean-cache --confirm-cache CONFIRMATION')
            before = shutil.disk_usage(self.directory).free
            owner = os.fstat(fd).st_uid
            if reviewed != confirmation(image, fd):
                raise Changed('Download cache changed or confirmation differs. Review cache-plan again.')
            vm.verify_locked_path(image, fd)
            image.unlink()
            vm.sync_directory(self.directory)
        return {'removed': image.name, 'owner_uid': owner, 'allocated_bytes': allocated,
                'linux_free_change_bytes': shutil.disk_usage(self.directory).free - before}
