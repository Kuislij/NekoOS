"""Exercise Steam in a new personal VM only. Never open a user's games profile."""
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time

import arch_personal as personal
import arch_personal_test as seat
import arch_personal_vm as wire
import arch_report as report
import arch_update as update
import arch_vm as vm

require = report.require
LIBS = {bits: dict.fromkeys(('OpenGL', 'Vulkan', 'PulseAudio', 'PipeWire', 'SDL', 'glibc', 'JSON-GLib'), True)
        for bits in ('32', '64')}
PHASES = ('space', 'offline', 'download', 'reopen')
FILES = (*seat.FILES, 'tools/arch_steam_test.py', 'tools/arch_steam_guest.py', 'tools/arch_report.py',
         'games/packages.x86_64', 'games/airootfs/usr/share/nekoos/steam-profile',
         'games/airootfs/usr/local/lib/nekoos/apps/steam_client.py', 'live/packages.gpu.x86_64',
         'games/airootfs/usr/local/lib/nekoos/apps/discord_client.py',
         'games/airootfs/usr/local/lib/nekoos/apps/client_catalog.py', 'games/frame_log.rs',
         'games/airootfs/usr/local/lib/nekoos/apps/game_window.py',
         'games/airootfs/usr/local/lib/nekoos/apps/game_choice.py',
         'games/airootfs/usr/local/lib/nekoos/apps/game_sources.py',
         'tools/arch_steam_packages.py',
         'arch/airootfs/usr/local/bin/neko-apps', 'personal/seat.rs', 'arch/packages.x86_64',
         'arch/airootfs/usr/local/lib/nekoos/apps/catalog.c',
         'arch/airootfs/usr/local/lib/nekoos/apps/neko_apps.py',
         'arch/airootfs/usr/local/lib/nekoos/apps/neko_access.py')


GPU_SCHEMA = 'neko-steam-window-1'


def inputs(schema):
    if schema == GPU_SCHEMA:
        import arch_graphics_test as ui
        return set(FILES).union(ui.SOURCES)
    return set(FILES)


def sources(root, schema=None):
    return {f: vm.sha256_file(root / f) for f in sorted(inputs(schema))}


def virtual_window(sample, scope, request):
    require(type(sample) is dict, 'Missing window sample')
    frames = sample.get('presentations')
    updates = sample.get('updates')
    require(type(frames) is int and 0 <= frames <= 100000 and type(updates) is int
            and 0 <= updates <= 1000 and frames + updates > 0, 'No visible changes')
    expected = dict(status='sampled', scope=scope, request=request, presentations=frames,
                    updates=updates, local=False, activity=dict(source='none'))
    require(report.same(sample, expected), 'Unexpected window information or physical GPU claim')
    return expected


def validate_gpu(row):
    require(type(row) is dict and type(row.get('samples')) is list and len(row['samples']) == 3,
            'Missing GPU checks')
    trials = []
    for trial, mode in zip(row['samples'], ('unset', 'nvidia', 'unset'), strict=True):
        require(type(trial) is dict, 'Invalid GPU check')
        sample = virtual_window(trial.get('sample'), 'steam', mode)
        trials.append(dict(sample=sample, mismatch='refused', visible=True, xres_owner=True))
    require(report.same(row, dict(step='done', phase='gpu', uid=1000, client=False, source='vkcube',
                                  samples=trials, cancelled=True, library_fixture=True, record_unchanged=True)),
            'Unexpected per-window evidence or guest data')


def validate_phase(row, phase, schema='neko-steam-3'):
    # Explicit, closed field lists. Steam configuration, environment, paths, raw
    # graphics reports and identifiers must not make it into the published file.
    require(type(row) is dict and type(row.get('free_mib')) is int and
            (0 < row['free_mib'] < 4096 if phase == 'space' else 6144 <= row['free_mib'] <= 32768),
            'Unexpected library capacity')
    expected = dict(step='done', phase=phase, uid=1000, libraries=LIBS, card=True, free_mib=row['free_mib'],
                    client=phase == 'reopen', ready=phase in ('download', 'reopen'))
    if phase in ('space', 'offline'):
        expected.update(blocked=True)
        if phase == 'offline':
            expected.update(sound='virtual-sink', scenes=['opengl64', 'vulkan64', 'opengl32', 'vulkan32'])
            demo = row.get('demo')
            require(type(demo) is dict and type(demo.get('frames')) is int and 120 <= demo['frames'] <= 120000
                    and type(demo.get('seconds')) in (int, float) and 30 <= demo['seconds'] <= 45,
                    'Expected per-frame MangoHud data')
            if schema in ('neko-steam-2', 'neko-steam-3'):
                expected['folders'] = dict(extra=True, selection='local', duplicate='merged', conflict='skipped',
                                           cleaned=True)
            expected.update(comparison='cancelled', manifest='fixture',
                            demo=dict(tool='vkcube', source='MangoHud', frames=demo['frames'],
                                      seconds=demo['seconds'], renderer='software'))
            if schema == 'neko-steam-3':
                expected['demo']['imports'] = dict(line_endings='same', duplicate='refused',
                                                    virtual_header='refused', missing_gpu='refused',
                                                    source_unchanged=True)
    else:
        require(row.get('window') in ('sign-in', 'client') and type(row.get('library')) is bool,
                'Missing stable Steam window')
        expected.update(bootstrap=True, client_process=True, webhelper=True, window=row['window'],
                        library=row['library'], closed=True)
        if phase == 'download':
            expected.update(cancelled=True, other_client='discord-cancelled')
        else:
            diag = row.get('diagnostic')
            require(type(diag) is dict and all(isinstance(diag.get(key), str) and
                    re.fullmatch('[a-f0-9]{64}', diag[key]) for key in ('tool_sha256', 'i386_vulkan_sha256')),
                    'Missing Valve tool identity')
            expected.update(diagnostic=dict(context='guest-system', arch=['x86_64', 'i386'],
                                            tests=['glx/gl', 'x11/vulkan'], renderer='llvmpipe',
                                            tool_sha256=diag['tool_sha256'],
                                            i386_vulkan_sha256=diag['i386_vulkan_sha256']))
    require(report.same(expected, row), 'Unconfirmed Steam action or unexpected guest fields')


VOLUMES = ('external', 'detached', 'reattached')
USB_BYTES = 32 * 1024**2


def library_image(work):
    """Build a bounded file in the disposable lab. Never format or mount a host device."""
    folder = vm.safe_directory(work)
    info = folder.stat()
    require(folder.name.startswith('pc-') and info.st_uid == os.getuid() and
            not info.st_mode & 0o077, 'Expected a private test tree')
    seed = folder / 'source-usb'
    apps = seed / 'Library/steamapps'
    apps.mkdir(parents=True, mode=0o755)
    name = 'appmanifest_620.acf'
    (apps / name).write_bytes(b'"AppState"\n{\n"appid" "620"\n"name" "A External"\n"buildid" "7"\n}\n')
    path = folder / 'test-library.img'
    with path.open('xb') as f:
        f.truncate(USB_BYTES)
    cfg = dict(cwd=folder, timeout=30, check=True, capture_output=True, env={**os.environ, 'LC_ALL': 'C'})
    subprocess.run(['mkfs.ext4', '-q', '-O', '^has_journal', '-L', 'NEKOSTEAM', '-d', str(seed),
                    '-E', 'root_owner=0:0', str(path)], **cfg)
    # The unprivileged user in this image has uid 1000, independently of the builder.
    for entry in ('/Library', '/Library/steamapps', '/Library/steamapps/' + name):
        subprocess.run(['debugfs', '-w', '-R', 'set_inode_field ' + entry + ' uid 1000', str(path)], **cfg)
    subprocess.run(['e2fsck', '-fn', str(path)], **cfg)
    path.chmod(0o400)
    return vm.sha256_file(path)


def connect_library(work, qmp, digest):
    path = work / 'test-library.img'
    info = vm.safe_regular(path, writable=True)
    require(work.name.startswith('pc-') and info.st_size == USB_BYTES and info.st_uid == os.getuid()
            and info.st_mode & 0o777 == 0o400 and vm.sha256_file(path) == digest, 'Unexpected test medium')
    qmp.execute('blockdev-add', {'driver': 'raw', 'node-name': 'qa-library', 'read-only': True,
                                 'file': {'driver': 'file', 'filename': str(path), 'read-only': True}})
    qmp.execute('device_add', {'driver': 'usb-storage', 'id': 'qa-volume', 'drive': 'qa-library',
                               'serial': 'NEKOQA65', 'removable': True})


def validate_volume(row, phase, schema='neko-steam-storage-2'):
    attached = phase != 'detached'
    require(type(row) is dict, 'Invalid storage result')
    boot = row.get('boot')
    if schema == 'neko-steam-storage-2':
        row = dict(row)
        space = row.pop('space', None)
        require(type(space) is dict, 'Missing space test')
        large = space.get('free_first')
        small = space.get('free_after_refresh')
        other = space.get('external_read_only')
        require(all(type(free) is int and 2400 < free < 3200 for free in (large, small))
                and abs(large - small) <= 1
                and (type(other) is int and 0 < other < 4 if attached else other is None)
                and report.same(space, dict(unit='GiB/100', free_first=large, short_40=4000 - large,
                                            external_read_only=other, free_after_refresh=small,
                                            remaining_1=small - 100, external_after_refresh=None)),
                'Unexpected visible library capacity')
    require(phase in VOLUMES and type(boot) is str and re.fullmatch('[a-f0-9]{64}', boot) and
            report.same(row, dict(step='done', phase=phase, boot=boot, uid=1000, removable=attached,
                                  separate_device=attached, read_only=attached, mounted=attached, unmounted=attached,
                                  count=2 if attached else 1, selected='external' if attached else 'local',
                                  local_unchanged=True, unavailable_after=True, client=False)),
            'Unexpected external Steam library result')


def validate(data):
    fields = {'schema', 'result', 'sources', 'template', 'inventory', 'boots', 'document_unchanged'}
    media = data['schema'] in ('neko-steam-storage-1', 'neko-steam-storage-2')
    if media:
        fields.add('media')
    require(set(data) == fields
            and (media or data['schema'] in (GPU_SCHEMA, 'neko-steam-1', 'neko-steam-2', 'neko-steam-3')) and data['result'] == 'passed'
            and data['document_unchanged'] is True and data['inventory'] == personal.GAMES_PACKAGES
            and set(data['sources']) == inputs(data['schema'])
            and all(re.fullmatch('[a-f0-9]{64}', value)
                    for value in [*data['sources'].values(), data['template']]), 'Unexpected gaming profile')
    boots = data['boots']
    if data['schema'] == GPU_SCHEMA:
        require(type(boots) is list and len(boots) == 1, 'Expected one offline window check')
        validate_gpu(boots[0])
        return dict(result='passed', boots=1, client=False, library_fixture=True, account_tested=False,
                    game_tested=False, physical_gpu=False, window_samples=3, restored_request=True)
    if media:
        hashes = data['media']
        require(type(boots) is list and len(boots) == len(VOLUMES) and type(hashes) is list and
                len(hashes) == 1 + len(boots) and all(type(h) is str and re.fullmatch('[a-f0-9]{64}', h)
                                                     for h in hashes) and len(set(hashes)) == 1,
                'Changed or incomplete test medium')
        for row, phase in zip(boots, VOLUMES, strict=True):
            validate_volume(row, phase, data['schema'])
        require(len({b['boot'] for b in boots}) == len(VOLUMES), 'Repeated login session')
        return dict(result='passed', boots=len(boots), client=False, library_fixture=True, sign_in_windows=0,
                    account_tested=False, game_tested=False, physical_gpu=False, physical_usb=False,
                    virtual_ext4=True, reconnected=True, media_unchanged=True,
                    measured_space=data['schema'] == 'neko-steam-storage-2')
    require(type(boots) is list and len(boots) in (2, 4), 'Expected two or four checks')
    for row, phase in zip(boots, PHASES):
        validate_phase(row, phase, data['schema'])
    result = dict(result='passed', boots=len(boots), client=len(boots) == 4,
                  library_fixture=data['schema'] in ('neko-steam-2', 'neko-steam-3'),
                  sign_in_windows=sum(row.get('window') == 'sign-in' for row in boots),
                  account_tested=False, game_tested=False, physical_gpu=False)
    if data['schema'] == 'neko-steam-3':
        result['frame_imports'] = True
    return result


def verify_sources(data, commit):
    for name in sorted(inputs(data['schema'])):
        report.verify_blob(commit, name, data['sources'][name])


def disk_tool(work, manager, *args):
    # Only the unmounted ext4 scratch volume generated under our private pc-* directory.
    path = personal.destination(work, 'games')
    require(manager.directory == path and work.name.startswith('pc-') and
            manager.home.parent == path and vm.safe_regular(manager.home, writable=True).st_uid == os.getuid(),
            'Expected the new test HOME')
    return subprocess.run([*args, str(manager.home)], cwd=work, check=True, timeout=120, capture_output=True,
                          env={**os.environ, 'LC_ALL': 'C'}).stdout


def size_trial(work, manager, *, small):
    # resize2fs shrinks the backing file as well. Specify both sizes explicitly.
    with manager.locked_state():
        disk_tool(work, manager, 'e2fsck', '-fp')
        old, new = (32, 4) if small else (4, 32)
        require(manager.home.stat().st_size == old * 1024**3, 'Unexpected test disk size')
        subprocess.run(['resize2fs', str(manager.home), f'{new}G'], check=True, capture_output=True, timeout=120)
        require(manager.home.stat().st_size == new * 1024**3, 'Test disk did not change size')
        disk_tool(work, manager, 'e2fsck', '-fn')


def install_test(work, manager, code):
    script = work / 'qa.py'
    script.write_bytes(code)
    script.chmod(0o644)
    with manager.locked_state():
        disk_tool(work, manager, 'debugfs', '-w', '-R', 'write qa.py /qa.py')
        require(disk_tool(work, manager, 'debugfs', '-R', 'cat /qa.py') == code, 'QA helper did not match')


def read_result(work, manager, phase):
    with manager.locked_state():
        info = disk_tool(work, manager, 'debugfs', '-R', 'stat /frost/steam-qa.json')
        size = re.search(rb'\bSize:\s*(\d+)\b', info)
        require(b'Type: regular' in info and re.search(rb'User:\s*1000\s', info)
                and size and 0 < int(size[1]) <= 8192, 'Missing bounded QA result')
        raw = disk_tool(work, manager, 'debugfs', '-R', 'cat /frost/steam-qa.json')
    require(len(raw) == int(size[1]), 'Incomplete QA output')
    row = json.loads(raw, object_pairs_hook=report.object_fields)
    if row.get('step') != 'done':
        code = row.get('error', '')
        if code not in ('identity', 'phase', 'already-open', 'address', 'source', 'launcher', 'client',
                        'ready', 'abi', 'offline', 'sink', 'render', 'space', 'catalog', 'card', 'focus',
                        'blocked', 'cancel', 'dialog', 'bootstrap', 'window', 'unstable', 'client-files',
                        'choice', 'manifest', 'log', 'runtime', 'close', 'command', 'unexpected', 'other',
                        'usb', 'usb-device', 'usb-id', 'usb-flags', 'usb-mount', 'usb-detached', 'usb-choice',
                        'usb-home', 'usb-list', 'usb-unmount', 'space-dialog', 'space-local',
                        'space-external', 'space-detached', 'gpu-dialog', 'gpu-probe', 'gpu-focus', 'gpu-mismatch',
                        'gpu-selector', 'gpu-guest', 'gpu-motion', 'gpu-target', 'gpu-visible', 'gpu-request',
                        'gpu-activity', 'gpu-cancel', 'gpu-saved', 'gpu-owner', 'gpu-display'):
            code = 'incomplete'
        if code == 'unexpected' and type(row.get('line')) is int and 0 < row['line'] < 1000:
            code += ' at guest line ' + str(row['line'])
        raise RuntimeError(f'Steam QA failed at {phase} ({code})')
    if phase == 'gpu':
        validate_gpu(row)
    elif phase in VOLUMES:
        validate_volume(row, phase)
    else:
        validate_phase(row, phase)
    return row


def exercise(work, manager, secret, phase, timeout, digest=None):
    print('NEKO_STEAM_BOOT', phase, flush=True)
    with manager.selected(uefi=True, login=True, offline=phase != 'download') as session:
        seat.sign_in_at_greeter(session, 'frost', secret, lambda *_: None, phase)
        seat.launch(session.qmp, 'python3 -IB /home/qa.py ' + phase)
        if phase in ('external', 'reattached'):
            connect_library(work, session.qmp, digest)
        # The guest powers off via Xfce. Never send input to an unknown window.
        end = time.monotonic() + min(timeout, 1050 if phase == 'download' else 480)
        while session.process.poll() is None and time.monotonic() < end:
            time.sleep(1)
        session.poweroff()
    return read_result(work, manager, phase)


def run(root, args):
    if args.verify:
        result = report.replay(args.verify, validate, lambda d: verify_sources(d, args.commit), bool(args.commit))
        print('NEKO_STEAM_PASSED', json.dumps(result, sort_keys=True))
        return
    logs = vm.safe_directory(root / 'build/logs', create=True)
    code = vm.read_regular(root / 'tools/arch_steam_guest.py')
    schema = GPU_SCHEMA if args.window_gpu else 'neko-steam-storage-2' if args.storage else 'neko-steam-3'
    data = dict(schema=schema, sources=sources(root, schema), inventory=personal.GAMES_PACKAGES, boots=[])
    with vm.file_lock(root / 'build/arch/.test-personal.lock'), \
            vm.file_lock(root / 'build/arch/.build.lock', shared=True), seat.laboratory(root, games=True) as work:
        images, hashes = personal.verified_template(work, games=True)
        stamp = subprocess.check_output(['bash', 'scripts/arch-profile.sh', 'games'], cwd=root, timeout=60)
        require(stamp == vm.read_regular(images / 'snapshot.txt'), 'Rebuild the games template first')
        data['template'] = hashes['system-template.img']
        secret = secrets.token_hex(10)
        setup = personal.parse(['create', '--games', '--user', 'frost', '--role', 'standard',
                                '--locale', 'ru_RU.UTF-8', '--timeout', str(args.timeout)])
        personal.command(work, setup, supply=lambda: wire.secret_bytes(secret))
        manager = personal.manager_for(work, 'games', args.timeout)
        require(manager.games_profile(), 'Wrong personal profile')
        seat.verify_configuration(manager, secret)
        original = seat.document(manager)
        install_test(work, manager, code)
        if args.storage:
            data['media'] = [library_image(work)]
        phases = ('gpu',) if args.window_gpu else VOLUMES if args.storage else PHASES if args.download else PHASES[:2]
        for phase in phases:
            if phase in ('space', 'offline'):
                size_trial(work, manager, small=phase == 'space')
            digest = data['media'][0] if args.storage else None
            data['boots'].append(exercise(work, manager, secret, phase, args.timeout, digest))
            if args.storage:
                current = vm.sha256_file(work / 'test-library.img')
                require(current == digest, 'External fixture was changed')
                data['media'].append(current)
            require(seat.document(manager) == original, 'Changed personal document')
        seat.verify_configuration(manager, secret)
        require(hashes == personal.verified_template(work, games=True)[1] and data['sources'] == sources(root, schema),
                'Template or inputs changed during test')
        data.update(document_unchanged=True, result='passed')
        result = validate(data)
    suffix = 'window' if args.window_gpu else 'storage' if args.storage else 'client' if args.download else 'offline'
    update.atomic_json(logs / f'arch-steam-{suffix}.json', data)
    print('NEKO_STEAM_PASSED', json.dumps(result, sort_keys=True))
