"""Upgrade the preview on disposable system and home overlays.

No installed profile or physical disk is accepted. A new copy inherits the
original system, and only the rollback inherits the candidate's newer saves.
"""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile

import arch_vm as vm
import arch_windows_preview as preview
import windows_preview_bundle as bundle
import windows_preview_report as report
from windows_desktop_build import require, encode

PREFIX = 'arch-preview-upgrade'
STAGES = ('baseline', 'interrupted', 'damaged', 'candidate', 'restored')
TOOLS = (*preview.HARNESS, 'tools/arch_preview_upgrade.py', 'tools/arch_preview_upgrade_guest.py',
         'tools/windows_preview_report.py', 'tools/windows_preview_upgrade_report.py')
DATA_MIB = 4096

# Provision the empty account before the first launch. A file-by-file
# transfer changes the inode and birth time used to distinguish portable
# copies. Subsequent generations inherit the whole filesystem as a block device.
IMPORT_HOME = r'''
test ! -e "$HOME/.local/share/nekoos/windows"
test ! -L "$HOME/.local/share/nekoos/windows"
cd /
sudo -n bash -ec '
test -z "$(findmnt -rn -S /dev/vdd)"
test "$(findmnt -n -o TARGET --target /home/neko)" = /
systemctl stop lightdm.service
install -d -m 0700 /mnt/neko-home-import
mount /dev/vdd /mnt/neko-home-import
# The display manager can exit before the initial session has flushed
# Xfce settings. Require a quiet interval and a successful checksum pass.
test "$(findmnt -n -o SOURCE /mnt/neko-home-import)" = /dev/vdd
for pass in {1..5}; do
    rsync -aHAX --numeric-ids /home/neko/ /mnt/neko-home-import/
    sleep 1
    changes=$(rsync -aHAXnc --numeric-ids --itemize-changes /home/neko/ /mnt/neko-home-import/)
    if test -z "$changes"; then break; fi
    printf "NEKO_UPGRADE_HOME_CHANGED %s\n" "$pass"
done
test -z "$changes"
uuid=$(blkid -s UUID -o value /dev/vdd)
test -n "$uuid"
printf "UUID=%s /home/neko ext4 nodev,nosuid,discard 0 2\n" "$uuid" >> /etc/fstab
umount /mnt/neko-home-import
systemctl daemon-reload
mount /home/neko
systemctl start lightdm.service
'
cd "$HOME"
'''

# These commands are sent only through the serial port of the discarded VM.
MOUNT_DATA = r'''
test "$(id -u)" = 1000
test "$(ls -1 /sys/class/net)" = lo
test "$(cat /sys/block/@DEV@/ro)" = 0
test "$(cat /sys/block/@DEV@/size)" = @SECTORS@
printf 'neko\n' | sudo -S -p '' true
test "$(sudo -n blkid -s LABEL -o value /dev/@DEV@)" = NEKOPROFILES
@SEED@
test "$(findmnt -n -o SOURCE /home/neko)" = /dev/@DEV@
test "$(findmnt -n -o FSTYPE /home/neko)" = ext4
test "$(stat -c %u "$HOME")" = 1000
test "$(stat -c %d "$HOME")" != "$(stat -c %d /)"
'''

CHECK_PROFILES = r'''
base="$HOME/.local/share/nekoos/windows"
test -d "$base" && test ! -L "$base"
test "$(stat -c %u "$base")" = 1000
test "$(stat -c %d "$base")" = "$(stat -c %d "$HOME")"
test "$(stat -c %d "$base")" != "$(stat -c %d /)"
'''

PREPARE = r'''
test "$(cat /sys/block/vdb/ro)" = 1
test "$(cat /sys/block/vdc/ro)" = 1
test -z "$(ls -A /mnt/center)"
test -z "$(ls -A /mnt/packages)"
printf 'neko\n' | sudo -S -p '' true
sudo -n mount -t ext4 -o ro,nosuid,nodev,noexec,noload /dev/vdb /mnt/center
sudo -n mount -t ext4 -o ro,nosuid,nodev,noexec,noload /dev/vdc /mnt/packages
cd /mnt/center
echo '@ANCHOR@  checksums' | sha256sum -c -
sha256sum -c checksums
cd /mnt/packages
echo '@PACKAGE@  checksums' | sha256sum -c -
sha256sum -c checksums
cd /mnt/center
test "$(cat /var/lib/nekoos-windows-preview.receipt)" = '@PREVIOUS@'
test "$(pacman -Q neko-windows)" = 'neko-windows 0.1.0-1'
pacman -Qkk neko-windows
LC_ALL=C pacman -Q | grep -v '^neko-windows ' > "$HOME/.preview-others"
sha256sum "$HOME/.config/mimeapps.list" > "$HOME/.preview-handlers"
# An authenticated test centre supplies the reviewed pair of releases.
# Pacman itself will install only the new neko-windows archive.
sudo -n install -m 0755 windows-control "$dir/"
cmp windows-defaults "$defs"
cmp panel.py "$dir/windows-panel.py"
cmp org.nekoos.windows.policy /usr/share/polkit-1/actions/org.nekoos.windows.policy
sudo -n install -m 0644 release.tsv release.tsv.sig authority.gpg "$anchor/"
sudo -n install -m 0644 /mnt/packages/neko-windows-*.pkg.tar.zst* "$media/"
cd "$HOME"
pkaction --action-id org.nekoos.windows.upgrade --verbose | grep -F 'auth_admin'
state upgrade
grep -Fxq 'version=0.1.0-2' "$plan"
test "$("$defs" status | grep -c '=true$')" = 3
check_ring
'''

DENIALS = r'''
printf 'neko\n' | sudo -S -p '' true
state upgrade
# A valid ticket authorizes neither a reinstall nor removal.
if sudo -n "$bin" disable "$token"; then exit 1; fi
if sudo -n "$bin" enable "$token"; then exit 1; fi
if sudo -n "$bin" upgrade "$(printf '%064d' 0)"; then exit 1; fi
if sudo -n flock -x /run/nekoos-apps.lock "$bin" upgrade "$token"; then exit 1; fi
receipt=/var/lib/nekoos-windows-preview.receipt
test "$(cat "$receipt")" = '@PREVIOUS@'
sudo -n cp -p "$receipt" /run/preview-approved
printf '%064d\n' 0 | sudo -n tee "$receipt" >/dev/null
if "$bin" status; then exit 1; fi
sudo -n cp -p /run/preview-approved "$receipt"
state upgrade
# First a signature over the wrong content, then a different archive signature.
archive='@APP@'
sudo -n install -m 0644 "$media/$archive.sig" "$anchor/release.tsv.sig"
if "$bin" status; then exit 1; fi
sudo -n install -m 0644 /mnt/center/release.tsv.sig "$anchor/"
state upgrade
sudo -n install -m 0644 "$anchor/release.tsv.sig" "$media/$archive.sig"
if result=$(sudo -n "$bin" upgrade "$token" 2>&1); then exit 1; fi
printf '%s\n' "$result" | grep -Fx 'windows-control: Проверьте подписанный комплект приложений Windows.'
sudo -n install -m 0644 "/mnt/packages/$archive.sig" "$media/"
state upgrade
test "$(findmnt -n -o SOURCE /)" = /dev/vda3
test "$(findmnt -n -o FSTYPE /)" = ext4
test "$(findmnt -n -o TARGET --target /var/tmp)" = /
need=$(sed -n 's/^needed=//p' "$plan")
free=$(sed -n 's/^available=//p' "$plan")
test "$need" -gt 1610612736
test "$free" -gt "$need"
pad=$(mktemp /var/tmp/.update-reserve.XXXXXXXX)
trap 'unlink -- "$pad"' EXIT
fallocate --length "$((free - need + 268435456))" -- "$pad"
state upgrade
left=$(sed -n 's/^available=//p' "$plan")
test "$left" -gt 1073741824 && test "$left" -lt "$need" || exit 1
if result=$(sudo -n "$bin" upgrade "$token" 2>&1); then exit 1; fi
printf '%s\n' "$result" | grep -Fx 'windows-control: Недостаточно места для пакетов и рабочего запаса.'
unlink -- "$pad"
trap - EXIT
state upgrade
test "$(sed -n 's/^available=//p' "$plan")" -gt "$need"
test "$(pacman -Q neko-windows)" = 'neko-windows 0.1.0-1'
test "$(cat "$receipt")" = '@PREVIOUS@'
sha256sum -c "$HOME/.preview-handlers"
LC_ALL=C pacman -Q | grep -v '^neko-windows ' | cmp "$HOME/.preview-others" -
check_ring
'''

CONFIRM = r'''
state upgrade
open_panel 'доступно обновление'
key ctrl+u
focus_title "$dialog"
'''

APPROVE = r'''
focus_title "$dialog"
key Tab space
# The agent advertises its toplevel before the password entry accepts
# input on the first request after a boot. Check the same active agent
# again after mapping, including while a game has a nested X server.
polkit_dialog
agent=$(xdotool getactivewindow)
sleep 1
test "$(xdotool getactivewindow)" = "$agent"
authorize_qa
for attempt in {1..35}; do
    test "$(xdotool getactivewindow)" = "$agent" || break
    sleep 1
done
if test "$(xdotool getactivewindow)" = "$agent"; then
    printf 'NEKO_UPGRADE_AUTH_NOT_CONFIRMED\n' >&2
    exit 1
fi
'''

FINISHED = r'''
wait_panel включено
close_panel
state enabled
test "$(cat /var/lib/nekoos-windows-preview.receipt)" = '@NEW@'
test ! -e /var/lib/nekoos-windows-preview.receipt.next
test "$(pacman -Q neko-windows)" = 'neko-windows 0.1.0-2'
test "$("$defs" status | grep -c '=true$')" = 3
pacman -Qkk neko-windows
LC_ALL=C pacman -Q | grep -v '^neko-windows ' | cmp "$HOME/.preview-others" -
test "$(grep -cF 'upgraded neko-windows (0.1.0-1 -> 0.1.0-2)' /var/log/pacman.log)" = 1
sha256sum -c "$HOME/.preview-handlers"
check_ring
'''

BUSY = r'''
state upgrade
printf 'neko\n' | sudo -S -p '' true
if result=$(sudo -n "$bin" upgrade "$token" 2>&1); then exit 1; fi
printf '%s\n' "$result" | grep -Fx 'windows-control: Закройте приложения Windows во всех сеансах.'
''' + CONFIRM + APPROVE + r'''
wait_panel 'доступно обновление'
state upgrade
check_ring
test "$(pacman -Q neko-windows)" = 'neko-windows 0.1.0-1'
sha256sum -c "$HOME/.preview-handlers"
printf 'NEKO_PREVIEW_SHOT busy-upgrade\n'
sleep 2
close_panel
'''

# A one-shot test hook on the interruption copy only. It stops pacman at
# a deterministic point after writing files but before control can commit
# the new receipt. QMP terminates that VM while the hook is waiting.
STOP_HOOK = r'''
printf 'neko\n' | sudo -S -p '' true
hook=/usr/share/libalpm/hooks/99-neko-test-interrupt.hook
test ! -e "$hook"
sudo -n tee "$hook" >/dev/null <<'HOOK'
[Trigger]
Operation = Upgrade
Type = Package
Target = neko-windows

[Action]
Description = Wait for the disposable update test
When = PostTransaction
Exec = /usr/bin/sleep 120
HOOK
test -z "$(pgrep -f '^/usr/bin/sleep 120$' || true)"
'''

INTERRUPT = r'''
for n in {1..120}; do
    if pgrep -f '^/usr/bin/sleep 120$'; then break; fi
    sleep 1
done
pgrep -f '^/usr/bin/sleep 120$'
test "$(cat /var/lib/nekoos-windows-preview.receipt)" = '@PREVIOUS@'
test "$(pacman -Q neko-windows)" = 'neko-windows 0.1.0-2'
if "$bin" status; then exit 1; fi
sha256sum -c "$HOME/.preview-handlers"
sync
pgrep -f '^/usr/bin/sleep 120$'
'''

DAMAGE = r'''
test "$(findmnt -n -o SOURCE /home/neko)" = /dev/vdd
test "$(ls -1 /sys/class/net)" = lo
shopt -s nullglob
slots=("$HOME"/.local/share/nekoos/windows/profiles/*/Save/slot.txt)
test "${#slots[@]}" = 2
for slot in "${slots[@]}"; do
    test -f "$slot" && test ! -L "$slot"
    if grep -Fxq 'Зима' "$slot"; then printf 'changed on candidate\n' > "$slot"; fi
done
'''

RESTORED = r'''
test ! -e /dev/vdc
state enabled
test "$(cat /var/lib/nekoos-windows-preview.receipt)" = '@PREVIOUS@'
test "$(pacman -Q neko-windows)" = 'neko-windows 0.1.0-1'
test "$("$defs" status | grep -c '=true$')" = 3
pacman -Qkk neko-windows
check_ring
open_panel включено
close_panel
'''

def sources():
    return {path: vm.sha256_file(vm.ROOT / path) for path in TOOLS}


def prepare(work, old, new, games, data):
    media = {}
    for key, directory, version in (('old', old, bundle.PREVIOUS), ('new', new, bundle.VERSION)):
        base = work / key
        stage = base / 'stage'
        stage.mkdir(parents=True, mode=0o700)
        prior = data['components']['old']['trust']['release.tsv'] if key == 'new' else ''
        details = bundle.stage(vm.ROOT, directory, stage, version=version, predecessor=prior)
        report.release(details, bundle.reviewed(vm.ROOT, version), verify_signature=True)
        data['components'][key] = details
        media[key] = (base, stage)
    new = data['components']['new']
    trust = media['old'][1] / 'trust'
    data['reference'] = preview.game.prepare(games, trust, vm.ROOT)
    observe = trust / 'observe'
    observe.mkdir()
    helpers = {**preview.HELPERS, 'upgrade.py': 'tools/arch_preview_upgrade_guest.py'}
    for name, source in helpers.items():
        shutil.copyfile(vm.ROOT / source, observe / name)
        require(vm.sha256_file(observe / name) == data['inputs'][source], 'Observer changed')
    (observe / 'busy.sh').write_text('set -euo pipefail\n' + vm.GUEST_HELPERS + '\n'
                                    + preview.common(new, upgrade=True) + BUSY)
    devices = {}
    for key, (base, stage) in media.items():
        anchor, proof = preview.media(base, stage, 'trust', '24M')
        payload, digest = preview.media(base, stage, 'packages', '112M')
        data['media'][key] = dict(anchor=proof, packages=digest)
        devices[key] = (anchor, payload)
    return devices


def pair(folder, parents, *, initial=False):
    folder.mkdir(mode=0o700)
    disks = {}
    for key, parent in parents.items():
        file = folder / (key + '.qcow2')
        if initial:
            vm.create_qcow(file, parent)
        else:
            subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', '-F', 'qcow2',
                            '-b', parent, file], check=True, timeout=30)
        require(not file.samefile(parent), 'Disposable overlays required')
        disks[key] = file
    return disks


def fingerprints(disks):
    return {name: vm.sha256_file(path) for name, path in disks.items()}


def capture(guest, target, label, shots, *, requested=False):
    if requested:
        guest.wait('NEKO_PREVIEW_SHOT ' + label)
    path = target / f'{PREFIX}-{label}.png'
    guest.qmp.screenshot(path)
    shots[label] = vm.sha256_file(path)


def observe(guest, name, phase, target, record):
    done = 'NEKO_UPGRADE_OBSERVED_' + name
    cmd = 'set -euo pipefail\n' + vm.GUEST_HELPERS + '\ndesktop_environment\n' + (
        f'python3 -IBu "$HOME/.preview-check/upgrade.py" {phase}\n' + vm.marker_command(done))
    marker = 'NEKO_PREVIEW_OBSERVATION '
    position = len([line for line in guest.content().splitlines() if line.startswith(marker)])
    guest.send('bash -c ' + shlex.quote(cmd) + ' || ' + vm.marker_command('ARCH_GUEST_FAILED'))
    for label in {'busy': ('busy-upgrade',), 'resume': ('menu', 'play-menu'),
                  'again': ('play-again',)}.get(phase, ()):
        capture(guest, target, label, record['captures'], requested=True)
    guest.wait(done)
    lines = [line[len(marker):] for line in guest.content().splitlines() if line.startswith(marker)]
    require(len(lines) == position + 1, 'Expected one new application observation')
    record['observations'][name] = vm.parse_json(lines[-1], 'Upgrade observation')
    record['checks'].append(name)


def boot(stage, disks, devices, data, logs, target, timeout):
    baseline, restored = stage == 'baseline', stage == 'restored'
    old, new = (data['components'][k] for k in ('old', 'new'))
    first, last = (detail['trust']['release.tsv'] for detail in (old, new))
    selected = 'old' if baseline else 'new'
    media = data['media'][selected]
    original, upgrade, installed = preview.common(old), preview.common(new, upgrade=True), preview.common(new)
    folder = disks['system'].parent
    socket = folder / 'q.sock'
    firmware = None if baseline else vm.uefi_firmware(folder)
    cmd = vm.qemu_command(disks['system'], 'grub', headless=True, qmp_path=socket,
                          firmware=firmware, offline=True, no_reboot=True)
    if not restored:
        for image in devices[selected]:
            cmd.extend(['-drive', f'file={str(image).replace(",", ",,")},format=raw,if=virtio,readonly=on'])
    drive = str(disks['data']).replace(',', ',,')
    cmd += ['-drive', f'file={drive},format=qcow2,if=virtio,discard=unmap']
    record = dict(boot='bios' if baseline else 'uefi', checks=[], captures={}, observations={})
    with vm.Guest(cmd, logs / f'{PREFIX}-{stage}.log', timeout=timeout) as guest:
        guest.wait_for_shell()
        guest.qmp = vm.QMP(socket)

        def step(name, script, *, shot=False):
            print('NEKO_UPGRADE_STEP', stage, name, flush=True)
            script = (script.replace('@PREVIOUS@', first).replace('@NEW@', last)
                      .replace('@BASE@', bundle.BASE).replace('@APP@', bundle.build.PKG)
                      .replace('@ANCHOR@', media['anchor']).replace('@PACKAGE@', media['packages']))
            guest.check(script, 'NEKO_UPGRADE_CHECK_' + name.upper())
            record['checks'].append(name)
            if shot:
                capture(guest, target, stage + '-' + name, record['captures'])

        def inspect(name, phase='inspect'):
            print('NEKO_UPGRADE_PROBE', stage, name, flush=True)
            observe(guest, name, phase, target, record)

        try:
            data_mount = (MOUNT_DATA.replace('@DEV@', 'vdb' if restored else 'vdd')
                          .replace('@SECTORS@', str(2048 * DATA_MIB)))
            if baseline:
                step('fresh', vm.DESKTOP_CHECK)
                step('data', data_mount.replace('@SEED@', IMPORT_HOME))
            step('desktop', vm.DESKTOP_CHECK)
            if not baseline:
                step('data', data_mount.replace('@SEED@', '') + CHECK_PROFILES)
            record['guest_storage'] = [vm.guest_storage(guest, stage + '-before')]
            if baseline:
                step('media', preview.MOUNT)
                step('cancel', original + preview.CANCEL)
                step('confirm', original + preview.CONFIRM)
                step('install', original + preview.INSTALL)
                step('associate', original + preview.ASSOCIATE)
                preview.play(guest, 'play', target, record, prefix=PREFIX)
                step('profiles', CHECK_PROFILES)
                inspect('baseline')
                record['guest_storage'].append(vm.guest_storage(guest, stage + '-after'))
            if restored:
                step('recover', original + RESTORED)
                inspect('restored')
                inspect('again', 'again')
            elif not baseline:
                inspect('before')
                step('prepare', upgrade + PREPARE)
                if stage == 'interrupted':
                    step('denials', upgrade + DENIALS)
                    inspect('busy', 'busy')
                    step('hook', STOP_HOOK)
                step('confirm', upgrade + CONFIRM, shot=stage == 'candidate')
                step('approve', upgrade + APPROVE)
                if stage == 'interrupted':
                    step('interrupted', upgrade + INTERRUPT)
                    record['guest_storage'].append(vm.guest_storage(guest, stage + '-after'))
                    guest.qmp.execute('quit')
                    require(guest.process.wait(timeout=15) == 0 and 'Power down' not in guest.content(),
                            'Unexpected shutdown at the interruption checkpoint')
                    record['shutdown'] = 'interrupted'
                    return record
                step('updated', installed + FINISHED)
                if stage == 'damaged':
                    step('damage', DAMAGE)
                inspect('after')
                if stage == 'candidate':
                    inspect('resume', 'resume')
            if not baseline:
                record['guest_storage'].append(vm.guest_storage(guest, stage + '-after'))
            guest.poweroff()
            record['shutdown'] = 'clean'
        except Exception:
            if guest.process.poll() is None:
                guest.qmp.screenshot(target / f'{PREFIX}-{stage}-failure.png')
            raise
    return record


def run(previous, folder, games, timeout):
    import windows_preview_upgrade_report as policy
    images, hashes, mode = vm.verify_images(vm.ROOT)
    require(mode == 'grub' and hashes['packages.lock'] == bundle.BASE, 'Need the original desktop image')
    logs = vm.safe_directory(vm.ROOT / 'build/logs', create=True)
    previews = vm.safe_directory(vm.ROOT / 'out/previews', create=True)
    path = logs / f'{PREFIX}-summary.json'
    data = dict(schema=1, suite='windows-preview-upgrade', inputs=sources(), images=hashes, result='incomplete',
                offline=True, acceleration=vm.acceleration()[1], records={}, components={}, media={})

    def save():
        with vm.open_guarded_log(path) as output:
            output.write(encode(data))

    save()
    with tempfile.TemporaryDirectory(prefix='wu-', dir=vm.ROOT / 'build') as name:
        work = Path(name)
        devices = prepare(work, previous, folder, games, data)
        data_template = work / 'profiles.img'
        subprocess.run(['mkfs.ext4', '-q', '-F', '-m', '0', '-E', 'root_owner=1000:1000',
                        '-L', 'NEKOPROFILES', data_template, f'{DATA_MIB}M'], check=True, timeout=60)
        template = dict(system=images / 'system-template.img', data=data_template)
        data['template'] = fingerprints(template)
        policy.inputs(data, check_sources=True, verify_signature=True)
        save()
        selected = {}
        for stage in STAGES:
            print('NEKO_UPGRADE_BOOT', stage, flush=True)
            parents = template if not selected else dict(selected['baseline'])
            if stage == 'restored':
                parents['data'] = selected['candidate']['data']
            parent = fingerprints(parents)
            require(parent == policy.parents(data, stage), 'Source changed before selecting the next pair')
            current = pair(work / stage, parents, initial=stage == 'baseline')
            item = boot(stage, current, devices, data, logs, previews, timeout)
            require(parent == fingerprints(parents) and data['inputs'] == sources()
                    and all(fingerprints(disks) == data['records'][key]['files'] for key, disks in selected.items()),
                    'A source disk or test input changed')
            item.update(files=fingerprints(current), parent=parent, allocated={
                key: file.stat().st_blocks * 512 for key, file in current.items()})
            data['records'][stage] = item
            save()
            decision = policy.decide(data, stage)
            if decision in ('baseline', 'activate', 'rollback'):
                selected[stage] = current
            item['decision'] = decision
            save()
            print('NEKO_UPGRADE_DECISION', stage, decision, flush=True)
        require(fingerprints(template) == data['template'] and vm.verify_images(vm.ROOT)[1] == hashes,
                'Reference changed during review')
    policy.summary(dict(data, result='passed'), check_sources=True, verify_signature=True)
    data['result'] = 'passed'
    save()
    print('NEKO_WINDOWS_PREVIEW_UPGRADE_PASSED', flush=True)
