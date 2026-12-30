#!/usr/bin/env python3
"""Operate the packaged GTK catalog and the VM's own authentication agent."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import arch_apps_test as apps
import arch_vm as vm

ROOT = vm.ROOT
INPUTS = [*apps.INPUTS, apps.APP_DIR / 'catalog.c', apps.APP_DIR / 'build.sh',
          Path('arch/airootfs/usr/share/polkit-1/actions/org.nekoos.apps.policy'), Path('tools/arch_center_test.py')]

UI = r'''
desktop_environment
key() { xdotool key --clearmodifiers --delay 90 "$@"; sleep 0.3; }
focus_title() {
    local id desktop host title attempt=0
    while true; do
        while read -r id desktop host title; do
            if [[ "$title" == "$1" ]]; then
                wmctrl -ia "$id"
                sleep 0.4
                return 0
            fi
        done < <(wmctrl -l)
        attempt=$((attempt + 1)); test "$attempt" -le 150 || { wmctrl -lx; return 1; }
        sleep 0.25
    done
}
focus_class() {
    local attempt=0
    until wmctrl -xa "$1"; do
        attempt=$((attempt + 1)); test "$attempt" -le 120 || { wmctrl -lx; return 1; }
        sleep 0.25
    done
    sleep 0.4
}
launch_catalog() {
    # This route uses the interactive Xfce session with its polkit agent.
    local finder
    key alt+F2
    focus_class Xfce4-appfinder
    finder=$(xdotool getactivewindow)
    xdotool search --onlyvisible --class '^Xfce4-appfinder$' | grep -Fx "$finder"
    key ctrl+a
    xdotool type --delay 85 'neko-apps'
    test "$(xdotool getactivewindow)" = "$finder"
    key Return
    # The first Enter may just select /usr/local/bin/neko-apps in
    # Appfinder's completion list. Never send another Enter to a new window.
    sleep .8
    if test "$(xdotool getactivewindow)" = "$finder" &&
       xdotool search --onlyvisible --class '^Xfce4-appfinder$' | grep -Fx "$finder"; then
        xdotool key --window "$finder" Return
    fi
    focus_class Neko-apps-gtk
}
viewer() {
    focus_title 'Ristretto — Приложения NekoOS'
}
check_pin() {
    neko-apps plan org.xfce.ristretto --json --desktop | python3 -IB -c '
import json, sys
data = json.load(sys.stdin)
pin = data["pin"]
choice = data["selected"]
assert (choice["provider"], choice["package"], choice["package_version"]) == ("arch", "ristretto", "0.14.0-1")
assert bool(pin) == (sys.argv[1] == "yes")
if pin:
    assert pin["id"] == data["id"]
    assert all(value == choice[key] for key, value in pin.items() if key not in ("id", "format"))
' "$1"
}
plan_window() {
    key ctrl+i
    focus_title 'Подтверждение — Приложения NekoOS'
}
accept_plan() { key Tab space; }
polkit_dialog() {
    local attempt=0 id pid
    until id=$(xdotool getactivewindow) &&
          pid=$(xdotool getwindowpid "$id" 2>/dev/null) &&
          test "$(readlink -f "/proc/$pid/exe")" = /usr/lib/polkit-gnome/polkit-gnome-authentication-agent-1; do
        attempt=$((attempt+1)); test "$attempt" -le 300 || { wmctrl -lx; return 1; }; sleep 0.5
    done
    test "$(xdotool getactivewindow)" = "$id"
}
authorize_qa() {
    polkit_dialog
    # Public development image account in the disposable guest. No host input.
    xdotool type --delay 120 neko
    key Return
}
'''

LAUNCH = r'''
launch_catalog
sleep 1
key ctrl+f
xdotool type --delay 80 'ristretto'
viewer
'''

EMPTY = r'''
key ctrl+f
xdotool type --delay 20 'neko-no-matches'
key ctrl+p ctrl+i
test "$(xdotool getactivewindow getwindowname)" = 'Приложения NekoOS'
key ctrl+3
focus_title 'Обновления — Приложения NekoOS'
key ctrl+1
test "$(xdotool getactivewindow getwindowname)" = 'Приложения NekoOS'
key ctrl+f
xdotool type --delay 20 'ristretto'
viewer
check_pin no
test ! -e /usr/bin/ristretto
'''

PIN = r'''
check_pin no
key ctrl+p
focus_title 'Закрепить сборку — Приложения NekoOS'
key Return
viewer
check_pin no
key ctrl+p
focus_title 'Закрепить сборку — Приложения NekoOS'
accept_plan
viewer
check_pin yes
test ! -e /usr/bin/ristretto
'''

UNPIN = r'''
check_pin yes
key ctrl+p
focus_title 'Снять закрепление — Приложения NekoOS'
key Escape
viewer
check_pin yes
key ctrl+p
focus_title 'Снять закрепление — Приложения NekoOS'
accept_plan
viewer
check_pin no
test ! -e /usr/bin/ristretto
'''

CANCEL = r'''
test ! -e /usr/bin/ristretto
plan_window
key Escape
viewer
test ! -e /usr/bin/ristretto
test ! -e /var/lib/pacman/db.lck
'''

OFFLINE = r'''
plan_window
accept_plan
focus_title 'Действие не завершено'
test ! -e /usr/bin/ristretto
test ! -e /var/lib/pacman/db.lck
'''

AFTER = r'''
key Escape
viewer
key ctrl+3
focus_title 'Обновления — Приложения NekoOS'
'''

INSTALL = r'''
plan_window
accept_plan
authorize_qa
viewer
test "$(pacman -Q ristretto)" = 'ristretto 0.14.0-1'
test -e /usr/share/applications/org.xfce.ristretto.desktop
test ! -e /var/lib/pacman/db.lck
key ctrl+2
viewer
'''

OPEN = r'''
key ctrl+o
focus_class ristretto
test -x /usr/bin/ristretto
wmctrl -xc ristretto
attempt=0
while pgrep -u 1000 -x ristretto >/dev/null; do
    attempt=$((attempt+1)); test "$attempt" -lt 40; sleep 0.5
done
viewer
'''

CANCEL_AUTH = r'''
plan_window
accept_plan
polkit_dialog
key Escape
focus_title 'Действие не завершено'
test -x /usr/bin/ristretto
test ! -e /var/lib/pacman/db.lck
key Escape
viewer
'''

REMOVE = r'''
plan_window
accept_plan
authorize_qa
viewer
test ! -e /usr/bin/ristretto
test ! -e /usr/share/applications/org.xfce.ristretto.desktop
test ! -e /var/lib/pacman/db.lck
LC_ALL=C pacman -Q | cmp "$HOME/before-center" -
test "$(cat "$HOME/Documents/neko-center.txt")" = 'NekoOS document'
'''


def exercise(guest, name, previews):
    def stage(task, script, capture=False):
        print('NEKO_CENTER', name, task, flush=True)
        guest.check(UI + script, 'NEKO_CENTER_' + task.upper())
        if capture:
            guest.qmp.screenshot(previews / ('arch-center-' + task + '.png'))

    guest.check(vm.DESKTOP_CHECK, 'NEKO_CENTER_DESKTOP')
    if name == 'offline':
        stage('start', '''
mkdir -p "$HOME/Documents"
printf %s 'NekoOS document' > "$HOME/Documents/neko-center.txt"
LC_ALL=C pacman -Q > "$HOME/before-center"
test "$(ls -1 /sys/class/net)" = lo
pkaction --action-id org.nekoos.apps.install
pkaction --action-id org.nekoos.apps.remove
''')
    network = vm.check_network_with_retries(guest) if name == 'install' else None
    stage('launch', LAUNCH)
    if name == 'offline':
        stage('empty', EMPTY)

        def hardware(*keys):
            for key in keys:
                guest.qmp.key(key)
                time.sleep(0.28)

        # Send physical keys, not precomposed text. On the stock us,ru
        # layout the following two queries are "текст" and "фото".
        hardware('alt-shift', 'ctrl-f', 'n', 't', 'r', 'c', 'n')
        stage('russian_text', "focus_title 'Mousepad — Приложения NekoOS'\n")
        hardware('ctrl-f', 'a', 'j', 'n', 'j')
        stage('russian_photos', 'viewer\n', True)
        hardware('ctrl-i')
        stage('russian_shortcut', "focus_title 'Подтверждение — Приложения NekoOS'\n")
        hardware('esc', 'alt-shift')
        stage('english', 'viewer\n')
        stage('pinned', PIN, True)
        stage('preview', CANCEL, True)
        stage('offline', OFFLINE, True)
        stage('updates', AFTER, True)
    elif name == 'install':
        stage('saved_choice', 'check_pin yes\n')
        stage('plan', 'plan_window\n', True)
        stage('cancel', 'key Escape\nviewer\n')
        stage('installed', INSTALL, True)
        stage('installed_choice', 'check_pin yes\n')
        stage('opened', OPEN)
    else:
        stage('repeat', OPEN)
        stage('declined', CANCEL_AUTH)
        stage('removed', REMOVE, True)
        stage('unpinned', UNPIN, True)
    guest.check(UI + 'wmctrl -xc Neko-apps-gtk\n', 'NEKO_CENTER_CLOSED')
    return network


def run(timeout):
    images, hashes, mode = vm.verify_images(ROOT)
    apps.check_template(hashes['packages.lock'])
    if mode != 'grub':
        raise RuntimeError('The center test needs a GRUB disk image')
    logs = vm.safe_directory(ROOT / 'build/logs', create=True)
    previews = vm.safe_directory(ROOT / 'out/previews', create=True)
    report = logs / 'arch-center-summary.json'
    inputs = {str(p): vm.sha256_file(ROOT / p) for p in INPUTS}
    data = {'result': 'running', 'system_sha256': hashes['system-template.img'], 'inputs_sha256': inputs, 'boots': []}

    def save():
        with vm.open_guarded_log(report) as stream:
            stream.write((json.dumps(data, indent=2) + '\n').encode())

    save()
    with tempfile.TemporaryDirectory(prefix='center-', dir=ROOT / 'build') as name:
        work = Path(name)
        disk = work / 'system.qcow2'
        vm.create_qcow(disk, images / 'system-template.img')
        for tag in ('offline', 'install', 'remove'):
            qmp = work / (tag + '.sock')
            firmware = vm.uefi_firmware(work) if tag == 'remove' else None
            cmd = vm.qemu_command(disk, mode, headless=True, qmp_path=qmp, firmware=firmware,
                                  offline=tag != 'install', no_reboot=True)
            with vm.Guest(cmd, logs / f'arch-center-{tag}.log', timeout=timeout) as guest:
                guest.wait_for_shell()
                guest.qmp = vm.QMP(qmp)
                try:
                    checks = ''.join(f'echo "{inputs[str(p)]}  /{p.relative_to("arch/airootfs")}" | sha256sum -c -\n'
                                     for p in INPUTS if p.parts[0] == 'arch')
                    guest.check(checks, 'NEKO_CENTER_FILES')
                    network = exercise(guest, tag, previews)
                    if network is not None:
                        data['network'] = network
                except (RuntimeError, ValueError, OSError):
                    if guest.process.poll() is None:
                        guest.qmp.screenshot(previews / 'arch-center-failed.png')
                    raise
                guest.poweroff()
            data['boots'].append(tag)
            save()
    if any(vm.sha256_file(ROOT / p) != inputs[str(p)] for p in INPUTS):
        raise RuntimeError('App Center sources changed')
    if vm.sha256_file(images / 'system-template.img') != data['system_sha256']:
        raise RuntimeError('App Center base image changed')
    data.update(result='passed', viewer='ristretto 0.14.0-1', preflight_cancel=True, offline_retry=True,
                polkit_approved=True, polkit_cancelled=True, installed_filter=True, launched_before_and_after_reboot=True,
                updates_page=True, empty_filter_no_actions=True, restored_packages=True, user_document_preserved=True,
                pin={'id': 'org.xfce.ristretto', 'provider': 'arch', 'version': '0.14.0-1',
                     'default_cancel': True, 'after_install': True, 'after_remove': True, 'unpin': True},
                physical_keyboard_search=['ristretto', 'текст', 'фото'], shortcuts_in_russian=True)
    save()
    print('NEKO_CENTER_PASSED')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--timeout', type=int, default=540)
    args = parser.parse_args()
    if os.geteuid() == 0 or sys.platform != 'linux' or str(ROOT).startswith('/mnt/') or args.timeout < 1:
        parser.error('use the regular Linux user, native workspace and positive timeout')
    try:
        with vm.file_lock(ROOT / 'build/arch/.test.lock'), vm.file_lock(ROOT / 'build/arch/.build.lock', shared=True):
            run(args.timeout)
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_CENTER_FAILED: {error}')
