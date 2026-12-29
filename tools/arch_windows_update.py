#!/usr/bin/env python3
"""Prove a local Wine update and rollback on four offline QA disk pairs. No real HOME."""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

import arch_compatibility as policy
import arch_vm as vm
import arch_windows_kit as kit
import arch_windows_profiles as profiles
import arch_windows_test as tests
from arch_windows_kit import require

ROOT = vm.ROOT
PREFIX = 'arch-windows-update'
TOOLS = ('arch_windows_update.py', 'arch_windows_update_guest.py', 'arch_compatibility.py',
         'arch_windows_test.py', *kit.KIT_TOOLS, 'arch_windows_lantern.py', 'arch_windows_runner.py',
         'arch_windows_guest.py', 'arch_runner_guest.py', 'arch_windows_profiles.py', 'arch_profiles_guest.py',
         'arch_vm.py')
# The published 2026-12-29 receipt predates the shared archive fetcher.
# Replay only that exact source list. check_current still compares every
# local source, including the downloader, before accepting a new review.
LEGACY_SOURCES = 'efc6245e0218bd3b0b75f214595af95af2087eecd41a16b5172348667c7977f5'
MOUNT_DATA = r'''
test "$(cat /sys/block/vdc/ro)" = 0
test "$(cat /sys/block/vdc/size)" = 131072
test "$(sudo -n blkid -s LABEL -o value /dev/vdc)" = NEKOSAVES
mkdir -p "$HOME/Saves"
test ! -L "$HOME/Saves"
test -z "$(ls -A "$HOME/Saves")"
sudo -n mount -t ext4 -o nodev,noexec,nosuid /dev/vdc "$HOME/Saves"
test "$(stat -c %u "$HOME/Saves")" = 1000
'''


def source_hashes():
    return {f: vm.sha256_file(ROOT / 'tools' / f) for f in TOOLS}


def requirement(*, require_kvm):
    if require_kvm and vm.acceleration()[1] != 'kvm':
        return 'permission-denied' if Path('/dev/kvm').exists() else 'hardware-unavailable'
    if not all(shutil.which(exe) for exe in ('qemu-system-x86_64', 'qemu-img', 'rustc', 'mkfs.ext4',
                                            os.environ.get('WINCC', 'x86_64-w64-mingw32-gcc'))):
        return 'unsupported'
    return None


def qemu_version():
    return subprocess.check_output(['qemu-system-x86_64', '--version'], text=True, timeout=15).splitlines()[0]


def inputs_for(images, hashes, ref, game, runner, checksum):
    """Keep approved metadata and checksums, never include the local kit path, environment or argv."""
    inventory = dict(line.split(' ', 1) for line in (images / 'packages.lock').read_text().splitlines())
    versions = {k: inventory[k] for k in ('linux', 'glibc', 'xfce4-session', 'thunar', 'xorg-server')}
    editor = ref['samples']['x64']
    puzzle = game['samples']['x86']
    cases = {k: {field: editor['cases'][k][field] for field in ('exit', 'stdout', 'stderr')} for k in policy.CASES}
    require(all(type(case['exit']) is int and policy.checksum(case['stdout']) and policy.checksum(case['stderr'])
                for case in cases.values()), 'Invalid Windows reference case')
    saved = {k: {'save_sha256': puzzle[k]['save_sha256']} for k in ('portable-first', 'portable-second')}
    require(all(policy.checksum(v['save_sha256']) for v in saved.values()) and
            editor['document_sha256'] == policy.digest(policy.EDITED.encode()) and
            policy.checksum(editor['save_sha256']), 'Invalid reference files')
    for record in (ref, game):
        require(re.fullmatch(r'[0-9.]{3,30}', record['build']), 'Invalid Windows build')
    return dict(schema=1, suite='neko-runtime-review-1', system='NekoOS Arch development desktop x86_64',
                kernel=versions['linux'].replace('.arch', '-arch'), inventory=versions,
                packages_sha256=hashes['packages.lock'], system_sha256=hashes['system-template.img'],
                snapshots={kit.SNAPSHOT: kit.EXTRA, kit.OLDER: kit.OLDER_DB[2]},
                packages={name: sha for name, _, sha in (kit.PACKAGES | kit.OLDER_PACKAGES).values()},
                sources=source_hashes(), media_manifest=checksum, runner=runner,
                runtime=policy.VERSIONS, execution='local neko run, Wine, shared X11 and Z:/, offline',
                windows_guest=False, remote=False, acceleration=vm.acceleration()[1], qemu=qemu_version(),
                apps={'x64': ['NekoPad 1.0 -> 1.1', 'Orbit Tiles 1.0', 'run-x64'],
                      'x86': ['Lantern 1.0', 'run-x86']},
                reference=dict(build=ref['build'], sha256=policy.identity(ref),
                               fixture={'binaries': {'x64': {k: ref['fixture']['binaries']['x64'][k]
                                                             for k in kit.PROGRAMS}}},
                               samples={'x64': dict(cases=cases, document_sha256=editor['document_sha256'],
                                                    save_sha256=editor['save_sha256'])}),
                game_reference=dict(build=game['build'], sha256=policy.identity(game),
                                    fixture={'binaries': {'x86': {'Game.exe': game['fixture']['binaries']['x86']['Game.exe']}}},
                                    samples={'x86': saved}))


def create_pair(folder, template, base=None, latest=None):
    """Only work inside a fresh directory. A rollback uses A's root and B's newest data."""
    folder.mkdir(mode=0o700)
    disk, data = folder / 'system.qcow2', folder / 'data.img'
    if base is None:
        vm.create_qcow(disk, template)
        subprocess.run(['mkfs.ext4', '-q', '-F', '-m', '0', '-E', 'root_owner=1000:1000',
                        '-L', 'NEKOSAVES', str(data), '64M'], check=True)
    else:
        subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', '-F', 'qcow2',
                        '-b', str(base[0]), str(disk)], check=True)
        shutil.copyfile((latest or base)[1], data)
        require(not data.samefile(base[1]) and (not latest or not data.samefile(latest[1])),
                'User data not copied')
    return disk, data


def fingerprints(pair, base=None):
    disk, data = pair
    system = [vm.sha256_file(disk)]
    if base:
        system.append(vm.sha256_file(base[0]))
    return dict(system=policy.identity(system), data=vm.sha256_file(data))


def collect(guest, stage, previews):
    done = 'NEKO_REVIEW_COMPLETE_' + stage
    script = ('set -euo pipefail\n' + vm.GUEST_HELPERS +
              '\ndesktop_environment\nexport LC_ALL=C.UTF-8\npython3 -IBu /mnt/review.py ' + stage +
              '\n' + vm.marker_command(done))
    guest.send('bash -c ' + shlex.quote(script) + ' || ' + vm.marker_command('ARCH_GUEST_FAILED'))
    if stage != 'damaged':
        guest.wait('NEKO_REVIEW_SHOT_' + stage)
        guest.qmp.screenshot(previews / f'{PREFIX}-{stage}.png')
    guest.wait(done)
    lines = guest.content().splitlines()
    results = [vm.parse_json(s.split(' ', 1)[1], 'Compatibility result') for s in lines
               if s.startswith('NEKO_REVIEW_RESULT ')]
    require(len(results) == 1 and results[0]['stage'] == stage, 'Expected one compatibility event')
    item = results[0]
    cases = [vm.parse_json(s.split(' ', 1)[1], 'Reference event') for s in lines if s.startswith('NEKO_WIN_EVENT ')]
    cases = [e for e in cases if 'case' in e]
    order = policy.CASES if stage in ('baseline', 'candidate') else ()
    require([e['case'] for e in cases] == list(order), 'Missing or repeated application steps')
    for case in cases:
        require(case['arch'] == 'x64' and case['shell'] == case['observed']['exit'] & 255,
                'Incorrect architecture or exit code')
        item['observations']['case/' + case['case']] = case['observed']
    return item


def exercise(stage, pair, media, checksum, timeout, logs, previews):
    disk, data = pair
    folder = disk.parent
    qmp = folder / 'q.sock'
    firmware = None if stage == 'baseline' else vm.uefi_firmware(folder)
    cmd = vm.qemu_command(disk, 'grub', headless=True, qmp_path=qmp, firmware=firmware,
                          offline=True, no_reboot=True)
    cmd += ['-drive', f'file={str(media).replace(",", ",,")},format=raw,if=virtio,readonly=on',
            '-drive', f'file={str(data).replace(",", ",,")},format=raw,if=virtio']
    with vm.Guest(cmd, logs / f'{PREFIX}-{stage}.log', timeout=timeout) as guest:
        guest.wait_for_shell()
        guest.qmp = vm.QMP(qmp)
        try:
            guest.check(vm.DESKTOP_CHECK, 'NEKO_REVIEW_DESKTOP')
            before = vm.guest_storage(guest, stage + '-before')
            guest.check(tests.MOUNT.replace('@SHA@', checksum) + MOUNT_DATA, 'NEKO_REVIEW_MEDIA')
            if stage == 'baseline':
                guest.check(tests.RUNNER_INSTALL + profiles.package_command('prepare'), 'NEKO_REVIEW_INSTALL')
            elif stage != 'restored':
                guest.check(profiles.package_command('switch'), 'NEKO_REVIEW_SWITCH')
            guest.check(tests.RUNNER_CHECK, 'NEKO_REVIEW_LAUNCHER')
            result = collect(guest, stage, previews)
            result['guest_storage'] = [before, vm.guest_storage(guest, stage + '-after')]
        except (RuntimeError, ValueError, OSError):
            if guest.process.poll() is None:
                guest.qmp.screenshot(previews / f'{PREFIX}-failed.png')
            raise
        guest.poweroff()
    result['firmware'] = 'uefi' if firmware else 'bios'
    result['allocated_bytes'] = {name: p.stat().st_blocks * 512 for name, p in zip(('system', 'data'), pair)}
    return result


def verify(data, *, finished=True):
    if finished:
        require(data['result'] == 'passed' and data['stage'] == 'finished' and
                data['temporary_disks_removed'] is True, 'Incomplete review')
    inputs = data['inputs']
    sequence = data['events']
    require([e['stage'] for e in sequence] == list(policy.STAGES) and
            [e['firmware'] for e in sequence] == ['bios', 'uefi', 'uefi', 'uefi'] and
            len({e['boot'] for e in sequence}) == 4 and
            all(re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', e['boot']) for e in sequence),
            'Missing offline reboot')
    require(data['schema'] == inputs['schema'] == 1 and inputs['suite'] == 'neko-runtime-review-1'
            and inputs['acceleration'] in ('kvm', 'tcg') and inputs['qemu'].startswith('QEMU emulator version ')
            and (set(inputs['sources']) == set(TOOLS) or policy.identity(inputs['sources']) == LEGACY_SOURCES)
            and all(policy.checksum(s) for s in inputs['sources'].values())
            and inputs['windows_guest'] is False and inputs['remote'] is False and
            inputs['runtime'] == policy.VERSIONS and inputs['packages'] ==
            {name: sha for name, _, sha in (kit.PACKAGES | kit.OLDER_PACKAGES).values()} and
            inputs['snapshots'] == {kit.SNAPSHOT: kit.EXTRA, kit.OLDER: kit.OLDER_DB[2]},
            'Unreviewed environment')
    a, bad, b, returned = sequence
    require(not a['previous'] and a['active'] == bad['previous'] == b['previous'] == returned['previous']
            and not bad['active'], 'Changed baseline profile')
    for item in (a, b, returned):
        require(set(item['active']) == set(kit.ARCHES) and all(profiles.registry(value)
                for value in item['active'].values()), 'Invalid registry evidence')
    require(len({s['canary'] for row in (a, b) for s in row['active'].values()}) == 4 and
            all(returned['active'][arch]['canary'] == a['active'][arch]['canary'] for arch in kit.ARCHES),
            'Rollback did not restore both old profiles')
    require(len({e['pair']['system'] for e in sequence}) == 4 and
            all(e['parent_system'] == a['pair']['system'] for e in sequence[1:]) and
            bad['source_data'] == b['source_data'] == a['pair']['data'] and
            returned['source_data'] == b['pair']['data'] != a['pair']['data'] and
            a['parent_system'] is None and a['source_data'] is None, 'Wrong disk lineage')
    for event in sequence:
        stage = event['stage']
        review = event['decision']
        pair = event['pair']
        sizes = event['allocated_bytes']
        require(set(sizes) == {'system', 'data'} and all(type(n) is int and n > 0 for n in sizes.values()),
                'Missing disk allocation')
        require(event['baseline_unchanged'] is True, 'Last good image changed')
        if stage == 'damaged':
            negative = policy.expected(stage, inputs)
            negative['open_save'] = 72
            expected = policy.decide(stage, inputs, negative, pair=pair)
            require(expected['result'] == 'regression' and policy.identity(expected) == policy.identity(review)
                    and not policy.allows(review, inputs, pair, stage) and event['selected'] == 'baseline',
                    'The injected fault was not caught')
        else:
            require(policy.allows(review, inputs, pair, stage) and event['selected'] == stage,
                    'No verified runtime to select')


def check_current(report, probes, games):
    """Recheck working inputs only. Never boot or approve a VM using a stored JSON receipt."""
    data = vm.read_json(report)
    verify(data)
    inputs = data['inputs']
    _, hashes, mode = vm.verify_images(ROOT)
    require(mode == 'grub' and hashes['system-template.img'] == inputs['system_sha256']
            and hashes['packages.lock'] == inputs['packages_sha256'] and source_hashes() == inputs['sources']
            and vm.acceleration()[1] == inputs['acceleration'] and qemu_version() == inputs['qemu'],
            'The system, test or execution environment changed. Repeat the review')
    with tempfile.TemporaryDirectory(prefix='win-compare-', dir=ROOT / 'build') as name:
        work = Path(name)
        _, checksum, ref, binary = kit.medium(probes, work, runner=True, profiles=True, review=games,
                                              compare_only=True)
        puzzle = binary.pop('review')
        binary.pop('build_ms')
        require(checksum == inputs['media_manifest'] and binary == inputs['runner']
                and policy.identity(ref) == inputs['reference']['sha256']
                and policy.identity(puzzle) == inputs['game_reference']['sha256'],
                'The medium, launcher, Windows probes or reference changed. Repeat the review')
    print('NEKO_REVIEW_INPUTS_MATCH')


def run(probes, games, timeout, *, require_kvm=False):
    logs = vm.safe_directory(ROOT / 'build/logs', create=True)
    previews = vm.safe_directory(ROOT / 'out/previews', create=True)
    summary = logs / f'{PREFIX}-summary.json'
    data = dict(schema=1, result='incomplete', events=[], stage='preparation',
                repeat='bash os arch test-windows-update --kit build/probes-01 --games build/lantern-01')

    def save():
        with vm.open_guarded_log(summary) as log:
            log.write((json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode())

    save()
    try:
        reason = requirement(require_kvm=require_kvm)
        if reason:
            data['result'] = reason
            raise RuntimeError('Review prerequisites not met: ' + reason)
        images, hashes, mode = vm.verify_images(ROOT)
        if mode != 'grub':
            data['result'] = 'unsupported'
            raise RuntimeError('The compatibility test needs a GRUB disk image')
        template = images / 'system-template.img'
        with tempfile.TemporaryDirectory(prefix='win-review-', dir=ROOT / 'build') as name:
            work = Path(name)
            sources = source_hashes()
            media, checksum, ref, runner = kit.medium(probes, work, runner=True, profiles=True, review=games)
            game = runner.pop('review')
            runner.pop('build_ms')
            inputs = inputs_for(images, hashes, ref, game, runner, checksum)
            require(inputs['sources'] == sources, 'Test sources changed during preparation')
            data['inputs'] = inputs
            save()
            pairs, selected = {}, None
            for stage in policy.STAGES:
                data['stage'] = stage
                save()
                print('NEKO_REVIEW_STAGE', stage, flush=True)
                base = pairs.get('baseline')
                latest = pairs.get('candidate')
                pair = create_pair(work / stage, template, base, latest)
                before = vm.sha256_file(pair[1]) if base else None
                if base:
                    source = data['events'][2 if latest else 0]
                    require(before == source['pair']['data'] and
                            policy.allows(source['decision'], inputs, fingerprints(latest or base, base if latest else None),
                                          source['stage']), 'Source disks changed since review')
                item = exercise(stage, pair, media, checksum, timeout, logs, previews)
                require(item['previous'] == (data['events'][0]['active'] if base else {}),
                        'The earlier registry was not restored')
                if stage == 'restored':
                    require(all(item['active'][arch]['canary'] == item['previous'][arch]['canary']
                                for arch in kit.ARCHES), 'Profile marker missing on rollback')
                stamp = fingerprints(pair, base)
                decision = policy.decide(stage, inputs, item.pop('observations'), pair=stamp)
                previous = data['events'][0]['pair'] if base else None
                intact = not base or fingerprints(base) == previous
                require(intact and sources == source_hashes(), 'Changed baseline or test definition')
                if policy.allows(decision, inputs, fingerprints(pair, base), stage):
                    selected = stage
                    pairs[stage] = pair
                item.update(pair=stamp, decision=decision, baseline_unchanged=intact, selected=selected,
                            parent_system=previous['system'] if previous else None, source_data=before)
                data['events'].append(item)
                save()
                print('NEKO_REVIEW_DECISION', stage, decision['result'], 'selected', selected, flush=True)
                if stage == 'damaged':
                    require(decision['result'] == 'regression' and selected == 'baseline', 'Bad candidate accepted')
                elif selected != stage:
                    data['result'] = decision['result']
                    raise RuntimeError('The proposed runtime failed review')
            verify(data, finished=False)
            require(vm.sha256_file(template) == inputs['system_sha256'] and
                    vm.sha256_file(images / 'packages.lock') == inputs['packages_sha256'] and
                    sources == source_hashes(), 'The tested build has changed')
        require(not work.exists(), 'Temporary disks remain')
        data.update(result='passed', stage='finished', temporary_disks_removed=True)
    except PermissionError:
        data['result'] = 'permission-denied'
        raise
    finally:
        save()
    print('NEKO_WINDOWS_UPDATE_PASSED')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--kit', type=Path, required=True, help='local Test-WindowsProbes.ps1 kit')
    parser.add_argument('--games', type=Path, required=True, help='separate Test-WindowsGame.ps1 kit')
    parser.add_argument('--timeout', type=int, default=1500)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--require-kvm', action='store_true', help='report when hardware acceleration is unavailable')
    group.add_argument('--check-current', type=Path, help='compare a past report with local inputs without starting a VM')
    args = parser.parse_args()
    if os.geteuid() == 0 or sys.platform != 'linux' or str(ROOT).startswith('/mnt/') or args.timeout < 1:
        parser.error('use the regular Linux user, native workspace and positive timeout')
    try:
        with vm.file_lock(ROOT / 'build/arch/.test.lock'), vm.file_lock(ROOT / 'build/arch/.build.lock', shared=True):
            probes = vm.safe_directory(Path(os.path.abspath(args.kit)))
            games = vm.safe_directory(Path(os.path.abspath(args.games)))
            if args.check_current:
                check_current(args.check_current, probes, games)
            else:
                run(probes, games, args.timeout, require_kvm=args.require_kvm)
    except (RuntimeError, ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_WINDOWS_UPDATE_FAILED: {error}')
