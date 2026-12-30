"""Build disposable EFI test media from verified NekoOS Live kits. No host mounts or loop devices."""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess as sp
import tempfile
import uuid

import arch_vm as vm
from arch_report import require

MIB = 1024**2
ESP = 320 * MIB
ROOT_OFFSET = MIB + ESP
FIRMWARE = Path('/usr/share/OVMF/OVMF_CODE_4M.secboot.fd')
TEMPLATE = Path('/usr/share/OVMF/OVMF_VARS_4M.fd')
STUB = 'usr/lib/systemd/boot/efi/linuxx64.efi.stub'
# Pin the exact upstream hook and insertion point. Refuse an unreviewed initramfs.
ARCHISO = '6e7263e703bf9bab16cbf054937f1595e70ed760e296ff8c4ef6967311b25623'
BEFORE_ROOT = b'    # We need this block at the top for early failure'
CMDLINE = ('archisobasedir=neko archisodevice=/dev/disk/by-partlabel/NekoRoot '
           'console=tty0 console=ttyS0,115200 systemd.show_status=false cow_spacesize=50% copytoram=n panic=10')
GUARD = r'''    # NekoOS disposable Secure Boot test. The expected digest is inside the signed UKI.
    local validated_root=/run/archiso/bootmnt/neko/x86_64/airootfs.sfs
    echo "NEKO_QA_MEASURING_ROOT" >/dev/console
    if ! printf '%s  %s\n' '@ROOT_DIGEST@' "$validated_root" | sha512sum -c -; then
        echo "NEKO_QA_REJECTED_ROOT" >/dev/console
        poweroff -f
        while :; do sleep 60; done
    fi
    echo "NEKO_QA_VERIFIED_ROOT @ROOT_DIGEST@" >/dev/console
'''


def sha(data):
    return hashlib.sha256(data).hexdigest()


def private(folder):
    folder = vm.safe_directory(folder)
    st = folder.stat()
    require(folder.resolve() == folder and st.st_uid == os.getuid() and not st.st_mode & 0o077
            and not str(folder).startswith(('/mnt/', '/dev/', '/proc/', '/sys/')), 'Need a private Linux workspace')
    return folder


def run(*args, cwd=None, data=None):
    """External tools get explicit arguments, never shell commands or a path from a report."""
    process = sp.run(args, cwd=cwd, input=data, stdin=sp.DEVNULL if data is None else None,
                     stdout=sp.PIPE, stderr=sp.PIPE, timeout=240)
    if process.returncode:
        # Keep payloads, private keys and machine-specific directories out of reports.
        message = process.stderr.decode(errors='replace').strip()[-320:]
        raise RuntimeError(f'{args[0]} failed ({process.returncode}): {message}')
    return process.stdout


def compressed_offset(stream):
    """Skip mkinitcpio's early uncompressed newc archive without unpacking it."""
    for _ in range(50000):
        raw = stream.read(110)
        require(re.fullmatch(b'070701[0-9A-Fa-f]{104}', raw), 'Expected early newc archive')
        size, length = int(raw[54:62], 16), int(raw[94:102], 16)
        require(0 < length < 4096 and size < 512 * MIB, 'Unexpected early cpio record')
        name = stream.read(length)
        require(len(name) == length and name.endswith(b'\0'), 'Truncated cpio entry')
        stream.seek(-stream.tell() % 4 + size + (-size % 4), 1)
        if name == b'TRAILER!!!\0':
            offset = stream.tell()
            # bsdtar can pad the archive to a full tape block.
            block = stream.read(65536)
            frame = block.lstrip(b'\0')
            require(not size and frame.startswith(b'\x28\xb5\x2f\xfd'), 'Missing zstd initramfs')
            return offset + len(block) - len(frame)
    raise ValueError('Too many files in early cpio archive')


def protected_hook(hook, digest):
    require(sha(hook) == ARCHISO and hook.count(BEFORE_ROOT) == 1, 'Review the upstream Archiso hook first')
    require(re.fullmatch('[0-9a-f]{128}', digest), 'Invalid SquashFS digest')
    return hook.replace(BEFORE_ROOT, GUARD.replace('@ROOT_DIGEST@', digest).encode() + BEFORE_ROOT)


def root_guard(folder, digest):
    # zstd inherits the file descriptor, so its offset must agree with tell().
    with (folder / 'initramfs').open('rb', buffering=0) as f:
        f.seek(compressed_offset(f))
        with sp.Popen(['zstd', '-dc'], stdin=f, stdout=sp.PIPE) as zstd:
            result = sp.run(['cpio', '--quiet', '-i', '--to-stdout', 'hooks/archiso'],
                            stdin=zstd.stdout, stdout=sp.PIPE, timeout=60, check=True)
            zstd.stdout.close()
            require(zstd.wait(timeout=20) == 0, 'Truncated initramfs')
    hooks = folder / 'hooks'
    hooks.mkdir()
    (hooks / 'archiso').write_bytes(protected_hook(result.stdout, digest))
    (hooks / 'archiso').chmod(0o755)
    # The second cpio contains only the reviewed hook, preserving its original SPDX notice.
    overlay = run('cpio', '--quiet', '-o', '-H', 'newc', '--owner=0:0', cwd=folder, data=b'hooks/archiso\n')
    (folder / 'guard.cpio').write_bytes(overlay)


def root_extent(image):
    rel = '/neko/x86_64/airootfs.sfs'
    data = run('xorriso', '-indev', image, '-find', rel, '-exec', 'report_lba', '--').decode()
    rows = re.findall(r"^File data lba:\s+0\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*'([^']+)'$", data, re.M)
    require(len(rows) == 1 and rows[0][3] == rel, 'Expected one contiguous SquashFS')
    start, count, size = map(int, rows[0][:3])
    require(start > 0 and size > 0 and (size + 2047) // 2048 == count
            and (start + count) * 2048 <= image.stat().st_size, 'Unexpected SquashFS range')
    return start * 2048, size


def unsigned(work, bundle):
    """Only take the stub, kernel, initrd and root from the same trusted ISO."""
    folder = private(work)
    image = bundle.file
    start, size = root_extent(image)
    files = {'linux': '/neko/boot/x86_64/vmlinuz-linux', 'initramfs': '/neko/boot/x86_64/initramfs-linux.img',
             'root.sha': '/neko/x86_64/airootfs.sha512'}
    run('xorriso', '-osirrox', 'on', '-indev', image,
        *(a for name, path in files.items() for a in ('-extract', path, folder / name)))
    for f in files:
        require(vm.safe_regular(folder / f).st_size <= 512 * MIB, 'Unexpected Live file size')
    checksum, name = (folder / 'root.sha').read_text('ascii').split()
    require(name == 'airootfs.sfs', 'Unexpected Live root')
    with image.open('rb') as stream:
        stream.seek(start)
        h = hashlib.sha512()
        while size:
            block = stream.read(min(size, 4 * MIB))
            require(block, 'Truncated SquashFS')
            h.update(block)
            size -= len(block)
    require(h.hexdigest() == checksum, 'Bad Live root digest')
    stub = run('unsquashfs', '-offset', str(start), '-cat', image, STUB)
    require(stub.startswith(b'MZ') and len(stub) < 2 * MIB, 'Missing x64 systemd stub')
    (folder / 'stub').write_bytes(stub)
    root_guard(folder, checksum)
    packages = (image.parent / 'packages.lock').read_text().splitlines()
    kernel, = [line.split()[1] for line in packages if line.startswith('linux ')]
    require(re.fullmatch(r'\d+\.\d+(?:\.\d+)?\.arch\d+-\d+', kernel), 'Unknown kernel package release')
    version = kernel.replace('.arch', '-arch')
    (folder / 'os.release').write_text('ID=nekoos\nPRETTY_NAME="NekoOS Disposable Live"\n')
    run('ukify', 'build', '--config=/dev/null', '--stub=stub', '--linux=linux', '--uname=' + version,
        '--os-release=@os.release', '--initrd=initramfs', '--initrd=guard.cpio', '--cmdline=' + CMDLINE,
        '--no-sign-kernel', '--output=unsigned.efi', cwd=folder)
    parts = {p: vm.sha256_file(folder / p) for p in ('linux', 'initramfs', 'stub', 'guard.cpio', 'unsigned.efi')}
    return dict(**bundle.metadata(), root_sha512=checksum, kernel=version, parts=parts)


@dataclass(frozen=True)
class Update:
    variable: str
    auth: bytes
    entry: bytes

    def metadata(self):
        return dict(auth=sha(self.auth), entry=sha(self.entry))


def sign(work, template=TEMPLATE):
    """No caller keys. Destroy every ephemeral private key BEFORE starting QEMU."""
    work = private(work)
    vm.safe_regular(template)
    tmpfs = Path('/dev/shm')
    require(tmpfs.resolve() == tmpfs and run('stat', '-f', '-c', '%T', tmpfs).strip() == b'tmpfs', 'Need tmpfs')
    keys = ('pk', 'kek', 'old', 'new', 'rescue')
    certs, updates, signed = {}, {}, {}
    owner = str(uuid.uuid4())
    with tempfile.TemporaryDirectory(prefix='neko-ovmf-', dir=tmpfs) as folder:
        k = Path(folder)
        for name in keys:
            run('openssl', 'req', '-new', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2',
                '-subj', '/CN=NekoOS Disposable OVMF ' + name + '/', '-sha256',
                '-keyout', name + '.key', '-out', name + '.crt', cwd=k)
            run('cert-to-efi-sig-list', '-g', owner, name + '.crt', name + '.esl', cwd=k)
            certs[name] = (k / (name + '.esl')).read_bytes()
        run('virt-fw-vars', '-i', template, '--set-pk', owner, 'pk.crt', '--add-kek', owner, 'kek.crt',
            '--add-db', owner, 'old.crt', '--add-db', owner, 'rescue.crt', '--microsoft-db', 'none',
            '--microsoft-kek', 'none', '--sb', '-o', work / 'vars.fd', cwd=k)
        for db, key in (('db', 'new'), ('dbx', 'old')):
            run('sign-efi-sig-list', '-a', '-k', 'kek.key', '-c', 'kek.crt', db, key + '.esl', db + '.auth', cwd=k)
            updates[db] = Update(db, (k / (db + '.auth')).read_bytes(), certs[key])
        for name, source in (('old', 'previous'), ('new', 'candidate'), ('rescue', 'previous')):
            dest = work / (name + '.efi')
            run('sbsign', '--key', name + '.key', '--cert', name + '.crt', '--output', dest,
                work / source / 'unsigned.efi', cwd=k)
            run('sbverify', '--cert', name + '.crt', dest, cwd=k)
            signed[name] = vm.sha256_file(dest)
    require(not k.exists(), 'Private key directory was not removed')
    return certs, signed, updates


class Medium:
    """One private GPT file per Live version, always exposed read-only over virtual USB."""
    def __init__(self, path, bundle):
        self.folder = private(path)
        self.file = self.folder / 'qa-usb.raw'
        self.size = ROOT_OFFSET + bundle.size + MIB
        with self.file.open('xb') as f:
            f.truncate(self.size)
            self.created = os.fstat(f.fileno())
        layout = (f'label: gpt\nstart=2048,size={ESP//512},type=U,name=NekoESP\n'
                  f'start={ROOT_OFFSET//512},size={bundle.size//512},type=L,name=NekoRoot\n')
        self.check()
        run('sfdisk', '--no-reread', '--no-tell-kernel', '--quiet', self.file, data=layout.encode())
        self.check()
        with self.file.open('r+b') as out, bundle.file.open('rb') as src:
            out.seek(ROOT_OFFSET)
            shutil.copyfileobj(src, out, length=4 * MIB)
            out.flush()
            os.fsync(out.fileno())
            out.seek(ROOT_OFFSET)
            h = hashlib.sha256()
            remaining = bundle.size
            while remaining:
                chunk = out.read(min(remaining, 4 * MIB))
                require(chunk, 'Missing Live data on USB')
                remaining -= len(chunk)
                h.update(chunk)
            require(h.hexdigest() == bundle.sha256, 'Live data readback mismatch')
            os.posix_fadvise(out.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)

    def check(self):
        private(self.folder)
        st = vm.safe_regular(self.file, writable=True)
        require(stat.S_ISREG(st.st_mode) and os.path.samestat(self.created, st)
                and st.st_uid == os.getuid() and st.st_size == self.size, 'Changed USB test file')

    def select(self, path, digest):
        self.check()
        require(vm.safe_regular(path).st_size < ESP and vm.sha256_file(path) == digest, 'Changed signed UKI')
        with tempfile.TemporaryDirectory(dir=self.folder) as temp:
            esp = Path(temp) / 'boot.fat'
            run('mkfs.fat', '-C', '-F', '32', '-h', '2048', '-n', 'NEKOEFI', esp, str(ESP // 1024))
            require(vm.safe_regular(esp).st_size == ESP, 'Unexpected EFI partition size')
            run('mmd', '-i', esp, '::/EFI', '::/EFI/BOOT')
            run('mcopy', '-i', esp, path, '::/EFI/BOOT/BOOTX64.EFI')
            self.check()
            with self.file.open('r+b') as disk, esp.open('rb') as source:
                disk.seek(MIB)
                shutil.copyfileobj(source, disk, length=4 * MIB)
                require(disk.tell() == ROOT_OFFSET, 'Wrong EFI partition length')
                disk.flush()
                os.fsync(disk.fileno())
        # Read the UKI from the actual FAT partition, not the staging directory.
        with sp.Popen(['mtype', '-i', str(self.file) + '@@' + str(MIB), '::/EFI/BOOT/BOOTX64.EFI'],
                      stdout=sp.PIPE) as proc:
            actual = hashlib.file_digest(proc.stdout, 'sha256').hexdigest()
            require(proc.wait(timeout=30) == 0 and actual == digest, 'Wrong UKI on USB')
        self.check()
