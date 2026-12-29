"""Disposable GPT disks for Live ISO tests. No host block device or mount is used."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import tempfile
import uuid

import arch_vm as vm

MIB = 1024**2
# Offsets and lengths in MiB. Keep space at both ends for primary and backup GPT.
PARTS = (
    (1, 64, 'EFI', 'vfat', 'c12a7328-f81f-11d2-ba4b-00a0c93ec93b'),
    (65, 32, 'DATA', 'ext4', '0fc63daf-8483-4772-8e79-3d69d8477de4'),
    (97, 8, 'SWAP', 'swap', '0657fd6d-a4ab-43c4-84e5-0933c84b4f4f'),
)
CAPACITY = 106 * MIB
BUSES = {'virtio': 'virtio-blk-pci', 'sata': 'ide-hd,bus=ide.3', 'nvme': 'nvme'}
COUNTERS = ('wr_bytes', 'wr_operations', 'failed_wr_operations', 'invalid_wr_operations',
            'unmap_bytes', 'unmap_operations')


class DiskChanged(RuntimeError):
    """The entire control image no longer matches its initial checksum."""


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def preflight():
    needed = ('sfdisk', 'mkfs.fat', 'mkfs.ext4', 'mkswap', 'blkid')
    missing = [exe for exe in needed if not shutil.which(exe)]
    if missing:
        raise RuntimeError('Missing tools for Live partition tests: ' + ', '.join(missing))


def run(*cmd, script=None):
    return subprocess.run(cmd, check=True, input=script, stdout=subprocess.PIPE,
                          text=True, timeout=60, env={**os.environ, 'LC_ALL': 'C'}).stdout


def sparse(path, size):
    with path.open('xb') as f:
        os.fchmod(f.fileno(), 0o600)
        f.truncate(size)


def copy_part(src, dst):
    # Avoid allocating the empty regions of the FAT, swap and ext4 fixtures.
    with src.open('rb') as part:
        while chunk := part.read(64 * 1024):
            if chunk.count(0) == len(chunk):
                dst.seek(len(chunk), 1)
            else:
                dst.write(chunk)


@dataclass(frozen=True)
class Probe:
    bus: str
    image: Path
    sha256: str
    partitions: tuple

    @property
    def identifier(self):
        return 'nekoqa-' + self.bus

    def unchanged(self):
        info = vm.safe_regular(self.image, writable=True)
        if info.st_size != CAPACITY or vm.sha256_file(self.image) != self.sha256:
            raise DiskChanged(f'Live changed the {self.bus} test disk')
        return self.sha256

    def arguments(self):
        self.unchanged()
        drive = f'if=none,id={self.identifier},format=raw,file={str(self.image).replace(",", ",,")}'
        device = f'{BUSES[self.bus]},drive={self.identifier},serial={self.identifier}'
        return ['-drive', drive, '-device', device]

    def counters(self, records):
        rows = [r['stats'] for r in records if r.get('device') == self.identifier]
        check(len(rows) == 1, 'Missing block statistics for ' + self.bus)
        optional = ('failed_unmap_operations', 'invalid_unmap_operations')
        values = {k: rows[0].get(k) for k in COUNTERS}
        values.update({k: rows[0][k] for k in optional if k in rows[0]})
        check(all(type(n) is int and n == 0 for n in values.values()),
              f'Live attempted I/O to internal {self.bus}: {values}')
        return values


def create(work, bus):
    # Only exclusive regular files below the private directory made in test_iso.
    work = Path(work).absolute()
    info = work.lstat()
    check(stat.S_ISDIR(info.st_mode) and work.resolve() == work and info.st_uid == os.getuid()
          and not info.st_mode & 0o077 and bus in BUSES, 'Need a private directory and a known bus')
    image = work / ('internal-' + bus + '.img')
    sparse(image, CAPACITY)
    tag = 'NK' + bus[0].upper() + '_'
    entries = [f'start={start*2048}, size={size*2048}, type={guid}, name="{tag}{kind}"'
               for start, size, kind, _, guid in PARTS]
    run('sfdisk', '--quiet', '--no-reread', '--no-tell-kernel', '--wipe=never',
        '--wipe-partitions=never', image, script='label: gpt\nunit: sectors\n\n' + '\n'.join(entries) + '\n')
    table = json.loads(run('sfdisk', '--json', image))['partitiontable']
    check(table['label'] == 'gpt' and table['sectorsize'] == 512 and len(table['partitions']) == len(PARTS),
          'Missing GPT partitions')
    data = []
    with tempfile.TemporaryDirectory(dir=work) as temporary, image.open('r+b') as disk:
        source = Path(temporary) / 'source'
        source.mkdir()
        (source / 'keep.txt').write_text('Live disk sentinel for ' + bus + '\n')
        for (start, size, kind, fs, guid), part in zip(PARTS, table['partitions']):
            label = tag + kind
            check(part['name'] == label and part['type'].lower() == guid and part['start'] == start * 2048
                  and part['size'] == size * 2048, 'Unexpected GPT geometry or type')
            raw = Path(temporary) / kind
            sparse(raw, size * MIB)
            if fs == 'vfat':
                run('mkfs.fat', '-F', '32', '-n', label, raw)
            elif fs == 'ext4':
                run('mkfs.ext4', '-q', '-F', '-m', '0', '-d', source, '-L', label, raw)
            else:
                run('mkswap', '--quiet', '-L', label, raw)
            disk.seek(start * MIB)
            copy_part(raw, disk)
            check(disk.tell() == (start + size) * MIB, 'Unexpected partition size')
            disk.flush()
            observed = run('blkid', '-p', '-o', 'export', '-O', str(start * MIB), '-S', str(size * MIB), image)
            props = dict(line.split('=', 1) for line in observed.splitlines() if '=' in line)
            check(props['TYPE'] == fs and props['LABEL'] == label, 'Incorrect filesystem after copying')
            data.append(dict(label=label, fs=fs, uuid=props['UUID'], partuuid=part['uuid'].lower(), guid=guid))
        os.fsync(disk.fileno())
    # Invert one byte of our generated image BEFORE giving it to QEMU.
    # Require the same full-image verifier to fail, then restore and recheck.
    result = Probe(bus, image, vm.sha256_file(image), tuple(data))
    with image.open('r+b', buffering=0) as disk:
        offset = PARTS[1][0] * MIB + 1024
        saved = os.pread(disk.fileno(), 1, offset)
        check(os.pwrite(disk.fileno(), bytes([saved[0] ^ 1]), offset) == 1, 'Cannot write the negative control')
        try:
            result.unchanged()
        except DiskChanged:
            pass
        else:
            raise RuntimeError('A changed test disk passed the whole-image check')
        finally:
            check(os.pwrite(disk.fileno(), saved, offset) == 1, 'Cannot restore the negative control')
            os.fsync(disk.fileno())
    result.unchanged()
    return result


def guest_check(guest, probes, phase):
    check(phase in ('desktop', 'access', 'end'), 'Unknown Live check phase')
    plans = {p.bus: {'serial': p.identifier, 'parts': p.partitions} for p in probes}
    check(plans.keys() == BUSES.keys(), 'Incomplete Live disk coverage')
    script = vm.read_regular(Path(__file__).with_name('arch_live_guest.py')).decode()
    token = 'NEKO_INTERNAL_' + uuid.uuid4().hex
    payload = json.dumps(plans, separators=(',', ':'))
    guest.check('desktop_environment\nexport LC_ALL=C.UTF-8\n' +
                'python3 -IB - ' + shlex.quote(payload) + ' ' + phase + ' ' + token +
                " <<'NEKO_GUEST_SCRIPT'\n" + script + '\nNEKO_GUEST_SCRIPT', token + '_OK')
    lines = [line[len(token) + 1:] for line in guest.content().splitlines() if line.startswith(token + ' ')]
    check(len(lines) == 1, 'Missing guest disk observations')
    data = json.loads(lines[0])
    check(set(data) == set(BUSES), 'Missing internal bus in guest response')
    for probe in probes:
        observed = data[probe.bus]
        if phase == 'access':
            check(observed.get('thunar') in ('volume-error', 'hidden-node-error')
                  and all(observed.get(p['label']) == 'NotAuthorized'
                          for p in probe.partitions if p['fs'] != 'swap'), 'Incomplete desktop access test')
        else:
            check(set(observed['partitions']) == {p['label'] for p in probe.partitions},
                  'Unexpected guest partition set')
    return data
