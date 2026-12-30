"""Private boot protocol for the NekoOS installed-profile VM. No serial shell."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import time

import arch_update as update
import arch_vm as vm

LOCALES = ('ru_RU.UTF-8', 'en_US.UTF-8')
ROLES = ('standard', 'admin')
NAME = re.compile(r'[a-z][a-z0-9_-]{0,30}')
ACTIONS = ('CREATE', 'STAGE', 'BOOT', 'LOGIN')
FAILURES = frozenset('''FIELDS GENERATION LOGIN_NAME LOCALE ROLE RELEASE EXTRA_FIELDS EXEC COMMAND UTF8 READ
FRAME CHANNEL SECRET_LENGTH SECRET_INPUT SECRET_FORMAT PASSWORD_TOOL PASSWORD_PIPE PASSWORD CREATE_FILE
SAVE_FILE IMAGE DEMO_USER ROOT SERIAL_PROFILE SERIAL HOME HOME_PERMISSIONS ALREADY_CONFIGURED NAME_TAKEN
ADAPTERS PROVISION_OFFLINE USERADD PERMISSIONS SET_LOCALE LOCALE_MODE PERSON ROOT_ID ACCOUNT USER_HOME
GROUPS SUDO LOCKED LANG INVENTORY PIPE DIGEST NETWORK TOKEN TRANSACTION NOTIFY GREETER NO_XFCE DEVICE
SHADOW REVISION_FILE CREDENTIAL_DRIFT NOT_READY JOB SESSION_ENV SESSION_LOCALE NO_PANEL NO_DISPLAY NO_THUNAR
BOOT_ORDER ACCOUNT_WATCH'''.split())


def require(test, message):
    if not test:
        raise RuntimeError(message)


def person(login, locale, role):
    require(isinstance(login, str) and NAME.fullmatch(login) and
            login not in {'root', 'neko', 'lightdm', 'nobody', 'daemon'}, 'Choose a new, non-system login name')
    require(locale in LOCALES and role in ROLES, 'Unsupported locale or account role')
    return {'login': login, 'locale': locale, 'role': role}


def identity(record):
    require(isinstance(record, dict) and set(record) == {'login', 'locale', 'role'}, 'Invalid account metadata')
    return ' '.join(person(**record).values())


def secret_bytes(value):
    require(isinstance(value, str) and value.strip() == value and ':' not in value and
            all(c.isprintable() for c in value), 'Use printable characters, without colon or outer spaces')
    result = bytearray(value, 'utf-8')
    require(12 <= len(result) <= 128, 'Use 12 to 128 UTF-8 bytes for the password')
    return result


def message(job, identifier, account, release):
    require(job in ACTIONS and update.ID.fullmatch(identifier), 'Unknown action or generation')
    line = f'{job} {identifier} {identity(account)}'
    if job == 'STAGE':
        update.release_record(release)
        fields = release['databases']
        line += f" {release['snapshot']} {fields['core']} {fields['extra']}"
    else:
        require(release is None, 'Unexpected update request')
    return (line + '\n').encode('ascii')


class Session:
    def __init__(self, process, port, qmp, timeout):
        self.process, self.port, self.qmp = process, port, qmp
        self.deadline = time.monotonic() + timeout
        self.buffer = bytearray()
        self.facts = None

    def event(self):
        while b'\n' not in self.buffer:
            code = self.process.poll()
            if code is not None:
                if code == 0:
                    raise update.BootCancelled('VM closed before login confirmation')
                raise RuntimeError('QEMU stopped before login confirmation')
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise update.BootFailure('Timed out waiting for the login screen')
            self.port.settimeout(min(.5, remaining))
            try:
                block = self.port.recv(512)
            except TimeoutError:
                continue
            if not block:
                raise RuntimeError('Disconnected boot status channel')
            self.buffer.extend(block)
            require(len(self.buffer) <= 1024, 'Invalid boot response')
        raw, _, self.buffer = self.buffer.partition(b'\n')
        require(raw.isascii() and len(raw) <= 400, 'Invalid boot response')
        line = raw.decode('ascii')
        if line.startswith('ERROR '):
            code = line[6:] if line[6:] in FAILURES else 'UNKNOWN'
            raise update.BootFailure('Guest readiness check failed (' + code + ')')
        return line

    def expect(self, text):
        require(self.event() == text, 'Unexpected boot event')

    def request(self, job, identifier, account, *, password=None, release=None):
        line = message(job, identifier, account, release)
        self.expect('NEKO_SEAT_1')
        self.port.sendall(line)
        if job == 'CREATE':
            self.expect('SECRET')
            require(type(password) is bytearray and 12 <= len(password) <= 128, 'Account password required')
            try:
                self.port.sendall(bytes([len(password)]))
                self.port.sendall(password)
            finally:
                password[:] = b'\0' * len(password)
        self.expect('ACCOUNTS_OK')
        if job == 'STAGE':
            self.expect('STAGING')
            print('NEKO_PERSONAL_STAGING', flush=True)
            result = self.event().split(' ')
            require(len(result) == 3 and result[:2] == ['STAGED', identifier] and update.SHA.fullmatch(result[2]),
                    'Update incomplete')
            return result[2]
        result = self.event().split(' ')
        if (len(result) != 7 or result[:2] != ['GREETER', identifier] or
                result[4:] != identity(account).split(' ') or
                not re.fullmatch(r'[a-zA-Z0-9._+-]{1,100}', result[2]) or not update.SHA.fullmatch(result[3])):
            raise update.BootFailure('Missing identity, kernel or package inventory on login screen')
        self.facts = dict(KERNEL=result[2], PACKAGES=result[3])
        return self.facts

    def poweroff(self, timeout=100):
        if self.process.poll() is None:
            self.qmp.execute('system_powerdown')
        require(self.process.wait(timeout=timeout) == 0, 'Unclean shutdown of personal VM')


def qemu(disk, home, work, endpoint, *, visible=False, uefi=False, offline=True, staging=False, games=False):
    firmware = vm.uefi_firmware(work) if uefi else None
    command = vm.qemu_command(disk, 'grub', headless=not visible, offline=offline, firmware=firmware,
                              qmp_path=work / 'qmp.sock', no_reboot=True, cpus=4 if games else 2)
    if games:
        command[command.index('-m') + 1] = '4096M'
        if not visible:
            # Exercise the same output-only controller in QA, with no host audio socket.
            command += vm.audio_device('none')
    command[command.index('-serial') + 1] = 'null'
    fmt = 'qcow2' if staging else 'raw'
    command += ['-drive', f'file={str(home).replace(",", ",,")},format={fmt},if=virtio',
                '-device', 'virtio-serial-pci',
                '-chardev', f'socket,id=owner,fd={endpoint}',
                '-device', 'virtserialport,chardev=owner,name=org.nekoos.seat.1']
    return command


@contextmanager
def machine(directory, disk, home, timeout, *, visible=False, uefi=False, offline=True, staging=False, games=False):
    """Single connected virtio port, never a TCP listener. No persisted console transcript."""
    vm.safe_regular(disk, writable=True)
    vm.safe_regular(home, writable=True)
    with tempfile.TemporaryDirectory(prefix='seat-', dir=directory) as tmp:
        work = Path(tmp)
        local, peer = socket.socketpair()
        with local, peer:
            command = qemu(disk, home, work, peer.fileno(), visible=visible, uefi=uefi,
                           offline=offline, staging=staging, games=games)
            proc = subprocess.Popen(command, pass_fds=(peer.fileno(),), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL)
            peer.close()
            monitor = None
            try:
                end = time.monotonic() + min(timeout, 30)
                while not (work / 'qmp.sock').exists():
                    require(proc.poll() is None and time.monotonic() < end, 'QEMU did not start')
                    time.sleep(.1)
                monitor = vm.QMP(work / 'qmp.sock')
                yield Session(proc, local, monitor, timeout)
            finally:
                try:
                    if monitor and proc.poll() is None:
                        monitor.execute('system_powerdown')
                        proc.wait(timeout=30)
                except (OSError, RuntimeError, subprocess.SubprocessError):
                    pass
                finally:
                    if monitor:
                        monitor.close()
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=20)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
