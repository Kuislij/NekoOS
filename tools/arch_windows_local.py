"""Offline test of the user-driven path for a previously unseen program.

Only the test harness knows the sample names and hashes. The launcher was
committed independently, before the fixture sources or binaries existed.
"""
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess

import arch_vm as vm
import arch_windows_desktop as viewer
import arch_windows_kit as kit
import arch_windows_runner as runner
from arch_windows_kit import require

SUITE = 'neko-local-1'
REFERENCE = Path('docs/validation/local-fixture-2026-12-29.json')
FROZEN = '04d6a55c4d0fe6b380f78d70e7b53fb69a07c4b6'
# These inputs are already known to the newer controller. Only the original
# pre-fixture build counts as independent evidence of a first encounter.
REPLAYS = {
    'replay-wine-mono-1': {
        'compat/windows/runner/cli.rs': 'ff1a9617a08b882e42e10b23d0a596236dbec1e724b3fc5d89d58eac980f40ed',
        'compat/windows/runner/runtime.rs': '906dc4ba33777f3ee85fa0df82d5945f55745f1d80a5d709c95eac1ae71f4b63',
    },
    'replay-desktop-1': {
        'compat/windows/Cargo.toml': '816a23c06f8addcf0464f770abfb26206ec3b4caf2ba4889c4eaac8c917d2790',
        'compat/windows/runner/cli.rs': 'ff1a9617a08b882e42e10b23d0a596236dbec1e724b3fc5d89d58eac980f40ed',
        'compat/windows/runner/frame.c': 'ff5731cfef55069c29f47915886ec7d93a4dcb861de84586d5eab4c1d2d6ec8a',
        'compat/windows/runner/games-ui.c': 'cf285feeeabc79514be43741697e61ad5c21c561a3268b5de18079efcb752f39',
        'compat/windows/runner/games.rs': 'c09265222a04e89f68f5b0bfa61c848911e89297a6d01f11b4e3e959e7df72db',
        'compat/windows/runner/install-ui.c': 'ac267c2a3f0eb92ceaa4908edecc50a3d8b4415afdc1889114c6e8dcfbe7b3a3',
        'compat/windows/runner/local.rs': '5b54cd30b9dcdc9f94eea9f84b17c9905306ee0569c779613a820b7cca55750a',
        'compat/windows/runner/main.rs': 'd8da0aa722c590638d720dcb7696e702fb0a161fbf88e6827bbac7742c5d6cbc',
        'compat/windows/runner/open.c': '1bd5dd54f903f6803e0684efdfa956a246e6b3ab563ecc9d147a66a649e824f1',
        'compat/windows/runner/packages.rs': '974550510e3a6d7cb0d587d9738bfbc3bf3527f5205d6a54c6c40dce26224158',
        'compat/windows/runner/runtime.rs': '906dc4ba33777f3ee85fa0df82d5945f55745f1d80a5d709c95eac1ae71f4b63',
        'compat/windows/runner/store.rs': '34c8ea1fa4d3f9fce33abd95750bf2185aa72474f73326261513d36b6492a8fe',
        'compat/windows/runner/viewer.h': '76bfba64d933e87e5c54cdccf6de1257cffea6c90c95fc58e4f8833730ccdfab',
    },
}
# Explicit replay of the same #83 inputs. Retain the original and the
# earlier desktop controller as distinct, immutable comparisons.
REPLAYS['replay-portable-1'] = REPLAYS['replay-desktop-1'] | {
    'compat/windows/runner/game_tree.rs': 'c63b701c5cee1d05a2107e0eedd1a08be1827a5ed972b2ffd72ca01c4c0e74de',
    'compat/windows/runner/games.rs': '63a3122028617835cb7d8ef2fb566325a1e3df7529b3efff260ebb2a32dc1dd4',
}
REPLAYS['replay-documents-1'] = REPLAYS['replay-portable-1'] | {
    'compat/windows/runner/games.rs': 'c776ce9958f55150ebad66ce0d9f63731f3a4fe6206118aae20778ab19c2f9c5',
    'compat/windows/runner/frame.c': '80f66ef6f5978945c5d6bc93c4244a6aa6a45a490aaf392ac20ac2881557c464',
    'compat/windows/runner/local.rs': '673aa0ec703f09b8617036379f068fcb62b12b70adaaf7950a304a017b90a172',
}
REPLAYS['replay-glx-1'] = REPLAYS['replay-documents-1'] | {
    'compat/windows/runner/runtime.rs': '08145096c422037feb88a2c54bb28a94c8ce9774bae12c19da04fc071324e7db',
    'compat/windows/runner/frame.c': '7fa79166e5c7feab781cd3f994343de0da1b1a9d9f05c40826198711ac9cf182',
}
REPLAYS['replay-workarea-1'] = REPLAYS['replay-glx-1'] | {
    'compat/windows/runner/frame.c': '95948cddfacb8c4370ed2e69ed70c94513606dab65d6be8a03ffdc81962fb22f',
}
ROOT = '/usr/local/share/nekoos/windows-qa'
HELPERS = {'session.py': 'compat/windows/runner/session.py',
           'boundary.py': 'tools/arch_window_access_guest.py',
           'local.py': 'tools/arch_local_guest.py',
           'exercise.py': 'tools/arch_packages_guest.py',
           'integration.py': 'tools/arch_integration_guest.py'}
SETUP = r'''
target=/usr/local/share/nekoos/windows-qa
test ! -e "$target"
for file in /mnt/window/*.py /mnt/window/local-enabled /mnt/local/fixture.json; do
    sudo -n install -D -m 0644 "$file" "$target/$(basename "$file")"
done
test ! -e "$target/catalog.json"
test ! -e "$target/games-enabled"
cc -std=c17 -O2 -Wall -Wextra -Werror -fPIE -pie -Wl,-z,relro,-z,now -o "$HOME/.local-window-check" \
    /mnt/window/boundary.c $(pkg-config --cflags --libs gtk+-3.0)
'''
SHOTS = {
    'install': ('thunar', 'review', 'files', 'stale', 'damaged', 'blocked', 'x86', 'x64',
                'install', 'wizard', 'installed', 'document', 'msi'),
    'reopen': ('renamed', 'menu', 'resumed', 'folder', 'remove'),
}
CHECKS = {
    'install': ('cancel', 'single', 'changed_bytes', 'changed_set', 'damaged_msi', 'manifest',
                'missing_isolation', 'same_name', 'different_arch', 'cancel_wizard', 'missing_package',
                'wizard_msi', 'direct_msi', 'private_window', 'private_clipboard', 'no_leaks', 'drop_media'),
    'reopen': ('no_media', 'renamed', 'menu_then_folder', 'removal_cancel', 'removed', 'saves_kept',
               'other_install', 'restored_handler', 'no_leaks'),
}
EXPECTED = {
    'install': (('x86', 'x86', 'Pocket', '', 'March'), ('x64', 'x64', 'Field', '', 'June'),
                ('installed', 'x64', 'Station', '', 'North')),
    'reopen': (('renamed', 'x86', 'Pocket', 'March', 'April'), ('menu', 'x64', 'Station', 'North', 'South'),
               ('folder', 'x64', 'Station', 'South', 'West'), ('other', 'x86', 'Station', '', 'East')),
}
PROFILES = {'x86': 'x86', 'x64': 'x64', 'installed': 'installed', 'renamed': 'x86',
            'menu': 'installed', 'folder': 'installed', 'other': 'other'}


def controller(root):
    paths = ['compat/windows/runner/' + name for name in (*runner.SOURCES, 'session.py')]
    paths += ['compat/windows/' + name for name in viewer.SOURCES if not name.startswith('probes/')]
    paths += ['tools/arch_window_access_guest.py']
    return {path: vm.sha256_file(root / path) for path in sorted(set(paths))}


def pinned_inputs(root, actual):
    data = json.loads((root / REFERENCE).read_bytes())
    require(data['pinned_at'] == FROZEN, 'Unexpected reference')
    if data['controller'] == actual:
        return data
    for label, changed in REPLAYS.items():
        if changed.keys() <= data['controller'].keys() and (data['controller'] | changed) == actual:
            return dict(data, pinned_at=label, controller=actual)
    raise RuntimeError('Controller changed. Review a new replay or freeze a new independent test first.')


def approved(root):
    data = pinned_inputs(root, controller(root))
    spec = data['fixture']
    require(spec['schema'] == 1 and spec['suite'] == SUITE and set(spec['binaries']) == set(kit.ARCHES)
            and all(set(b) == {'Leaf.exe', 'Wizard.exe'} for b in spec['binaries'].values())
            and set(spec['sources']) == {'local/common.h', 'local/leaf.c', 'local/wizard.c'}
            and all(vm.sha256_file(root / 'compat/windows/probes' / name) == digest
                    for name, digest in spec['sources'].items()), 'Unexpected sample sources')
    hashes = [h for builds in spec['binaries'].values() for h in builds.values()]
    require(len(set(hashes)) == 4 and all(re.fullmatch('[a-f0-9]{64}', h) for h in hashes), 'Invalid PE identities')
    markers = hashes + ['Leaf.exe', 'Wizard.exe', 'Notebook.msi', 'book.txt', 'LeafPage', 'neko-local-1']
    for path in data['controller']:
        source = (root / path).read_bytes().lower()
        require(not any(text.lower().encode() in source for text in markers), f'Fixture rule in {path}')
    return data


def prepare_images(base, dest, root=vm.ROOT):
    record = approved(root)
    manifest = base / 'manifest.json'
    vm.safe_regular(manifest)
    require(manifest.stat().st_size <= 8192 and json.loads(manifest.read_bytes()) == record['fixture'],
            'Use the original test kit with exactly the reviewed binaries')
    local = dest / 'local'
    local.mkdir()
    source = root / 'compat/windows/probes/local/notebook.wxs'
    wxs = vm.sha256_file(source)
    installers = {}
    for arch, binaries in record['fixture']['binaries'].items():
        folder = local / arch
        folder.mkdir()
        for name, expected in binaries.items():
            f = base / arch / 'kit' / name
            vm.safe_regular(f)
            require(f.stat().st_size <= 1024 * 1024, 'Unexpected test executable size')
            data = f.read_bytes()
            require(kit.digest(data) == expected, 'Unexpected executable in approved kit')
            kit.check_pe(data, arch, name)
            (folder / name).write_bytes(data)
        (folder / 'book.txt').write_bytes(b'Station')
        shutil.copyfile(source, folder / 'notebook.wxs')
        require(vm.sha256_file(folder / 'notebook.wxs') == wxs, 'MSI source changed')
        subprocess.run(['wixl', '-a', arch, '-o', 'Notebook.msi', 'notebook.wxs'],
                       cwd=folder, check=True, timeout=30)
        installers[arch] = vm.sha256_file(folder / 'Notebook.msi')
    require(len(set(installers.values())) == 2, 'Expected one MSI per architecture')
    info = {'fixture': record['fixture'], 'build': {'pinned_at': record['pinned_at'], 'controller': record['controller'],
            'msi_source': wxs, 'installers': installers}}
    (local / 'fixture.json').write_text(json.dumps(info, indent=2) + '\n')
    return info


def prepare(root, dest):
    window = dest / 'window'
    window.mkdir()
    kit.packages(root, window, display=True)
    for name, source in {**HELPERS, 'boundary.c': 'compat/windows/probes/boundary.c'}.items():
        shutil.copyfile(root / source, window / name)
        require(vm.sha256_file(root / source) == vm.sha256_file(window / name), 'Helper changed during copy')
    (window / 'local-enabled').write_bytes(b'NekoOS offline local application test 1\n')
    installed = {name: vm.sha256_file(window / name) for name in (*HELPERS, 'local-enabled')}
    installed['fixture.json'] = vm.sha256_file(dest / 'local/fixture.json')
    return {'installed': installed, 'boundary_source': vm.sha256_file(window / 'boundary.c'),
            'harness': vm.sha256_file(root / 'tools/arch_windows_local.py')}


def check(stage, info):
    require(stage in SHOTS, 'Invalid stage')
    script = 'test "$(id -u)" = 1000\ntest "$(ls /sys/class/net)" = lo\n'
    if stage == 'reopen':
        script += 'test ! -e /dev/vdb\ntest ! -e /mnt/local\n'
    files = {f'{ROOT}/{name}': sha for name, sha in info['local']['installed'].items()}
    files['/usr/local/bin/neko'] = info['with_planner']['files']['neko']['sha256']
    files['/usr/local/lib/nekoos/windows/neko-win32.exe'] = info['base']['outputs']['neko-win32.exe']['sha256']
    for path, digest in files.items():
        script += 'echo ' + shlex.quote(f'{digest}  {path}') + ' | sha256sum -c -\n'
    return script


def msi_observations(content, stage):
    observed = [line for line in content.splitlines() if line.startswith('NEKO_LOCAL_MSI ')]
    expected = ['NEKO_LOCAL_MSI private wizard', 'NEKO_LOCAL_MSI private direct'] if stage == 'install' else []
    require(observed == expected, 'Unexpected or missing MSI process observations')


def collect(guest, stage, previews, *, packaged=False):
    require(stage in SHOTS, 'Invalid local test stage')
    observer = '/home/neko/.preview-local' if packaged else ROOT
    prefix = 'arch-preview-local' if packaged else 'arch-local'
    script = 'set -euo pipefail\n' + vm.GUEST_HELPERS + '\ndesktop_environment\n' + (
        f'python3 -IBu {observer}/local.py {stage}\n' + vm.marker_command('NEKO_LOCAL_DONE_' + stage))
    guest.send('bash -c ' + shlex.quote(script) + ' || ' + vm.marker_command('ARCH_GUEST_FAILED'))
    captured = []
    for label in SHOTS[stage]:
        guest.wait('NEKO_LOCAL_SHOT ' + label)
        guest.qmp.screenshot(previews / f'{prefix}-{label}.png')
        captured.append(label)
        print('NEKO_LOCAL_STEP', label, flush=True)
    guest.wait('NEKO_LOCAL_DONE_' + stage)
    msi_observations(guest.content(), stage)
    marker = 'NEKO_LOCAL_EVENT_' + stage + ' '
    events = [vm.parse_json(line[len(marker):], 'Local application event') for line in guest.content().splitlines()
              if line.startswith(marker)]
    require(len(events) == 1 and events[0]['stage'] == stage, 'Expected one local session record')
    events[0]['previews'] = captured
    return events


def verify(data, root=vm.ROOT, *, current=False):
    """Check both sessions against the predeclared builds, not against one another alone."""
    build = data['reference_build']
    pinned = approved(root) if current else pinned_inputs(root, build['controller'])
    info = data['runner']
    require(data['schema'] == 1 and data['suite'] == SUITE and data['boots'] == ['bios', 'uefi']
            and data['result'] == ('running' if current else 'passed') and 'failure' not in data
            and data['execution'] == 'NekoOS on QEMU, local Wine, network disabled'
            and data['remote'] is False and data['windows_guest'] == 'not-tested'
            and data['qa_packages'] == {n: sha for n, _, sha in (kit.PACKAGES | kit.DISPLAY_PACKAGES).values()}
            and data['binaries'] == pinned['fixture']['binaries'] and build['controller'] == pinned['controller']
            and build['pinned_at'] == pinned['pinned_at'] and set(build['installers']) == {'x86', 'x64'}
            and len(set(build['installers'].values())) == 2, 'Unverified system, launcher or test images')
    hashes = [data['system_sha256'], data['packages_sha256'], build['msi_source'], *build['installers'].values(),
              info['with_planner']['files']['neko']['sha256'], info['base']['outputs']['neko-win32.exe']['sha256']]
    require(all(re.fullmatch('[a-f0-9]{64}', s) for s in hashes), 'Missing evidence digest')
    ref = {'fixture': pinned['fixture'], 'build': build}
    expected = kit.digest((json.dumps(ref, ensure_ascii=False, indent=2) + '\n').encode())
    require(data['reference_sha256'] == expected and
            info['local']['installed']['fixture.json'] == kit.digest((json.dumps(ref, indent=2) + '\n').encode()),
            'Wrong fixture metadata')
    require(info['local']['installed']['local-enabled'] == kit.digest(b'NekoOS offline local application test 1\n'),
            'Missing offline test marker')
    controller_files = {'compat/windows/runner/' + name: sha for name, sha in info['base']['sources'].items()}
    controller_files.update({'compat/windows/' + name: sha for name, sha in info['with_planner']['sources'].items()
                             if not name.startswith('probes/')})
    for name in ('session.py', 'boundary.py'):
        controller_files[HELPERS[name]] = info['local']['installed'][name]
    require(controller_files == pinned['controller'], 'The tested launcher differs from the frozen source')
    if current:
        require(vm.sha256_file(root / 'compat/windows/probes/local/notebook.wxs') == build['msi_source']
                and all(vm.sha256_file(root / path) == info['local']['installed'][name]
                        for name, path in HELPERS.items()), 'Scenario changed while testing')
    verify_events(data)


def verify_events(data, *, packaged=False):
    """Apply identical acceptance criteria to the original and the packaged launcher."""
    require(len(data['events']) == 2, 'Expected exactly two Xfce logins')
    first, second = data['events']
    require(first['boot'] != second['boot'] and first['profiles'] == second['profiles']
            and set(first['profiles']) == {'x86', 'x64', 'installed', 'other'}
            and len(set(first['profiles'].values())) == 4
            and all(re.fullmatch('[0-9a-f]{64}', h) for h in first['profiles'].values()),
            'Mixed profiles or missing reboot')
    refusals = ['changed_bytes', 'changed_set', 'damaged_msi', 'manifest', 'missing_isolation',
                'missing_package', 'cancel_wizard']
    for stage, event in zip(SHOTS, data['events']):
        if packaged:
            screens = event['display']
            require(isinstance(screens, list) and len(screens) == (6 if stage == 'install' else 4)
                    and all(re.fullmatch(r':2[0-9]{2}', s) for s in screens), 'Missing private display')
        else:
            require(event['display'] == ':104', 'Unexpected desktop display')
        require(event['stage'] == stage and event['previews'] == list(SHOTS[stage])
                and re.fullmatch('[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', event['boot'])
                and event['uid'] == 1000 and event['runtime'] == 'wine 11.18-1'
                and type(event['manual_runtime_settings']) is int and event['manual_runtime_settings'] == 0
                and event['refusals'] == (refusals if stage == 'install' else []),
                'Unexpected desktop, bypassed consent or missing negative control')
        require(set(event['checks']) == set(CHECKS[stage]) and all(v is True for v in event['checks'].values()),
                'Missing behavioural checks')
        require(len(event['edits']) == len(EXPECTED[stage]), 'Not all edits were performed')
        for edit, (case, arch, book, before, after) in zip(event['edits'], EXPECTED[stage]):
            expected_edit = dict(case=case, arch=arch, book=book, before=before, after=after,
                                 profile=event['profiles'][PROFILES[case]], exe=data['binaries'][arch]['Leaf.exe'],
                                 note=kit.digest(after.encode()), processes=2)
            require(edit == expected_edit, 'Wrong document, program, child process or profile for ' + case)
