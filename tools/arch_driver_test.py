#!/usr/bin/env python3
"""Exercise offline graphics updates, first-boot checks and recovery on temporary managed images."""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess as sp
import sys
import tempfile
import time

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import arch_driver_kit as kit
import arch_driver_report as report
import arch_driver_trial as trial
import arch_driver_video as media
from arch_report import replay, require
import arch_update as update
import arch_vm as vm

ROOT = vm.ROOT
FAULT = r'''set -o noclobber
mkdir -p /etc/X11/xorg.conf.d
file=/etc/X11/xorg.conf.d/99-neko-driver-qa.conf
test ! -L "$file"
printf '%s\n' 'NekoInvalidDirective "stop"' >"$file"
test -f "$file"'''


def documents(number, *, create=False):
    """Observe the mounted ext4 volume and read the complete bytes, not just filenames."""
    lines = [update.HOME_CHECK, 'set -o noclobber',
             'home_uuid=$(findmnt -rn -o UUID /home)', 'test -n "$home_uuid"']
    names = [shlex.quote('/home/neko/Documents/' + s) for s in list(report.NOTES)[:number]]
    if create:
        lines.append('printf %s ' + shlex.quote(list(report.NOTES.values())[number - 1]) + ' > ' + names[-1])
    lines += ['test -O ' + name + ' && test -f ' + name + ' && ! test -L ' + name + ' || exit 4' for name in names]
    lines.append('printf "NEKO_DRIVER_HOME %s" "$home_uuid"')
    for name in names:
        lines.append("printf ' %s' \"$(sha256sum <" + name + " | cut -d' ' -f1)\"")
    lines.append("printf '\\n'")
    return '\n'.join(lines)


def note_result(m, tag, number):
    text = vm.terminal_text((m.logs / ('arch-update-' + tag + '.log')).read_text(errors='replace'))
    home, hashes = trial.one(text, r'NEKO_DRIVER_HOME (' + trial.BOOT_ID + r') ([a-f0-9 ]+)')
    require(hashes.split() == report.note_hashes(number), 'Unexpected document content')
    m.report['documents'][tag] = dict(home=home, sha256=hashes.split())
    require(home == m.report['documents']['seed']['home'], 'Boot selected a different HOME')


def view(guest, log, number):
    name = list(report.NOTES)[number - 1]
    file = shlex.quote('/home/neko/Documents/' + name)
    trial.check(guest, r'''desktop_environment
nohup mousepad @FILE@ </dev/null >"$XDG_RUNTIME_DIR/driver-view.log" 2>&1 &
for i in {1..100}; do
    title=$(xdotool getactivewindow getwindowname 2>/dev/null || :)
    if [[ "$title" == *@NAME@* ]] && [[ "$title" == *Mousepad* ]]; then break; fi
    sleep .15
done
printf 'NEKO_DRIVER_VIEW %s\n' "$title"
[[ "$title" == *@NAME@* ]] && [[ "$title" == *Mousepad* ]] || exit 6
'''.replace('@FILE@', file).replace('@NAME@', shlex.quote(name)))
    time.sleep(.5)
    guest.qmp.screenshot(log)
    guest.qmp.key('alt-f4')
    return vm.sha256_file(log)


def selected(m, tag, target, number, *, uefi=False, create=False, cause=None, damage=False):
    initial = m.load(check_disks=False)
    armed = initial['trial'] is not None
    require(armed == (tag != 'repeat'), 'Unscheduled trial')
    expected = initial['previous' if cause else 'active']
    record = initial['generations'][expected]
    require(record['snapshot'] == target and record['graphics'] == m.report['verified'][trial.NAMES[target]]['graphics'],
            'Wrong generation or changed graphics requirement')
    actual = tag + '-recovered' if cause else tag
    playback = media.Playback() if m.report['schema'] == 4 else None
    with m.guarded_boot(tag=tag, uefi=uefi, timeout=m.timeout, offline=True, channel=playback) as guest:
        require(guest.log.stem == 'arch-update-' + actual, 'Wrong boot path')
        state = m.load(check_disks=False)
        require(state['active'] == expected and not state['trial'] and not state['pending'], 'Unconfirmed boot')
        if cause:
            recovery = state['last_recovery']
            require(recovery['cause'] == cause and recovery['failed'] == initial['active']
                    and recovery['restored'] == expected and state['previous'] == initial['active'],
                    'Unexpected fallback or failure reason')
        else:
            require(state['last_recovery'] == initial['last_recovery'], 'Unexpected fallback')
        trial.check(guest, 'test "$(cat /usr/share/nekoos/managed-generation)" = ' + expected + '\n' +
                    documents(number, create=create))
        require(m.facts(guest) == record['facts'], 'Wrong booted package inventory')
        note_result(m, actual, number)
        if cause or tag == 'first-update':
            picture = m.previews / ('arch-update-' + actual + '.png')
            m.report['screens'][actual] = view(guest, picture, number)
        if damage:
            require(target == kit.NEXT and tag == 'restored-update', 'Unexpected destination for Xorg control')
            trial.root(guest, FAULT)
        if playback:
            movie = playback.capture(m, guest, actual)
        guest.poweroff(timeout=125)
    if playback:
        require(m.report['boots'][-1].get('shutdown') is True, 'Unconfirmed media shutdown')
        movie['shutdown'] = True
        m.report['video'][actual] = movie
    m.report['selections'][actual] = dict(generation=expected, snapshot=target, armed=armed, reason=cause)
    print('NEKO_DRIVERS_DESKTOP', actual, target, number, 'documents', flush=True)


def digests(m):
    state = m.load()
    return {key: vm.sha256_file(m.home if key == 'home' else m.disk(state[key]))
            for key in ('active', 'previous', 'home')}


def incomplete(m):
    before = digests(m)
    original = m.load()
    try:
        m.prepare(fault='incomplete', use_cache=False, compact=True)
    except trial.RehearsalFailure:
        pending = m.load()['pending']
        require(pending and pending['phase'] == 'failed' and not os.path.lexists(m.private_home(pending['id'])),
                'Failed transaction leaked HOME or became bootable')
    else:
        raise RuntimeError('Accepted incomplete driver stage')
    try:
        m.activate(replace_previous=True)
    except RuntimeError as err:
        require(str(err) == 'Only a completely tested candidate may be activated', 'Unrelated activation error')
    else:
        raise RuntimeError('Incomplete graphics generation was selectable')
    m.discard()
    after = digests(m)
    require(before == after and m.load() == original, 'Damaged original disks or selector')
    m.report['incomplete'] = dict(before=before, after=after, activation='refused', discarded=True)
    print('NEKO_DRIVERS_PRESERVED', flush=True)


def acceleration(m):
    # This VM has no NVIDIA card. Demand one for exactly one armed boot
    # to show why four software passes and a working Xfce are insufficient.
    m.rollback()
    initial = m.load()
    candidate = initial['active']
    proof = initial['generations'][candidate]['graphics']
    require(initial['trial'] and proof == m.report['verified']['after']['graphics'], 'Wrong test candidate')
    initial['generations'][candidate]['graphics'] = dict(proof, require='nvidia')
    m.save(initial)
    selected(m, 'acceleration', kit.BASE, 3, cause='graphics_not_ready')
    log = vm.terminal_text((m.logs / 'arch-update-acceleration.log').read_text(errors='replace'))
    trial.one(log, r'NEKO_BOOT_READY_[a-f0-9]{32}')
    trial.one(log, r'NEKO_DRIVER_REFUSED acceleration')
    require('NEKO_GRAPHICS_CONFIRMED_' not in log and 'NEKO_DRIVER_DESKTOP ' not in log, 'False acceleration')
    modes = trial.one(log, r'NEKO_DRIVER_RENDER (\S+)')
    require(modes == trial.MODES, 'Expected a software-only machine')
    m.report['acceleration'] = dict(desktop='ready', required='nvidia', renderer=modes, refused='acceleration')
    # Restore the original requirement on the now inactive disposable copy.
    with m.locked_state() as (current, _, _):
        require(current['previous'] == candidate and
                current['generations'][candidate]['graphics'] == dict(proof, require='nvidia'),
                'Unexpected test state')
        current['generations'][candidate]['graphics'] = proof
        m.save(current)


def scenario(m, images):
    for name in (*update.HELPER_INPUTS, *update.APP_INPUTS):
        target = m.root / name
        vm.safe_directory(target.parent, create=True)
        with target.open('xb') as f:
            f.write(vm.read_regular(ROOT / name))
    m.select_catalog(kit.BASE)
    m.initialize(images)
    active = m.load()['active']
    m.health(active, m.home, 'seed', extra=documents(1, create=True) + '\n' + trial.OBSERVE)
    note_result(m, 'seed', 1)
    log = vm.terminal_text((m.logs / 'arch-update-seed.log').read_text(errors='replace'))
    m.report['adapters'] = dict(seed=trial.observed(log), probe=vm.sha256_file(ROOT / 'build/arch/graphics-probe'))
    require(m.report['adapters']['seed'] == ['1af4:1050=virtual'], 'Expected the isolated virtio control')
    print('NEKO_DRIVERS_GROUP', *m.report['adapters']['seed'], flush=True)
    m.prepare(use_cache=False, compact=True)
    m.activate()
    selected(m, 'first-base', kit.BASE, 1)
    m.select_catalog(kit.NEXT)
    if m.report['schema'] != 4:
        incomplete(m)
    m.prepare(use_cache=False, compact=True)
    m.activate(replace_previous=True)
    selected(m, 'first-update', kit.NEXT, 2, uefi=True, create=True)
    m.rollback()
    selected(m, 'manual', kit.BASE, 3, create=True)
    if m.report['schema'] != 4:
        acceleration(m)
        m.rollback()
        selected(m, 'restored-update', kit.NEXT, 3, uefi=True, damage=True)
        m.rollback()
        selected(m, 'before-xorg', kit.BASE, 3, uefi=True)
        m.rollback()
        selected(m, 'xorg', kit.BASE, 3, uefi=True, cause='desktop_not_ready')
        log = vm.terminal_text((m.logs / 'arch-update-xorg.log').read_text(errors='replace'))
        require(re.search(r'Parse error on line 1 .*' + re.escape(trial.XCONF), log)
                and '"NekoInvalidDirective" is not a valid keyword' in log
                and 'NEKO_BOOT_READY_' not in log and 'NEKO_DRIVER_RENDER' not in log, 'No Xorg startup failure')
        m.report['xorg'] = dict(file=trial.XCONF, line=1, rejected='NekoInvalidDirective')
    selected(m, 'repeat', kit.BASE, 3)
    history = vm.read_json(m.directory / update.catalog.CHECKPOINT)
    require(history['sequence'] == 2 and history['sha256'] == m.report['catalogs']['after']['approval'],
            'A fallback rewound the trusted catalog')
    m.report['history'] = history


def export_files(m, logs, previews):
    for folder, target, pattern in ((m.logs, logs, 'arch-update-*.log'), (m.previews, previews, 'arch-update-*.png')):
        for source in folder.glob(pattern):
            name = source.name.replace('arch-update-', 'arch-driver-', 1)
            raw = vm.read_regular(source)
            with vm.open_guarded_log(target / name) as out:
                out.write(raw)


def exercise(args, logs, previews, work):
    summary = logs / ('arch-driver-video-summary.json' if args.video else 'arch-driver-summary.json')
    if args.video:
        logs = vm.safe_directory(logs / 'arch-driver-video', create=True)
        previews = vm.safe_directory(previews / 'arch-driver-video', create=True)
    update.atomic_json(summary, {'result': 'incomplete'})
    images = vm.verify_images(ROOT)
    require(images[2] == 'grub', 'Need a GRUB desktop template')
    config = dict(machine='q35', gpu='virtio-vga', physical=False, network='none', memory_mb=2048, vcpus=2,
                  qemu=sp.check_output(['qemu-system-x86_64', '--version'], text=True, timeout=10).split()[3],
                  accelerator=vm.acceleration()[1])
    names = report.VIDEO_SOURCES if args.video else report.SOURCES
    sources = {f: vm.sha256_file(ROOT / f) for f in names}
    print('NEKO_DRIVERS_KIT', flush=True)
    medium, metadata = kit.prepare(work, ROOT / 'build/arch/rootfs', args.packages, args.toolchain32)
    report.check_kit(metadata)
    data = dict(schema=3, sources=sources, platform=config, images=images[1], kit=metadata,
                result='incomplete', boots=[], catalogs={}, verified={}, documents={}, selections={}, screens={})
    if args.video:
        config['playback_cpus'] = args.cpus or 2
        data.update(schema=4, video={})
    m = trial.DriverManager(work, args.timeout, medium, metadata, data)
    try:
        scenario(m, images)
        data['after'] = vm.verify_images(ROOT)[1]
        data['kit_after'] = vm.sha256_file(medium)
        require(all(vm.sha256_file(ROOT / name) == digest for name, digest in sources.items()), 'Test code changed')
    finally:
        update.atomic_json(summary, data)
        export_files(m, logs, previews)
    data['result'] = 'passed'
    verified = report.validate(data, video=args.video)
    update.atomic_json(summary, data)
    return verified


def run(args):
    require(sys.platform == 'linux' and os.geteuid() and ROOT.resolve() == ROOT
            and not str(ROOT).startswith('/mnt/'), 'Run as an ordinary Linux user in the Linux workspace')
    logs = vm.safe_directory(ROOT / 'build/logs', create=True)
    previews = vm.safe_directory(ROOT / 'out/previews', create=True)
    folder = vm.safe_directory(ROOT / 'build/arch')
    require(shutil.disk_usage(folder).free >= 30 * 1024**3, 'Need 30 GiB under build/arch')
    with vm.file_lock(folder / '.test.lock'), vm.file_lock(folder / '.build.lock', shared=True):
        with tempfile.TemporaryDirectory(prefix='gd-', dir=folder) as temp:
            return exercise(args, logs, previews, Path(temp))


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--verify', type=Path, help='Read a saved report without launching a VM')
    mode.add_argument('--download', action='store_true', help='Fetch the pinned kernel and graphics packages')
    mode.add_argument('--packages', type=Path, help='Read a Linux cache with date directories and packages/<digest>')
    parser.add_argument('--video', action='store_true',
                        help='Separate mpv/Firefox update and manual rollback, without injected failures')
    parser.add_argument('--cpus', type=int, choices=(2, 4), help='Only --video desktop sessions, default 2')
    parser.add_argument('--toolchain32', type=Path, help='Private Ubuntu i386 compiler sysroot matching rustc')
    parser.add_argument('--timeout', type=int, help='Maximum seconds per boot')
    parser.add_argument('--commit', help='Check source hashes against the full commit with --verify')
    args = parser.parse_args()
    if args.cpus is not None and (not args.video or args.verify):
        parser.error('--cpus requires a new --video test')
    if args.verify:
        if args.timeout is not None or args.toolchain32 is not None:
            parser.error('the offline verifier takes no compiler or VM options')
        result = replay(args.verify, lambda data: report.validate(data, video=args.video),
                        lambda data: report.source_check(data, args.commit), args.commit is not None)
    else:
        if args.timeout is None:
            args.timeout = 720
        if args.commit is not None or not 30 <= args.timeout <= 3600:
            parser.error('use --commit only for a saved report, timeout range 30..3600 seconds')
        result = run(args)
    print('NEKO_DRIVERS_PASSED', json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, TypeError, KeyError, ValueError, sp.SubprocessError) as error:
        raise SystemExit('Driver QA failed: ' + str(error))
