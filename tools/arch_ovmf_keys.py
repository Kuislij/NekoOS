"""Read back an isolated OVMF varstore and authenticate additions inside our disposable guest."""
import base64
import hashlib
import json
from pathlib import Path
import re
import shlex
import tempfile

import arch_graphics_test as ui
import arch_ovmf_media as media
import arch_vm as vm
from arch_report import object_fields, require

GLOBAL = '8be4df61-93ca-11d2-aa0d-00e098032b8c'
SIGNATURES = 'd719b2cb-3d3a-4596-a3bc-dad00e67656f'
NAMES = {'PK': GLOBAL, 'KEK': GLOBAL, 'db': SIGNATURES, 'dbx': SIGNATURES}


def variables(path):
    """Read the actual pflash after shutdown. Ignore unrelated boot order and clock variables."""
    media.private(path.parent)
    require(path.name == 'vars.fd' and vm.safe_regular(path, writable=True).st_uid == path.parent.stat().st_uid,
            'Expected the disposable variable store')
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        out = Path(temp) / 'vars.json'
        media.run('virt-fw-vars', '-i', path, '--output-json', out)
        items = json.loads(vm.read_regular(out), object_pairs_hook=object_fields)['variables']
    result = {}
    for key, guid in {**NAMES, 'CustomMode': 'c076ec0c-7028-4399-a072-71ee5c448b9f',
                      'SecureBootEnable': 'f0a30bc7-af08-4556-99c4-001009c93a44'}.items():
        row, = (r for r in items if r['name'] == key and r['guid'] == guid)
        require(row['attr'] == (39 if key in NAMES else 3), 'Unexpected OVMF attributes for ' + key)
        result[key] = bytes.fromhex(row['data'])
    require(result.pop('SecureBootEnable') == b'\1' and result.pop('CustomMode') == b'\0',
            'OVMF left the enrolled Secure Boot configuration')
    return result


def digests(values):
    return {name: media.sha(value) for name, value in values.items()}


def plans(initial, certs):
    # virt-fw-vars initializes dbx with one SHA-256 entry for an empty file.
    dbx = initial['dbx']
    require(len(dbx) == 76 and dbx[44:] == hashlib.sha256(b'').digest(), 'Unexpected initial dbx')
    require(initial == dict(PK=certs['pk'], KEK=certs['kek'], db=certs['old'] + certs['rescue'], dbx=dbx),
            'Enrollment differs from the disposable certificate lists')
    overlap = dict(initial, db=initial['db'] + certs['new'])
    revoked = dict(overlap, dbx=dbx + certs['old'])
    return {stage: digests(values) for stage, values in
            (('initial', initial), ('overlap', overlap), ('revoked', revoked))}


# This string is sent to the serial shell of a newly created VM. Only append
# a KEK-authenticated ESL to its exact, per-run db or dbx. No private key,
# guest-provided filename, real device or host efivarfs is ever passed here.
GUEST = r'''import base64, hashlib, json, os, subprocess, tempfile
from pathlib import Path

def check(ok, message):
    if not ok:
        raise SystemExit(message)

def command(*args):
    return subprocess.check_output(args, timeout=15).decode().strip()

def read(path):
    return Path(path).read_text().strip()

def digest(b):
    return hashlib.sha256(b).hexdigest()

def variable(name):
    key, = Path('/sys/firmware/efi/efivars').glob(name + '-*')
    data = key.read_bytes()
    if name in names:
        check(key.name == name + '-' + names[name] and int.from_bytes(data[:4], 'little') == 39, 'Wrong attributes')
    return data[4:]

def state():
    check(variable('SecureBoot') == bytes([1]) and variable('SetupMode') == bytes([0]), 'Secure Boot inactive')
    return {name: digest(variable(name)) for name in names}

parsed = json.loads(r"""@PARAMS@""")
names = parsed['names']
check(command('systemd-detect-virt') in ('kvm', 'qemu'), 'Expected virtual firmware')
check(read('/sys/class/dmi/id/product_name') == 'NekoOSOVMFQA'
      and read('/sys/class/dmi/id/product_serial') == parsed['token'], 'Wrong guest')
check(read('/usr/share/nekoos/live-mode') == 'ephemeral-live' and os.listdir('/sys/class/net') == ['lo'],
      'Expected an offline Live session')
check(command('findmnt', '-rn', '-o', 'FSTYPE', '/') == 'overlay', 'Not the Live root')
check(read('/proc/cmdline') == parsed['cmdline'], 'Unexpected boot options')
check(command('uname', '-r') == parsed['kernel'], 'Unexpected running kernel')
check('secure boot enabled' in command('dmesg').lower(), 'Kernel did not confirm Secure Boot')
root = Path('/dev/disk/by-partlabel/NekoRoot').resolve(strict=True)
check(command('findmnt', '-rn', '-o', 'SOURCE,FSTYPE', '/run/archiso/bootmnt') == str(root) + ' iso9660',
      'Not the expected Live partition')
parent = command('lsblk', '-dnro', 'PKNAME', str(root))
check(parent and command('lsblk', '-dnro', 'TRAN,RO', '/dev/' + parent).split() == ['usb', '1'],
      'Live USB is not read-only')
efi = Path('/dev/disk/by-partlabel/NekoESP').resolve(strict=True)
check(command('lsblk', '-dnro', 'PKNAME', str(efi)) == parent, 'Mismatched USB partitions')
part = command('lsblk', '-dnro', 'PARTUUID', str(efi))
check(variable('StubDevicePartUUID').decode('utf-16-le').strip('\0').lower() == part.lower(), 'Unexpected stub drive')
stub = variable('StubInfo').decode('utf-16-le').strip('\0')
check(stub.startswith('systemd-stub '), 'Unexpected EFI stub')
before = state()
check(before == parsed['before'], 'Unexpected guest signature databases')
name = parsed['update']
if name:
    check(name in ('db', 'dbx'), 'Only db and dbx updates are tested')
    auth = base64.b64decode("""@AUTH@""")
    check(digest(auth) == parsed['auth'], 'Corrupted authenticated variable')
    with tempfile.NamedTemporaryFile(dir='/run') as f:
        f.write(auth)
        f.flush()
        command('/usr/bin/efivar', '--append', '--attributes', '39', '--name',
                names[name] + '-' + name, '--datafile', f.name)
after = state()
check(after == parsed['after'], 'Failed to confirm the authenticated update')
print(json.dumps(dict(before=before, after=after, stub=stub, kernel=command('uname', '-r'),
                      secure_boot=True, setup_mode=False, readonly_usb=True, bootfile=part.lower(),
                      boot_id=read('/proc/sys/kernel/random/boot_id')), separators=(',', ':')))'''


def observe(guest, token, kernel, before, after, update):
    require(re.fullmatch('[a-f0-9]{32}', token) and re.fullmatch('[a-z0-9.-]+', kernel), 'Bad guest identity')
    for state in (before, after):
        require(set(state) == set(NAMES) and all(vm.valid_digest(v) for v in state.values()),
                'Invalid expected signature databases')
    changed = {n for n in NAMES if before[n] != after[n]}
    require((not update and not changed) or (update and update.variable in ('db', 'dbx')
            and changed == {update.variable}), 'Inconsistent key change')
    params = dict(names=NAMES, token=token, kernel=kernel, cmdline=media.CMDLINE, before=before, after=after,
                  update=update.variable if update else '', auth=media.sha(update.auth) if update else '')
    script = GUEST.replace('@PARAMS@', json.dumps(params, separators=(',', ':')))
    script = script.replace('@AUTH@', base64.encodebytes(update.auth).decode() if update else '')
    cmd = "observed=$(printf 'neko\\n' | sudo -k -S -p '' /usr/bin/python3 -IB -c " + shlex.quote(script) + ")"
    return json.loads(ui.line(guest, 'NEKO_EFI', cmd), object_pairs_hook=object_fields)
