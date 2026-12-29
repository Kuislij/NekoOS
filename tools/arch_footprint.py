"""Space telemetry for the predefined jobs of 'arch measure peak'.

Aggregate counts only. No shell command, guest content, file name, path,
interface or user name comes from a report consumer.
"""
import json
import os
import re
import select
import shutil
import stat
import subprocess
import time

# Include both sides of the atomic publication, but never scan mounted
# guest rootfs trees, developer home directories or the contents of disks.
PUBLISHED = re.compile(r'(?:images|iso|\.(?:images|iso)-(?:new|old|previous)\.[a-zA-Z0-9]{8})')
TEMP = re.compile(r'(?:app|ma|ws|k|p|dsk|qa|wp|wu|win-review|win-compare|live-test|boot|center|flatpak)-[a-z0-9_]{8}')
LOGS = re.compile(
    r'arch-(?:apps-(?:bios|retry|uefi)|iso-test-(?:bios|uefi)(?:-(?:usb|cd))?|'
    r'windows-update-(?:baseline|damaged|candidate|restored)|'
    r'windows-preview-(?:bios|uefi)|preview-upgrade-(?:baseline|interrupted|damaged|candidate|restored)|'
    r'update-(?:init(?:-verify)?|data-(?:before|after)|prepare(?:-(?:primary-down|offline|'
    r'wrong-pin|archives-down|interrupt|normal|cache-(?:cold|cut|retry)|'
    r'package-(?:valid|bad-(?:primary|secondary|packages)|wrong-signature|missing-signature|'
    r'cache|network|not-found|space)))?|'
    r'candidate(?:-uefi)?|activated|rollback(?:-uefi|-repeat)?|first-boot|before|after|cache|'
    r'settings-(?:initial|rebooted|updated|returned)))\.log')
KINDS = ('templates', 'iso', 'cache', 'downloads', 'system', 'home', 'other_disks')
HOST = ('free_bytes', 'vhdx_length_bytes', 'vhdx_allocated_bytes')
TIMELINE_COLUMNS = ['elapsed_ms', 'linux_free_bytes', 'windows_free_bytes', 'vhdx_length_bytes',
                    'vhdx_allocated_bytes', 'scan_errors', 'collection_ms']
TIMELINE_COLUMNS += [kind + '_' + metric + '_bytes' for kind in KINDS for metric in ('logical', 'allocated')]


class WindowsSamples:
    """One read-only helper for one job. Do not start PowerShell at every tick."""
    def __init__(self, command, volume):
        self.process = None
        self.volume = volume
        self.command = command

    def __enter__(self):
        if self.command and self.volume:
            try:
                self.process = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                stderr=subprocess.DEVNULL, bufsize=0)
            except OSError:
                pass
        return self

    def stop(self):
        process, self.process = self.process, None
        if process is not None:
            process.stdin.close()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            finally:
                process.stdout.close()

    def __exit__(self, *_):
        self.stop()

    def read(self, timeout=1.5):
        proc = self.process
        if proc is not None:
            try:
                proc.stdin.write(b'sample\n')
                deadline = time.monotonic() + timeout
                data = b''
                while b'\n' not in data:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select([proc.stdout], [], [], remaining)[0]:
                        raise TimeoutError('No host volume sample')
                    chunk = os.read(proc.stdout.fileno(), 2048)
                    if not chunk or len(data) + len(chunk) > 4096:
                        raise ValueError('Missing host volume sample')
                    data += chunk
                record = json.loads(data)
                if (isinstance(record, dict) and record.get('volume') == self.volume
                        and all(type(record.get(key)) is int and record[key] >= 0 for key in HOST)):
                    return [record[key] for key in HOST]
            except (OSError, ValueError):
                self.stop()
        return [None] * len(HOST)


def disk_kind(name):
    if name.startswith('downloads-') and name.endswith('.img'):
        return 'downloads'
    if name.startswith(('home.', 'home-', '.home-', 'work-gen-')) and name.endswith(('.img', '.qcow2')):
        return 'home'
    if name.startswith(('gen-', 'system')) and name.endswith(('.img', '.qcow2')):
        return 'system'
    if name.endswith(('.img', '.qcow2', '.raw', '.iso')):
        return 'other_disks'


def group_for(parts):
    """Match only the layout of our build products and scratch VMs."""
    a, b = parts[:2]
    if a == 'cache' and b == 'arch':
        return 'cache'
    if a == 'out' and b == 'arch' and len(parts) == 4:
        return 'iso' if 'iso' in parts[2] else 'templates'
    if a == 'build' and parts[-2] != 'logs' and any(TEMP.fullmatch(part) for part in parts[1:3]):
        if b.startswith('wu-') and parts[-1] in ('profiles.img', 'data.qcow2'):
            return 'home'
        return disk_kind(parts[-1])


def descend(parts):
    """Explicit directory allow-list, even in a checkout with unrelated data."""
    if len(parts) == 1:
        return parts[0] in ('build', 'cache', 'out')
    a, b = parts[:2]
    if a == 'cache':
        return b == 'arch' and (len(parts) == 2 or (len(parts) == 3 and parts[2] in ('packages', 'windows')))
    if a == 'out':
        return b == 'arch' and (len(parts) == 2 or (len(parts) == 3 and PUBLISHED.fullmatch(parts[2])))
    if len(parts) == 2:
        return b in ('logs', 'arch-update', 'archiso') or TEMP.fullmatch(b)
    if b in ('arch-update', 'archiso'):
        if len(parts) == 3:
            return TEMP.fullmatch(parts[2])
        parts = parts[1:]
        b = parts[1]
    if not TEMP.fullmatch(b):
        return False
    if b.startswith('win-review-') and len(parts) == 3:
        return parts[2] in ('baseline', 'damaged', 'candidate', 'restored')
    if b.startswith(('wu-', 'wp-')):
        rest = parts[2:]
        if b.startswith('wu-'):
            if len(rest) == 1:
                return rest[0] in ('baseline', 'interrupted', 'damaged', 'candidate', 'restored', 'old', 'new')
            if rest[0] not in ('old', 'new'):
                return False
            rest = rest[1:]
        return rest in (('trust',), ('packages',))
    return parts[2:] in (('build',), ('build', 'logs'), ('out',), ('out', 'arch'), ('out', 'arch', 'managed'))


def snapshot(root):
    """Never open an artifact for writing or follow a replaced path component."""
    stats = {kind: [0, 0] for kind in KINDS}
    seen, logs = set(), {}
    errors = 0
    device = root.stat().st_dev
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY

    def visit(descriptor, base):
        nonlocal errors
        for name in (sorted(os.listdir(descriptor)) if base else ('out', 'cache', 'build')):
            parts = (*base, name)
            try:
                if descend(parts):
                    try:
                        fd = os.open(name, flags, dir_fd=descriptor)
                    except (NotADirectoryError, FileNotFoundError):
                        continue
                    try:
                        if os.fstat(fd).st_dev == device:
                            visit(fd, parts)
                    finally:
                        os.close(fd)
                elif len(parts) >= 3:
                    log = parts[-2] == 'logs' and LOGS.fullmatch(name)
                    kind = None if log else group_for(parts)
                    if not log and not kind:
                        continue
                    info = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                    key = info.st_dev, info.st_ino
                    if not stat.S_ISREG(info.st_mode) or info.st_dev != device:
                        continue
                    if log:
                        logs[name[:-4]] = (info.st_ino, info.st_mtime_ns)
                    elif key not in seen:
                        seen.add(key)
                        stats[kind][0] += info.st_size
                        stats[kind][1] += info.st_blocks * 512
            except FileNotFoundError:
                # A concurrent atomic publication or a finished operation.
                continue
            except OSError:
                errors += 1

    fd = os.open(root, flags)
    try:
        # Charge hard links to the published source before its QA copy.
        visit(fd, ())
    finally:
        os.close(fd)
    return stats, logs, errors


class Timeline:
    """Optional extended readings, aligned with the Linux block counter."""
    def __init__(self, root, command, volume):
        self.root = root
        self.host = WindowsSamples(command, volume)
        self.available = bool(command and volume)
        self.samples, self.events = [], []
        self.logs = {}
        self.changed = set()

    def __enter__(self):
        self.host.__enter__()
        return self

    def __exit__(self, *exc):
        self.host.__exit__(*exc)

    def sample(self, at, final=False):
        if self.samples and not final and at - self.samples[-1][0] < 2500:
            return
        started = time.monotonic()
        free = shutil.disk_usage(self.root).free
        sizes, logs, errors = snapshot(self.root)
        if self.samples:
            for name, metadata in logs.items():
                if self.logs.get(name) != metadata and name not in self.changed:
                    self.events.append([at, name])
                    self.changed.add(name)
        self.logs = logs
        windows = self.host.read(20 if not self.samples else 1.5)
        cost = round((time.monotonic() - started) * 1000)
        self.samples.append([at, free, *windows, errors, cost, *(n for k in KINDS for n in sizes[k])])

    def report(self):
        return dict(columns=TIMELINE_COLUMNS.copy(), samples=self.samples, windows_requested=self.available,
                    windows_complete=self.available and bool(self.samples) and
                    all(None not in row[2:5] for row in self.samples),
                    first_log_activity_ms=self.events,
                    scope='Sampled regular files in build caches, published images and temporary QA disks. '
                          'Excludes mounted rootfs, other workspaces and user profiles. Filesystem totals '
                          'include all writes. An event is the first observed change of an allow-listed log.')
