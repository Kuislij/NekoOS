#!/usr/bin/env python3
"""Compare trusted local Windows QA builds on disposable offline NekoOS disks."""
import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

import arch_vm as vm
import arch_windows_kit as kit
import arch_windows_profiles as profiles
import arch_windows_desktop as viewer
import arch_windows_rebuild as native
import arch_windows_access as permissions
import arch_windows_history as historical
import arch_windows_x11 as window_test
import arch_windows_packages as packages_test
import arch_windows_integration as integration_test
import arch_windows_games as games_test
import arch_windows_local as local_test
import arch_windows_lantern as lantern
from arch_windows_kit import require

ROOT = vm.ROOT
CASES = ('arguments', 'binary', 'wide', 'create', 'no-clobber', 'original', 'install', 'edit', 'read',
         'play', 'load', 'update', 'reopen', 'remove', 'uninstalled-document', 'uninstalled-save')

MOUNT = r'''
test "$(id -u)" = 1000
test "$(ls -1 /sys/class/net)" = lo
test "$(cat /sys/block/vdb/ro)" = 1
printf 'neko\n' | sudo -S -p '' mount -t ext4 -o ro,nosuid,nodev,noexec,noload /dev/vdb /mnt
cd /mnt
echo '@SHA@  checksums' | sha256sum -c -
sha256sum -c checksums
'''

INSTALL = r'''
export LC_ALL=C
test ! -e /usr/bin/wine
test ! -e "$HOME/windows-qa"
pacman -Q | sort > "$HOME/windows-before"
printf '[options]\nSigLevel = Required TrustedOnly\nLocalFileSigLevel = Required TrustedOnly\n' |
    sudo -n tee /run/neko-win-qa.conf > /dev/null
sudo -n pacman --config /run/neko-win-qa.conf --noconfirm -U -- /mnt/*.pkg.tar.zst
pacman -Q | sort > "$HOME/windows-after"
test "$(comm -23 "$HOME/windows-before" "$HOME/windows-after")" = ''
test "$(comm -13 "$HOME/windows-before" "$HOME/windows-after")" = "$(printf 'ntsync-autoload 1-1\nwine 11.18-1\n')"
'''

CHECK = r'''
test "$(pacman -Q wine)" = 'wine 11.18-1'
test "$(pacman -Q ntsync-autoload)" = 'ntsync-autoload 1-1'
LC_ALL=C pacman -Q | LC_ALL=C sort | cmp "$HOME/windows-after" -
test "$(ls -1 /sys/class/net)" = lo
'''


def evaluate(events, reference):
    """Do not count matching exits alone or a truncated Windows result as full parity."""
    differences = []
    matches = 0
    for arch in kit.ARCHES:
        obs = [item for item in events if item.get('arch') == arch]
        cases = [item for item in obs if 'case' in item]
        expected = reference['samples'][arch]
        require([i['case'] for i in cases] == list(CASES) and set(expected['cases']) == set(CASES),
                'Incomplete or duplicated test cases')
        runtimes = [item for item in obs if 'runtime' in item]
        require(len(runtimes) == 1 and runtimes[0]['archive_extracted'] and not runtimes[0]['executable_bit'],
                'Missing runtime evidence')
        documents = [item for item in obs if 'document_sha256' in item]
        require(len(documents) == (4 if arch == 'x64' else 3), 'Missing save checkpoints')
        for d in documents:
            require(all(d[key] == expected[key] for key in ('document_sha256', 'save_sha256')),
                    'Document or saved game changed')
        for case in cases:
            name = case['case']
            target = expected['cases'][name]
            observed = case['observed']
            if target == observed:
                matches += 1
                continue
            limited = name == 'wide' and target['exit'] == 4660 and observed == dict(target, exit=52)
            differences.append({'arch': arch, 'case': name, 'expected': target, 'observed': observed,
                                'reason': 'low-byte' if limited else 'unexplained'})
    windows = [(i['arch'], i['window']) for i in events if 'window' in i]
    require(windows == [('x64', 'NekoPad.exe'), ('x64', 'Game.exe')], 'Missing local windows')
    return matches, differences


def collect(guest, stage, previews):
    cmd = 'set -euo pipefail\n' + vm.GUEST_HELPERS + '\ndesktop_environment\n' + (
        f'python3 -IBu /mnt/exercise.py {stage}\n' + vm.marker_command('NEKO_WIN_COMPLETE'))
    guest.send('bash -c ' + shlex.quote(cmd) + ' || ' + vm.marker_command('ARCH_GUEST_FAILED'))
    if stage == 'install':
        guest.wait('NEKO_WINDOWS_VISIBLE')
        guest.qmp.screenshot(previews / 'arch-windows-local.png')
        guest.send('NEKO_SCREEN_CAPTURED')
    guest.wait('NEKO_WIN_COMPLETE')
    events = []
    for line in guest.content().splitlines():
        if line.startswith('NEKO_WIN_EVENT '):
            events.append(vm.parse_json(line.split(' ', 1)[1], 'Win32 event'))
    require(events, 'Missing Win32 comparison log')
    return events


RUNNER_INSTALL = r'''
test ! -e /usr/local/bin/neko
test ! -e /usr/local/lib/nekoos/windows/neko-win32.exe
sudo -n install -D -m 0755 /mnt/runner/neko /usr/local/bin/neko
sudo -n install -D -m 0644 /mnt/runner/neko-win32.exe /usr/local/lib/nekoos/windows/neko-win32.exe
'''
RUNNER_CHECK = r'''
test "$(command -v neko)" = /usr/local/bin/neko
cmp /mnt/runner/neko /usr/local/bin/neko
cmp /mnt/runner/neko-win32.exe /usr/local/lib/nekoos/windows/neko-win32.exe
'''


def collect_runner(guest, stage, previews):
    guest.check((RUNNER_INSTALL if stage == 'install' else '') + RUNNER_CHECK, 'NEKO_RUNNER_INSTALLED')
    cmd = 'set -euo pipefail\n' + vm.GUEST_HELPERS + '\ndesktop_environment\n' + (
        f'python3 -IBu /mnt/run_tests.py {stage}\n' + vm.marker_command('NEKO_RUNNER_COMPLETE'))
    guest.send('bash -c ' + shlex.quote(cmd) + ' || ' + vm.marker_command('ARCH_GUEST_FAILED'))
    if stage == 'install':
        guest.wait('NEKO_RUNNER_PROMPT')
        guest.qmp.type_ascii('neko run --profile run-x64 probe')
        guest.qmp.key('dot')
        guest.qmp.type_ascii('exe --read ')
        guest.qmp.key('shift-backslash')
        guest.qmp.type_ascii(' tee received')
        guest.qmp.key('ret')
        guest.wait('NEKO_RUNNER_VISIBLE')
        guest.qmp.screenshot(previews / 'arch-runner-terminal.png')
        guest.qmp.type_ascii('exit')
        guest.qmp.key('ret')
    guest.wait('NEKO_RUNNER_COMPLETE')
    return [vm.parse_json(line.split(' ', 1)[1], 'Runner event')
            for line in guest.content().splitlines() if line.startswith('NEKO_WIN_EVENT ')]


def verify_runner(events, ref):
    for arch in kit.ARCHES:
        rows = [e for e in events if e['arch'] == arch]
        expected = ref['samples'][arch]
        cases = [e for e in rows if 'case' in e]
        require([e['case'] for e in cases] == list(CASES), 'Incomplete launcher scenarios')
        for case in cases:
            target = expected['cases'][case['case']]
            require(case['observed'] == target and case['shell'] == (target['exit'] & 255),
                    'Launcher differs from the native reference')
        docs = [e for e in rows if 'document_sha256' in e]
        require(len(docs) == 3 and all(e[k] == expected[k] for e in docs for k in ('document_sha256', 'save_sha256')),
                'Runner did not preserve the document and save across reboot')
        profiles = [e for e in rows if 'profile' in e]
        require(len(profiles) == 1 and profiles[0]['profile'] == 'run-' + arch
                and profiles[0]['archive_extracted'] and not profiles[0]['executable_bit'], 'Missing runtime checks')
    trees = [e for e in events if 'lifecycle' in e]
    require([e['lifecycle'] for e in trees] == ['timeout', 'ctrl-c'] and all(e['child_released'] for e in trees)
            and [e['status']['shell'] for e in trees] == [124, 130], 'Missing process-group checks')
    typed = [e for e in events if 'terminal_sha256' in e]
    require(len(typed) == 1 and typed[0]['real_keyboard']
            and typed[0]['terminal_sha256'] == ref['samples']['x64']['document_sha256'], 'Missing terminal evidence')
    mime = [e for e in events if 'mime' in e]
    require(len(mime) == 1 and mime[0]['direct_denied'] and mime[0]['association_used']
            and mime[0]['association_restored'], 'Missing optional association test')
    extra = [e for e in events if 'mapped_path' in e]
    require(len(extra) == 1 and all(extra[0][key] for key in ('mapped_path', 'redirected', 'blocked_env',
            'unavailable', 'existing_status_preserved')) and extra[0]['invalid_exe']['kind'] == 'launch-error'
            and extra[0]['reserved_exit'] == 125 and extra[0]['large_exit'] == 0x80000007,
            'Missing path or exit tests')


def run(build, timeout, *, runner=False, compare=False, desktop=False, archive=None, rebuild=False, access=False,
        history=None, window_access=False, installers=False, integration=False, games=False, local=False):
    runner = runner or compare or desktop or access or bool(history) or window_access or installers or integration or games or local
    images, hashes, mode = vm.verify_images(ROOT)
    require(mode == 'grub', 'The Windows QA run requires a GRUB disk image')
    logs = vm.safe_directory(ROOT / 'build/logs', create=True)
    previews = vm.safe_directory(ROOT / 'out/previews', create=True)
    prefix = 'arch-windows-profiles' if compare else ('arch-runner' if runner else 'arch-windows')
    if desktop:
        prefix = 'arch-native-viewer' if rebuild else 'arch-viewer'
    if access:
        prefix = 'arch-windows-access'
    if history:
        prefix = 'arch-windows-history'
    if window_access:
        prefix = 'arch-window-access'
    if installers:
        prefix = 'arch-windows-packages'
    if integration:
        prefix = 'arch-windows-integration'
    if games:
        prefix = 'arch-windows-games'
    if local:
        prefix = 'arch-windows-local'
    summary = logs / f'{prefix}-summary.json'
    data = {'schema': 1, 'result': 'running', 'suite': kit.SUITE, 'system_sha256': hashes['system-template.img'],
            'packages_sha256': hashes['packages.lock'], 'snapshot': kit.SNAPSHOT, 'extra_sha256': kit.EXTRA,
            'execution': 'NekoOS on QEMU, local Wine, network disabled', 'acceleration': vm.acceleration()[1],
            'windows_guest': 'not-tested', 'remote': False, 'boots': [], 'events': [],
            'qa_packages': {name: sha for name, _, sha in kit.PACKAGES.values()},
            'inputs': {name: vm.sha256_file(ROOT / 'tools' / name) for name in
                       ('arch_windows_test.py', *kit.KIT_TOOLS, 'arch_windows_guest.py')}}

    def save():
        with vm.open_guarded_log(summary) as log:
            log.write((json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode())

    save()
    with tempfile.TemporaryDirectory(prefix='win-qa-', dir=ROOT / 'build') as name:
        work = Path(name)
        media, checksum, ref, runner_info = kit.medium(build, work, runner=runner, profiles=compare,
                                                       desktop=desktop, archive=archive, rebuild=rebuild,
                                                       access=access, history=history, window_access=window_access,
                                                       installers=installers, integration=integration, games=games, local=local)
        if runner:
            data['runner'] = runner_info
            for name in ('arch_windows_runner.py', 'arch_runner_guest.py'):
                data['inputs'][name] = vm.sha256_file(ROOT / 'tools' / name)
        if desktop or installers or integration or games or local:
            for name in ('arch_windows_desktop.py', 'arch_desktop_guest.py'):
                data['inputs'][name] = vm.sha256_file(ROOT / 'tools' / name)
        if installers or integration:
            data.update(scope='local NekoPad fixtures only, isolated displays and HTTPS on loopback')
            data['qa_packages'].update({name: sha for name, _, sha in kit.DISPLAY_PACKAGES.values()})
        if games:
            data.update(suite=lantern.SUITE, scope='original Win32/GDI puzzle and child installer, offline QA only')
            data['qa_packages'].update({name: sha for name, _, sha in kit.DISPLAY_PACKAGES.values()})
        if local:
            data.update(suite=local_test.SUITE, scope='offline notebook fixtures built after the review controller')
            data['qa_packages'].update({name: sha for name, _, sha in kit.DISPLAY_PACKAGES.values()})
        if rebuild:
            for name in ('arch_windows_rebuild.py', 'arch_rebuild_guest.py'):
                data['inputs'][name] = vm.sha256_file(ROOT / 'tools' / name)
        if access:
            for name in ('arch_windows_access.py', 'arch_access_guest.py'):
                data['inputs'][name] = vm.sha256_file(ROOT / 'tools' / name)
            data['scope'] = 'own x64 console fixture only, no graphical isolation'
            data['expected'] = {'granted': permissions.actors(True), 'revoked': permissions.actors(False)}
        if history:
            data.update(history_suite=historical.SUITE, scope='offline historical Python, local runs only')
        if window_access:
            data.update(scope='own offline x64 installer and private X display only',
                        expected=window_test.expected(runner_info['window_access']['programs']))
            data['qa_packages'].update({name: sha for name, _, sha in kit.DISPLAY_PACKAGES.values()})
        if compare:
            data.update(earlier_snapshot=kit.OLDER, earlier_extra_sha256=kit.OLDER_DB[2],
                        proton='not-tested', protection='shared X11 and Z: maps /, not sandboxed')
            data['qa_packages'].update({name: sha for name, _, sha in kit.OLDER_PACKAGES.values()})
            for name in ('arch_windows_profiles.py', 'arch_profiles_guest.py'):
                data['inputs'][name] = vm.sha256_file(ROOT / 'tools' / name)
        data.update(reference_build=ref['build'], binaries=ref['fixture']['binaries'],
                    reference_sha256=kit.digest(json.dumps(ref, ensure_ascii=False, indent=2).encode() + b'\n'))
        save()
        disk = work / 'system.qcow2'
        vm.create_qcow(disk, images / 'system-template.img')
        reopen = desktop or access or history or window_access or installers or integration or games or local
        stages = profiles.STAGES if compare else ('install', 'reopen' if reopen else 'remove')
        for stage in stages:
            print('NEKO_WINDOWS', stage, flush=True)
            qmp = work / (stage + '.sock')
            firmware = vm.uefi_firmware(work) if stage in ('remove', 'switch', 'reopen') else None
            cmd = vm.qemu_command(disk, mode, headless=True, qmp_path=qmp, firmware=firmware,
                                  offline=True, no_reboot=True)
            no_media = (games or local) and stage == 'reopen'
            if not no_media:
                cmd += ['-drive', f'file={str(media).replace(",", ",,")},format=raw,if=virtio,readonly=on']
            with vm.Guest(cmd, logs / f'{prefix}-{stage}.log', timeout=timeout) as guest:
                guest.wait_for_shell()
                guest.qmp = vm.QMP(qmp)
                try:
                    guest.check(vm.DESKTOP_CHECK, 'NEKO_WIN_DESKTOP')
                    if not no_media:
                        guest.check(MOUNT.replace('@SHA@', checksum), 'NEKO_WIN_MEDIA')
                    if local:
                        if stage == 'install':
                            guest.check(RUNNER_INSTALL + viewer.SETUP + local_test.SETUP, 'NEKO_LOCAL_TOOLS')
                            guest.check(INSTALL + window_test.INSTALL, 'NEKO_LOCAL_PACKAGES')
                            guest.check(RUNNER_CHECK + viewer.CHECK, 'NEKO_LOCAL_VIEWER')
                        guest.check(CHECK + local_test.check(stage, runner_info), 'NEKO_LOCAL_OFFLINE')
                        data['events'].extend(local_test.collect(guest, stage, previews))
                    elif games:
                        if stage == 'install':
                            guest.check(RUNNER_INSTALL + viewer.SETUP + games_test.INSTALL, 'NEKO_GAME_TOOLS')
                            guest.check(INSTALL + window_test.INSTALL, 'NEKO_WIN_PACKAGES')
                            guest.check(RUNNER_CHECK + viewer.CHECK, 'NEKO_GAME_VIEWER')
                        guest.check(CHECK + games_test.check(stage, runner_info), 'NEKO_WIN_OFFLINE')
                        data['events'].extend(games_test.collect(guest, stage, previews))
                    elif compare:
                        data['events'].extend(profiles.collect(guest, stage, RUNNER_INSTALL, RUNNER_CHECK))
                    elif integration or installers:
                        if stage == 'install':
                            guest.check(RUNNER_INSTALL + viewer.SETUP + viewer.MANAGER + packages_test.INSTALL,
                                        'NEKO_WIN_SETUP_TOOLS')
                            if integration:
                                data['events'].extend(integration_test.collect(guest, 'missing', previews))
                            guest.check(INSTALL + window_test.INSTALL +
                                        ('' if integration else packages_test.SMALL_DISK), 'NEKO_WIN_PACKAGES')
                        guest.check(CHECK + RUNNER_CHECK + viewer.CHECK + packages_test.CHECK, 'NEKO_WIN_OFFLINE')
                        suite = integration_test if integration else packages_test
                        data['events'].extend(suite.collect(guest, stage, previews))
                    elif window_access:
                        if stage == 'install':
                            guest.check(INSTALL + RUNNER_INSTALL + window_test.INSTALL, 'NEKO_WIN_PACKAGES')
                        guest.check(CHECK + RUNNER_CHECK, 'NEKO_WIN_OFFLINE')
                        data['events'].extend(window_test.collect(guest, stage, previews))
                    elif access or history:
                        if stage == 'install':
                            guest.check(INSTALL + RUNNER_INSTALL, 'NEKO_WIN_PACKAGES')
                        guest.check(CHECK + RUNNER_CHECK, 'NEKO_WIN_OFFLINE')
                        suite = historical if history else permissions
                        data['events'].extend(suite.collect(guest, stage))
                    elif desktop:
                        install, check = RUNNER_INSTALL, RUNNER_CHECK
                        if rebuild:
                            source = '"$HOME/build-plan/planner"'
                            install = install.replace('/mnt/runner/neko ', source + ' ')
                            check = check.replace('/mnt/runner/neko ', source + ' ')
                        if stage == 'install':
                            if rebuild:
                                guest.check(native.INSTALL, 'NEKO_NATIVE_COMPILER_REMOVED')
                            guest.check(install + viewer.SETUP, 'NEKO_VIEWER_READY')
                            guest.check('desktop_environment\npython3 -IBu /mnt/viewer.py missing',
                                        'NEKO_VIEWER_MISSING')
                            guest.check(INSTALL, 'NEKO_WIN_PACKAGES')
                        guest.check(CHECK + check, 'NEKO_WIN_OFFLINE')
                        if rebuild and stage == 'install':
                            data['native'] = native.collect(guest)
                        data['events'].extend(viewer.collect(guest, stage, previews))
                    else:
                        if stage == 'install':
                            guest.check(INSTALL, 'NEKO_WIN_PACKAGES')
                        guest.check(CHECK, 'NEKO_WIN_OFFLINE')
                        probe = collect_runner if runner else collect
                        data['events'].extend(probe(guest, stage, previews))
                except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
                    if local:
                        data.update(result='failed', failure={'stage': stage, 'reason': str(error)[:350],
                                    'steps': [s for s in guest.content().splitlines() if s.startswith('NEKO_LOCAL_')][-24:]})
                        save()
                    if guest.process.poll() is None:
                        guest.qmp.screenshot(previews / f'{prefix}-failed.png')
                    raise
                guest.poweroff()
            data['boots'].append('uefi' if firmware else 'bios')
            save()
    require(vm.sha256_file(images / 'system-template.img') == data['system_sha256'], 'Base image changed')
    if local:
        local_test.verify(data, current=True)
        data.update(result='passed')
        save()
        print('NEKO_WINDOWS_LOCAL_PASSED')
        return
    if games:
        games_test.verify(data, ref)
        data.update(result='passed')
        save()
        print('NEKO_WINDOWS_GAMES_PASSED')
        return
    if integration:
        integration_test.verify(data)
        data.update(result='passed')
        save()
        print('NEKO_WINDOWS_INTEGRATION_PASSED')
        return
    if installers:
        packages_test.verify(data)
        data.update(result='passed')
        save()
        print('NEKO_WINDOWS_PACKAGES_PASSED')
        return
    if window_access:
        window_test.verify(data)
        data.update(result='passed')
        save()
        print('NEKO_WINDOWS_WINDOW_ACCESS_PASSED')
        return
    if history:
        require(data['runner']['history'] == {key: vm.sha256_file(ROOT / key) for key in historical.INPUTS},
                'Historical suite changed during the test')
        historical.verify(data['events'], ref)
        data.update(result='passed')
        save()
        print('NEKO_WINDOWS_HISTORY_PASSED')
        return
    if access:
        permissions.verify(data['events'], data['runner']['permissions']['exe_sha256'])
        data.update(result='passed')
        save()
        print('NEKO_WINDOWS_ACCESS_PASSED')
        return
    if desktop:
        viewer.verify(data['events'], ref, bool(archive))
        data.update(result='passed')
        save()
        print('NEKO_WINDOWS_DESKTOP_PASSED')
        return
    if compare:
        profiles.verify(data['events'], ref, CASES)
        data.update(result='passed', matches=len(CASES) * len(kit.ARCHES) * 2)
        save()
        print('NEKO_WINDOWS_PROFILES_PASSED')
        return
    if runner:
        verify_runner(data['events'], ref)
        data.update(result='passed', windows_guest='not-tested')
        save()
        print('NEKO_WINDOWS_RUNNER_PASSED')
        return
    count, differences = evaluate(data['events'], ref)
    data.update(matches=count, differences=differences, total=len(CASES) * len(kit.ARCHES),
                result='differences' if differences else 'passed')
    save()
    require(all(i['reason'] == 'low-byte' for i in differences), 'Unexpected Windows differences')
    print(f'NEKO_WINDOWS_COMPARED matches={count} differences={len(differences)}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--kit', type=Path, required=True, help='trusted test kit with its Windows reference')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--components', action='store_true', help='verify two versions of the private QA dependency')
    mode.add_argument('--providers', action='store_true', help='check offline runtime choices and signed Wine Mono on QA samples')
    mode.add_argument('--documents', action='store_true', help='verify isolated text edits from Thunar and the Xfce menu')
    mode.add_argument('--seamless', action='store_true', help='compare private application windows and Xephyr in Xfce')
    mode.add_argument('--native', action='store_true', help='run the two audited x64 fixtures in an offline lab')
    mode.add_argument('--pair', action='store_true', help='compare Desk and Relay, settings updates and rollback offline')
    mode.add_argument('--collisions', action='store_true', help='check events and settings with two independent apps')
    parser.add_argument('--control-x86', type=Path, help='optional original Trace.exe x86 for a refusal check')
    mode.add_argument('--trace', action='store_true', help='compare ReplaceFileW and two-process waits against Windows')
    mode.add_argument('--runner', action='store_true', help='build and exercise the local neko run launcher')
    mode.add_argument('--profiles', action='store_true', help='check versioned profiles and switch back offline')
    mode.add_argument('--desktop', action='store_true', help='inspect MSI and EXE files, then use Thunar twice')
    mode.add_argument('--access', action='store_true', help='test a read-only document grant in an offline namespace')
    mode.add_argument('--history', type=Path, help='directory with three Python installers and qwpython.exe.gz')
    mode.add_argument('--window-access', action='store_true', help='check a synthetic windowed installer offline')
    mode.add_argument('--packages', action='store_true', help='install, interrupt, resume and roll back QA EXE/MSI')
    mode.add_argument('--setup-desktop', action='store_true', help='install and manage EXE/MSI from Thunar and Xfce')
    mode.add_argument('--games', action='store_true', help='test portable and installed games with a -Games kit')
    mode.add_argument('--local-files', action='store_true', help='test the independent -LocalFiles kit in offline Xfce')
    parser.add_argument('--legacy-archive', type=Path, help='optional original 7za920.zip, desktop test only')
    parser.add_argument('--rebuild', action='store_true', help='build in NekoOS, remove compiler and test the result')
    parser.add_argument('--timeout', type=int, default=1200)
    args = parser.parse_args()
    if args.control_x86 and not args.native:
        parser.error('--control-x86 needs --native')
    if args.legacy_archive and not args.desktop:
        parser.error('--legacy-archive needs --desktop')
    if args.rebuild and not args.desktop:
        parser.error('--rebuild needs --desktop')
    if os.geteuid() == 0 or sys.platform != 'linux' or str(ROOT).startswith('/mnt/') or args.timeout < 1:
        parser.error('use the regular Linux user, native workspace and positive timeout')
    try:
        with vm.file_lock(ROOT / 'build/arch/.test.lock'), vm.file_lock(ROOT / 'build/arch/.build.lock', shared=True):
            if args.pair or args.collisions:
                import arch_windows_pair
                sys.exit(arch_windows_pair.run(vm.safe_directory(Path(os.path.abspath(args.kit))), args.timeout,
                                               collisions=args.collisions))
            if args.seamless:
                import arch_windows_seamless
                sys.exit(arch_windows_seamless.run(vm.safe_directory(Path(os.path.abspath(args.kit))), args.timeout))
            if args.documents:
                import arch_windows_documents
                sys.exit(arch_windows_documents.run(vm.safe_directory(Path(os.path.abspath(args.kit))), args.timeout))
            if args.providers:
                import arch_windows_providers
                sys.exit(arch_windows_providers.run(vm.safe_directory(Path(os.path.abspath(args.kit))), args.timeout))
            if args.components:
                import arch_windows_components
                sys.exit(arch_windows_components.run(vm.safe_directory(Path(os.path.abspath(args.kit))), args.timeout))
            if args.native:
                import arch_windows_native
                sys.exit(arch_windows_native.run(vm.safe_directory(Path(os.path.abspath(args.kit))),
                                                 args.timeout, args.control_x86))
            if args.trace:
                import arch_windows_trace
                sys.exit(arch_windows_trace.run(vm.safe_directory(Path(os.path.abspath(args.kit))), args.timeout))
            run(vm.safe_directory(Path(os.path.abspath(args.kit))), args.timeout,
                runner=args.runner, compare=args.profiles, desktop=args.desktop, archive=args.legacy_archive,
                rebuild=args.rebuild, access=args.access, window_access=args.window_access, installers=args.packages,
                integration=args.setup_desktop, games=args.games, local=args.local_files,
                history=Path(os.path.abspath(args.history)) if args.history else None)
    except (RuntimeError, ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_WINDOWS_FAILED: {error}')
