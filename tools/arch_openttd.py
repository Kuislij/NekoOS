"""Reproduce the two OpenTTD 16.0 decisions in the reviewed NekoOS Windows preview."""
import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_graphics_test as ui
import arch_openttd_kit as kit
from arch_report import object_fields, replay, require, same, verify_blob
from arch_update import atomic_json
import arch_vm as vm
import arch_windows_preview as preview
import windows_preview_bundle as bundle

HELPERS = {'archive.py': 'tools/arch_archive_guest.py', 'open.py': 'tools/arch_openttd_guest.py'}
SOURCES = tuple(dict.fromkeys(('tools/arch_openttd.py', 'tools/arch_openttd_kit.py', *HELPERS.values(),
                               'tools/arch_graphics_test.py', 'tools/arch_report.py', 'tools/arch_update.py',
                               *preview.HARNESS, *bundle.SOURCES, *(str(p) for p in bundle.build.INPUTS))))
STAGES = ('download', 'setup', 'close-setup', 'extract', 'limit', 'close-limit')


def sources():
    return {f: vm.sha256_file(vm.ROOT / f) for f in SOURCES}


def check_inputs(checks):
    setup, portable = (entry[2] for entry in kit.INPUTS[:2])
    require(same(checks['download'], dict(archive=portable, setup=setup))
            and same(checks['setup'], dict(refused=True, sha256=setup, session=False,
                                          reason='Найдена заявка повышенных прав'))
            and same(checks['close-setup'], {'closed': True}),
            'Unexpected input or refusal')
    content = checks['extract']
    require(same(content, dict(zip=portable, files=146, exe=kit.EXE, bytes=18909520,
                              execute_bit=content.get('execute_bit'),
                              basesets={name: row[1] for name, row in kit.BASESETS.items()}))
            and type(content['execute_bit']) is bool, 'Unexpected OpenTTD contents')


def assert_result(checks):
    require(set(checks) == set(STAGES), 'Missing game test stage')
    check_inputs(checks)
    require(same(checks['limit'], dict(refused=True, sha256=kit.EXE, session=False, reason='16 МиБ на файл'))
            and same(checks['close-limit'], {'closed': True}), 'Changed portable refusal')


def validate(row):
    require(set(row) == {'schema', 'suite', 'sources', 'result', 'inputs', 'package', 'images',
                         'checks', 'captures', 'admin', 'network', 'game_tested'}
            and same(row['schema'], 1) and row['suite'] == 'openttd-preflight' and row['result'] == 'observed'
            and row['admin'] is False and row['network'] is False and row['game_tested'] is False,
            'Wrong OpenTTD preflight report')
    expected = {Path(url).name: dict(url=kit.ORIGIN + url, bytes=size, sha256=sha)
                for url, size, sha, _, _ in kit.INPUTS}
    require(same(row['inputs'], expected) and set(row['images']) == set(vm.IMAGE_NAMES)
            and row['images']['packages.lock'] == bundle.BASE and set(row['sources']) == set(SOURCES)
            and set(row['captures']) == {'setup', 'limit'}
            and all(vm.valid_digest(value) for key in ('images', 'sources', 'captures')
                    for value in row[key].values()), 'Changed input, desktop or screenshot record')
    pinned = bundle.reviewed(vm.ROOT, bundle.VERSION)
    require(same(row['package'], dict(filename=pinned['package'], **pinned['builds'][0][pinned['package']])),
            'Unexpected controller build')
    assert_result(row['checks'])
    return dict(result='observed', installer='elevation-denied', archive='file-limit', game_tested=False)


def verify_sources(row, commit):
    for path in SOURCES:
        verify_blob(commit, path, row['sources'][path])


def enable(guest, details, key, payload):
    env = preview.common(details)
    tasks = [('desktop', vm.DESKTOP_CHECK),
             ('media', preview.MOUNT.replace('@ANCHOR@', key).replace('@PACKAGE@', payload)
              .replace('@BASE@', bundle.BASE)),
             ('preview', env + r'''
state disabled
"$defs" status > "$HOME/.preview-initial"
open_panel отключено
''' + preview.CONFIRM),
             ('install', env + preview.INSTALL), ('associate', env + preview.ASSOCIATE)]
    for step, script in tasks:
        print('NEKO_OPENTTD', step, flush=True)
        ui.check(guest, script)


def observe(guest, step):
    require(step in STAGES, 'Unknown game check')
    script = f'''desktop_environment
export LC_ALL=C.UTF-8
observed=$(python3 -IB /mnt/center/openttd/open.py {step})'''
    value = ui.line(guest, 'NEKO_OPENTTD', script)
    require(0 < len(value) < 2048, 'Invalid guest observation')
    return json.loads(value, object_pairs_hook=object_fields)


def prepare(work, args, data, *, version=bundle.VERSION, helpers=HELPERS, previous_release=None):
    stage = work / 'stage'
    stage.mkdir(mode=0o700)
    details = bundle.stage(vm.ROOT, args.package.absolute(), stage, version=version,
                           previous_release=previous_release)
    data['package'] = {k: details['packages'][bundle.COMPONENT][k] for k in ('filename', 'bytes', 'sha256')}
    target = stage / 'trust/openttd'
    target.mkdir(mode=0o755)
    data['inputs'] = kit.stage(args.cache, target, download=args.download)
    for name, source in helpers.items():
        require(name == Path(name).name and name.endswith('.py') and not os.path.lexists(target / name)
                and source in data['sources'], 'Unexpected observer')
        shutil.copyfile(vm.ROOT / source, target / name)
        require(vm.sha256_file(target / name) == data['sources'][source], 'Observer changed')
    anchor, key = preview.media(work, stage, 'trust', '72M')
    payload, sha = preview.media(work, stage, 'packages', '112M')
    return anchor, payload, details, key, sha


def run(args):
    root = vm.ROOT
    require(sys.platform == 'linux' and os.geteuid() and root.resolve() == root
            and not str(root).startswith('/mnt/') and vm.acceleration()[1] == 'kvm',
            'Use a Linux user with KVM and Linux storage')
    arch = vm.safe_directory(root / 'build/arch')
    logs = vm.safe_directory(root / 'build/logs', create=True)
    previews = vm.safe_directory(root / 'out/previews', create=True)
    report = logs / 'arch-openttd.json'
    data = dict(schema=1, suite='openttd-preflight', result='incomplete', sources=sources(), checks={},
                captures={}, game_tested=False, admin=False, network=False)
    with vm.file_lock(arch / '.test.lock'), vm.file_lock(arch / '.build.lock', shared=True), \
            tempfile.TemporaryDirectory(prefix='tt-', dir=root / 'build') as temp:
        atomic_json(report, data)
        work = Path(temp)
        images, hashes, mode = vm.verify_images()
        require(mode == 'grub' and hashes['packages.lock'] == bundle.BASE, 'Need reviewed desktop')
        data['images'] = hashes
        anchor, payload, details, key, sha = prepare(work, args, data)
        disk = work / 'system.qcow2'
        vm.create_qcow(disk, images / 'system-template.img')
        socket = work / 'q.sock'
        cmd = vm.qemu_command(disk, mode, headless=True, qmp_path=socket, offline=True, no_reboot=True)
        cmd += ['-smbios', 'type=1,product=NekoGameQA']
        for image in (anchor, payload):
            cmd.extend(['-drive', f'file={str(image).replace(",", ",,")},format=raw,if=virtio,readonly=on'])
        with vm.Guest(cmd, logs / 'arch-openttd.log', timeout=args.timeout) as guest:
            guest.wait_for_shell()
            guest.qmp = vm.QMP(socket)
            try:
                enable(guest, details, key, sha)
                for step in STAGES:
                    print('NEKO_OPENTTD', step, flush=True)
                    data['checks'][step] = observe(guest, step)
                    if step in ('setup', 'limit'):
                        time.sleep(.5)
                        image = previews / f'openttd-{step}.png'
                        guest.qmp.screenshot(image)
                        data['captures'][step] = vm.sha256_file(image)
                    atomic_json(report, data)
                assert_result(data['checks'])
                guest.poweroff(timeout=150)
            except Exception:
                if guest.process.poll() is None:
                    guest.qmp.screenshot(previews / 'openttd-failure.png')
                raise
        require(hashes == vm.verify_images()[1] and sources() == data['sources'], 'Changed game test inputs')
        data['result'] = 'observed'
        validate(data)
        atomic_json(report, data)
        print('NEKO_OPENTTD_OBSERVED', vm.sha256_file(report))


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    command = parser.add_mutually_exclusive_group(required=True)
    command.add_argument('--package', type=Path)
    command.add_argument('--verify', type=Path)
    parser.add_argument('--commit')
    parser.add_argument('--cache', type=Path)
    parser.add_argument('--download', action='store_true')
    parser.add_argument('--timeout', type=int, default=540)
    opts = parser.parse_args()
    if opts.verify:
        if opts.download or opts.cache:
            parser.error('Report verification never downloads or opens a cache')
        print(json.dumps(replay(opts.verify, validate, lambda d: verify_sources(d, opts.commit),
                                bool(opts.commit)), sort_keys=True))
        return
    if opts.commit or not opts.cache:
        parser.error('For a new measurement provide --package and --cache')
    if not 120 <= opts.timeout <= 1800:
        parser.error('Choose a timeout between 120 and 1800 seconds')
    run(opts)


if __name__ == '__main__':
    main()
