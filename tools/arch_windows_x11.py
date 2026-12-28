"""Verify the offline, windowed test installer and its private X11 boundary."""
import json
import os
import re
import shlex
import shutil
import subprocess

import arch_vm as vm
import arch_windows_kit as kit
from arch_windows_kit import require

INSTALL = r'''
test ! -e /usr/bin/Xephyr
sudo -n pacman --config /run/neko-win-qa.conf --noconfirm -U -- /mnt/window/*.pkg.tar.zst
LC_ALL=C pacman -Q | LC_ALL=C sort > "$HOME/windows-display"
test -z "$(comm -23 "$HOME/windows-after" "$HOME/windows-display")"
test "$(comm -13 "$HOME/windows-after" "$HOME/windows-display")" = "$(printf '%s\n' \
    'xcb-util-image 0.4.1-3' 'xcb-util-keysyms 0.4.1-5' 'xcb-util-renderutil 0.3.10-2' \
    'xcb-util-wm 0.4.2-2' 'xorg-server-xephyr 21.1.24-1')"
mv "$HOME/windows-display" "$HOME/windows-after"
'''

SOURCES = ('tools/arch_window_access_guest.py', 'tools/arch_windows_x11.py',
           'compat/windows/probes/grant.c', 'compat/windows/probes/boundary.c')
CHECKS = ('loopback_private', 'session_hidden', 'only_loopback', 'no_devices', 'no_session_env',
          'private_display', 'outer_windows_blocked', 'outer_input_blocked', 'outer_clipboard_blocked',
          'inner_input_and_selection', 'drive_c', 'drive_z', 'netns_distinct', 'session_removed')


def prepare(root, dest):
    folder = dest / 'window'
    folder.mkdir()
    kit.packages(root, folder, display=True)
    inputs = {path: vm.sha256_file(root / path) for path in SOURCES}
    cc = os.environ.get('WINCC', 'x86_64-w64-mingw32-gcc')
    hashes = {}
    for version in (1, 2):
        exe = folder / f'Setup{version}.exe'
        subprocess.run([cc, '-std=c17', f'-DFIXTURE_VERSION={version}', '-Wall', '-Wextra', '-Werror',
                        '-municode', '-Wl,--no-insert-timestamp', '-s', '-O2', '-o', str(exe),
                        str(root / 'compat/windows/probes/grant.c'), '-luser32'], check=True, timeout=90)
        kit.check_pe(exe.read_bytes(), 'x64', 'Setup.exe')
        hashes[exe.name] = vm.sha256_file(exe)
    shutil.copyfile(root / 'compat/windows/probes/boundary.c', folder / 'boundary.c')
    shutil.copyfile(root / 'tools/arch_window_access_guest.py', folder / 'exercise.py')
    require(inputs == {path: vm.sha256_file(root / path) for path in SOURCES}, 'Inputs changed during build')
    return {'programs': hashes, 'sources': inputs}


def collect(guest, stage, previews):
    require(stage in ('install', 'reopen'), 'Unknown test stage')
    cmd = 'set -euo pipefail\n' + vm.GUEST_HELPERS + '\ndesktop_environment\n' + (
        f'python3 -IBu /mnt/window/exercise.py {stage}\n' + vm.marker_command('NEKO_X11_COMPLETE'))
    guest.send('bash -c ' + shlex.quote(cmd) + ' || ' + vm.marker_command('ARCH_GUEST_FAILED'))
    if stage == 'install':
        guest.wait('NEKO_X11_DIALOG grant cancel')
        guest.qmp.screenshot(previews / 'arch-project-dialog.png')
        guest.wait('NEKO_X11_WIZARD cancel')
        guest.wait('NEKO_X11_WIZARD install')
    else:
        guest.wait('NEKO_X11_DIALOG upgrade cancel')
        guest.qmp.screenshot(previews / 'arch-project-permissions.png')
        guest.wait('NEKO_X11_WIZARD upgrade')
    guest.qmp.screenshot(previews / f'arch-project-{stage}.png')
    guest.wait('NEKO_X11_COMPLETE')
    events = [vm.parse_json(line.split(' ', 1)[1], 'Window access event') for line in guest.content().splitlines()
              if line.startswith('NEKO_WIN_EVENT ')]
    require(len(events) == 1, 'Expected one window access event')
    return events


def expected(programs):
    require(set(programs) == {'Setup1.exe', 'Setup2.exe'} and len(set(programs.values())) == 2
            and all(re.fullmatch('[a-f0-9]{64}', value) for value in programs.values()), 'Invalid test versions')

    def test(stage, version, roles):
        grant = stage != 'menu'
        actors = [dict(actor=role, version=version, read=grant, nested=grant, exists=grant,
                       write=False, sibling=False, links=False, devices=False, session=False, drives=True,
                       environment=False) for role in roles]
        return dict(stage=stage, actors=actors, folder_read=grant, checks=dict.fromkeys(CHECKS, True),
                    win32=1223 if stage == 'cancel' else 0,
                    installed_sha256=None if stage == 'cancel' else programs[f'Setup{version}.exe'])

    chain = ('installer', 'application', 'child')
    base = dict(uid=1000, controls_passed=True, original_files_unchanged=True)
    return [dict(base, stage='install', actions=['busy-display-refused', 'cancel-grant', 'cancel-wizard', 'install'],
                 rows=[test('cancel', 1, chain[:1]), test('install', 1, chain)]),
            dict(base, stage='reopen', actions=['reopen', 'deny-network', 'upgrade', 'revoke-folder', 'gtk-launch'],
                 rows=[test('upgrade', 2, chain), test('menu', 2, chain[1:])])]


def verify(data):
    bundle = data['runner']['window_access']
    require(data['boots'] == ['bios', 'uefi'] and data['remote'] is False
            and data['windows_guest'] == 'not-tested'
            and data['execution'] == 'NekoOS on QEMU, local Wine, network disabled'
            and data['qa_packages'] == {name: sha for name, _, sha in
                                        [*kit.PACKAGES.values(), *kit.DISPLAY_PACKAGES.values()]},
            'Wrong guest, package set or boot sequence')
    # Unlike Python equality, canonical JSON distinguishes 0/1 from false/true.
    required = json.dumps(expected(bundle['programs']), sort_keys=True)
    for field in ('expected', 'events'):
        require(json.dumps(data[field], sort_keys=True) == required, 'Incomplete or inconsistent window access checks')
