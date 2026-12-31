#!/usr/bin/env python3
"""Exercise a pinned Steam Linux Runtime in the disposable gaming profile, without an account."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import subprocess as sp
import sys
import time
from unittest.mock import patch

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_input as controls
import arch_personal as personal
import arch_personal_test as seat
import arch_personal_vm as wire
import arch_render_test as scenes
from arch_report import object_fields, replay, require, verify_blob
import arch_runtime_kit as kit
import arch_runtime_report as report
import arch_runtime_screen as view
import arch_steam_test as steam
import arch_update as update
import arch_virgl as vg
import arch_vm as vm

ROOT = vm.ROOT


def launcher(work, manager, screen, gpu):
    """Use the gaming VM's real UEFI, seat and networking rules on a private VirGL screen."""
    original = wire.qemu
    directory = personal.destination(work, 'games')
    require(work.parent == ROOT / 'build' and re.fullmatch('pc-[a-z0-9_]{8}', work.name)
            and vm.safe_directory(work).resolve() == work and work.stat().st_uid == os.getuid()
            and work.stat().st_mode & 0o077 == 0 and manager.directory == directory
            and gpu in report.ORDER, 'Only a disposable gaming seat is supported')

    def command(disk, home, tmp, endpoint, **options):
        require(options == dict(visible=False, uefi=True, offline=True, staging=False, games=True)
                and tmp.parent == directory and tmp.name.startswith('seat-')
                and disk.parent == directory and home.parent == directory and home == manager.home
                and disk != home and all(vm.safe_regular(p, writable=True).st_uid == os.getuid()
                                         for p in (disk, home)), 'Unexpected VM or disk')
        cmd = original(disk, home, tmp, endpoint, **options)
        for key, value in (('-display', 'none'), ('-serial', 'null'), ('-accel', 'kvm'),
                           ('-nic', 'none'), ('-machine', 'q35'), ('-m', '4096M'), ('-smp', '4')):
            require(cmd.count(key) == 1 and cmd[cmd.index(key)+1] == value, 'Unexpected QEMU ' + key)
        require(cmd.count('virtio-vga') == 1 and '-netdev' not in cmd, 'Unexpected device')
        cmd[cmd.index('-display') + 1] = vg.PROFILE['display']
        cmd[cmd.index('virtio-vga')] = vg.PROFILE['device']
        # The QMP socket may be relative to ROOT. No bind of ROOT, the manager, or the user's HOME.
        mounts = ['--bind', tmp, tmp, '--bind', disk, disk, '--bind', home, home]
        return [*vg.private_host(screen, gpu, mounts, ROOT), '--', *cmd, '-no-user-config']

    return command


def receive(work, manager, gpu):
    with manager.locked_state():
        path = '/frost/steam-qa.json'
        info = steam.disk_tool(work, manager, 'debugfs', '-R', 'stat ' + path)
        size = re.search(rb'\bSize:\s*(\d+)\b', info)
        require(b'Type: regular' in info and re.search(rb'User:\s*1000\s', info)
                and size and 0 < int(size[1]) <= 65536, 'Missing bounded guest result')
        raw = steam.disk_tool(work, manager, 'debugfs', '-R', 'cat ' + path)
    require(len(raw) == int(size[1]), 'Incomplete guest result')
    record = json.loads(raw, object_pairs_hook=object_fields)
    if record.get('step') != 'done':
        details = record.get('error', '')
        if details not in ('identity', 'geometry', 'client', 'profile', 'archive', 'bases', 'helper', 'valve',
                           'command', 'file', 'game', 'abi', 'draw', 'container', 'desktop', 'focus', 'task',
                           'render', 'namespace', 'launch', 'play', 'close', 'changed', 'save', 'unexpected'):
            details = 'incomplete'
        if details == 'unexpected' and type(record.get('line')) is int and 0 < record['line'] <= 999:
            details += ' at line ' + str(record['line'])
        raise RuntimeError(f'Runtime guest failed on {gpu} ({details})')
    report.check_guest(record, gpu)
    return record


def interact(session, screen, end):
    """Match the live 448 x 252 pattern before sending input, once per new window."""
    result = {}
    for bits, api in scenes.report.CASES:
        key = api + str(bits)
        limit = min(time.monotonic() + (200 if not result else 60), end)
        while time.monotonic() < limit and session.process.poll() is None:
            current = scenes.frame(screen.screen())
            if current is not None:
                time.sleep(.8)
                if current == scenes.frame(screen.screen()):
                    break
            time.sleep(.15)
        else:
            raise RuntimeError('No interactive runtime window for ' + key)
        size, x, y = current
        require(size == vg.display.SIZE, 'Unexpected guest resolution')
        if api == 'opengl':
            session.qmp.key('spc')
        else:
            controls.pointer(session.qmp, size, x + 145, y + 168)
            controls.click(session.qmp)
        limit = min(time.monotonic() + 10, end)
        while scenes.frame(screen.screen()) is not None:
            require(time.monotonic() < limit, 'No response to virtual input')
            time.sleep(.1)
        result[key] = len(scenes.POINTS)
        print('NEKO_RUNTIME_SCENE', key, flush=True)
    return result


def exercise(work, manager, secret, gpu, previews, timeout):
    print('NEKO_RUNTIME_BOOT', gpu, flush=True)
    view_dir = work / ('view-' + gpu)
    view_dir.mkdir(mode=0o700)
    failure = None
    with vg.display.private(view_dir) as screen:
        # Only the display and process mounts change in this one test process.
        # The same launcher, account handshake, inventory and real LightDM stay in use.
        with patch.object(wire, 'qemu', launcher(work, manager, screen, gpu)), \
                manager.selected(uefi=True, login=True, offline=True) as session:
            seat.sign_in_at_greeter(session, 'frost', secret, lambda *_: None, gpu)
            vg.align(screen, view_dir)
            seat.launch(session.qmp, 'python3 -IB /home/qa.py ' + gpu)
            end = time.monotonic() + timeout
            try:
                scanout = interact(session, screen, end)
                frames = view.play(session, screen, gpu, end, previews)
            except (ValueError, RuntimeError) as err:
                failure = err
                end = min(end, time.monotonic() + 8)
            while session.process.poll() is None and time.monotonic() < end:
                time.sleep(.5)
            if failure is not None and session.process.poll() is None:
                raise failure
            require(session.process.poll() is not None, 'No clean exit after the runtime test')
            session.poweroff()
    guest = receive(work, manager, gpu)
    if failure is not None:
        raise failure
    return dict(gpu=gpu, selectors=vg.selection(gpu), guest=guest, scanout=scanout, frames=frames,
                exit_code=0, poweroff=True)


def run(args):
    folder, _ = vg.preflight()
    logs = vm.safe_directory(ROOT / 'build/logs', create=True)
    previews = vm.safe_directory(ROOT / 'out/previews', create=True)
    sources = {n: vm.sha256_file(ROOT / n) for n in report.SOURCES}
    data = dict(schema=report.SCHEMA, sources=sources, profile=report.PROFILE,
                inventory=personal.GAMES_PACKAGES, inputs=kit.expected(), host=vg.host(), boots=[])
    with vm.file_lock(folder / '.test-personal.lock'), vm.file_lock(folder / '.build.lock', shared=True), \
            seat.laboratory(ROOT, games=True) as work:
        images, hashes = personal.verified_template(work, games=True)
        stamp = sp.check_output(['bash', 'scripts/arch-profile.sh', 'games'], cwd=ROOT, timeout=60)
        require(stamp == vm.read_regular(images / 'snapshot.txt'), 'Rebuild the games template first')
        data['template'] = hashes['system-template.img']
        kit.prepare(work, args.packages)
        secret = secrets.token_hex(10)
        setup = personal.parse(['create', '--games', '--user', 'frost', '--role', 'standard',
                                '--locale', 'ru_RU.UTF-8', '--timeout', str(args.timeout)])
        personal.command(work, setup, supply=lambda: wire.secret_bytes(secret))
        manager = personal.manager_for(work, 'games', args.timeout)
        require(manager.games_profile(), 'Wrong gaming profile')
        seat.verify_configuration(manager, secret)
        original = seat.document(manager)
        steam.install_test(work, manager, kit.program(ROOT))
        kit.install(work, manager)
        for gpu in report.ORDER:
            data['boots'].append(exercise(work, manager, secret, gpu, previews, args.timeout))
            require(seat.document(manager) == original, 'The unrelated test document changed')
        seat.verify_configuration(manager, secret)
        require(hashes == personal.verified_template(work, games=True)[1] and data['host'] == vg.host()
                and all(vm.sha256_file(ROOT / p) == h for p, h in sources.items()), 'Changed test inputs')
        data.update(result='passed', document_unchanged=True, template_unchanged=True)
        summary = report.validate(data)
    output = logs / 'arch-steam-runtime.json'
    update.atomic_json(output, data)
    return dict(report_sha256=vm.sha256_file(output), **summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--verify', type=Path, help='Validate a saved report without running a VM')
    mode.add_argument('--download', action='store_true', help='Fetch the pinned public runtime and Linux game')
    mode.add_argument('--packages', type=Path, help='Read all four pinned archives from a Linux directory')
    parser.add_argument('--timeout', type=int, help='Maximum guest test time per desktop, seconds')
    parser.add_argument('--commit', help='Source commit for --verify')

    args = parser.parse_args()

    def check_sources(data):
        for name in report.SOURCES:
            verify_blob(args.commit, name, data['sources'][name])

    try:
        if args.verify:
            if args.timeout is not None:
                parser.error('No VM timeout with --verify')
            result = replay(args.verify, report.validate, check_sources, args.commit is not None)
        else:
            if args.timeout is None:
                args.timeout = 540
            if args.commit is not None or not 90 <= args.timeout <= 1800:
                parser.error('Timeout range 90..1800 seconds, --commit needs --verify')
            result = run(args)
    except (OSError, RuntimeError, TypeError, KeyError, ValueError, sp.SubprocessError) as err:
        raise SystemExit('Steam Linux Runtime QA failed: ' + str(err))
    print('NEKO_STEAM_RUNTIME_PASSED', json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
