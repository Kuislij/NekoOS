#!/usr/bin/env python3
"""Exercise the installed app CLI using a temporary QEMU overlay and the current guest helpers."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import arch_vm as vm
from arch_inventories import check_template

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = Path('arch/airootfs/usr/local/lib/nekoos/apps')
CLIENT = {name: APP_DIR / name for name in ('neko_apps.py', 'arch_app.py', 'neko_access.py', 'neko_session.py',
                                            'catalog.json')}
CLIENT['neko-apps'] = Path('arch/airootfs/usr/local/bin/neko-apps')
INPUTS = [*CLIENT.values(), Path('tools/arch_vm.py'), Path('tools/arch_apps_test.py')]

DELIVER = r'''
test "$(id -u)" = 1000
sudo -k
printf 'neko\n' | sudo -S -p '' /usr/bin/mount -o ro,nosuid,nodev,noexec /dev/vdb /mnt
sudo -n /usr/bin/install -d -m 755 /usr/local/lib/nekoos/apps
sudo -n /usr/bin/install -m 644 /mnt/{neko_apps.py,arch_app.py,neko_access.py,neko_session.py,catalog.json} /usr/local/lib/nekoos/apps/
sudo -n /usr/bin/install -m 755 /mnt/neko-apps /usr/local/bin/neko-apps
sudo -n /usr/bin/umount /mnt
'''

SETUP = r'''
sudo -k
printf 'neko\n' | sudo -S -p '' /usr/bin/id -u
systemd-detect-virt --vm
findmnt -n -o SOURCE,FSTYPE /
sha256sum /var/lib/pacman/sync/{core,extra}.db
LC_ALL=C pacman -Q > "$HOME/before.list"
LC_ALL=C pacman -Qqe > "$HOME/explicit.list"
sha256sum "$HOME/before.list"
test ! -e /usr/bin/ristretto
scratch=$(mktemp -d)
printf 'NekoOS text\n' > "$scratch/selected.txt"
printf 'control\n' > "$scratch/private"
test "$(HOME="$scratch" neko-apps preview "$scratch/selected.txt")" = 'NekoOS text'
HOME="$scratch" NEKO_TEST_SECRET=private-value neko-apps access org.nekoos.TextPreview --check --json |
    python3 -c 'import json,sys; v=json.load(sys.stdin)["verified"]; assert v["granted"]["readonly"] and v["granted"]["controls_hidden"] and v["revoked"]["absent"]'
neko-apps access org.xfce.Thunar --json |
    python3 -c 'import json,sys; v=json.load(sys.stdin); assert v["verified"] is None and v["allowed"]["clipboard"] == "user-permissions"'
if neko-apps plan org.xfce.Thunar --deny clipboard; then false; fi
test "$(cat "$scratch/private")" = control
test ! -e "$scratch/.config"
neko-apps search ristretto --json | python3 -c 'import json,sys; assert json.load(sys.stdin)["results"][0]["id"] == "org.xfce.ristretto"'
neko-apps install org.xfce.ristretto --json | tee "$HOME/preview.json"
python3 -c 'import json; d=json.load(open("preview.json")); assert d["change"] and not d["applied"] and d["download_bytes"]==275178 and d["extra_packages"]==[]'
test ! -e /usr/bin/ristretto
helper=/usr/local/lib/nekoos/apps/arch_app.py
if printf broken | sudo -n /usr/bin/python3 -IB "$helper" install; then false; fi
if sudo -n /usr/bin/python3 -IB "$helper" arbitrary </dev/null; then false; fi
if neko-apps install org.mozilla.firefox --confirm; then false; fi
test ! -e /var/lib/pacman/db.lck
sudo -n /usr/bin/touch /var/lib/pacman/db.lck
if neko-apps install org.xfce.ristretto --confirm; then false; fi
sudo -n /usr/bin/unlink /var/lib/pacman/db.lck
LC_ALL=C pacman -Q | cmp "$HOME/before.list" -
'''

COLLISION = r'''
test ! -e /usr/bin/ristretto
printf 'keep\n' | sudo -n /usr/bin/tee /usr/bin/ristretto >/dev/null
if neko-apps install org.xfce.ristretto --confirm 2>&1 | tee "$HOME/conflict.log"; then false; fi
grep -F '/usr/bin/ristretto exists in filesystem' "$HOME/conflict.log"
test "$(cat /usr/bin/ristretto)" = keep
LC_ALL=C pacman -Q | cmp "$HOME/before.list" -
sudo -n /usr/bin/unlink /usr/bin/ristretto
'''

INTERRUPT = r'''
sudo -n install -dm755 /etc/pacman.d/hooks
sudo -n tee /etc/pacman.d/hooks/00-neko-qa-stop.hook >/dev/null <<'HOOK'
[Trigger]
Operation = Install
Type = Package
Target = ristretto
[Action]
Description = Test a failed Ristretto write
When = PreTransaction
Exec = /usr/bin/bash /run/neko-qa-write
AbortOnFail
HOOK
sudo -n tee /run/neko-qa-write >/dev/null <<'LIMIT'
set -eu
readlink /proc/$PPID/exe
test "$(readlink /proc/$PPID/exe)" = /usr/bin/pacman
prlimit --pid "$PPID" --core=0 --fsize=131072
echo NEKO_ALPM_LIMIT_APPLIED
LIMIT
if neko-apps install org.xfce.ristretto --confirm 2>&1 | tee "$HOME/partial.log"; then false; fi
grep -F NEKO_ALPM_LIMIT_APPLIED "$HOME/partial.log"
sudo -n /usr/bin/unlink /etc/pacman.d/hooks/00-neko-qa-stop.hook
test /var/lib/pacman/db.lck -ef /var/lib/pacman/nekoos-ristretto.installing
test "$(stat -c %s /usr/bin/ristretto)" = 131072
test ! -e /var/lib/pacman/local/ristretto-0.14.0-1/desc
'''

INSTALL = r'''
sudo -k
printf 'neko\n' | sudo -S -p '' /usr/bin/id -u
neko-apps install org.xfce.ristretto --json | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["recovery"] and not d["applied"]'
test "$(stat -c %s /usr/bin/ristretto)" = 131072
echo 'NEKO_APPS_RECOVERY_PREVIEW_OK'
printf keep | sudo -n /usr/bin/tee -a /usr/bin/ristretto >/dev/null
if neko-apps install org.xfce.ristretto --confirm 2>&1 | tee "$HOME/modified.log"; then false; fi
grep -F '/usr/bin/ristretto изменилось' "$HOME/modified.log"
test "$(tail -c 4 /usr/bin/ristretto)" = keep
test /var/lib/pacman/db.lck -ef /var/lib/pacman/nekoos-ristretto.installing
sudo -n /usr/bin/truncate -s 131072 /usr/bin/ristretto
neko-apps install org.xfce.ristretto --confirm --json | tee "$HOME/installed.json"
python3 -c 'import json; d=json.load(open("installed.json")); assert d["applied"] and d["recovery"]'
test "$(stat -c %s /usr/bin/ristretto)" = 242400
test ! -e /var/lib/pacman/nekoos-ristretto.installing
test ! -e /var/lib/pacman/db.lck
LC_ALL=C pacman -Qk ristretto
test "$(pacman -Q ristretto)" = 'ristretto 0.14.0-1'
neko-apps install org.xfce.ristretto --confirm --json | python3 -c 'import json,sys; assert not json.load(sys.stdin)["change"]'
neko-apps list --json | python3 -c 'import json,sys; assert any(x["package"]=="ristretto" and x["version"]=="0.14.0-1" for x in json.load(sys.stdin)["installed"])'
desktop_environment
neko-apps open org.xfce.ristretto
attempt=0
until wmctrl -lx | grep -i ristretto; do
    attempt=$((attempt+1)); test "$attempt" -lt 60; sleep 1
done
mkdir -p "$HOME/Pictures"
cp /usr/share/icons/hicolor/48x48/apps/ristretto.png "$HOME/Pictures/neko-test.png" 2>/dev/null ||
    cp "$(find /usr/share/icons -iname '*.png' -type f -print -quit)" "$HOME/Pictures/neko-test.png"
sha256sum "$HOME/Pictures/neko-test.png" > "$HOME/picture.sha"
'''

OPEN_AGAIN = r'''
desktop_environment
test "$(ls -1 /sys/class/net)" = lo
test "$(pacman -Q ristretto)" = 'ristretto 0.14.0-1'
sha256sum -c "$HOME/picture.sha"
gio launch /usr/share/applications/org.xfce.ristretto.desktop "$HOME/Pictures/neko-test.png"
attempt=0
until wmctrl -lx | grep -i ristretto | grep -F 'neko-test.png'; do
    attempt=$((attempt+1)); test "$attempt" -lt 60; sleep 1
done
'''

REMOVE = r'''
desktop_environment
wmctrl -xc ristretto
attempt=0
while pgrep -u 1000 -x ristretto >/dev/null; do
    attempt=$((attempt+1)); test "$attempt" -lt 30; sleep 1
done
sudo -k
# Cancel the actual sudo authentication dialog on a new controlling PTY.
python3 - <<'PY'
import os, pty, select, time
pid, tty = pty.fork()
if pid == 0:
    os.environ['NEKO_TEST_SECRET'] = 'private-value'
    os.execl('/usr/local/bin/neko-apps', 'neko-apps', 'remove', 'org.xfce.ristretto', '--confirm')
end = time.monotonic() + 15
out = b''
try:
    while b'password' not in out.lower():
        if time.monotonic() > end:
            raise RuntimeError('No sudo prompt')
        if select.select([tty], [], [], 0.1)[0]:
            out += os.read(tty, 2048)
    os.write(tty, b'\x03')
    while time.monotonic() < end:
        finished, status = os.waitpid(pid, os.WNOHANG)
        if finished:
            assert os.waitstatus_to_exitcode(status) != 0
            break
        time.sleep(0.1)
    else:
        raise RuntimeError('Authorization was not cancelled')
finally:
    os.close(tty)
PY
test "$(pacman -Q ristretto)" = 'ristretto 0.14.0-1'
test ! -e /var/lib/pacman/db.lck
printf 'neko\n' | sudo -S -p '' /usr/bin/id -u
sudo -n journalctl -b -t neko-apps -o cat --no-pager > "$HOME/transaction.log"
grep -Fx 'package=ristretto operation=remove result=aborted' "$HOME/transaction.log"
if grep -Ev '^package=ristretto operation=remove result=(started|aborted)$' "$HOME/transaction.log"; then false; fi
neko-apps remove org.xfce.ristretto --json | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["change"] and not d["applied"]'
test -x /usr/bin/ristretto
neko-apps remove org.xfce.ristretto --confirm
test ! -e /usr/bin/ristretto
test ! -e /usr/share/applications/org.xfce.ristretto.desktop
if neko-apps open org.xfce.ristretto; then false; fi
sha256sum -c "$HOME/picture.sha"
LC_ALL=C pacman -Q | cmp "$HOME/before.list" -
LC_ALL=C pacman -Qqe | cmp "$HOME/explicit.list" -
'''


def inputs(root):
    return {str(p): vm.sha256_file(root / p) for p in INPUTS}


def client_medium(root, work):
    payload = work / 'files'
    payload.mkdir()
    for filename, path in CLIENT.items():
        (payload / filename).write_bytes(vm.read_regular(root / path))
    media = work / 'client.img'
    subprocess.run(['mkfs.ext4', '-q', '-F', '-d', str(payload), str(media), '16M'], check=True)
    return ['-drive', f'file={str(media).replace(",", ",,")},format=raw,if=virtio,readonly=on']


def check(root, timeout, installed_client=False):
    if sys.platform != 'linux' or os.geteuid() == 0 or str(root).startswith('/mnt/'):
        raise RuntimeError('Use a regular user in a native Linux workspace')
    logs = vm.safe_directory(root / 'build/logs', create=True)
    previews = vm.safe_directory(root / 'out/previews', create=True)
    report = logs / 'arch-apps-test-summary.json'
    with vm.open_guarded_log(report) as stream:
        stream.write(b'{"result":"running"}\n')
    images, hashes, mode = vm.verify_images(root)
    check_template(hashes['packages.lock'])
    if mode != 'grub':
        raise RuntimeError('This scenario requires a disk with GRUB')
    test_inputs = inputs(root)
    samples = []
    with tempfile.TemporaryDirectory(prefix='app-', dir=root / 'build') as name:
        work = Path(name)
        disk = work / 'system.qcow2'
        vm.create_qcow(disk, images / 'system-template.img')
        for tag in ('bios', 'retry', 'uefi'):
            qmp = work / (tag + '.sock')
            print(f'NEKO_APPS_TEST {tag}', flush=True)
            firmware = vm.uefi_firmware(work) if tag == 'uefi' else None
            cmd = vm.qemu_command(disk, mode, headless=True, qmp_path=qmp, firmware=firmware,
                                  offline=tag == 'uefi', no_reboot=True)
            if tag == 'bios' and not installed_client:
                cmd += client_medium(root, work)
            with vm.Guest(cmd, logs / f'arch-apps-{tag}.log', timeout=timeout) as guest:
                guest.wait_for_shell()
                guest.qmp = vm.QMP(qmp)
                guest.check(vm.DESKTOP_CHECK, 'NEKO_APPS_DESKTOP_READY')
                samples.append(vm.guest_storage(guest, tag + '-before'))
                if tag == 'bios':
                    if not installed_client:
                        guest.check(DELIVER, 'NEKO_APPS_CLIENT_READY')
                    checks = ''.join(f'echo "{test_inputs[str(path)]}  /{path.relative_to("arch/airootfs")}" | sha256sum -c -\n'
                                     for path in CLIENT.values())
                    guest.check(checks + SETUP, 'NEKO_APPS_PREVIEW_READY')
                    vm.check_network(guest)
                    guest.check(COLLISION, 'NEKO_APPS_CONFLICT_REFUSED')
                    guest.check(INTERRUPT, 'NEKO_APPS_INTERRUPTED_WRITE')
                elif tag == 'retry':
                    vm.check_network(guest)
                    guest.check(INSTALL, 'NEKO_APPS_INSTALL_READY')
                else:
                    guest.check(OPEN_AGAIN, 'NEKO_APPS_RESTART_READY')
                guest.qmp.screenshot(previews / f'arch-apps-{tag}.png')
                if tag == 'uefi':
                    samples.append(vm.guest_storage(guest, 'uefi-opened'))
                    guest.check(REMOVE, 'NEKO_APPS_REMOVED')
                samples.append(vm.guest_storage(guest, tag + '-after'))
                guest.poweroff()
    if test_inputs != inputs(root) or vm.sha256_file(images / 'system-template.img') != hashes['system-template.img']:
        raise RuntimeError('Application test inputs changed')
    summary = {'result': 'passed', 'inputs_sha256': test_inputs, 'base_sha256': hashes['system-template.img'],
               'guest_storage': samples, 'source': 'extra', 'package': 'ristretto 0.14.0-1', 'download_bytes': 275178,
               'preview_unchanged': True, 'invalid_input_refused': True, 'busy_refused': True,
               'installed_client': installed_client, 'conflicting_file_preserved': True,
               'preview_read_only_and_revoked': True, 'native_clipboard_filter': True,
               'cancelled_real_sudo_prompt': True, 'transaction_log_checked': True,
               'partial_write_bytes': 131072, 'modified_partial_file_preserved': True,
               'retried_after_reboot': True, 'installed_binary_bytes': 242400,
               'installed_and_opened_bios': True, 'reopened_file_offline_uefi': True,
               'removed_without_changing_explicit_packages_or_user_file': True}
    with vm.open_guarded_log(report) as stream:
        stream.write((json.dumps(summary, indent=2) + '\n').encode())
    print('NEKO_ARCH_APPS_TEST_PASSED')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--timeout', type=int, default=600)
    parser.add_argument('--installed-client', action='store_true', help='require the client already in the image')
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error('timeout must be positive')
    try:
        check(ROOT, args.timeout, args.installed_client)
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_ARCH_APPS_FAILED: {error}')
