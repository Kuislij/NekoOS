"""Write only a brand new throwaway USB image through a networkless NekoOS guest."""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import secrets
import shlex
import stat

import arch_iso as iso
import arch_vm as vm
from arch_report import require

VERSION = '1.1.19'
ARCHIVE = '7eaa775fc5ecaef75ee81b5f0e98c976560db8e1d4032190ea8d70144da1e4a9'
ARCHIVE_BYTES = 20287824
CAPACITY = 7 * 1024**3
NAMES = ('NekoOS-Recovery.iso', 'NekoOS-Testing.iso')


@dataclass(frozen=True)
class Bundle:
    file: Path
    commit: str
    sha256: str
    stamp: str
    size: int

    def metadata(self):
        return dict(commit=self.commit, sha256=self.sha256, stamp=self.stamp, size=self.size)


def bundle(folder):
    folder = vm.safe_directory(folder)
    require(folder.resolve() == folder and not str(folder).startswith(('/mnt/', '/dev/', '/proc/', '/sys/')),
            'Use local Linux build directories')
    for name in (*iso.NAMES, 'SHA256SUMS'):
        size = vm.safe_regular(folder / name).st_size
        if name == iso.NAMES[0]:
            require(0 < size <= 3 * 1024**3 and not size % 2048, 'Unexpected Live ISO size')
        else:
            require(0 < size <= 2 * 1024**2, 'Unexpected companion file size')
    image, info, hashes = iso.verify_bundle(folder)
    iso.validate_bundle(image, info, hashes)
    return Bundle(image, info['git_commit'], hashes[image.name], hashes['build-info.json'], image.stat().st_size)


def installer(source, dest):
    require(vm.safe_regular(source).st_size == ARCHIVE_BYTES, 'Unexpected Ventoy archive length')
    content = vm.read_regular(source)
    require(hashlib.sha256(content).hexdigest() == ARCHIVE, 'Ventoy archive checksum mismatch')
    # A virtual disk must have an integral number of sectors. Hash the original
    # bytes again inside the disposable guest before unpacking anything.
    with dest.open('xb') as stream:
        stream.write(content)
        stream.truncate((len(content) + 511) // 512 * 512)


class Medium:
    """No option accepts an existing device or chooses a writable path."""
    def __init__(self, work):
        self.path = work / 'disposable-usb.img'
        self.serial = 'NKVT' + secrets.token_hex(6)
        self.guard()
        with self.path.open('xb') as stream:
            stream.truncate(CAPACITY)
            self.created = os.fstat(stream.fileno())

    def guard(self):
        folder = vm.safe_directory(self.path.parent)
        st = folder.stat()
        require(folder.resolve() == folder and st.st_uid == os.getuid() and not st.st_mode & 0o077
                and not str(folder).startswith(('/mnt/', '/dev/', '/proc/', '/sys/')), 'Use a private Linux folder')

    def check(self, empty=False):
        self.guard()
        st = vm.safe_regular(self.path, writable=True)
        require(stat.S_ISREG(st.st_mode) and os.path.samestat(self.created, st)
                and st.st_uid == os.getuid() and st.st_size == CAPACITY and (not empty or st.st_blocks == 0),
                'Unexpected USB test image')


def attach_readonly(name, path):
    require(name in ('install', 'recovery', 'testing') and vm.safe_regular(path).st_size % 512 == 0,
            'Invalid read-only input')
    quoted = str(path).replace(',', ',,')
    return ['-drive', f'if=none,id={name},file={quoted},format=raw,readonly=on,cache=none',
            '-device', f'virtio-blk-pci,drive={name},serial=neko-{name}']


def writer_command(images, mode, disk, usb, payload):
    """Only provisioning uses the template kernel. The four Live boots use the USB firmware path."""
    require(mode == 'grub' and vm.safe_regular(disk, writable=True).st_uid == os.getuid(), 'Expected a QA root')
    usb.check(empty='install' in payload)
    cmd = vm.qemu_command(disk, 'direct', images / 'vmlinuz-linux', images / 'initramfs-linux.img',
                          headless=True, no_reboot=True, offline=True)
    # The GRUB template has separate BIOS and EFI partitions before its root.
    # An implicit if=virtio drive gets enumerated AFTER the explicit ISO inputs.
    arg = cmd.index('-append') + 1
    require(cmd[arg].startswith('root=/dev/vda '), 'Unexpected kernel arguments')
    cmd[arg] = cmd[arg].replace('root=/dev/vda ', 'root=/dev/vda3 ', 1) + ' systemd.unit=multi-user.target'
    index = cmd.index('-drive') + 1
    require(cmd[index].endswith(',format=qcow2,if=virtio'), 'Unexpected system drive')
    cmd[index] = cmd[index].removesuffix('if=virtio') + 'if=none,id=stagebase'
    cmd += ['-device', 'virtio-blk-pci,drive=stagebase,bootindex=1,serial=neko-stagebase',
            '-smbios', f'type=1,product=NekoOSVentoyQA,serial={usb.serial}',
            '-drive', f'if=none,id=qausb,file={str(usb.path).replace(",", ",,")},format=raw,cache=none',
            '-device', f'usb-storage,drive=qausb,removable=on,serial={usb.serial}']
    for name, path in payload.items():
        cmd.extend(attach_readonly(name, path))
    return cmd


# Never run this script on the host. A fresh, random token has to match the
# emulated SMBIOS and USB serial. The guest has no shared folders or network.
GUEST = r'''set -euo pipefail
export LC_ALL=C
action=$1
token=$2
archive_sha=$3
length=$4
first=$5
second=$6
next=$7
test "$(cat /sys/class/dmi/id/product_name)" = NekoOSVentoyQA
test "$(cat /sys/class/dmi/id/product_serial)" = "$token"
systemd-detect-virt | grep -Ex '(kvm|qemu)'
test "$(ls /sys/class/net)" = lo
test "$(findmnt -rn -o SOURCE /)" = /dev/vda3
udevadm settle --timeout=15
test "$(lsblk -dnro SERIAL /dev/vda)" = neko-stagebase
test "$(lsblk -dnro SERIAL /dev/sda)" = "$token"
test "$(lsblk -dnro TRAN /dev/sda)" = usb
test "$(lsblk -dnro RM /dev/sda)" = 1
test "$(lsblk -dnro RO /dev/sda)" = 0
test "$(blockdev --getsize64 /dev/sda)" = "$8"
last_sectors=$(("$8" / 512 - 34))
test -z "$(lsblk -nrpo MOUNTPOINTS /dev/sda)"
read_input() {
    test "$(lsblk -dnro SERIAL "$1")" = "neko-$2"
    test "$(lsblk -dnro RO "$1")" = 1
}
if [[ "$action" == create ]]; then
    read_input /dev/vdb install
    read_input /dev/vdc recovery
    read_input /dev/vdd testing
    test "$(lsblk -nrpo NAME /dev/sda)" = /dev/sda
    if blkid -p /dev/sda; then exit 6; else test "$?" = 2; fi
    cd "$(mktemp -d)"
    head -c "$length" /dev/vdb >ventoy.tar.gz
    echo "$archive_sha  ventoy.tar.gz" | sha256sum --check
    tar --no-same-owner -xzf ventoy.tar.gz
    cd ventoy-1.1.19
    printf 'y\ny\n' | timeout 130 sh Ventoy2Disk.sh -i -g /dev/sda
    udevadm settle --timeout=15
else
    test "$action" = replace
    read_input /dev/vdb testing
    test ! -b /dev/vdc
fi
test "$(blkid -s TYPE -o value /dev/sda1)" = exfat
test "$(blkid -s LABEL -o value /dev/sda1)" = Ventoy
test "$(blkid -s LABEL -o value /dev/sda2)" = VTOYEFI
test "$(blkid -s PTTYPE -o value /dev/sda)" = gpt
seal() {
    {
        head -c 1048576 /dev/sda
        cat /dev/sda2
        dd if=/dev/sda bs=512 skip="$last_sectors" count=34 status=none
    } | sha256sum | cut -d' ' -f1
}
before=$(seal)
point=$(mktemp -d)
mount -t exfat -o noexec,nodev,nosuid /dev/sda1 "$point"
cd "$point"
if [[ "$action" == create ]]; then
    dd if=/dev/vdc of=NekoOS-Recovery.iso conv=excl,fsync bs=4M
    dd if=/dev/vdd of=NekoOS-Testing.iso conv=excl,fsync bs=4M
else
    echo "$first  NekoOS-Recovery.iso" | sha256sum --check
    echo "$second  NekoOS-Testing.iso" | sha256sum --check
    dd if=/dev/vdb of=testing.part conv=excl,fsync bs=4M
    echo "$next  testing.part" | sha256sum --check
    mv -T -- testing.part NekoOS-Testing.iso
    second=$next
fi
cd /
umount "$point"
mount -t exfat -o ro,noexec,nodev,nosuid /dev/sda1 "$point"
cd "$point"
test "$(find . -type f -iname '*.iso' -printf '%f\n' | sort)" = $'NekoOS-Recovery.iso\nNekoOS-Testing.iso'
test ! -e testing.part
a=$(sha256sum NekoOS-Recovery.iso | cut -d' ' -f1)
b=$(sha256sum NekoOS-Testing.iso | cut -d' ' -f1)
test "$a" = "$first" && test "$b" = "$second" || exit 7
cd /
umount "$point"
after=$(seal)
test "$before" = "$after"
printf '\nNEKO_MEDIA_READBACK %s %s %s %s\n' "$action" "$a" "$b" "$after"
'''


def write(work, logs, images, mode, usb, recovery, testing, *, archive=None, replacement=None, timeout):
    create = replacement is None
    require(create == (archive is not None), 'Only creation uses the installer')
    action = 'create' if create else 'replace'
    disk = work / f'{action}.qcow2'
    vm.create_qcow(disk, images / 'system-template.img')
    if create:
        payload = dict(install=archive, recovery=recovery.file, testing=testing.file)
    else:
        payload = dict(testing=replacement.file)
    args = [action, usb.serial, ARCHIVE, str(ARCHIVE_BYTES), recovery.sha256, testing.sha256,
            '-' if create else replacement.sha256, str(CAPACITY)]
    command = writer_command(images, mode, disk, usb, payload)
    print('NEKO_VENTOY_WRITER', action, flush=True)
    with vm.Guest(command, logs / f'arch-ventoy-{action}.log', timeout=timeout) as guest:
        guest.wait_for_shell()
        guest.check("printf 'neko\\n' | sudo -k -S -p '' /usr/bin/bash -c " + shlex.quote(GUEST)
                    + ' stage ' + shlex.join(args), 'NEKO_VENTOY_STAGED')
        prefix = 'NEKO_MEDIA_READBACK '
        record, = (line[len(prefix):] for line in guest.content().splitlines() if line.startswith(prefix))
        observed, a, b, seal = record.split()
        require(observed == action and a == recovery.sha256 and b == (testing if create else replacement).sha256
                and vm.valid_digest(seal), 'Guest USB readback mismatch')
        guest.poweroff(timeout=125)
    usb.check()
    return dict(action=action, recovery=a, testing=b, boot_sha256=seal, poweroff=True)
