"""Build the optional Windows file viewer and check launches from a disposable Xfce desktop."""
import io
import os
import shlex
import shutil
import subprocess
import time
import zipfile

import arch_vm as vm
from arch_windows_kit import require, digest

SOURCES = ('runner/formats.rs', 'runner/planner.rs', 'runner/qa-rules.tsv', 'runner/open.c',
           'runner/packages.rs', 'runner/setup.rs', 'runner/store.rs', 'runner/frame.c',
           'runner/game_tree.rs', 'runner/games.rs', 'runner/local.rs', 'runner/games-ui.c',
           'runner/install-ui.c', 'runner/viewer.h', 'runner/neko-windows-apps.desktop',
           'runner/neko-windows-open.desktop', 'Cargo.toml', 'Cargo.lock', 'probes/notice.wxs', 'probes/notice.txt')
TARGET = 'x86_64-unknown-linux-gnu'
ZIP = '2a3afe19c180f8373fa02ff00254d5394fec0349f5804e0ad2f6067854ff28ac'
ARCHIVER = 'c136b1467d669a725478a6110ebaaab3cb88a3d389dfa688e06173c066b76fcf'


def legacy(archive, dest):
    """Include just the specified console build and its original terms, never arbitrary archive members."""
    error = 'Expected the original 7-Zip 9.20 command line ZIP'
    require(vm.safe_regular(archive).st_size == 384846, error)
    fd = os.open(archive, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        original = stream.read(384847)
    require(digest(original) == ZIP, error)
    with zipfile.ZipFile(io.BytesIO(original)) as z:
        for name in ('7za.exe', 'license.txt', 'readme.txt'):
            require(z.getinfo(name).file_size <= 600000, 'Unexpected archive contents')
            data = z.read(name)
            if name == '7za.exe':
                require(digest(data) == ARCHIVER, 'Wrong archiver executable')
            with (dest / name).open('xb') as f:
                f.write(data)


def build(root, dest, work, archive):
    src = root / 'compat/windows'
    before = {name: vm.sha256_file(src / name) for name in SOURCES}
    if not shutil.which('cargo') or not shutil.which('wixl'):
        raise RuntimeError('The desktop check needs Cargo and wixl. See docs/windows-plan.md')
    # Never resolve versions or make Cargo downloads as part of a VM test.
    target = vm.safe_directory(root / 'build/arch/windows-target', create=True)
    common = ['--frozen', '--release', '--target', TARGET, '--target-dir', str(target), '-j', '2']
    env = dict(os.environ, CARGO_NET_OFFLINE='true')
    start = time.monotonic()
    subprocess.run(['cargo', 'build', *common], cwd=src, env=env, check=True, timeout=600)
    elapsed = round(1000 * (time.monotonic() - start))
    subprocess.run(['cargo', 'test', *common], cwd=src, env=env, check=True, timeout=600)
    shutil.copyfile(target / TARGET / 'release/neko', dest / 'neko')
    for item in ('open.c', 'frame.c', 'install-ui.c', 'games-ui.c', 'viewer.h', 'neko-windows-open.desktop',
                 'neko-windows-apps.desktop'):
        shutil.copyfile(src / 'runner' / item, dest / item)
    for arch in ('x86', 'x64'):
        subprocess.run(['wixl', '-a', arch, '-o', str(dest / f'notice-{arch}.msi'), 'notice.wxs'],
                       cwd=src / 'probes', check=True, timeout=30)
    if archive:
        legacy(archive, dest)
    shutil.copyfile(root / 'tools/arch_desktop_guest.py', dest.parent / 'viewer.py')
    require(before == {name: vm.sha256_file(src / name) for name in SOURCES}, 'Planner source changed')
    return {'sources': before, 'build_ms': elapsed, 'target': TARGET,
            'cargo': subprocess.check_output(['cargo', '-V'], text=True).strip(),
            'wixl': subprocess.check_output(['wixl', '--version'], text=True).strip(),
            'archive_sha256': ZIP if archive else None,
            'files': {p.name: {'size': p.stat().st_size, 'sha256': vm.sha256_file(p)} for p in sorted(dest.iterdir())}}


SETUP = r'''
test ! -e /usr/local/bin/neko-windows-open
test ! -e /usr/local/share/applications/neko-windows-open.desktop
cc -std=c17 -O2 -Wall -Wextra -Wformat=2 -Werror -fPIE -pie -Wl,-z,relro,-z,now \
   -fstack-protector-strong -D_FORTIFY_SOURCE=3 -o "$HOME/.neko-windows-open-build" /mnt/runner/open.c \
   /mnt/runner/frame.c /mnt/runner/install-ui.c /mnt/runner/games-ui.c $(pkg-config --cflags --libs gtk+-3.0 jansson x11)
desktop-file-validate /mnt/runner/neko-windows-open.desktop
sudo -n install -D -m 0755 "$HOME/.neko-windows-open-build" /usr/local/bin/neko-windows-open
sudo -n install -D -m 0644 /mnt/runner/neko-windows-open.desktop /usr/local/share/applications/neko-windows-open.desktop
sudo -n update-desktop-database /usr/local/share/applications
'''

CHECK = r'''
cmp "$HOME/.neko-windows-open-build" /usr/local/bin/neko-windows-open
cmp /mnt/runner/neko-windows-open.desktop /usr/local/share/applications/neko-windows-open.desktop
test ! -e /usr/bin/rustc
'''

MANAGER = r'''
test ! -e /usr/local/share/applications/neko-windows-apps.desktop
desktop-file-validate /mnt/runner/neko-windows-apps.desktop
sudo -n install -D -m 0644 /mnt/runner/neko-windows-apps.desktop /usr/local/share/applications/neko-windows-apps.desktop
sudo -n update-desktop-database /usr/local/share/applications
'''


def collect(guest, stage, previews):
    guest.check(CHECK, 'NEKO_VIEWER_INSTALLED')
    cmd = 'set -euo pipefail\n' + vm.GUEST_HELPERS + '\ndesktop_environment\n' + (
        f'python3 -IBu /mnt/viewer.py {stage}\n' + vm.marker_command('NEKO_VIEWER_COMPLETE'))
    guest.send('bash -c ' + shlex.quote(cmd) + ' || ' + vm.marker_command('ARCH_GUEST_FAILED'))
    if stage == 'install':
        guest.wait('NEKO_UNKNOWN_DIALOG')
        guest.qmp.screenshot(previews / 'arch-viewer-unknown.png')
        guest.qmp.key('esc')
        guest.wait('NEKO_CANCEL_DIALOG')
        guest.qmp.screenshot(previews / 'arch-viewer-cancel.png')
        guest.qmp.key('esc')
    guest.wait('NEKO_LAUNCH_DIALOG')
    guest.qmp.screenshot(previews / f'arch-viewer-{stage}.png')
    guest.qmp.key('ctrl-ret')
    guest.wait('NEKO_GAME_READY')
    if stage == 'install':
        for key in ('r', 'right', 'right', 'down', 's'):
            guest.qmp.key(key)
    guest.wait('NEKO_GAME_VERIFIED')
    guest.qmp.screenshot(previews / f'arch-game-{stage}.png')
    guest.qmp.key('alt-f4')
    guest.wait('NEKO_VIEWER_COMPLETE')
    return [dict(vm.parse_json(line.split(' ', 1)[1], 'Viewer event'), stage=stage)
            for line in guest.content().splitlines() if line.startswith('NEKO_WIN_EVENT ')]


def verify(events, reference, historical):
    require([e['stage'] for e in events] == ['install', 'reopen'], 'Both desktop sessions required')
    a, b = events
    for row in events:
        require(row['game'] == reference['samples']['x64']['save_sha256'] and row['offline']
                and row['original'] == reference['fixture']['binaries']['x64']['Game.exe']
                and row['double_click'] and row['no_chmod'] and row['loaded']
                and row['profile'] == a['profile'] and row['profile'].startswith('app-'),
                'Missing local game, file or menu evidence')
    require(all(a[k] for k in ('no_runtime', 'same_name', 'new_version', 'unknown', 'damaged', 'oversized',
                               'mismatch', 'symlink', 'fifo', 'no_launch', 'cancel', 'denied_after_change',
                               'denied_after_chmod', 'renamed', 'x86', 'installer', 'stale_token')),
            'Missing planning checks')
    require(a['msi'] == ['x86', 'x64'] and b['association_restored'], 'Missing MSI or association checks')
    require((a['archive'] == b['archive'] == ARCHIVER) if historical else
            (a['archive'] is None and b['archive'] is None), 'Incorrect legacy archive report')
