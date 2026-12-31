"""Install the signed opt-in Windows component on a disposable disk through Xfce.

Only the reference image and approved local inputs are opened. The two
read-only devices deliver the test centre and package media separately.
"""
import argparse
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_center_test as center
import arch_preview_local as local
import arch_vm as vm
import arch_windows_kit as kit
import arch_windows_lantern as game
import windows_preview_bundle as bundle
from windows_desktop_build import require, encode

ROOT = vm.ROOT
HELPERS = {'integration.py': 'tools/arch_integration_guest.py', 'exercise.py': 'tools/arch_packages_guest.py',
           'archive.py': 'tools/arch_archive_guest.py', 'play.py': 'tools/arch_preview_guest.py'}
HARNESS = ('scripts/arch.sh', 'tools/arch_windows_preview.py', 'tools/arch_center_test.py', 'tools/arch_vm.py',
           'tools/arch_windows_lantern.py', *HELPERS.values())
CAPTURES = {'play': ('review', 'play-portable', 'wizard'), 'resume': ('menu', 'play-menu'), 'after-removal': ()}
CYCLE = {**CAPTURES, 'again': ('busy', 'play-again'), 'final': ()}

# All public credentials and input simulation below belong only to the
# throwaway development VM. No part of this harness goes into the package.
MOUNT = r'''
test "$(id -u)" = 1000
test "$(ls -1 /sys/class/net)" = lo
test "$(cat /sys/block/vdb/ro)" = 1
test "$(cat /sys/block/vdc/ro)" = 1
test ! -e /usr/local/lib/nekoos/apps/windows-control
test ! -e /usr/local/lib/nekoos/windows/neko
test ! -e /usr/bin/wine
test ! -e /usr/local/share/nekoos/windows-qa
test ! -e /usr/local/share/nekoos/windows-preview
test ! -e /var/cache/nekoos/windows-preview
test ! -e /usr/local/bin/neko-windows-open
printf 'neko\n' | sudo -S -p '' mkdir -m 755 /mnt/center /mnt/packages
sudo -n mount -t ext4 -o ro,nosuid,nodev,noexec,noload /dev/vdb /mnt/center
sudo -n mount -t ext4 -o ro,nosuid,nodev,noexec,noload /dev/vdc /mnt/packages
cd /mnt/center
echo '@ANCHOR@  checksums' | sha256sum -c -
sha256sum -c checksums
cd /mnt/packages
echo '@PACKAGE@  checksums' | sha256sum -c -
sha256sum -c checksums
cd "$HOME"
export LC_ALL=C
pacman -Q | sha256sum | grep -Fx '@BASE@  -'
sudo -n sha256sum /etc/pacman.d/gnupg/pubring.gpg > "$HOME/.preview-system-ring"
sudo -n install -d -m 0755 /usr/local/share/nekoos/windows-preview /var/cache/nekoos/windows-preview
cd /mnt/center
dir=/usr/local/lib/nekoos/apps
sudo -n install -m 0755 windows-control windows-defaults neko-apps-gtk "$dir/"
sudo -n install -m 0644 panel.py "$dir/windows-panel.py"
sudo -n install -m 0644 org.nekoos.windows.policy /usr/share/polkit-1/actions/
sudo -n install -m 0644 release.tsv release.tsv.sig authority.gpg /usr/local/share/nekoos/windows-preview/
sudo -n install -m 0644 /mnt/packages/*.pkg.tar.zst* /var/cache/nekoos/windows-preview/
cd "$HOME"
pkaction --action-id org.nekoos.windows.enable --verbose | grep -F 'auth_admin'
pkaction --action-id org.nekoos.windows.disable --verbose | grep -F 'auth_admin'
'''

ENV = center.UI + r'''
dir=/usr/local/lib/nekoos/apps
bin="$dir/windows-control"
defs="$dir/windows-defaults"
media=/var/cache/nekoos/windows-preview
anchor=/usr/local/share/nekoos/windows-preview
entry=/usr/local/share/applications/org.nekoos.Windows.desktop
plan="$XDG_RUNTIME_DIR/preview-status"
panel='Программы Windows'
dialog='Подтверждение изменения'
state() {
    "$bin" status | tee "$plan"
    grep -Fxq "state=$1" "$plan"
    grep -Fxq "bytes=@TOTAL@" "$plan"
    grep -Fxq "installed=@SIZE@" "$plan"
    grep -Fxq "release=@ROOT@" "$plan"
    token=$(sed -n 's/^ticket=//p' "$plan")
    test "$(printf '%s' "$token" | wc -c)" = 64
}
wait_panel() {
    local expected="$panel — $1" attempts=0 windows
    while :; do
        # The panel may change from checking to enabled between two wmctrl calls.
        # Evaluate success and failure against a single observation.
        windows=$(wmctrl -l) || windows=''
        if [[ $windows == *"$panel — ошибка проверки"* ]]; then wmctrl -lx; return 1; fi
        if [[ $windows == *"$expected"* ]]; then break; fi
        attempts=$((attempts + 1))
        if ((attempts > 6)) && [[ $windows == *"$panel — "* && $windows != *"$panel — проверка"* ]]; then
            wmctrl -lx; tail -25 /var/log/pacman.log; return 1
        fi
        if ((attempts > 250)); then wmctrl -lx; tail -25 /var/log/pacman.log; return 1; fi
        sleep 1
    done
    focus_title "$expected"
}
open_panel() {
    launch_catalog
    key ctrl+4
    wait_panel "$1"
}
close_panel() {
    key Escape
    focus_class Neko-apps-gtk
    key alt+F4
}
check_ring() {
    printf 'neko\n' | sudo -S -p '' sha256sum -c "$HOME/.preview-system-ring"
    test -z "$(find /run -maxdepth 1 -name 'neko-win-*' -print)"
}
services() {
    # Compare installed service definitions, independent of temporary session units.
    for level in --system --user; do
        LC_ALL=C systemctl "$level" --no-pager --no-legend list-unit-files --type=service |
            awk '$1 ~ /\.service$/ {print $1, $2}' | LC_ALL=C sort
    done
}
unchanged() {
    test ! -e /usr/bin/wine
    test ! -e "$entry"
    test ! -e /usr/local/bin/neko-windows-open
    test ! -e /var/lib/pacman/db.lck
    LC_ALL=C pacman -Q | sha256sum | grep -Fx '@BASE@  -'
}
'''

DENIALS = r'''
state disabled
services > "$HOME/.preview-services"
test -s "$HOME/.preview-services"
test ! -e /var/lib/nekoos-windows-preview.receipt
# Exercise the exact privileged entry point with invalid plans and damaged
# staging media. Do not edit the installed OS or skip signature validation.
printf 'neko\n' | sudo -S -p '' true
if sudo -n "$bin" enable "$(printf '%064d' 0)"; then exit 1; fi
if sudo -n "$bin" disable "$token"; then exit 1; fi
if sudo -n "$bin" enable "$token" /tmp; then exit 1; fi
if sudo -n flock -x /run/nekoos-apps.lock "$bin" enable "$token"; then exit 1; fi
unchanged
sudo -n install -m 0644 /dev/null "$anchor/release.tsv.sig"
if "$bin" status; then exit 1; fi
sudo -n install -m 0644 /mnt/center/release.tsv.sig "$anchor/"
state disabled
name='@APP@'
sudo -n install -m 0644 "$anchor/release.tsv.sig" "$media/$name.sig"
if sudo -n "$bin" enable "$token"; then exit 1; fi
unchanged
sudo -n install -m 0644 "/mnt/packages/$name.sig" "$media/"
sudo -n truncate -s 1024 "$media/$name"
if sudo -n "$bin" enable "$token"; then exit 1; fi
unchanged
sudo -n install -m 0644 "/mnt/packages/$name" "$media/"
test ! -e /var/lib/nekoos-windows-preview.receipt
check_ring
'''

SPACE = r'''
# Reserve blocks in an unprivileged file in the disposable ext4 guest. Do
# not write gigabytes or fill a volume. At least 1 GiB must remain available.
state disabled
test "$(findmnt -n -o TARGET --target "$HOME")" = /
test "$(findmnt -n -o SOURCE /)" = /dev/vda3
test "$(findmnt -n -o FSTYPE /)" = ext4
unchanged
need=$(sed -n 's/^needed=//p' "$plan")
free=$(sed -n 's/^available=//p' "$plan")
test "$need" -gt 1610612736
test "$free" -gt "$need"
pad=$(mktemp "$HOME/.preview-space.XXXXXXXX")
trap 'unlink -- "$pad"' EXIT
fallocate --length "$((free - need + 268435456))" -- "$pad"
state disabled
left=$(sed -n 's/^available=//p' "$plan")
test "$left" -gt 1073741824 && test "$left" -lt "$need" || exit 1
printf 'neko\n' | sudo -S -p '' true
if answer=$(sudo -n "$bin" enable "$token" 2>&1); then exit 1; fi
printf '%s\n' "$answer" | grep -Fx 'windows-control: Недостаточно места для пакетов и рабочего запаса.'
unchanged
check_ring
test ! -e /var/lib/nekoos-windows-preview.receipt
unlink -- "$pad"
trap - EXIT
state disabled
test "$(sed -n 's/^available=//p' "$plan")" -gt "$need"
'''

CANCEL = r'''
state disabled
"$defs" status > "$HOME/.preview-initial"
grep -Fxq application/x-msi=false "$HOME/.preview-initial"
grep -Fxq application/vnd.microsoft.portable-executable=false "$HOME/.preview-initial"
open_panel отключено
key ctrl+i
focus_title "$dialog"
key Escape
wait_panel отключено
key ctrl+i
focus_title "$dialog"
key Tab space
polkit_dialog
key Escape
wait_panel отключено
unchanged
check_ring
'''

CONFIRM = r'''
state disabled
focus_title "$panel — отключено"
key ctrl+i
focus_title "$dialog"
'''

INSTALL = r'''
focus_title "$dialog"
key Tab space
authorize_qa
wait_panel включено
state enabled
test -x /usr/local/bin/neko-windows-open
test -x /usr/local/lib/nekoos/windows/neko
test ! -e /usr/local/bin/neko
test -x /usr/bin/wine
test -x /usr/bin/Xephyr
test ! -e /usr/local/share/nekoos/windows-qa
test -f "$entry"
if grep -q '^MimeType=' "$entry"; then exit 1; fi
pacman -Qk neko-windows wine xorg-server-xephyr
cmp "$defs" /usr/local/lib/nekoos/windows/neko-windows-defaults
"$defs" status | cmp "$HOME/.preview-initial" -
check_ring
'''

ASSOCIATE = r'''
focus_title "$panel — включено"
key ctrl+e
wait_panel включено
"$defs" status > "$plan"
grep -Fxq application/vnd.microsoft.portable-executable=true "$plan"
grep -Fxq application/x-msi=false "$plan"
key ctrl+m
wait_panel включено
test "$("$defs" status | grep -c '=true$')" = 3
close_panel
state enabled
printf 'neko\n' | sudo -S -p '' true
if sudo -n flock -s /usr/local/share/nekoos/windows/local-enabled "$bin" disable "$token"; then exit 1; fi
state enabled
check_ring
'''

PROFILES = r'''
test "$(id -u)" = 1000
test "$(ls -1 /sys/class/net)" = lo
test -f "$HOME/.preview-system-ring"
test ! -e /home/visitor
if getent passwd visitor || getent passwd 1118; then exit 1; fi
printf 'neko\n' | sudo -S -p '' useradd -m -U -u 1118 -s /usr/bin/bash visitor
test "$(id -u visitor)" = 1118
test "$(id -nG visitor)" = visitor
# A second UID uses GIO with a clean environment. No desktop key or X
# connection from the first account is shared or required for this check.
second() {
    sudo -n runuser -u visitor -- env -i HOME=/home/visitor USER=visitor PATH=/usr/bin \
         XDG_CURRENT_DESKTOP=XFCE LC_ALL=C GIO_USE_VFS=local GSETTINGS_BACKEND=memory "$@"
}
second install -d -m 0700 /home/visitor/.config
second bash -ec 'printf "Visitor profile\n" > "$HOME/untouched.txt"; chmod 0600 "$HOME/untouched.txt"'
test ! -r /home/visitor/untouched.txt
second gio mime application/x-msi org.xfce.mousepad.desktop
second gio mime application/vnd.microsoft.portable-executable org.xfce.mousepad.desktop
second "$defs" status | tee "$plan"
test "$(grep -c '=false$' "$plan")" = 3
second "$defs" enable msi "$(sed -n 's/^version=//p' "$plan")"
second "$defs" status | grep -Fx 'application/x-msi=true'
second "$defs" status | grep -Fx 'application/vnd.microsoft.portable-executable=false'
test "$("$defs" status | grep -c '=true$')" = 3
second sha256sum /home/visitor/.config/mimeapps.list /home/visitor/untouched.txt > "$HOME/.preview-other"
'''

USERS_AGAIN = r'''
test "$(id -u visitor)" = 1118
second() {
    sudo -n runuser -u visitor -- env -i HOME=/home/visitor USER=visitor PATH=/usr/bin \
         XDG_CURRENT_DESKTOP=XFCE LC_ALL=C GIO_USE_VFS=local GSETTINGS_BACKEND=memory "$@"
}
printf 'neko\n' | sudo -S -p '' true
second sha256sum -c - < "$HOME/.preview-other"
test ! -r /home/visitor/untouched.txt
'''

EARLIER = USERS_AGAIN + r'''
second "$defs" status | grep -Fx 'application/x-msi=true'
second "$defs" status | grep -Fx 'application/vnd.microsoft.portable-executable=false'
test "$("$defs" status | grep -c '=true$')" = 3
# The caller makes a different choice after enabling the component.
gio mime application/x-msi org.xfce.mousepad.desktop
LC_ALL=C gio mime application/x-msi | sed -n '1p' | grep -F 'org.xfce.mousepad.desktop'
"$defs" status | grep -Fx 'application/x-msi=false'
'''

LATER = USERS_AGAIN + r'''
LC_ALL=C gio mime application/x-msi | sed -n '1p' | grep -F 'org.xfce.mousepad.desktop'
second gio mime application/x-msi | sed -n '1p' | grep -F 'org.xfce.mousepad.desktop'
second "$defs" status | grep -Fx 'application/x-msi=false'
test "$("$defs" status | grep -c '=false$')" = 3
# A missing .desktop file can hide an obsolete association until reinstall.
test -r "$HOME/.config/mimeapps.list"
if grep -F 'org.nekoos.Windows.desktop' "$HOME/.config/mimeapps.list"; then exit 1; fi
test ! -e /usr/local/share/nekoos/windows/local-enabled
test ! -e /usr/local/lib/nekoos/windows/neko
services | cmp "$HOME/.preview-services" -
for name in wineserver wine64 wine Xephyr; do
    if pgrep -x "$name"; then exit 1; fi
done
'''


REOPEN = r'''
test "$(ls -1 /sys/class/net)" = lo
test ! -e /dev/vdb
test ! -e /dev/vdc
state enabled
test "$("$defs" status | grep -c '=true$')" = 3
check_ring
open_panel включено
'''

REMOVE = r'''
focus_title "$panel — включено"
key ctrl+d
focus_title "$dialog"
key Tab space
authorize_qa
wait_panel отключено
state disabled
unchanged
test ! -e /var/lib/nekoos-windows-preview.receipt
test "$("$defs" status | grep -c '=false$')" = 3
check_ring
close_panel
'''

ENABLE_AGAIN = USERS_AGAIN + r'''
state disabled
test ! -e /dev/vdb
test ! -e /dev/vdc
test "$(ls -1 /sys/class/net)" = lo
"$defs" status > "$HOME/.preview-uninstalled"
open_panel отключено
key ctrl+i
focus_title "$dialog"
key Tab space
authorize_qa
wait_panel включено
state enabled
check_ring
pacman -Qk neko-windows wine xorg-server-xephyr
"$defs" status | cmp "$HOME/.preview-uninstalled" -
LC_ALL=C gio mime application/x-msi | sed -n '1p' | grep -F 'org.xfce.mousepad.desktop'
# The second account has retained its own earlier opt-in. The first
# account must explicitly choose EXE again, independently of MSI.
second "$defs" status | grep -Fx 'application/x-msi=true'
second "$defs" status | grep -Fx 'application/vnd.microsoft.portable-executable=false'
key ctrl+e
wait_panel включено
"$defs" status | tee "$plan"
test "$(grep -c '=true$' "$plan")" = 2
grep -Fxq application/x-msi=false "$plan"
'''

BUSY = r'''
# The game is visible and holding the shared lock. Require a specific
# refusal from the real controller AND try the ordinary GUI action.
state enabled
printf 'neko\n' | sudo -S -p '' true
if answer=$(sudo -n "$bin" disable "$token" 2>&1); then exit 1; fi
printf '%s\n' "$answer" | grep -Fx 'windows-control: Закройте приложения Windows во всех сеансах.'
open_panel включено
key ctrl+d
focus_title "$dialog"
key Tab space
authorize_qa
wait_panel включено
state enabled
check_ring
test "$(grep -c '=true$' < <("$defs" status))" = 2
printf 'NEKO_PREVIEW_SHOT busy\n'
sleep 2
close_panel
'''


def media(work, stage, name, size):
    container = work / name
    container.mkdir()
    return kit.pack(container, stage / name, size=size)


def sources(root):
    return {path: vm.sha256_file(root / path) for path in HARNESS}


def common(details, *, upgrade=False):
    rows = details['packages']
    amount = rows[bundle.COMPONENT]['bytes'] if upgrade else sum(row['bytes'] for row in rows.values())
    return (ENV.replace('@TOTAL@', str(amount))
            .replace('@SIZE@', str(sum(row['installed'] for row in rows.values())))
            .replace('@ROOT@', details['trust']['release.tsv']).replace('@BASE@', bundle.BASE))


def play(guest, stage, previews, data, *, prefix='arch-windows-preview'):
    prelude = ''
    if stage == 'play':
        prelude = r'''
mkdir -m 0700 "$HOME/.preview-check"
cp /mnt/center/observe/*.py /mnt/center/observe/busy.sh /mnt/center/lantern/reference.json "$HOME/.preview-check/"
'''
    marker = 'NEKO_PREVIEW_PLAY_' + stage + ' '
    done = 'NEKO_PREVIEW_DONE_' + stage
    command = 'set -euo pipefail\n' + vm.GUEST_HELPERS + '\ndesktop_environment\n' + prelude + (
        f'python3 -IBu "$HOME/.preview-check/play.py" {stage}\n' + vm.marker_command(done))
    guest.send('bash -c ' + shlex.quote(command) + ' || ' + vm.marker_command('ARCH_GUEST_FAILED'))
    for label in CYCLE[stage]:
        guest.wait('NEKO_PREVIEW_SHOT ' + label)
        path = previews / f'{prefix}-{label}.png'
        guest.qmp.screenshot(path)
        data['captures'][label] = vm.sha256_file(path)
        print('NEKO_PREVIEW_SHOT', label, flush=True)
    guest.wait(done)
    items = [vm.parse_json(line[len(marker):], 'Windows game progress') for line in guest.content().splitlines()
             if line.startswith(marker)]
    require(len(items) == 1, 'Expected one progress report per session')
    data.setdefault('games', {})[stage] = items[0]
    data['checks'].append(stage)


def verify_games(data):
    play, resume, removed = (data['games'][name] for name in CAPTURES)
    require(removed == dict(resume, events=[]), 'Changed progress after removal')
    again = data['games'].get('again')
    if data['schema'] == 2:
        require(again and data['games']['final'] == dict(again, events=[]), 'Changed progress after second removal')
    check_progress(data['reference'], play, resume, again)


LAUNCHES = {
    'play': [('portable', 'x86', '1.0', '1.2'), ('installed', 'x64', '1.0', '1.2')],
    'resume': [('folder', 'x64', '1.2', '2.3'), ('menu', 'x64', '2.3', '2.2'),
               ('portable-resumed', 'x86', '1.2', '2.3')],
    'again': [('again', 'x64', '2.2', '2.1'), ('archive-again', 'x86', '2.3', '2.2')],
    'busy': [('busy', 'x64', '1.2', '2.3')],
}


def save_digest(arch, end):
    return kit.digest(f'Lantern 1.0\n{game.SEASONS[arch]}\n{end.replace(".", " ")}\n'.encode())


def check_launches(reference, stage, events, profiles):
    require(len(events) == len(LAUNCHES[stage]), 'Incomplete launch sequence')
    for item, (case, arch, start, end) in zip(events, LAUNCHES[stage], strict=True):
        profile = profiles.setdefault(arch, item['profile'])
        require(vm.valid_digest(profile) and item['active_lock'] is True and item['private_session'] is True
                and item == dict(case=case, arch=arch, profile=profile,
                binary=reference['fixture']['binaries'][arch]['Game.exe'], before=start, after=end,
                save=save_digest(arch, end), private_session=True, active_lock=True), 'Different launch, boundary or save')


def check_progress(reference, play, resume, again):
    require(play['document'] == resume['document'] == kit.digest(b'Outside\n')
            and play['shortcut'] == resume['shortcut'] and vm.valid_digest(play['shortcut']),
            'Changed shortcut, document or save after removal')
    profiles = {}
    check_launches(reference, 'play', play['events'], profiles)
    check_launches(reference, 'resume', resume['events'], profiles)
    if again is not None:
        check_launches(reference, 'again', again['events'], profiles)
        require(again['document'] == resume['document'] and again['shortcut'] == resume['shortcut']
                and again['saves'] == sorted(e['save'] for e in again['events']),
                'Missing progress after reinstall or final removal')
    require(profiles['x86'] != profiles['x64']
            and play['saves'] == sorted(e['save'] for e in play['events'])
            and resume['saves'] == sorted(e['save'] for e in resume['events'][1:]),
            'Installed and portable progress not independently preserved')


def run(folder, timeout, games=None, samples=None):
    root = ROOT
    require(not (samples and games), 'The local and game tests require separate clean profiles')
    images, hashes, mode = vm.verify_images(root)
    require(mode == 'grub' and hashes['packages.lock'] == bundle.BASE, 'Need the original desktop image')
    logs = vm.safe_directory(root / 'build/logs', create=True)
    previews = vm.safe_directory(root / 'out/previews', create=True)
    summary = logs / 'arch-windows-preview-summary.json'
    data = dict(schema=2, suite='windows-preview', inputs=sources(root), images=hashes, result='incomplete',
                offline=True, acceleration=vm.acceleration()[1], boots=[], checks=[], captures={}, guest_storage=[])

    def save():
        with vm.open_guarded_log(summary) as log:
            log.write(encode(data))

    save()
    with tempfile.TemporaryDirectory(prefix='wp-', dir=root / 'build') as temp:
        work = Path(temp)
        stage = work / 'stage'
        stage.mkdir(mode=0o700)
        details = bundle.stage(root, folder, stage)
        data['component'] = details
        if samples:
            data['local'] = local.prepare(root, samples, stage / 'trust', work)
        if games:
            data['reference'] = game.prepare(games, stage / 'trust', root)
            observe = stage / 'trust/observe'
            observe.mkdir()
            (observe / 'busy.sh').write_text('set -euo pipefail\n' + vm.GUEST_HELPERS + '\n' + common(details) + BUSY)
            for name, source in HELPERS.items():
                shutil.copyfile(root / source, observe / name)
                require(vm.sha256_file(observe / name) == data['inputs'][source], 'Observer changed')
        anchor, key = media(work, stage, 'trust', '24M')
        payload, digest = media(work, stage, 'packages', '112M')
        data['media'] = dict(anchor=key, packages=digest)
        env = common(details)
        save()
        disk = work / 'system.qcow2'
        vm.create_qcow(disk, images / 'system-template.img')
        for label in ('bios', 'uefi'):
            print('NEKO_PREVIEW_BOOT', label, flush=True)
            socket = work / f'{label}.sock'
            firmware = vm.uefi_firmware(work) if label == 'uefi' else None
            cmd = vm.qemu_command(disk, mode, headless=True, qmp_path=socket,
                                  firmware=firmware, offline=True, no_reboot=True)
            if label == 'bios':
                for image in (anchor, payload):
                    cmd.extend(['-drive', f'file={str(image).replace(",", ",,")},format=raw,if=virtio,readonly=on'])
            with vm.Guest(cmd, logs / f'arch-windows-preview-{label}.log', timeout=timeout) as guest:
                guest.wait_for_shell()
                guest.qmp = vm.QMP(socket)

                def sample(name):
                    data['guest_storage'].append(vm.guest_storage(guest, label + '-' + name))

                def step(name, script, *, shot=False):
                    print('NEKO_PREVIEW_START', name, flush=True)
                    guest.check(script, 'NEKO_PREVIEW_CHECK_' + name.upper())
                    if shot:
                        item = previews / f'arch-windows-preview-{name}.png'
                        guest.qmp.screenshot(item)
                        data['captures'][name] = vm.sha256_file(item)
                    data['checks'].append(name)
                    save()
                    print('NEKO_PREVIEW_PASSED_STEP', name, flush=True)

                try:
                    step('desktop-' + label, vm.DESKTOP_CHECK)
                    sample('desktop')
                    if label == 'bios':
                        step('media', MOUNT.replace('@ANCHOR@', key).replace('@PACKAGE@', digest)
                             .replace('@BASE@', bundle.BASE))
                        sample('media')
                        step('denials', env + DENIALS.replace('@APP@', bundle.build.PKG))
                        step('low-space', env + SPACE)
                        step('cancel', env + CANCEL, shot=True)
                        step('confirm', env + CONFIRM, shot=True)
                        step('install', env + INSTALL, shot=True)
                        sample('installed')
                        step('associate', env + ASSOCIATE)
                        step('profiles', env + PROFILES)
                        if samples:
                            local.exercise(guest, 'install', previews, data['local'])
                            data['checks'].append('local-install')
                            save()
                        if games:
                            play(guest, 'play', previews, data)
                            save()
                        sample('used')
                    else:
                        step('reopen', env + REOPEN, shot=True)
                        if samples or games:
                            step('close', env + 'close_panel')
                            if samples:
                                local.exercise(guest, 'reopen', previews, data['local'])
                                data['checks'].append('local-reopen')
                                save()
                            else:
                                play(guest, 'resume', previews, data)
                            step('centre', env + 'open_panel включено')
                        sample('used')
                        step('user-choice', env + EARLIER)
                        step('remove', env + REMOVE)
                        step('user-restored', env + LATER)
                        sample('removed')
                        if games:
                            play(guest, 'after-removal', previews, data)
                        step('reinstall', env + ENABLE_AGAIN, shot=True)
                        sample('reinstalled')
                        if games:
                            step('second-close', env + 'close_panel')
                            play(guest, 'again', previews, data)
                            step('second-centre', env + 'open_panel включено')
                        step('second-remove', env + REMOVE)
                        step('services', env + LATER)
                        if samples:
                            step('documents', env + local.DOCUMENTS)
                            local.verify(data['local'], root, current=True)
                        if games:
                            play(guest, 'final', previews, data)
                            verify_games(data)
                        sample('final')
                    guest.poweroff()
                except Exception:
                    if guest.process.poll() is None:
                        guest.qmp.screenshot(previews / 'arch-windows-preview-failure.png')
                    raise
                data['boots'].append(label)
                save()
    require(sources(root) == data['inputs'] and vm.verify_images(root)[1] == hashes, 'Changed test inputs')
    data['result'] = 'passed'
    save()
    print('NEKO_WINDOWS_PREVIEW_PASSED', flush=True)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument('--package', required=True, type=Path, help='reviewed build directory on the Linux filesystem')
    scenario = cli.add_mutually_exclusive_group()
    scenario.add_argument('--games', type=Path, help='directory of the original Lantern test kit and reference results')
    scenario.add_argument('--local', type=Path, help='directory of the #83 kit with the original EXE builds')
    cli.add_argument('--upgrade-from', type=Path, help='previous approved package directory, requires --games')
    cli.add_argument('--timeout', type=int, default=900)
    args = cli.parse_args(argv)
    try:
        require(os.geteuid() and 120 <= args.timeout <= 3600, 'Use an ordinary Linux user and 120–3600 seconds')
        folder = args.package.absolute()
        require(folder.resolve() == folder and not str(folder).startswith('/mnt/'), 'Use a local Linux build')
        if args.upgrade_from:
            require(args.games is not None, 'The upgrade check requires --games')
            previous = args.upgrade_from.absolute()
            require(previous.resolve() == previous and not str(previous).startswith('/mnt/')
                    and previous != folder, 'Use distinct local Linux builds')
            import arch_preview_upgrade
            arch_preview_upgrade.run(previous, folder, args.games, args.timeout)
        else:
            run(folder, args.timeout, args.games, args.local)
        return 0
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print('NEKO_WINDOWS_PREVIEW_FAILED:', error, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
