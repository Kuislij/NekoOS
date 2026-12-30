#!/usr/bin/env python3
"""Run the Arch desktop or test it twice on a disposable persistent disk."""

import argparse
from contextlib import contextmanager
import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
import uuid

if sys.platform == 'linux':
    import fcntl


ROOT = Path(__file__).resolve().parents[1]
IMAGE_NAMES = ('vmlinuz-linux', 'initramfs-linux.img', 'system-template.img',
               'packages.lock', 'snapshot.txt', 'boot-mode.txt')
FOLDER = '/home/neko/neko-gui-check'
NOTE = 'NekoOS: сохранённый файл после перезагрузки.\n'


def safe_directory(path, create=False):
    """Reject symlink ancestors before operating inside a managed directory."""
    path = Path(path).absolute()
    for component in reversed((path, *path.parents)):
        try:
            mode = component.lstat().st_mode
        except FileNotFoundError:
            if not create:
                raise RuntimeError(f'Missing directory: {component}') from None
            component.mkdir()
            mode = component.lstat().st_mode
        if not stat.S_ISDIR(mode):
            raise RuntimeError(f'Unsafe directory: {component}')
    return path


def safe_regular(path, writable=False):
    path = Path(path)
    safe_directory(path.parent)
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise RuntimeError(f'Missing file: {path}') from None
    if not stat.S_ISREG(info.st_mode) or (writable and info.st_nlink != 1):
        raise RuntimeError(f'Unsafe file: {path}')
    return info


def read_regular(path):
    safe_regular(path)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise RuntimeError(f'Unsafe file: {path}')
        return stream.read()


def read_json(path):
    return parse_json(read_regular(path), path.name)


def parse_json(data, name):
    def unique_keys(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise RuntimeError(f'Ambiguous metadata with duplicate keys: {name}')
        return result
    return json.loads(data, object_pairs_hook=unique_keys)


_IMAGE_CACHE_LIMIT = 512 * 1024**2
_ADVICE_INTERVAL = 64 * 1024**2


def sha256_file(path):
    safe_regular(path)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    digest = hashlib.sha256()
    with os.fdopen(descriptor, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError(f'Unsafe file: {path}')
        # A sequential integrity check otherwise leaves even the holes of a
        # 12 GiB sparse template in the page cache just before QEMU starts.
        advise = (info.st_size >= _IMAGE_CACHE_LIMIT and Path(path).suffix in ('.img', '.iso', '.qcow2')
                  and info.st_nlink == 1 and info.st_uid == os.geteuid()
                  and hasattr(os, 'posix_fadvise') and hasattr(os, 'POSIX_FADV_DONTNEED'))
        released = offset = 0
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b''):
            digest.update(chunk)
            offset += len(chunk)
            if advise and (offset - released >= _ADVICE_INTERVAL or offset == info.st_size):
                try:
                    os.posix_fadvise(stream.fileno(), released, offset - released, os.POSIX_FADV_DONTNEED)
                    released = offset
                except OSError:
                    # Hints are optional. Read and hash every remaining byte regardless.
                    advise = False
    return digest.hexdigest()


@contextmanager
def file_lock(path, shared=False):
    safe_directory(path.parent, create=True)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, 'a+b') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise RuntimeError(f'Unsafe lock: {path}')
        try:
            operation = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
            fcntl.flock(stream, operation | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError(f'Another build or VM is using {path.name}') from None
        yield


class ImageBusy(RuntimeError):
    """An image has another owner, even if its launcher has exited."""


def verify_locked_path(path, descriptor):
    if not os.path.samestat(safe_regular(path, writable=True), os.fstat(descriptor)):
        raise RuntimeError(f'Image path changed while locked: {path}')


@contextmanager
def exclusive_image(path):
    """Hold a Linux open-file-description lock until the last filesystem change.

    QEMU uses byte-range locks, independent of the launcher's flock. Cover the
    entire file (including future growth) without assuming QEMU's byte offsets.
    Closing a separate SHA-256 reader must not release this lock.
    """
    original = safe_regular(path, writable=True)
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not os.path.samestat(original, os.fstat(fd)):
            raise RuntimeError(f'Image path changed before locking: {path}')
        # Native struct flock on our Linux x86_64 host. Fail closed if unsupported.
        request = struct.pack('@hhqqi4x', fcntl.F_WRLCK, os.SEEK_SET, 0, 0, 0)
        try:
            fcntl.fcntl(fd, fcntl.F_OFD_SETLK, request)
        except OSError as error:
            if error.errno in (errno.EACCES, errno.EAGAIN):
                raise ImageBusy(f'Image busy: {path.name}. Shut down its VM before retrying.') from None
            raise
        verify_locked_path(path, fd)
        yield fd
    finally:
        os.close(fd)


def verify_images(root=ROOT):
    return verify_image_directory(root / 'out/arch/images')


def verify_image_directory(path):
    images = safe_directory(path)
    text = read_regular(images / 'SHA256SUMS').decode('ascii')
    if not text.endswith('\n'):
        raise RuntimeError('Image manifest must end with a newline')
    hashes = {}
    for line in text[:-1].split('\n'):
        match = re.fullmatch(r'([0-9a-f]{64})  ([a-z][a-z0-9.-]*)', line)
        if match is None or match[2] not in IMAGE_NAMES:
            raise RuntimeError('Image manifest has a malformed or unsafe entry')
        if match[2] in hashes:
            raise RuntimeError(f'Image manifest repeats {match[2]}')
        hashes[match[2]] = match[1]
    if set(hashes) != set(IMAGE_NAMES):
        missing = ', '.join(sorted(set(IMAGE_NAMES) - set(hashes)))
        raise RuntimeError(f'Image manifest is incomplete: {missing}')
    for name in IMAGE_NAMES:
        if sha256_file(images / name) != hashes[name]:
            raise RuntimeError(f'Image checksum verification failed: {name}')
    mode = read_regular(images / 'boot-mode.txt')
    if mode not in (b'grub\n', b'direct\n'):
        raise RuntimeError('Unsupported Arch image boot mode')
    return images, hashes, mode.decode().strip()


def ensure_images(root, no_build):
    safe_directory(root / 'out/arch', create=True)
    images = root / 'out/arch/images'
    if os.path.lexists(images):
        safe_directory(images)
        return
    if no_build:
        raise RuntimeError('Arch images are missing; run bash os arch build first')
    subprocess.run(['bash', str(root / 'scripts/arch-build.sh')], check=True)


def snapshot_file(source, destination, digest):
    """Hardlinks remain attached to the old inode after an atomic image rebuild."""
    if os.path.lexists(destination):
        safe_regular(destination)
        source_info, destination_info = source.stat(), destination.stat()
        same_inode = ((source_info.st_dev, source_info.st_ino) ==
                      (destination_info.st_dev, destination_info.st_ino))
        if not same_inode and sha256_file(destination) != digest:
            raise RuntimeError(f'Immutable VM base checksum failed: {destination.name}')
    else:
        os.link(source, destination, follow_symlinks=False)
    destination.chmod(0o444)


def qcow_info(path):
    safe_regular(path, writable=True)
    result = subprocess.run(['qemu-img', 'info', '-f', 'qcow2', '--output=json', str(path)],
                            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return json.loads(result.stdout)


def validate_qcow(path, base):
    info = qcow_info(path)
    allowed = {str(base)}
    if path.parent == base.parent:
        allowed.add(base.name)  # Atomic profile imports keep the verified base next to the overlay.
    if (info.get('format') != 'qcow2' or
            info.get('backing-filename') not in allowed or
            info.get('full-backing-filename') != str(base) or
            info.get('backing-filename-format') != 'raw'):
        raise RuntimeError('Persistent VM disk has an unexpected backing file; preserving it')
    data = info.get('format-specific', {}).get('data', {})
    if info.get('data-file') or data.get('data-file') or data.get('corrupt'):
        raise RuntimeError('Persistent VM disk has unsafe external data or corrupt metadata')


def sync_directory(path):
    descriptor = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def publish_new(source, destination):
    """Linux renameat2 with RENAME_NOREPLACE, including for whole directories."""
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    at_fdcwd, noreplace = -100, 1
    if rename(at_fdcwd, os.fsencode(source), at_fdcwd, os.fsencode(destination), noreplace):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(destination))
    sync_directory(destination.parent)


@contextmanager
def new_directory(path):
    """Reserve a new name only after the private tree is complete."""
    if os.path.lexists(path):
        raise RuntimeError(f'Destination already exists. Choose a new name: {path}')
    safe_directory(path.parent, create=True)
    with tempfile.TemporaryDirectory(prefix='.neko-transfer-', dir=path.parent) as name:
        work = Path(name)
        yield work
        sync_directory(work)
        publish_new(work, path)


def write_new_json(path, value):
    descriptor, name = tempfile.mkstemp(prefix='.metadata-new-', dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, 'w') as stream:
            json.dump(value, stream, sort_keys=True, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        publish_new(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def create_qcow(path, base, *, relative=False):
    if os.path.lexists(path):
        raise RuntimeError(f'Refusing to replace an existing VM disk: {path}')
    if relative and path.parent != base.parent:
        raise RuntimeError('Relative backing must be in the same profile')
    descriptor, temporary_name = tempfile.mkstemp(prefix='.system-new-', dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, 'rb') as stream:
            subprocess.run(['qemu-img', 'create', '-f', 'qcow2', '-F', 'raw',
                            '-b', base.name if relative else str(base), str(temporary)], check=True,
                           stdout=subprocess.DEVNULL)
            os.fsync(stream.fileno())
        publish_new(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def valid_digest(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None


def persistent_record(record):
    expected_keys = {'version', 'base', 'mode'}
    if isinstance(record, dict) and record.get('mode') == 'direct':
        expected_keys |= {'kernel', 'initramfs'}
    if (not isinstance(record, dict) or set(record) != expected_keys or
            type(record['version']) is not int or record['version'] != 1 or
            record['mode'] not in ('grub', 'direct') or
            any(not valid_digest(record[key]) for key in expected_keys - {'version', 'mode'})):
        raise RuntimeError('Invalid persistent VM metadata; preserving the disk')
    return record


def saved_images(directory, record):
    record = persistent_record(record)
    assets = {}
    for key in ('base', 'kernel', 'initramfs'):
        if key in record:
            path = directory / f'{key}-{record[key]}.img'
            if sha256_file(path) != record[key]:
                raise RuntimeError(f'Immutable VM {key} checksum failed; preserving the disk')
            assets[key] = path
    return assets


def begin_creation(directory, verified, *, relative=False):
    images, hashes, mode = verified
    record = {'version': 1, 'base': hashes['system-template.img'], 'mode': mode}
    if mode == 'direct':
        record.update(kernel=hashes['vmlinuz-linux'], initramfs=hashes['initramfs-linux.img'])
    persistent_record(record)
    for name, key in (('system-template.img', 'base'), ('vmlinuz-linux', 'kernel'),
                      ('initramfs-linux.img', 'initramfs')):
        if key in record:
            snapshot_file(images / name, directory / f'{key}-{record[key]}.img', record[key])
    staged = directory / ('.system-new-' + uuid.uuid4().hex)
    journal = directory / 'system.creating.json'
    create_qcow(staged, directory / f'base-{record["base"]}.img', relative=relative)
    try:
        # A durable intent precedes both public names. Never infer ownership
        # from a familiar filename or backing file alone.
        write_new_json(journal, {'record': record, 'staged': staged.name,
                                 'sha256': sha256_file(staged)})
    except BaseException:
        if not os.path.lexists(journal):
            staged.unlink(missing_ok=True)
        raise


def finish_creation(directory):
    journal = directory / 'system.creating.json'
    disk = directory / 'system.qcow2'
    metadata = directory / 'system.json'
    safe_regular(journal, writable=True)
    intent = read_json(journal)
    if (not isinstance(intent, dict) or set(intent) != {'record', 'staged', 'sha256'}
            or not isinstance(intent['staged'], str)
            or not re.fullmatch(r'\.system-new-[0-9a-f]{32}', intent['staged'])
            or not valid_digest(intent['sha256'])):
        raise RuntimeError('Invalid creation journal; preserving all files')
    record = persistent_record(intent['record'])
    assets = saved_images(directory, record)
    staged = directory / intent['staged']
    if os.path.lexists(staged) and (os.path.lexists(disk) or os.path.lexists(metadata)):
        raise RuntimeError('Ambiguous VM creation with a conflicting destination; preserving all files')
    source = staged if os.path.lexists(staged) else disk
    validate_qcow(source, assets['base'])
    with exclusive_image(source) as fd:
        if sha256_file(source) != intent['sha256']:
            raise RuntimeError('Uncommitted VM disk changed; preserving it for manual recovery')
        if source == staged:
            publish_new(staged, disk)
        verify_locked_path(disk, fd)
        if os.path.lexists(metadata):
            safe_regular(metadata, writable=True)
            if persistent_record(read_json(metadata)) != record:
                raise RuntimeError('VM metadata conflicts with the creation journal')
        else:
            write_new_json(metadata, record)
        journal.unlink()
        sync_directory(directory)
    return disk, record['mode'], assets.get('kernel'), assets.get('initramfs')


def profile_path(root, profile=None):
    if profile is None:
        return root / 'out/arch/disks'
    if not isinstance(profile, str) or not re.fullmatch('[a-z0-9][a-z0-9_-]{0,47}', profile):
        raise RuntimeError('Choose a profile name with 1-48 lowercase letters, digits, _ or -')
    return root / 'out/arch/profiles' / profile


def create_profile(root, name, no_build=False):
    """Use a new private overlay, never import an existing VM's files or HOME."""
    if name is None:
        raise RuntimeError('Choose a new profile name')
    destination = profile_path(root, name)
    with new_directory(destination) as work:
        ensure_images(root, no_build)
        with file_lock(root / 'build/arch/.build.lock', shared=True):
            begin_creation(work, verify_images(root), relative=True)
            finish_creation(work)


def prepare_persistent(root, verified=None, *, profile=None):
    directory = safe_directory(profile_path(root, profile), create=profile is None)
    disk = directory / 'system.qcow2'
    metadata = directory / 'system.json'
    if os.path.lexists(directory / 'system.creating.json'):
        return finish_creation(directory)
    if os.path.lexists(disk) or os.path.lexists(metadata):
        if not (os.path.lexists(disk) and os.path.lexists(metadata)):
            raise RuntimeError('Unrecognized or incomplete VM without a creation journal; preserving all files')
        safe_regular(metadata, writable=True)
        record = persistent_record(read_json(metadata))
        assets = saved_images(directory, record)
        validate_qcow(disk, assets['base'])
        return disk, record['mode'], assets.get('kernel'), assets.get('initramfs')
    if verified is None:
        raise RuntimeError('No saved VM. A verified template is required for the first run.')
    begin_creation(directory, verified)
    return finish_creation(directory)


def acceleration():
    if os.access('/dev/kvm', os.R_OK | os.W_OK):
        return ['-accel', 'kvm', '-cpu', 'host']
    return ['-accel', 'tcg', '-cpu', 'max']


def uefi_firmware(directory):
    """Use a read-only host CODE image and a private disposable VARS copy."""
    for suffix in ('_4M', ''):
        code = Path(f'/usr/share/OVMF/OVMF_CODE{suffix}.fd')
        variables = Path(f'/usr/share/OVMF/OVMF_VARS{suffix}.fd')
        if code.is_file() and variables.is_file():
            safe_regular(code)
            safe_regular(variables)
            private = directory / 'OVMF_VARS.fd'
            if os.path.lexists(private):
                raise RuntimeError('Refusing to replace private UEFI variables')
            shutil.copyfile(variables, private)
            private.chmod(0o600)
            return code, private
    raise RuntimeError('UEFI requires host OVMF_CODE[_4M].fd and OVMF_VARS[_4M].fd')


def unix_socket(path):
    """Keep nested disposable VM sockets below the Linux sun_path limit."""
    path = Path(path)
    if path.is_absolute() and len(os.fsencode(path)) >= 108 and path.is_relative_to(Path.cwd()):
        # QEMU and the Python client inherit the same working directory.
        path = path.relative_to(Path.cwd())
    if len(os.fsencode(path)) >= 108:
        raise RuntimeError('The VM socket path is too long. Run from the Linux project root.')
    return str(path)


def audio_device(driver, index=0):
    """Output-only Intel HDA. Physical input must never be attached implicitly."""
    if index not in (0, 1):
        raise ValueError('Expected at most two playback devices')
    controller = ('ich9-intel-hda', 'intel-hda')[index]
    card = f'neko-hda{index}'
    output = f'neko-audio{index}'
    return ['-audiodev', f'{driver},id={output}',
            '-device', f'{controller},id={card},addr={0x1b-index:x}',
            '-device', f'hda-output,audiodev={output},bus={card}.0']


def desktop_audio(headless):
    """WSLg exports a Unix Pulse socket. Never forward a microphone or choose a remote server."""
    if headless:
        return []
    runtime = os.environ.get('XDG_RUNTIME_DIR')
    pulse = os.environ.get('PULSE_SERVER', '')
    candidates = []
    if pulse.startswith('unix:/'):
        candidates.append(('pa', Path(pulse[5:])))
    elif not pulse:
        if runtime and Path(runtime).is_absolute():
            candidates.append(('pa', Path(runtime) / 'pulse/native'))
            if not any(os.environ.get(key) for key in ('PIPEWIRE_REMOTE', 'PIPEWIRE_RUNTIME_DIR', 'PIPEWIRE_CORE')):
                candidates.append(('pipewire', Path(runtime) / 'pipewire-0'))
        candidates.append(('pa', Path('/mnt/wslg/PulseServer')))
    for driver, path in candidates:
        # A stale WSLg socket makes QEMU exit before boot. Check the actual
        # backend on a paused empty machine, with no disk or sound card.
        if any(c.isspace() for c in str(path)):
            continue  # Pulse accepts whitespace-separated lists of servers.
        try:
            if not path.is_socket():
                continue
            backend = 'pa,server=unix:' + str(path).replace(',', ',,') if driver == 'pa' else 'pipewire'
            device = audio_device(backend)
            probe = subprocess.run(['qemu-system-x86_64', '-machine', 'none', '-nodefaults', '-display', 'none',
                                    '-S', '-monitor', 'stdio', *device[:2]], input=b'quit\n', timeout=3,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if probe.returncode == 0:
                return device
        except (OSError, subprocess.SubprocessError):
            continue
    print('Локальный вывод звука недоступен. Продолжаем загрузку без воспроизведения.', file=sys.stderr)
    return audio_device('none')


def qemu_command(disk, mode, kernel=None, initramfs=None, headless=False, qmp_path=None,
                 firmware=None, no_reboot=False, offline=False, cpus=2):
    if type(cpus) is not int or cpus not in (2, 4):
        raise ValueError('Expected two or four virtual CPUs')
    command = ['qemu-system-x86_64', '-machine', 'q35', *acceleration(),
               '-m', '2048M', '-smp', str(cpus), '-nodefaults',
               '-display', 'none' if headless else 'gtk',
               '-monitor', 'none', '-serial', 'stdio',
               '-device', 'virtio-vga', '-device', 'qemu-xhci',
               '-device', 'usb-kbd', '-device', 'usb-tablet',
               '-nic', 'none' if offline else 'user,model=virtio-net-pci,id=neko-net',
               '-drive', f'file={str(disk).replace(",", ",,")},format=qcow2,if=virtio']
    command += desktop_audio(headless)
    if no_reboot:
        command.append('-no-reboot')
    if qmp_path is not None:
        command += ['-qmp', f'unix:{unix_socket(qmp_path)},server=on,wait=off']
    if firmware is not None:
        if mode != 'grub':
            raise RuntimeError('UEFI requires the GRUB image; direct boot is a recovery fallback')
        code, variables = firmware
        command += ['-drive', f'if=pflash,format=raw,unit=0,readonly=on,file={code}',
                    '-drive', f'if=pflash,format=raw,unit=1,file={variables}']
    if mode == 'direct':
        if kernel is None or initramfs is None:
            raise RuntimeError('Direct boot requires its saved kernel and initramfs')
        command += ['-kernel', str(kernel), '-initrd', str(initramfs), '-append',
                    'root=/dev/vda rw console=tty0 console=ttyS0,115200 '
                    'systemd.show_status=false panic=-1']
    elif mode != 'grub':
        raise RuntimeError('Unsupported VM boot mode')
    return command


class QMP:
    def __init__(self, path):
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.settimeout(10)
        try:
            self.socket.connect(unix_socket(path))
            self.stream = self.socket.makefile('rwb')
            greeting = json.loads(self.stream.readline())
            if 'QMP' not in greeting:
                raise RuntimeError('Missing QMP greeting')
            self.request_id = 0
            self.execute('qmp_capabilities')
        except Exception:
            self.close()
            raise

    def execute(self, name, arguments=None):
        self.request_id += 1
        request = {'execute': name, 'id': self.request_id}
        if arguments is not None:
            request['arguments'] = arguments
        self.stream.write(json.dumps(request).encode() + b'\n')
        self.stream.flush()
        while True:
            line = self.stream.readline()
            if not line:
                raise RuntimeError('QMP connection closed')
            reply = json.loads(line)
            if reply.get('id') != self.request_id:
                continue
            if 'error' in reply:
                raise RuntimeError(f'QMP failed: {reply["error"]}')
            if 'return' in reply:
                return reply['return']

    def close(self):
        if hasattr(self, 'stream'):
            self.stream.close()
        self.socket.close()

    def key(self, combination):
        self.execute('human-monitor-command', {'command-line': f'sendkey {combination}'})
        time.sleep(0.15)

    def type_ascii(self, text):
        for character in text:
            if not re.fullmatch('[a-z0-9 -]', character):
                raise ValueError('QA input is restricted to unambiguous US ASCII keys')
            self.key({' ': 'spc', '-': 'minus'}.get(character, character))

    def move(self, x, y):
        self.execute('input-send-event', {'events': [
            {'type': 'abs', 'data': {'axis': 'x', 'value': x}},
            {'type': 'abs', 'data': {'axis': 'y', 'value': y}},
        ]})
        time.sleep(0.3)

    def screenshot(self, path):
        safe_directory(path.parent, create=True)
        if os.path.lexists(path):
            safe_regular(path, writable=True)
        self.execute('screendump', {'filename': str(path), 'format': 'png'})
        image = read_regular(path)
        if image[:8] != b'\x89PNG\r\n\x1a\n' or len(image) < 24:
            raise RuntimeError('QEMU did not produce a PNG screenshot')
        return struct.unpack('>II', image[16:24])


def marker_command(marker):
    midpoint = marker.rfind('_') + 1
    return f"printf '\\n%s%s\\n' '{marker[:midpoint]}' '{marker[midpoint:]}'"


def terminal_text(text):
    # systemd emits OSC 3008 context annotations around console output. Keep
    # the raw diagnostic log, but recognise markers as visible terminal text.
    escapes = r'\x1b(?:\[[0-?]*[ -/]*[@-~]|[\]PX^_][\s\S]*?(?:\x07|\x1b\\)|[@-_])'
    return re.sub(escapes, '', text).replace('\r', '')


def open_guarded_log(path):
    safe_directory(path.parent, create=True)
    if os.path.lexists(path):
        safe_regular(path, writable=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RuntimeError(f'Log must be a regular file without hardlinks: {path}')
        os.ftruncate(descriptor, 0)
        return os.fdopen(descriptor, 'wb')
    except Exception:
        os.close(descriptor)
        raise


def run_vm(command, headless, root=ROOT):
    if headless:
        print('NekoOS: вход в консоли — neko, пароль — neko.', flush=True)
        subprocess.run(command, check=True)
        return
    log = root / 'build/logs/arch-run.log'
    with open_guarded_log(log) as output:
        print('Открываю рабочий стол NekoOS. Пользователь и пароль: neko.\n'
              'Журнал запуска: build/logs/arch-run.log', flush=True)
        try:
            subprocess.run(command, stdin=subprocess.DEVNULL, stdout=output,
                           stderr=subprocess.STDOUT, check=True)
        except subprocess.CalledProcessError:
            raise RuntimeError(f'QEMU exited with an error; see {log}') from None


GUEST_HELPERS = r'''
desktop_environment() {
    export DISPLAY=:0 XAUTHORITY="$HOME/.Xauthority"
    session_pid=$(pgrep -u 1000 -x xfce4-session | head -n 1) || return 1
    test -n "$session_pid" && test -r "/proc/$session_pid/environ" || return 1
    while IFS= read -r -d '' entry; do
        case "$entry" in
            DISPLAY=*|XAUTHORITY=*|DBUS_SESSION_BUS_ADDRESS=*|XDG_RUNTIME_DIR=*) export "$entry" ;;
        esac
    done < "/proc/$session_pid/environ"
}
mapped_shell_window() {
    local class="$1" type="$2" minimum_width="$3" minimum_height="$4" window windows geometry
    local WIDTH HEIGHT X Y
    windows=$(xdotool search --onlyvisible --class "$class" 2>/dev/null) || return 1
    for window in $windows; do
        xprop -id "$window" _NET_WM_WINDOW_TYPE | grep -q "_NET_WM_WINDOW_TYPE_$type" || continue
        geometry=$(xdotool getwindowgeometry --shell "$window") || continue
        WIDTH=0 HEIGHT=0 X=-1 Y=-1
        eval "$geometry" || continue
        if [[ "$WIDTH:$HEIGHT:$X:$Y" =~ ^[0-9]+:[0-9]+:-?[0-9]+:-?[0-9]+$ ]] &&
           (( WIDTH >= minimum_width && HEIGHT >= minimum_height &&
              X >= 0 && Y >= 0 && X + WIDTH <= screen_width + 4 && Y + HEIGHT <= screen_height + 4 )); then
            return 0
        fi
    done
    return 1
}
arch_guest_diagnostics() {
    # Keep the caller's cleanup trap pointed at its own temporary file.
    local file window
    printf '\nARCH_GUEST_DIAGNOSTICS\n'
    id
    stat -c '%U:%G %a %n' /etc/sudoers.d /etc/sudoers.d/10-nekoos-wheel
    stat -c '%U:%G %a %n' "$HOME/.config" "$HOME/.config/xfce4" "$HOME/.config/xfce4/xfconf"
    ps -u 1000 -o pid,comm,stat,args
    systemctl status lightdm.service NetworkManager.service --no-pager
    desktop_environment
    wmctrl -m
    wmctrl -lx
    xrandr --current
    xprop -root _NET_CLIENT_LIST _NET_WORKAREA _NET_CURRENT_DESKTOP
    for window in $(xdotool search --onlyvisible --class 'xfce4-panel|xfdesktop' 2>/dev/null); do
        xprop -id "$window" _NET_WM_WINDOW_TYPE _NET_WM_STATE
        xdotool getwindowgeometry --shell "$window"
    done
    xfconf-query -c xfce4-panel -lv
    xfconf-query -c xfce4-desktop -lv
    for file in "$HOME/.xsession-errors" /var/log/lightdm/lightdm.log /var/log/Xorg.0.log; do
        if test -r "$file"; then printf '\n%s\n' "$file"; tail -n 80 "$file"; fi
    done
    journalctl --user -b --no-pager -n 60
    sudo -n /usr/bin/journalctl -b -u lightdm.service -u NetworkManager.service --no-pager -n 60
}
'''


# Invoked explicitly by disposable storage tests. Return numbers only, with
# no account, volume, mount, directory or device names in the report.
STORAGE_PROBE = r'''
import os, pathlib, re
def space(path):
    fs = os.statvfs(path)
    return (fs.f_frsize * fs.f_blocks, fs.f_frsize * fs.f_bavail)
root = space('/')
home = space('/home/neko')
same = int(os.stat('/').st_dev == os.stat('/home/neko').st_dev)
devices = reads = writes = 0
for disk in pathlib.Path('/sys/block').iterdir():
    if re.fullmatch(r'(?:[hsv]d[a-z]+|nvme[0-9]+n[0-9]+|mmcblk[0-9]+)', disk.name):
        counters = (disk / 'stat').read_text().split()
        devices += 1
        reads += 512 * int(counters[2])
        writes += 512 * int(counters[6])
uptime = round(float(pathlib.Path('/proc/uptime').read_text().split()[0]) * 1000)
print('NEKO_SPACE_@ID@', uptime, *root, *home, same, devices, reads, writes)
'''


def guest_storage(guest, stage):
    """Sample capacity at a named checkpoint, only with the serial shell idle."""
    token = uuid.uuid4().hex
    start = time.monotonic()
    guest.check('python3 -IB -c ' + shlex.quote(STORAGE_PROBE.replace('@ID@', token)),
                'NEKO_SPACE_READY_' + token)
    rows = [line.split()[1:] for line in guest.content().splitlines() if line.startswith('NEKO_SPACE_' + token + ' ')]
    if len(rows) != 1 or len(rows[0]) != 9 or not all(re.fullmatch(r'[0-9]{1,20}', s) for s in rows[0]):
        raise RuntimeError('Invalid guest space measurement')
    uptime, total, free, home_total, home_free, same, count, reads, writes = map(int, rows[0])
    if (not total or not home_total or free > total or home_free > home_total or same not in (0, 1)
            or (same and total != home_total) or (not count and (reads or writes)) or (reads | writes) % 512):
        raise RuntimeError('Inconsistent guest space counters')
    return dict(stage=stage, observed_unix_ms=time.time_ns() // 1_000_000,
                collection_ms=round((time.monotonic() - start) * 1000), uptime_ms=uptime,
                root_bytes=total, root_free_bytes=free, home_bytes=home_total, home_free_bytes=home_free,
                shared_volume=bool(same), block_devices=count, read_bytes=reads if count else None,
                written_bytes=writes if count else None)


class Guest:
    def __init__(self, command, log, timeout=480):
        self.command = command
        self.log = log
        self.timeout = timeout
        self.qmp = None
        self.process = None
        self.output = None

    def __enter__(self):
        self.output = open_guarded_log(self.log)
        try:
            self.process = subprocess.Popen(self.command, stdin=subprocess.PIPE,
                                            stdout=self.output, stderr=subprocess.STDOUT)
        except Exception:
            self.output.close()
            raise
        self.deadline = time.monotonic() + self.timeout
        return self

    def content(self):
        return terminal_text(self.log.read_text(errors='replace'))

    def wait(self, marker, *, observe=None):
        while time.monotonic() < self.deadline:
            content = self.content()
            if observe is not None:
                observe(content)
            lines = content.splitlines()
            if 'ARCH_GUEST_FAILED' in lines or 'Kernel panic' in content:
                raise RuntimeError(f'Arch guest assertion failed while waiting for {marker}; see {self.log}')
            if marker in lines:
                return
            if self.process.poll() is not None:
                raise RuntimeError(f'Arch guest exited before {marker}; see {self.log}')
            time.sleep(0.1)
        raise RuntimeError(f'Timed out waiting for {marker}; see {self.log}')

    def send(self, command):
        self.process.stdin.write(command.encode('utf-8') + b'\n')
        self.process.stdin.flush()

    def wait_for_shell(self):
        # A profile banner comes before the interactive shell. Wait for stty
        # and a fresh acknowledgement before streaming long multiline scripts.
        self.wait('NEKO_ARCH_READY')
        marker = 'NEKO_SERIAL_READY_' + uuid.uuid4().hex
        self.send('set +o history; export PS1="neko$ "; stty -echo && cd /home/neko && '
                  + marker_command(marker) + ' || ' + marker_command('ARCH_GUEST_FAILED'))
        self.wait(marker)

    def check(self, command, marker):
        script = ('set -euo pipefail\n' + GUEST_HELPERS +
                  "\ntrap 'status=$?; trap - ERR; set +e; arch_guest_diagnostics; exit \"$status\"' ERR\n" +
                  command + '\n' + marker_command(marker))
        self.send(f'bash -c {shlex.quote(script)} || ' + marker_command('ARCH_GUEST_FAILED'))
        self.wait(marker)

    def poweroff(self, timeout=40):
        self.send("printf 'neko\\n' | sudo -S -p '' /usr/bin/systemctl poweroff")
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(f'Arch test deadline expired; see {self.log}')
        try:
            self.process.wait(timeout=min(timeout, remaining))
        except subprocess.TimeoutExpired:
            raise RuntimeError(f'Arch guest did not power off; see {self.log}') from None
        if self.process.returncode != 0 or 'Power down' not in self.content():
            raise RuntimeError(f'Arch guest did not shut down cleanly; see {self.log}')

    def __exit__(self, kind, error, traceback):
        if self.process is not None and self.process.poll() is None:
            if self.qmp is not None:
                try:
                    self.qmp.execute('system_powerdown')
                    self.process.wait(timeout=10)
                except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
                    pass
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
        if self.qmp is not None:
            self.qmp.close()
        if self.process is not None:
            self.process.stdin.close()
        if self.output is not None:
            self.output.close()


SYSTEM_CHECK = r'''
test "$(id -un)" = neko
test "$(id -u)" = 1000
test "$(cat /proc/1/comm)" = systemd
(source /etc/os-release; test "$ID" = nekoos; test "$ID_LIKE" = arch)
sudo -k
sudo_uid=$(printf 'neko\n' | sudo -S -p '' /usr/bin/id -u)
test "$sudo_uid" = 0
for directory in "$HOME/.config" "$HOME/.config/xfce4" "$HOME/.config/xfce4/xfconf"; do
    test -O "$directory"; test -w "$directory"
done
case "$(getconf GNU_LIBC_VERSION)" in glibc\ *) ;; *) exit 1 ;; esac
pacman -Q base base-devel linux glibc systemd gcc firefox thunar
firefox --version
mkdir -p "$HOME/.cache"
c_work=$(mktemp -d "$HOME/.cache/neko-c-check.XXXXXXXX")
printf '#include <stdio.h>\nint main(void) { puts("NEKO_ARCH_C_READY"); return sizeof(void*) == 8 ? 0 : 1; }\n' > "$c_work/main.c"
gcc -Wall -Wextra -Werror "$c_work/main.c" -o "$c_work/check"
c_output=$("$c_work/check")
test "$c_output" = NEKO_ARCH_C_READY
rm -r "$c_work"
'''


STRICT_CONNECT_TIMEOUT = 15


def network_probe(marker, *, strict=False, blocked=False):
    """Report each layer. Only the QA fixture redirects this one HTTPS request."""
    endpoint = '--noproxy "*" --resolve archlinux.org:443:127.0.0.1' if blocked else ''
    return r'''
manager=inactive route=missing https=skipped http=000 rc=0
for (( attempt=1; ; attempt++ )); do
    if systemctl is-active --quiet NetworkManager.service; then manager=active; else manager=inactive; fi
    if ip -4 route show default | grep '^default ' >/dev/null; then route=present; else route=missing; fi
    if [[ "$manager" == active && "$route" == present ]]; then break; fi
    if [[ "$(ls -1 /sys/class/net)" == lo || $attempt -ge @ATTEMPTS@ ]]; then break; fi
    sleep 1
done
if [[ "$route" == present ]]; then
    https=unavailable
    if http=$(curl -q --silent --fail --connect-timeout @CONNECT@ --max-time @TIMEOUT@ \
                   --proto '=https' @ENDPOINT@ --output /dev/null --write-out '%{response_code}' \
                   -- https://archlinux.org/); then
        if [[ "$http" == 2[0-9][0-9] ]]; then https=ready; fi
    else
        rc=$?
    fi
    [[ "$http" =~ ^[0-9]{3}$ ]] || http=000
fi
printf '\n@MARKER@ %s %s %s %s %s\n' "$manager" "$route" "$https" "$http" "$rc"
'''.replace('@ATTEMPTS@', '90' if strict else '5').replace('@TIMEOUT@', '30' if strict else '8').replace(
        '@CONNECT@', str(STRICT_CONNECT_TIMEOUT) if strict else '5').replace(
        '@ENDPOINT@', endpoint).replace('@MARKER@', marker)


def network_result(content, marker):
    pattern = (r'^' + re.escape(marker) +
               r' (active|inactive) (present|missing) (ready|unavailable|skipped) ([0-9]{3}) ([0-9]{1,3})$')
    matches = re.findall(pattern, content, re.M)
    if len(matches) != 1:
        raise RuntimeError('Не получен однозначный результат проверки сети.')
    manager, route, https, status, code = matches[0]
    if ((route == 'missing') != (https == 'skipped') or
            (https == 'ready') != (code == '0' and status.startswith('2')) or
            (https == 'skipped' and (code != '0' or status != '000'))):
        raise RuntimeError('Противоречивый результат проверки сети.')
    return {'network_manager': manager, 'ipv4_route': route, 'https': https,
            'http_status': int(status) or None, 'curl_exit': int(code) if https != 'skipped' else None}


class NetworkUnavailable(RuntimeError):
    def __init__(self, result, message):
        super().__init__(message)
        self.result = result


def require_network(result):
    if result['ipv4_route'] != 'present':
        raise NetworkUnavailable(result, 'Нет маршрута IPv4. Проверьте подключение виртуального адаптера.')
    if result['network_manager'] != 'active':
        raise NetworkUnavailable(result, 'Служба NetworkManager не запущена.')
    if result['https'] != 'ready':
        raise NetworkUnavailable(result, 'Маршрут есть, но проверка HTTPS archlinux.org не пройдена. '
                                 f"Код curl {result['curl_exit']}, HTTP {result['http_status'] or 'нет ответа'}.")


def check_network(guest, *, strict=False, blocked=False):
    nonce = uuid.uuid4().hex
    marker = 'NEKO_NET_' + nonce
    guest.check(network_probe(marker, strict=strict, blocked=blocked), 'NEKO_PROBED_' + nonce)
    result = network_result(guest.content(), marker)
    route = 'есть' if result['ipv4_route'] == 'present' else 'отсутствует'
    site = {'ready': 'доступен', 'skipped': 'пропущен без маршрута', 'unavailable': 'недоступен'}
    print(f"NetworkManager {result['network_manager']} · маршрут IPv4 {route} · "
          f"HTTPS archlinux.org {site[result['https']]}", flush=True)
    if strict:
        require_network(result)
    return result


def check_network_with_retries(guest):
    """Recover a brief DNS/connect/timeout failure without accepting a weaker probe."""
    earlier = []
    while True:
        try:
            result = check_network(guest, strict=True)
            return {**result, 'previous_failures': earlier}
        except NetworkUnavailable as exc:
            result = exc.result
            if (len(earlier) >= 2 or result['network_manager'] != 'active'
                    or result['ipv4_route'] != 'present' or result['https'] != 'unavailable'
                    or result['http_status'] is not None or result['curl_exit'] not in (6, 7, 28)):
                raise
            delay = 1 + len(earlier)
            if time.monotonic() + delay + STRICT_CONNECT_TIMEOUT >= guest.deadline:
                raise
            earlier.append(result)
            print(f"HTTPS · curl {result['curl_exit']}. Попытка {len(earlier) + 1} из 3 через {delay} с.",
                  flush=True)
            time.sleep(delay)


# The stock image QA also verifies the factory layout and home-folder autostart.
DESKTOP_CHECK = SYSTEM_CHECK + r'''
attempt=0
while :; do
    if systemctl is-failed --quiet lightdm.service ||
       [[ "$(systemctl is-enabled lightdm.service || true)" == masked* ]]; then
        echo NEKO_DISPLAY_MANAGER_FAILED
        exit 1
    fi
    if systemctl is-active --quiet lightdm.service &&
       pgrep -u 1000 -x xfce4-session >/dev/null &&
       pgrep -u 1000 -x xfce4-panel >/dev/null &&
       pgrep -u 1000 -x xfdesktop >/dev/null &&
       pgrep -u 1000 -x xfwm4 >/dev/null &&
       pgrep -u 1000 -x '[Tt]hunar' >/dev/null; then break; fi
    attempt=$((attempt + 1))
    test "$attempt" -lt 90
    sleep 1
done
desktop_environment
read -r screen_width screen_height < <(xdotool getdisplaygeometry)
attempt=0
until LC_ALL=C wmctrl -m 2>/dev/null | grep -q '^Name: Xfwm4' &&
      mapped_shell_window '[Xx]fce4-panel' DOCK "$((screen_width / 2))" 16 &&
      mapped_shell_window '[Xx]fdesktop' DESKTOP "$((screen_width * 9 / 10))" "$((screen_height * 9 / 10))"; do
    attempt=$((attempt + 1))
    test "$attempt" -lt 90
    if (( attempt % 10 == 0 )); then
        printf 'ARCH_WAITING_FOR_VISIBLE_SHELL=%s\n' "$attempt"
        # _NET_CLIENT_LIST is absent until Xfwm has acquired the display.
        wmctrl -lx || true
    fi
    sleep 1
done
attempt=0
until wmctrl -xa Thunar; do
    attempt=$((attempt + 1))
    test "$attempt" -lt 90
    sleep 1
done
wmctrl -m
wmctrl -lx
'''


def test_desktop(root, verified, headless, uefi=False, timeout=480, *, offline=False, require_https=False):
    images, hashes, mode = verified
    build = safe_directory(root / 'build/arch', create=True)
    previews = safe_directory(root / 'out/previews', create=True)
    logs = safe_directory(root / 'build/logs', create=True)
    digest = hashlib.sha256(NOTE.encode()).hexdigest()
    report = logs / 'arch-desktop-summary.json'
    summary = {'result': 'running', 'system_sha256': hashes['system-template.img'],
               'offline': offline, 'require_https': require_https, 'boots': []}

    def save_summary():
        with open_guarded_log(report) as stream:
            stream.write((json.dumps(summary, indent=2) + '\n').encode())

    save_summary()
    with tempfile.TemporaryDirectory(prefix='arch-test-', dir=build) as directory:
        work = Path(directory)
        disk = work / 'system.qcow2'
        create_qcow(disk, images / 'system-template.img')
        if uefi and mode != 'grub':
            raise RuntimeError('UEFI test requires the GRUB image')
        passes = (False, False, True) if uefi else (False, False)
        for pass_number, use_uefi in enumerate(passes, 1):
            qmp_path = work / 'qmp.sock'
            qmp_path.unlink(missing_ok=True)
            command = qemu_command(disk, mode, images / 'vmlinuz-linux',
                                   images / 'initramfs-linux.img', headless, qmp_path,
                                   uefi_firmware(work) if use_uefi else None, no_reboot=True, offline=offline)
            log = logs / f'arch-test-{pass_number}.log'
            with Guest(command, log, timeout=timeout) as guest:
                try:
                    while not qmp_path.exists():
                        if guest.process.poll() is not None or time.monotonic() >= guest.deadline:
                            raise RuntimeError(f'QEMU did not open its control socket; see {log}')
                        time.sleep(0.1)
                    guest.qmp = QMP(qmp_path)
                    guest.wait_for_shell()
                    if pass_number > 1:
                        # Assert the previous boot's data before any test writes.
                        guest.check(f'test -d {FOLDER}\ntest -O {FOLDER}\n'
                                    f'test -O {FOLDER}/README.txt\n'
                                    f'checksum=$(sha256sum {FOLDER}/README.txt)\n'
                                    f'test "${{checksum%% *}}" = {digest}',
                                    'NEKO_ARCH_PERSISTENCE_READY')
                    else:
                        guest.check(f'test ! -e {FOLDER}', 'NEKO_ARCH_FRESH_READY')
                    entry = {'boot': pass_number, 'uefi': use_uefi, 'desktop': 'checking', 'network': None}
                    summary['boots'].append(entry)
                    save_summary()
                    guest.check(DESKTOP_CHECK, 'NEKO_ARCH_DESKTOP_READY')
                    entry['desktop'] = 'ready'
                    print(f'Загрузка {pass_number} · Xfce и Thunar готовы', flush=True)
                    entry['network'] = check_network(guest)
                    save_summary()
                    if require_https:
                        require_network(entry['network'])
                    if offline and entry['network']['ipv4_route'] != 'missing':
                        raise RuntimeError('Unexpected route on an offline VM')
                    mice = guest.qmp.execute('query-mice')
                    if not any(mouse['current'] and mouse['absolute'] for mouse in mice):
                        raise RuntimeError('QEMU USB tablet is not an active absolute pointer')
                    width, height = guest.qmp.screenshot(previews / 'arch-desktop.png')
                    if pass_number == 1:
                        guest.qmp.move(30000, 25000)
                        expected_x = 30000 * (width - 1) // 32767
                        expected_y = 25000 * (height - 1) // 32767
                        guest.check('desktop_environment\n'
                                    'eval "$(xdotool getmouselocation --shell)"\n'
                                    f'dx=$((X - {expected_x})); dy=$((Y - {expected_y}))\n'
                                    'test "$dx" -ge -4; test "$dx" -le 4\n'
                                    'test "$dy" -ge -4; test "$dy" -le 4',
                                    'NEKO_ARCH_POINTER_READY')
                        guest.qmp.key('ctrl-shift-n')
                        time.sleep(0.7)
                        guest.qmp.key('ctrl-a')
                        guest.qmp.type_ascii('neko-gui-check')
                        guest.qmp.key('ret')
                        guest.check(f'attempt=0\nwhile ! test -d {FOLDER}; do\n'
                                    'attempt=$((attempt + 1)); test "$attempt" -lt 20; sleep 1\ndone\n'
                                    f'test -O {FOLDER}\n'
                                    f'printf %s {shlex.quote(NOTE)} > {FOLDER}/README.txt\n'
                                    f'checksum=$(sha256sum {FOLDER}/README.txt)\n'
                                    f'test "${{checksum%% *}}" = {digest}',
                                    'NEKO_ARCH_GUI_FOLDER_READY')
                    guest.qmp.screenshot(previews / 'arch-desktop.png')
                    guest.qmp.screenshot(previews / f'arch-desktop-boot-{pass_number}.png')
                    if pass_number == 1:
                        guest.check('desktop_environment\n'
                                    'pacman -Q mousepad\n'
                                    f'nohup mousepad {FOLDER}/README.txt '
                                    '> "$HOME/.cache/neko-editor-check.log" 2>&1 < /dev/null &\n'
                                    'attempt=0\n'
                                    'until xdotool search --onlyvisible --class mousepad | '
                                    'xargs -r -n1 xdotool getwindowname | grep -Fq README.txt; do\n'
                                    'attempt=$((attempt + 1)); test "$attempt" -lt 60; sleep 1\ndone\n'
                                    'wmctrl -xa Mousepad', 'NEKO_ARCH_EDITOR_READY')
                        guest.qmp.screenshot(previews / 'arch-editor.png')
                        guest.qmp.key('ctrl-q')
                        guest.check('desktop_environment\n'
                                    'nohup firefox --no-remote about:blank '
                                    '> "$HOME/.cache/neko-firefox-check.log" 2>&1 < /dev/null &\n'
                                    'attempt=0\n'
                                    'until wmctrl -lx | grep -qi firefox; do\n'
                                    'attempt=$((attempt + 1)); test "$attempt" -lt 60; sleep 1\ndone\n'
                                    'wmctrl -xa Firefox', 'NEKO_ARCH_BROWSER_READY')
                        time.sleep(1)
                        guest.qmp.screenshot(previews / 'arch-browser.png')
                        guest.qmp.key('ctrl-q')
                    guest.poweroff()
                except Exception:
                    summary['result'] = 'failed'
                    if summary['boots'] and summary['boots'][-1]['desktop'] == 'checking':
                        summary['boots'][-1]['desktop'] = 'failed'
                    save_summary()
                    if guest.qmp is not None and guest.process.poll() is None:
                        try:
                            guest.qmp.screenshot(previews / 'arch-desktop-failed.png')
                        except (OSError, RuntimeError, ValueError):
                            pass
                    raise
    summary['result'] = 'passed'
    save_summary()
    print('ARCH_DESKTOP_TEST_PASSED: normal neko account, glibc/systemd/pacman, GCC, '
          'Xfce/Thunar/Mousepad/Firefox, USB pointer/keyboard and two-boot file persistence' +
          ('; additional UEFI boot passed' if uefi else ''))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('action', choices=('run', 'test'))
    parser.add_argument('--cpus', type=int, choices=(2, 4), help='Virtual CPUs for this run only (default: 2)')
    parser.add_argument('--no-build', action='store_true', help='require existing verified images')
    parser.add_argument('--headless', action='store_true', help='hide the QEMU window')
    parser.add_argument('--offline', action='store_true', help='run or test with no network adapter, using existing images')
    parser.add_argument('--require-https', action='store_true', help='also require a route and HTTPS in the desktop test')
    parser.add_argument('--network-cases', action='store_true', help='test isolated networking and login failures')
    parser.add_argument('--boot-menu', action='store_true', help='test GRUB navigation under BIOS and UEFI')
    profiles = parser.add_mutually_exclusive_group()
    profiles.add_argument('--profile', help='open a saved ordinary VM with this name')
    profiles.add_argument('--new-profile', help='create a separate ordinary VM from the template under a new name')
    parser.add_argument('--uefi', action='store_true',
                        help='run with private UEFI firmware, or add a third UEFI test boot')
    parser.add_argument('--timeout', type=int, default=480,
                        help='seconds per test boot including its checks (default: 480)')
    args = parser.parse_args(argv)
    if args.timeout < 1:
        parser.error('--timeout must be positive')
    if (args.profile is not None or args.new_profile is not None) and args.action != 'run':
        parser.error('--profile and --new-profile require run')
    if args.cpus is not None and args.action != 'run':
        parser.error('--cpus requires run')
    if args.require_https and (args.offline or args.action != 'test'):
        parser.error('--require-https requires a network-enabled test')
    if args.network_cases and (args.action != 'test' or args.offline or args.uefi or args.require_https):
        parser.error('--network-cases requires test and selects its own network and firmware modes')
    if args.boot_menu and (args.action != 'test' or args.network_cases or args.uefi or args.require_https):
        parser.error('--boot-menu requires test and selects its own network and firmware modes')
    if sys.platform != 'linux' or os.geteuid() == 0:
        parser.error('run as a regular Linux / WSL2 user')
    if str(ROOT).startswith('/mnt/'):
        parser.error('use the Linux workspace copy, not a Windows-mounted directory')
    for tool in ('qemu-img', 'qemu-system-x86_64'):
        if shutil.which(tool) is None:
            raise RuntimeError(f'Missing host tool: {tool}')
    if args.new_profile is not None:
        create_profile(ROOT, args.new_profile, args.no_build or args.offline)
        args.profile = args.new_profile
        print(f'Профиль {args.profile} создан. Повторный запуск — bash os arch run --profile {args.profile}', flush=True)
    directory = profile_path(ROOT, args.profile)
    if args.profile is not None:
        safe_directory(directory)
    lock_path = ROOT / 'build/arch/.test.lock' if args.action == 'test' else directory / '.run-lock'
    with file_lock(lock_path):
        if args.action == 'run':
            print('Подготавливаю запуск NekoOS…', flush=True)
        installed = args.action == 'run' and any(os.path.lexists(directory / name) for name in
                                                ('system.qcow2', 'system.json', 'system.creating.json'))
        if args.profile is not None and not installed:
            raise RuntimeError('No saved VM in the requested profile')
        if not installed:
            ensure_images(ROOT, args.no_build or args.offline)
        with file_lock(ROOT / 'build/arch/.build.lock', shared=True):
            verified = None if installed else verify_images(ROOT)
            if args.action == 'test':
                if args.boot_menu:
                    from arch_menu_test import test_menu
                    test_menu(ROOT, verified, args.timeout)
                elif args.network_cases:
                    from arch_network_test import test_network
                    test_network(ROOT, verified, args.timeout)
                else:
                    test_desktop(ROOT, verified, args.headless, args.uefi, args.timeout,
                                 offline=args.offline, require_https=args.require_https)
            else:
                disk, mode, kernel, initramfs = prepare_persistent(ROOT, verified, profile=args.profile)
                if mode == 'direct':
                    print('Arch VM uses the explicit direct-boot fallback; GRUB is unavailable.',
                          flush=True)
                if args.uefi:
                    with tempfile.TemporaryDirectory(prefix='arch-run-', dir=ROOT / 'build/arch') as directory:
                        firmware = uefi_firmware(Path(directory))
                        run_vm(qemu_command(disk, mode, kernel, initramfs,
                                            args.headless, firmware=firmware, offline=args.offline,
                                            cpus=args.cpus or 2), args.headless, ROOT)
                else:
                    run_vm(qemu_command(disk, mode, kernel, initramfs, args.headless,
                                        offline=args.offline, cpus=args.cpus or 2), args.headless, ROOT)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f'ARCH_VM_FAILED: {error}', file=sys.stderr)
        sys.exit(1)
