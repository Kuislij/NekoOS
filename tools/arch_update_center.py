"""Host-side review of managed VM changes. No guest text is a command or a UI label."""
from contextlib import contextmanager
from dataclasses import dataclass, field
import json
import os
import socket
import subprocess

import arch_managed_apps as apps
import arch_update as update
import arch_vm as vm
import neko_managed as shared


class RequestPort:
    """One bounded notification per QEMU lifetime, no disk shared with the host."""
    def __init__(self):
        self.payload = None
        self.clean = False

    @staticmethod
    def path(work):
        return vm.unix_socket(work / 'request.sock')

    def devices(self, work):
        return ['-device', 'virtio-serial-pci',
                '-chardev', f'socket,id=updates,path={self.path(work)},server=on,wait=off',
                '-device', f'virtserialport,chardev=updates,name={shared.PORT}']

    @contextmanager
    def connect(self, work):
        self.payload = None
        self.clean = False
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(3)
            channel.connect(self.path(work))
            self.channel = channel
            yield

    def collect(self, guest):
        # Only called after the interactive session. Closing the emulator's
        # window, a crash or a guest reset must not open a confirmation.
        if guest.process.poll() != 0:
            return
        try:
            for line in guest.qmp.stream:
                event = json.loads(line)
                if event.get('event') == 'RESET' and event.get('data', {}).get('guest'):
                    self.clean = False
                    return
                if event.get('event') == 'SHUTDOWN':
                    data = event.get('data', {})
                    self.clean = data.get('guest') is True and data.get('reason') == 'guest-shutdown'
            if self.clean:
                # The producer has exited. Read through EOF or one byte past the
                # sole valid length, even if the frame arrived in several writes.
                with self.channel.makefile('rb') as wire:
                    self.payload = wire.read(65) or None
        except (OSError, ValueError):
            self.clean = False
            self.payload = None

    def matches(self, generation, transaction):
        return (self.clean and self.payload is not None and
                self.payload == shared.ticket(generation, transaction).encode('ascii'))


class Changed(RuntimeError):
    """The operation shown in the confirmation dialog no longer applies."""


@dataclass
class Review:
    state: dict | None = None
    state_sha256: str | None = None
    release: dict | None = None
    approval: dict | None = None
    plan: dict = field(default_factory=dict)
    applications: dict = field(default_factory=dict)
    allocated_bytes: dict = field(default_factory=dict)
    downloads: dict | None = None
    warning: str = ''
    actions: set = field(default_factory=set)

    def matches(self, port):
        if 'update' not in self.actions:
            return False
        active = self.state['active']
        source = self.state['generations'][active]
        transaction = shared.transaction(source, self.release, {'operation': 'update', 'id': shared.BROWSER})
        return port.matches(active, transaction)


def inspect(manager):
    """Call under the normal host locks. Keep recovery accessible without a trusted release."""
    if not os.path.lexists(manager.state_path):
        return Review(actions={'init'})
    status = manager.status(include_allocations=True)
    allowed, issues = status.pop('run_allowed'), status.pop('disk_issues')
    # A legacy v1 file with a reserve produces a fresh, unsaved trial nonce
    # each time it is read. Bind consent to the actual bytes under the lock.
    allocations = status.pop('allocated_bytes', {})
    result = Review(state=status, state_sha256=vm.sha256_file(manager.state_path), allocated_bytes=allocations)
    pending = status['pending']
    if not allowed:
        result.warning = 'busy' if any('Image busy' in i['reason'] for i in issues) else 'disk'
        return result
    if pending:
        result.actions.add('discard')
    else:
        result.actions.add('run')
        if not status['trial'] and status['previous'] and not issues:
            result.actions.add('rollback')
    if issues:
        result.warning = 'stale' if all(i['role'] == 'pending' for i in issues) else 'disk'
        return result
    if result.allocated_bytes:
        # Disk sizes come from the already locked descriptors in status(). Do
        # not hash multi-GiB reserves a second time just to preview downloads.
        result.actions.add('storage')
        try:
            result.downloads = manager.downloads.plan(pending is not None, trial=status['trial'] is not None)
            if result.downloads['can_clean'] and not status['trial'] and not pending:
                result.actions.add('clean-cache')
        except (OSError, RuntimeError, subprocess.SubprocessError):
            # An unknown or busy download is never a reason to block recovery.
            pass
    try:
        result.release, result.approval = manager.approved_release()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        result.warning = 'trust'
        return result
    result.plan = manager.review_plan(status, result.release, result.approval)
    if pending:
        if result.plan.get('can_activate'):
            result.actions.add('activate')
        elif pending['phase'] == 'ready':
            result.warning = 'trust'
        return result
    if status['trial']:
        return result
    source = status['generations'][status['active']]
    try:
        snapshot, installed = shared.current(source)
    except RuntimeError:
        result.warning = 'inventory'
        return result
    # Keep the application upgrade and the OS change in the same full transaction.
    present = 'librewolf' in installed
    operations = ('update', 'remove') if present else ('install',)
    if snapshot == shared.TESTING and 'flatpak' not in installed:
        operations += ('flatpak',)
    for operation in operations:
        item = apps.application_plan(manager, status, result.release, result.approval, request_for(operation))
        if item['change']:
            result.applications[operation] = item
            if not item['blockers']:
                result.actions.add(operation)
    if not present and result.plan['can_prepare']:
        result.actions.add('system')
    return result


def request_for(action):
    if action == 'flatpak':
        return {'operation': 'install', 'id': shared.SUPPORT}
    return {'operation': action, 'id': shared.BROWSER}


@contextmanager
def locked(manager):
    with vm.file_lock(manager.root / 'build/arch/.build.lock', shared=True), \
            vm.file_lock(manager.root / 'out/arch/.managed.lock'):
        yield


def perform(manager, review, action, *, retire=None, progress=None):
    """Revalidate the reviewed selection under lock. Only a host click calls this function."""
    if action not in review.actions or (retire is not None and action != 'activate'):
        raise Changed('Действие недоступно.')
    if action == 'init':
        if os.path.lexists(manager.state_path):
            raise Changed('VM уже создана.')
        manager.import_vm()
        return
    state = manager.load(check_disks=False)
    if vm.sha256_file(manager.state_path) != review.state_sha256:
        raise Changed('Поколение изменилось.')
    if action in ('install', 'update', 'remove', 'flatpak', 'system'):
        request = None
        if action != 'system':
            request = request_for(action)
            # Do not let an old view authorize a changed application transaction.
            current = shared.transaction(state['generations'][state['active']], review.release, request)
            if any(review.applications[action].get(k) != v for k, v in current.items()):
                raise Changed('План приложения изменился.')
        manager.prepare(application=request, reviewed_approval=review.approval['sha256'], progress=progress)
    elif action == 'clean-cache':
        plan = review.downloads
        if (state['pending'] or state['trial'] or not plan or not plan['can_clean']
                or not plan['confirmation']):
            raise Changed('Нужен новый план очистки.')
        result = manager.cache_operation(clean=True, reviewed=plan['confirmation'])
        if not result['removed']:
            raise Changed('Кэш уже удалён.')
        return result
    elif action == 'activate':
        if state['previous'] != retire:
            raise Changed('Для замены этого резерва нужно отдельное подтверждение.')
        manager.activate(replace_previous=retire is not None)
    elif action == 'rollback':
        manager.rollback()
    elif action == 'discard':
        manager.discard()
    elif action == 'run':
        channel = RequestPort()
        with manager.guarded_boot(tag='desktop', headless=False, timeout=update.BOOT_TIMEOUT,
                                  channel=channel) as guest:
            if progress:
                current = manager.load(check_disks=False)
                progress('recovered' if current['active'] != state['active'] else 'running')
            guest.process.wait()
        return channel
    else:
        raise Changed('Неизвестное действие.')
