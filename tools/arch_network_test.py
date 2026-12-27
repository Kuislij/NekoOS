#!/usr/bin/env python3
"""Check an actual document with and without connectivity, plus a failed graphical login."""
import hashlib
import json
from pathlib import Path
import tempfile

import arch_apps_test as apps
import arch_vm as vm

CASES = ('offline', 'site-down', 'online')
PAGE = 'Документ NekoOS сохраняется без сети.\n'
DIGEST = hashlib.sha256(PAGE.encode()).hexdigest()
READ = r'''
desktop_environment
test -O "$HOME/neko-network.txt"
echo "@DIGEST@  $HOME/neko-network.txt" | sha256sum -c -
nohup mousepad "$HOME/neko-network.txt" >"$HOME/.cache/network-editor.log" 2>&1 </dev/null &
attempt=0
until wmctrl -lx | grep -i mousepad | grep -F 'neko-network.txt'; do
    attempt=$((attempt + 1)); test "$attempt" -lt 60; sleep 1
done
wmctrl -a 'neko-network.txt'
'''.replace('@DIGEST@', DIGEST)
CREATE = r'''
test ! -e "$HOME/neko-network.txt"
printf '%s\n' 'Документ NekoOS сохраняется без сети.' > "$HOME/neko-network.txt"
'''
OFFLINE_INSTALL = r'''
test "$(ls -1 /sys/class/net)" = lo
test ! -e /usr/bin/ristretto
LC_ALL=C pacman -Q > "$HOME/before-offline"
if neko-apps install org.xfce.ristretto --confirm >"$HOME/no-route" 2>&1; then false; fi
grep -F 'Нет маршрута для загрузки пакета' "$HOME/no-route"
test ! -e /var/lib/pacman/db.lck
test ! -e /usr/bin/ristretto
LC_ALL=C pacman -Q | cmp "$HOME/before-offline" -
'''


def verify_case(name, result):
    if name == 'online':
        vm.require_network(result)
        return
    if name == 'offline':
        if result['ipv4_route'] != 'missing' or result['https'] != 'skipped':
            raise RuntimeError('Expected an offline desktop and no HTTP request')
    elif name == 'site-down':
        if (result['network_manager'] != 'active' or result['ipv4_route'] != 'present'
                or result['https'] != 'unavailable' or not result['curl_exit']):
            raise RuntimeError('Expected an active local network with an unreachable site')
    else:
        raise ValueError('Unknown network fixture')
    try:
        vm.require_network(result)
    except RuntimeError:
        return
    raise RuntimeError('A network failure passed the release gate')


def test_network(root, verified, timeout):
    images, hashes, mode = verified
    if mode != 'grub':
        raise RuntimeError('This test requires the GRUB image')
    logs = vm.safe_directory(root / 'build/logs', create=True)
    previews = vm.safe_directory(root / 'out/previews', create=True)
    report = logs / 'arch-network-summary.json'
    paths = [*apps.INPUTS, Path('tools/arch_network_test.py')]
    inputs = {str(p): vm.sha256_file(root / p) for p in paths}
    summary = {'result': 'running', 'system_sha256': hashes['system-template.img'],
               'inputs_sha256': inputs, 'document_sha256': DIGEST, 'boots': []}

    def save():
        with vm.open_guarded_log(report) as stream:
            stream.write((json.dumps(summary, indent=2) + '\n').encode())

    save()
    with tempfile.TemporaryDirectory(prefix='network-', dir=root / 'build') as name:
        work = Path(name)
        for case in CASES:
            disk = work / f'{case}.qcow2'
            vm.create_qcow(disk, images / 'system-template.img')
            # The final online reboot uses the very same root with LightDM masked.
            for number in range(1, 4 if case == 'online' else 3):
                tag = f'{case}-{number}'
                print(f'NEKO_NETWORK_TEST {tag}', flush=True)
                qmp = work / (tag + '.sock')
                cmd = vm.qemu_command(disk, mode, headless=True, qmp_path=qmp,
                                      no_reboot=True, offline=case == 'offline')
                if tag == 'offline-1':
                    cmd += apps.client_medium(root, work)
                with vm.Guest(cmd, logs / f'arch-network-{tag}.log', timeout=timeout) as guest:
                    guest.wait_for_shell()
                    guest.qmp = vm.QMP(qmp)
                    if number == 3:
                        result = vm.check_network(guest, strict=True)
                        try:
                            guest.check(vm.DESKTOP_CHECK, 'NEKO_UNEXPECTED_DESKTOP')
                        except RuntimeError:
                            lines = guest.content().splitlines()
                            if 'NEKO_DISPLAY_MANAGER_FAILED' not in lines or 'ARCH_GUEST_FAILED' not in lines:
                                raise
                        else:
                            raise RuntimeError('A masked LightDM was reported as ready')
                        entry = {'desktop': 'failed_as_expected', 'document': 'skipped'}
                    else:
                        guest.check(vm.DESKTOP_CHECK, 'NEKO_LOCAL_DESKTOP_READY')
                        result = vm.check_network(guest, blocked=case == 'site-down')
                        verify_case(case, result)
                        if tag == 'offline-1':
                            guest.check(apps.DELIVER + OFFLINE_INSTALL, 'NEKO_NO_ROUTE_REFUSED')
                            summary['offline_install_refused_without_changes'] = True
                        guest.check((CREATE if number == 1 else '') + READ, 'NEKO_LOCAL_DOCUMENT_READY')
                        guest.qmp.screenshot(previews / f'arch-network-{tag}.png')
                        entry = {'desktop': 'ready', 'document': 'created' if number == 1 else 'reopened'}
                        if tag == 'online-2':
                            guest.check("printf 'neko\\n' | sudo -S -p '' systemctl mask lightdm.service",
                                        'NEKO_NEXT_BOOT_WITHOUT_LOGIN')
                    guest.poweroff()
                    summary['boots'].append({'case': case, 'boot': number, **entry, **result})
                    save()
    if inputs != {str(p): vm.sha256_file(root / p) for p in paths} or (
            vm.sha256_file(images / 'system-template.img') != hashes['system-template.img']):
        raise RuntimeError('Desktop network test inputs changed')
    summary['result'] = 'passed'
    save()
    print('NEKO_ARCH_NETWORK_TEST_PASSED', flush=True)
