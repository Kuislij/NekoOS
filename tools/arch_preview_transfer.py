"""Verify a file-level migration between disposable home filesystems in Xfce.

Run on the signed preview and the synthetic game kit only. Never accept paths to
a user disk or HOME. The packaged planner checks the resulting files twice.
"""
import argparse
from copy import deepcopy
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_vm as vm
import arch_windows_preview as preview
import windows_preview_bundle as bundle
import windows_preview_report as report
import windows_preview_upgrade_report as upgrade
from windows_desktop_build import require, encode

PREFIX = 'arch-preview-transfer'
STAGES = ('original', 'copy', 'resumed')
HELPERS = {**preview.HELPERS, 'upgrade.py': 'tools/arch_preview_upgrade_guest.py',
           'transfer.py': 'tools/arch_preview_transfer_guest.py'}
TOOLS = tuple(dict.fromkeys((*preview.HARNESS, *HELPERS.values(), 'tools/arch_preview_transfer.py',
                            'tools/windows_preview_upgrade_report.py', 'tools/windows_preview_report.py',
                            'compat/windows/examples/transfer.rs', 'compat/windows/transfer/transfer.rs',
                            *(str(p) for p in bundle.build.INPUTS))))
CHECKS = ['original-desktop', 'media', 'cancel', 'confirm', 'install', 'associate', 'play',
          'helper', 'copy-desktop', 'duplicate', 'transfer', 'prepared', 'resumed-desktop', 'volume', 'resume']
CONTROLS = ['locked-x86', 'lost-portable', 'ticket-x86', 'changed-x86', 'occupied', 'replay-x86',
            'locked-x64', 'stale-installed', 'ticket-x64', 'changed-x64', 'replay-x64']
SHOTS = (*preview.CAPTURES['play'], *preview.CAPTURES['resume'])
MIB = 4096

HELPER = r'''
test "$(findmnt -n -o TARGET --target "$HOME")" = /
test ! -e "$HOME/.preview-check/transfer"
install -m 0700 /mnt/center/observe/transfer "$HOME/.preview-check/transfer"
cd "$HOME/.preview-check"
echo '@TOOL@  transfer' | sha256sum -c -
'''

DUPLICATE = r'''
test "$(id -u)" = 1000
test "$(ls -1 /sys/class/net)" = lo
test "$(findmnt -n -o TARGET --target "$HOME")" = /
test ! -e /dev/vdc
test "$(cat /sys/block/vdb/ro)" = 0
test "$(cat /sys/block/vdb/size)" = @SECTORS@
test ! -e /mnt/neko-home-import
cd /
printf 'neko\n' | sudo -S -p '' bash -ec '
test "$(blkid -s LABEL -o value /dev/vdb)" = NEKOTRANSFER
test -z "$(findmnt -rn -S /dev/vdb)"
systemctl stop lightdm.service
install -d -m 0700 /mnt/neko-home-import
mount -o nosuid,nodev,noexec /dev/vdb /mnt/neko-home-import
test "$(findmnt -n -o SOURCE /mnt/neko-home-import)" = /dev/vdb
test -z "$(find /mnt/neko-home-import -mindepth 1 -maxdepth 1 ! -name lost+found -print)"
for pass in {1..5}; do
    rsync -aHAX --numeric-ids /home/neko/ /mnt/neko-home-import/
    sleep 1
    changes=$(rsync -aHAXnc --numeric-ids --itemize-changes /home/neko/ /mnt/neko-home-import/)
    if test -z "$changes"; then break; fi
done
test -z "$changes"
'
cd "$HOME/.preview-check"
echo '@TOOL@  transfer' | sha256sum -c -
'''

TRANSFER = r'''
test ! -L "$HOME/.preview-check/transfer"
python3 -IBu "$HOME/.preview-check/transfer.py"
'''

PREPARED = r'''
cd /
printf 'neko\n' | sudo -S -p '' bash -ec '
test "$(findmnt -n -o SOURCE /mnt/neko-home-import)" = /dev/vdb
uuid=$(blkid -s UUID -o value /dev/vdb)
test -n "$uuid"
umount /mnt/neko-home-import
printf "UUID=%s /home/neko ext4 nodev,nosuid,discard 0 2\n" "$uuid" >> /etc/fstab
sync
'
'''

VOLUME = r'''
test "$(id -u)" = 1000
test "$(ls -1 /sys/class/net)" = lo
test ! -e /dev/vdc
test "$(findmnt -n -o SOURCE "$HOME")" = /dev/vdb
test "$(lsblk -dnro LABEL /dev/vdb)" = NEKOTRANSFER
test "$(stat -c %d "$HOME")" != "$(stat -c %d /)"
test "$(pacman -Q neko-windows)" = 'neko-windows 0.1.0-2'
test "$(cat /var/lib/nekoos-windows-preview.receipt)" = '@RELEASE@'
pacman -Qkk neko-windows
'''


def sources():
    return {path: vm.sha256_file(vm.ROOT / path) for path in TOOLS}


def fixture_profile(arch):
    """Rebuild the exact Save directory digest used by game_tree::Tree::digest."""
    def field(value):
        return len(value).to_bytes(8, 'little') + value

    content = f'Lantern 1.0\n{preview.game.SEASONS[arch]}\n1 2\n'.encode()
    directory = field(b'Save') + b'\x00'
    file = field(b'Save/slot.txt') + b'\x01' + field(content)
    return preview.kit.digest(directory + file), len(content)


def verified_profiles(data):
    transfer = data['transfer']
    require(transfer['checks'] == CONTROLS and set(transfer['profiles']) == {'x86', 'x64'},
            'Incomplete controls or missing profile')
    start = transfer['original']
    require(start['package'] == upgrade.NEW and start['document'] == preview.kit.digest(b'Outside\n')
            and all(vm.valid_digest(start[k]) for k in ('shortcut', 'folders', 'handlers'))
            and set(start['profiles']) == {'x86', 'x64'}, 'Unexpected original home')
    initial = data['games']['play']
    upgrade.session(data, initial, start, 'play')
    moved = deepcopy(start)
    identities = set()
    for arch, expected in [('x86', 'portable-save'), ('x64', 'installed-record')]:
        event = transfer['profiles'][arch]
        row = moved['profiles'][arch]
        save_tree, size = fixture_profile(arch)
        require(event['action'] == expected and event['replay'] == 'blocked'
                and all(vm.valid_digest(event[k]) for k in ('old', 'new', 'plan', 'tree'))
                and event['old'] == row['profile'] and (event['old'] == event['new']) == (arch == 'x64')
                and event['save'] == save_tree and row['save'] == preview.save_digest(arch, '1.2')
                and event['bytes'] == size and event['binary'] == row['binary']
                == data['reference']['fixture']['binaries'][arch]['Game.exe']
                and row['permissions'] == ['input-copy', 'private-data', 'private-window']
                and row['denied'] == ['host-admin', 'host-clipboard', 'host-devices',
                                      'host-displays', 'host-home', 'network'], 'Wrong transfer or access')
        identities.update((event['old'], event['new']))
        row['profile'] = event['new']
    require(len(identities) == 3, 'Unexpected profile alias')
    upgrade.check(data, data['resumed'], moved, 'resume')


def verify(data, *, current=False, signature=False):
    require(data['schema'] == 1 and data['suite'] == 'preview-transfer'
            and data['result'] == 'passed' and data['offline'] is True and data['acceleration'] in ('kvm', 'tcg')
            and data['checks'] == CHECKS and data['boots'] == list(STAGES), 'Incomplete trial')
    report.checksums(data['images'], vm.IMAGE_NAMES)
    report.checksums(data['inputs'], TOOLS)
    report.checksums(data['media'], ('anchor', 'packages', 'helper'))
    report.checksums(data['captures'], SHOTS)
    report.checksums(data['disks'], ('old', 'retained', 'copied', 'new', 'before', 'after'))
    disks = data['disks']
    require(disks['old'] == disks['retained'] and len(set(disks.values())) == 5
            and len(set(data['captures'].values())) == len(SHOTS)
            and data['images']['packages.lock'] == data['component']['base'],
            'Changed reference, missing writes or repeated captures')
    component = data['component']
    report.release(component, bundle.reviewed(vm.ROOT, bundle.VERSION), verify_signature=signature)
    if current:
        require(data['inputs'] == sources() and component['inputs'] == {
            p: vm.sha256_file(vm.ROOT / p) for p in bundle.sources_for(bundle.VERSION)}, 'Changed inputs')
    preview.game.verify(data['reference'], data['reference']['fixture'])
    verified_profiles(data)
    return dict(boots=3, launches=5, profiles=2, controls=len(CONTROLS),
                checks=len(CHECKS), signatures_checked=signature)


def media(directory, games, work, data):
    stage = work / 'stage'
    stage.mkdir(mode=0o700)
    component = bundle.stage(vm.ROOT, directory, stage)
    report.release(component, bundle.reviewed(vm.ROOT, bundle.VERSION), verify_signature=True)
    data['component'] = component
    data['reference'] = preview.game.prepare(games, stage / 'trust', vm.ROOT)
    observer = stage / 'trust/observe'
    observer.mkdir()
    for name, source in HELPERS.items():
        shutil.copyfile(vm.ROOT / source, observer / name)
        require(vm.sha256_file(observer / name) == data['inputs'][source], 'Observer changed')
    (observer / 'busy.sh').write_text('exit 1\n')
    build = work / 'rust'
    subprocess.run(['cargo', 'build', '--frozen', '--release', '--no-default-features', '--features', 'desktop',
                    '--example', 'transfer', '--manifest-path', vm.ROOT / 'compat/windows/Cargo.toml',
                    '--target-dir', build], check=True, timeout=600)
    tool = observer / 'transfer'
    shutil.copyfile(build / 'release/examples/transfer', tool)
    trust, a = preview.media(work, stage, 'trust', '24M')
    packages, p = preview.media(work, stage, 'packages', '112M')
    data['media'] = dict(anchor=a, packages=p, helper=vm.sha256_file(tool))
    return (trust, packages)


def result(guest, name):
    lines = [line[len(name):] for line in guest.content().splitlines() if line.startswith(name)]
    require(len(lines) == 1, 'Expected one ' + name)
    return vm.parse_json(lines[0], name)


def resume(guest, previews, data):
    marker = 'NEKO_TRANSFER_RESUMED'
    command = 'set -euo pipefail\n' + vm.GUEST_HELPERS + '\ndesktop_environment\n' + (
        'python3 -IBu "$HOME/.preview-check/upgrade.py" resume\n' + vm.marker_command(marker))
    guest.send('bash -c ' + shlex.quote(command) + ' || ' + vm.marker_command('ARCH_GUEST_FAILED'))
    for shot in preview.CAPTURES['resume']:
        guest.wait('NEKO_PREVIEW_SHOT ' + shot)
        picture = previews / f'{PREFIX}-{shot}.png'
        guest.qmp.screenshot(picture)
        data['captures'][shot] = vm.sha256_file(picture)
    guest.wait(marker)
    data['resumed'] = result(guest, 'NEKO_PREVIEW_OBSERVATION ')
    data['checks'].append('resume')


def boot(stage, folder, system, drives, data, timeout):
    logs = vm.safe_directory(vm.ROOT / 'build/logs', create=True)
    previews = vm.safe_directory(vm.ROOT / 'out/previews', create=True)
    socket = folder / 'q.sock'
    firmware = vm.uefi_firmware(folder) if stage == 'resumed' else None
    cmd = vm.qemu_command(system, 'grub', headless=True, qmp_path=socket,
                          firmware=firmware, offline=True, no_reboot=True)
    flags = 'readonly=on' if stage == 'original' else 'discard=unmap'
    for drive in drives:
        cmd.extend(['-drive', f'file={str(drive).replace(",", ",,")},format=raw,if=virtio,{flags}'])
    env = preview.common(data['component'])
    with vm.Guest(cmd, logs / f'{PREFIX}-{stage}.log', timeout=timeout) as guest:
        guest.wait_for_shell()
        guest.qmp = vm.QMP(socket)

        def step(name, text):
            print('NEKO_TRANSFER_STEP', name, flush=True)
            values = data['media']
            script = (text.replace('@BASE@', bundle.BASE).replace('@ANCHOR@', values['anchor'])
                      .replace('@PACKAGE@', values['packages']).replace('@TOOL@', values['helper'])
                      .replace('@SECTORS@', str(2048 * MIB))
                      .replace('@RELEASE@', data['component']['trust']['release.tsv']))
            guest.check(script, 'NEKO_TRANSFER_CHECK_' + name.upper())
            data['checks'].append(name)

        try:
            step(stage + '-desktop', vm.DESKTOP_CHECK)
            if stage == 'original':
                step('media', preview.MOUNT)
                step('cancel', env + preview.CANCEL)
                step('confirm', env + preview.CONFIRM)
                step('install', env + preview.INSTALL)
                step('associate', env + preview.ASSOCIATE)
                preview.play(guest, 'play', previews, data, prefix=PREFIX)
                step('helper', HELPER)
            elif stage == 'copy':
                step('duplicate', DUPLICATE)
                step('transfer', TRANSFER)
                data['transfer'] = result(guest, 'NEKO_TRANSFER_RESULT ')
                step('prepared', PREPARED)
            else:
                step('volume', VOLUME)
                resume(guest, previews, data)
            guest.poweroff()
            data['boots'].append(stage)
        except Exception:
            if guest.process.poll() is None:
                guest.qmp.screenshot(previews / f'{PREFIX}-{stage}-failure.png')
            raise


def run(package, games, timeout):
    root = vm.ROOT
    images, hashes, mode = vm.verify_images(root)
    require(mode == 'grub' and hashes['packages.lock'] == bundle.BASE, 'Expected reviewed GRUB template')
    logs = vm.safe_directory(root / 'build/logs', create=True)
    target = logs / f'{PREFIX}-summary.json'
    data = dict(schema=1, suite='preview-transfer', offline=True, result='incomplete', images=hashes,
                inputs=sources(), acceleration=vm.acceleration()[1], boots=[], checks=[], captures={}, disks={})

    def save():
        with vm.open_guarded_log(target) as output:
            output.write(encode(data))

    save()
    with tempfile.TemporaryDirectory(prefix='migrate-', dir=root / 'build') as name:
        work = Path(name)
        drives = media(package, games, work, data)
        first = work / 'original.qcow2'
        vm.create_qcow(first, images / 'system-template.img')
        second = work / 'system.qcow2'
        home = work / 'home.img'
        records = data['disks']
        save()
        for stage in STAGES:
            folder = work / stage
            folder.mkdir(mode=0o700)
            if stage == 'copy':
                subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', '-F', 'qcow2', '-b', first, second],
                               check=True, timeout=30)
                subprocess.run(['mkfs.ext4', '-q', '-F', '-m', '0', '-L', 'NEKOTRANSFER', home, f'{MIB}M'],
                               check=True, timeout=60)
            if stage == 'original':
                boot(stage, folder, first, drives, data, timeout)
                records['old'] = vm.sha256_file(first)
            else:
                boot(stage, folder, second, [home], data, timeout)
                system_key, data_key = ('copied', 'before') if stage == 'copy' else ('new', 'after')
                records[system_key] = vm.sha256_file(second)
                records[data_key] = vm.sha256_file(home)
                records['retained'] = vm.sha256_file(first)
                require(records['old'] == records['retained'], 'Changed source image')
            save()
    require(vm.verify_images(root)[1] == hashes, 'Changed template')
    outcome = verify(dict(data, result='passed'), current=True, signature=True)
    data['result'] = 'passed'
    save()
    return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--package', type=Path)
    mode.add_argument('--verify', type=Path)
    parser.add_argument('--games', type=Path)
    parser.add_argument('--timeout', type=int, default=900)
    parser.add_argument('--check-sources', action='store_true')
    parser.add_argument('--verify-signature', action='store_true')
    args = parser.parse_args()
    require(bool(args.games) == bool(args.package), '--package and --games must be used together')
    if args.verify:
        return verify(report.read(args.verify), current=args.check_sources, signature=args.verify_signature)
    require(os.geteuid() and 120 <= args.timeout <= 3600, 'Use an ordinary Linux user and 120–3600 seconds')
    for path in (args.package, args.games):
        require(path.resolve() == path.absolute() and not str(path.absolute()).startswith('/mnt/'), 'Local builds only')
    return run(args.package.absolute(), args.games.absolute(), args.timeout)


if __name__ == '__main__':
    try:
        sys.stdout.buffer.write(encode(main()))
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_TRANSFER_FAILED: {error}')
