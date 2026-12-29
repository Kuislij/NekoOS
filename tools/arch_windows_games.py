"""Read-only setup media on boot 1, no media on boot 2. Only disposable Xfce users."""
import json
import re
import shlex
import shutil

import arch_vm as vm
import arch_windows_kit as kit
import arch_windows_lantern as game
from arch_windows_kit import require

ROOT = '/usr/local/share/nekoos/windows-qa'
HELPERS = {'session.py': 'compat/windows/runner/session.py',
           'boundary.py': 'tools/arch_window_access_guest.py',
           'game.py': 'tools/arch_games_guest.py',
           'exercise.py': 'tools/arch_packages_guest.py',
           'integration.py': 'tools/arch_integration_guest.py',
           'archive.py': 'tools/arch_archive_guest.py'}
INSTALL = r'''
target=/usr/local/share/nekoos/windows-qa
test ! -e "$target"
for file in /mnt/window/*.py /mnt/window/games-enabled /mnt/lantern/reference.json; do
    sudo -n install -D -m 0644 "$file" "$target/$(basename "$file")"
done
test ! -e "$target/catalog.json"
'''
SHOTS = {
    'install': ('archive', 'folder', 'plan', 'stale', 'spring', 'winter', 'missing', 'destination',
                'wizard', 'installed', 'progress'),
    'reopen': ('moved', 'appfinder', 'continue', 'remove'),
}


def prepare(root, dest):
    folder = dest / 'window'
    folder.mkdir()
    kit.packages(root, folder, display=True)
    for name, path in HELPERS.items():
        shutil.copyfile(root / path, folder / name)
        require(vm.sha256_file(root / path) == vm.sha256_file(folder / name), 'Unexpected test helper')
    (folder / 'games-enabled').write_bytes(b'NekoOS offline game test 1\n')
    installed = {name: vm.sha256_file(folder / name) for name in (*HELPERS, 'games-enabled')}
    installed['reference.json'] = vm.sha256_file(dest / 'lantern/reference.json')
    return {'installed': installed,
            'scripts': {name: vm.sha256_file(root / 'tools' / name) for name in
                        ('arch_windows_games.py', 'arch_windows_lantern.py', 'arch_windows_x11.py')},
            'archives': {a: vm.sha256_file(dest / 'lantern' / a / 'game.zip') for a in kit.ARCHES}}


def check(stage, info):
    require(stage in SHOTS, 'Unknown game stage')
    script = 'test "$(id -u)" = 1000\ntest "$(ls /sys/class/net)" = lo\n'
    if stage == 'reopen':
        script += 'test ! -e /dev/vdb\ntest ! -e /mnt/lantern\n'
    files = {f'{ROOT}/{name}': sha for name, sha in info['games']['installed'].items()}
    files['/usr/local/bin/neko'] = info['with_planner']['files']['neko']['sha256']
    files['/usr/local/lib/nekoos/windows/neko-win32.exe'] = info['base']['outputs']['neko-win32.exe']['sha256']
    for path, digest in files.items():
        script += 'echo ' + shlex.quote(f'{digest}  {path}') + ' | sha256sum -c -\n'
    return script


def collect(guest, stage, previews):
    require(stage in SHOTS, 'Invalid game stage')
    script = 'set -euo pipefail\n' + vm.GUEST_HELPERS + '\ndesktop_environment\n' + (
        f'python3 -IBu {ROOT}/game.py {stage}\n' + vm.marker_command('NEKO_PLAY_DONE_' + stage))
    guest.send('bash -c ' + shlex.quote(script) + ' || ' + vm.marker_command('ARCH_GUEST_FAILED'))
    captured = []
    for label in SHOTS[stage]:
        guest.wait('NEKO_PLAY_SHOT ' + label)
        guest.qmp.screenshot(previews / f'arch-play-{label}.png')
        captured.append(label)
        print('NEKO_GAME_STEP', label, flush=True)
    guest.wait('NEKO_PLAY_DONE_' + stage)
    marker = 'NEKO_PLAY_EVENT_' + stage + ' '
    events = [vm.parse_json(line[len(marker):], 'Game event') for line in guest.content().splitlines()
              if line.startswith(marker)]
    require(len(events) == 1 and events[0]['stage'] == stage, 'Expected one game session record')
    events[0]['previews'] = captured
    return events


def verify(data, ref):
    game.verify(ref, ref['fixture'])
    require(data['boots'] == ['bios', 'uefi'] and data['remote'] is False
            and data['execution'] == 'NekoOS on QEMU, local Wine, network disabled'
            and data['windows_guest'] == 'not-tested' and data['suite'] == game.SUITE
            and data['binaries'] == ref['fixture']['binaries']
            and data['reference_sha256'] == kit.digest(json.dumps(ref, ensure_ascii=False, indent=2).encode() + b'\n')
            and data['qa_packages'] == {n: sha for n, _, sha in (kit.PACKAGES | kit.DISPLAY_PACKAGES).values()},
            'Unverified system or different Windows images')
    require(len(data['events']) == 2, 'Expected two Xfce logins')
    first, second = data['events']
    require(first['boot'] != second['boot'] and first['archives'] == data['runner']['games']['archives']
            and set(first['archives']) == set(kit.ARCHES) and len(set(first['archives'].values())) == 2
            and first['profiles'] == second['profiles'] and len(set(first['profiles'].values())) == 4
            and set(first['profiles']) == {'spring', 'winter', 'installed', 'other'}
            and all(isinstance(s, str) and re.fullmatch('[a-f0-9]{64}', s)
                    for s in (*first['profiles'].values(), *first['archives'].values())),
            'Expected separate profiles, same archives and a reboot')
    expected = {
        'install': [('spring', '1.0', '1.2'), ('winter', '1.0', '2.3'), ('installed', '1.0', '1.2')],
        'reopen': [('spring', '1.2', '2.3'), ('winter', '2.3', '2.3'), ('menu', '1.2', '2.3'),
                   ('folder', '2.3', '2.3'), ('other', '1.0', '1.2')],
    }
    for stage, event in zip(SHOTS, data['events']):
        require(event['stage'] == stage and event['previews'] == list(SHOTS[stage]) and event['uid'] == 1000
                and re.fullmatch('[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', event['boot'])
                and type(event['manual_runtime_settings']) is int and event['manual_runtime_settings'] == 0
                and event['display'] == ':103'
                and event['runtime'] == 'wine 11.18-1', 'Incomplete game evidence')
        checks = ({'cancelled_before_run', 'stale_rejected', 'two_archives', 'missing_part', 'cancelled_wizard',
                   'child', 'removed_sources', 'fullscreen'} if stage == 'install' else
                  {'no_media', 'offline', 'moved', 'menu_then_folder', 'removal', 'saved_after_removal',
                   'neighbour', 'restored_handler'})
        require(set(event['checks']) == checks and all(v is True for v in event['checks'].values()),
                'Missing behavioural checks')
        counts = (dict(launch=3, install=4, remove=0, wizard_yes=2, wizard_cancel=1) if stage == 'install'
                  else dict(launch=5, install=0, remove=1, wizard_yes=0, wizard_cancel=0))
        require(event['confirmations'] == counts and all(type(n) is int for n in event['confirmations'].values()),
                'Missing or unexpected approval')
        require([(p['case'], p['start'], p['end']) for p in event['plays']] == expected[stage],
                'Missing game launches or lost progress')
        for p in event['plays']:
            arch = 'x86' if p['case'] in ('spring', 'other') else 'x64'
            profile = p['case'] if p['case'] not in ('menu', 'folder') else 'installed'
            which = 'portable' if profile in ('spring', 'winter') else 'installed'
            point = 'first' if (stage == 'install' and profile != 'winter') or profile == 'other' else 'second'
            require(p['profile'] == first['profiles'][profile] and p['arch'] == arch
                    and p['exe'] == data['binaries'][arch]['Game.exe'] and p['local_process'] is True
                    and p['private_mounts'] is True and p['private_network'] is True
                    and p['save'] == ref['samples'][arch][which + '-' + point]['save_sha256']
                    and type(p['control_ms']) is int and 0 < p['control_ms'] < 90000,
                    'Lost a profile, local input or Win32 save match')
            if stage == 'install' and p['case'] == 'winter':
                full = p['fullscreen']
                require(isinstance(full, dict) and full['frame'] == full['private'] == [0, 0, *full['desktop']]
                        and len(full['desktop']) == len(full['normal']) == 2
                        and all(type(n) is int and type(m) is int and 0 < n < m <= 1920
                                for n, m in zip(full['normal'], full['desktop'])),
                        'Game was clipped or did not enter fullscreen')
