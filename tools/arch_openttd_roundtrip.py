"""A real bus service and two saves across two complete boots of an offline disposable desktop."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import uuid

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_graphics_test as ui
import arch_openttd as entry
import arch_openttd_screen as screen
from arch_report import object_fields, replay, require, same, verify_blob
from arch_update import atomic_json
import arch_vm as vm
import arch_windows_preview as preview
import arch_xaudio_vm as sound
import windows_preview_bundle as bundle

VERSION = '0.1.0-6'
HELPERS = {**entry.HELPERS, 'play.py': 'tools/arch_openttd_player.py',
           'exercise.py': 'tools/arch_packages_guest.py',
           'operate.py': 'tools/arch_openttd_controls.py'}
SOURCES = tuple(dict.fromkeys(('tools/arch_openttd_roundtrip.py', 'tools/arch_openttd_screen.py',
                               'tools/windows_wind_pixels.py', *entry.SOURCES, *HELPERS.values(),
                               *bundle.sources_for(VERSION), *sound.SOURCES)))
OPEN = ('review', 'accept', 'running')
PREPARE = entry.STAGES[:4]
ACTIONS = (('boot', *OPEN, 'start', 'drive', 'switch', 'back', 'pause', 'save', 'leave'),
           ('boot', 'stored', *OPEN, 'live', 'load', 'resume', 'pause', 'again', 'leave'))
RESTORE = r'''
test "$(id -u)" = 1000
test "$(ls -1 /sys/class/net)" = lo
test "$(cat /sys/block/vdb/ro)" = 1
test "$(cat /sys/block/vdc/ro)" = 1
printf 'neko\n' | sudo -S -p '' mount -t ext4 -o ro,nosuid,nodev,noexec,noload /dev/vdb /mnt/center
sudo -n mount -t ext4 -o ro,nosuid,nodev,noexec,noload /dev/vdc /mnt/packages
cd /mnt/center
echo '@ANCHOR@  checksums' | sha256sum -c -
sha256sum --strict -c checksums
cd /mnt/packages
echo '@PACKAGE@  checksums' | sha256sum -c -
sha256sum --strict -c checksums
cd "$HOME"
state enabled
check_ring
test "$("$defs" status | grep -c '=true$')" = 3
pacman -Qk neko-windows wine xorg-server-xephyr
'''


def sources():
    return {path: vm.sha256_file(vm.ROOT / path) for path in SOURCES}


def observe(guest, action):
    require(any(action in steps for steps in ACTIONS), 'Unexpected action')
    helper = 'play' if action in OPEN else 'operate'
    value = ui.line(guest, 'NEKO_ROUTE', f'''desktop_environment
export LC_ALL=C.UTF-8
observed=$(python3 -IB /mnt/center/openttd/{helper}.py {action})''')
    require(0 < len(value) < 2048, 'Invalid guest observation')
    return json.loads(value, object_pairs_hook=object_fields)


def play(guest, boot, data, frame, previews, report, *, observer=observe):
    require(boot in (0, 1, 2), 'Unexpected game boot')
    prior, loaded, current = (('saved', 'restored', 'continued') if boot != 2 else
                              ('continued', 'returned', 'resumed'))
    steps, caps = data['boots'][boot], data['captures']

    def capture(name, *, figures=False):
        target = previews / f'openttd-route-{name}.png'
        caps[name] = screen.capture(guest.qmp, frame, target, figures=figures)

    for step in ACTIONS[int(bool(boot))]:
        print('NEKO_ROUTE', boot+1, step, flush=True)
        if step == 'pause':
            previous = caps[prior]['income'] if boot else None
            expected = screen.await_fare(guest.qmp, frame, previous)
        steps[step] = observer(guest, step)
        if step in ('start', 'drive', 'switch'):
            time.sleep(.5)
            capture(step)
        if step == 'pause':
            name = current if boot else prior
            capture(name, figures=True)
            require(caps[name]['income'] == expected, 'Income changed at pause')
        if step == 'load':
            capture(loaded, figures=True)
            require(all(caps[loaded][k] == caps[prior][k] for k in ('income', 'date', 'finances')),
                    'The loaded game shows a different date or revenue')
        atomic_json(report, data)


TREE = '8a55fd9591c3ed59497f94b466454d9f94ad60fd02b92a7a81105ec693e7471d'
EMPTY = screen.digest(b'')
FIGURES = ('income', 'date', 'finances')


def validate_boot(stage, boot):
    require(set(stage) == {*ACTIONS[int(bool(boot))], 'off'} and stage['off'] is True
            and set(stage['boot']) == {'id'} and vm.valid_digest(stage['boot']['id']),
            'Incomplete boot or exit')
    review = stage['review']
    size, save, profile = (review[k] for k in ('saved_bytes', 'save', 'profile'))
    require(vm.valid_digest(profile) and type(size) is int and vm.valid_digest(save)
            and (0 < size <= 64 * 1024**2 and save != EMPTY if boot else size == 0 and save == EMPTY)
            and same(review, dict(profile=profile, sha256=entry.kit.EXE, machine='x64', tree=TREE,
                                  entries=154, bytes=53380031, runtime='wine-11.18-1',
                                  saved_bytes=size, save=save, permissions=['input-copy', 'private-data',
                                  'private-window'], denied=['host-home', 'host-displays', 'host-devices',
                                  'host-clipboard', 'network', 'host-admin']))
            and same(stage['accept'], dict(confirmed=True))
            and same(stage['running'], dict(private=True, sha256=entry.kit.EXE, network=False,
                                            gpu_device=False, audio_device=False)),
            'Unexpected input, launch or scope')
    if not boot:
        x, y, w, h = stage['start']['window']
        require(set(stage['start']) == {'window'} and all(type(n) is int for n in (x, y, w, h))
                and 0 <= x <= 320 and 0 <= y <= 200 and (w, h) == (960, 600)
                and same(stage['switch'], dict(thunar=True)), 'Invalid initial window or app switch')
    require(all(same(stage[k], dict(fullscreen=[0, 0, *screen.SIZE])) for k in
                (('load', 'resume', 'pause') if boot else ('drive', 'back', 'pause'))),
            'Wrong fullscreen geometry')
    files = stage['again' if boot else 'save']
    require(set(files) == set(('trips.sav', 'trips2.sav', 'trips3.sav')[:boot+1])
            and all(set(f) == {'bytes', 'sha256'} and type(f['bytes']) is int
                    and 0 < f['bytes'] <= 1024**2 and vm.valid_digest(f['sha256']) for f in files.values())
            and same(stage['leave'], dict(profile=profile, files=files)), 'Save lost on leaving the game')


def validate_restore(boots, captures):
    first, second = boots
    for i, stage in enumerate(boots):
        validate_boot(stage, i)
    require(first['boot']['id'] != second['boot']['id']
            and first['review']['profile'] == second['review']['profile']
            and same(first['leave'], second['stored']) and same(first['save'], second['live'])
            and same(first['save']['trips.sav'], second['again']['trips.sav'])
            and second['again']['trips2.sav']['sha256'] != first['save']['trips.sav']['sha256'],
            'Boot, profile or save continuity failed')
    require(set(captures) == {'start', 'drive', 'switch', 'saved', 'restored', 'continued'}
            and all(set(v) == ({'png'} if k in ('start', 'drive', 'switch') else {'png', *FIGURES})
                    and all(vm.valid_digest(s) for s in v.values()) for k, v in captures.items())
            and len({c['png'] for c in captures.values()}) >= 5
            and all(captures['saved'][k] == captures['restored'][k] != captures['continued'][k]
                    for k in FIGURES), 'Invalid captures or unexpected game progress')


def validate_kit(data, paths):
    pinned = bundle.reviewed(vm.ROOT, VERSION)
    name = pinned['package']
    inputs = {Path(url).name: dict(url=entry.kit.ORIGIN + url, bytes=size, sha256=sha)
              for url, size, sha, _, _ in entry.kit.INPUTS}
    require(same(data['inputs'], inputs) and set(data['images']) == set(vm.IMAGE_NAMES)
            and data['images']['packages.lock'] == bundle.BASE and set(data['sources']) == set(paths)
            and all(vm.valid_digest(v) for key in ('images', 'sources') for v in data[key].values())
            and data['sources'][sound.trial.PATCH] == sound.trial.SHA
            and data['sources'][sound.trial.SOURCE] == sound.trial.SOURCE_SHA
            and same(data['package'], dict(filename=name, **pinned['builds'][0][name]))
            and set(data['preflight']) == set(PREPARE), 'Unexpected route inputs')
    sound.trial.wine.validate(data['build'], pair=sound.trial.PAIR)
    entry.check_inputs(data['preflight'])


def validate(data):
    require(set(data) == {'schema', 'suite', 'result', 'sources', 'images', 'package', 'build', 'inputs',
                          'preflight', 'boots', 'captures', 'network', 'physical_gpu', 'audio', 'admin'}
            and same(data['schema'], 1) and data['suite'] == 'openttd-route' and data['result'] == 'observed'
            and all(data[k] is False for k in ('network', 'physical_gpu', 'audio', 'admin')),
            'Invalid scope of game test')
    validate_kit(data, SOURCES)
    validate_restore(data['boots'], data['captures'])
    return dict(result='observed', boots=2, games=1, files=2, wine='11.18-1', audio=False, physical_gpu=False)


def verify_sources(data, commit):
    for path in SOURCES:
        verify_blob(commit, path, data['sources'][path])


def run(args):
    root = vm.ROOT
    require(sys.platform == 'linux' and os.geteuid() and root.resolve() == root
            and not str(root).startswith('/mnt/') and vm.acceleration()[1] == 'kvm',
            'Use a Linux user with KVM and Linux storage')
    arch = vm.safe_directory(root / 'build/arch')
    logs = vm.safe_directory(root / 'build/logs', create=True)
    previews = vm.safe_directory(root / 'out/previews', create=True)
    report = logs / 'arch-openttd-route.json'
    modules, probes = args.modules.absolute(), args.probes.absolute()
    data = dict(schema=1, suite='openttd-route', result='incomplete', sources=sources(), preflight={},
                boots=[{}, {}], captures={}, network=False, physical_gpu=False, audio=False, admin=False)
    with vm.file_lock(arch / '.test.lock'), vm.file_lock(arch / '.build.lock', shared=True), \
            tempfile.TemporaryDirectory(prefix='route-', dir=root / 'build') as name:
        work = Path(name)
        atomic_json(report, data)
        images, hashes, mode = vm.verify_images()
        require(mode == 'grub' and hashes['packages.lock'] == bundle.BASE, 'Need reviewed desktop')
        data['images'] = hashes
        data['build'] = sound.trial.wine.published(modules, pair=sound.trial.PAIR)
        anchor, payload, details, key, sha = entry.prepare(work, args, data, version=VERSION, helpers=HELPERS)
        patch, proof = sound.media(work, modules, probes, 'neko', data['sources'])
        disk = work / 'system.qcow2'
        vm.create_qcow(disk, images / 'system-template.img')
        for boot in range(2):
            token = uuid.uuid4().hex
            socket = work / f'q{boot}.sock'
            cmd = sound.command(disk, socket, (anchor, payload, patch), token)
            print('NEKO_ROUTE boot', boot+1, flush=True)
            with vm.Guest(cmd, logs / f'arch-openttd-route-{boot+1}.log', timeout=args.timeout) as guest:
                guest.wait_for_shell()
                guest.qmp = vm.QMP(socket)
                try:
                    if boot:
                        ui.check(guest, vm.DESKTOP_CHECK)
                        ui.check(guest, preview.common(details) +
                                 RESTORE.replace('@ANCHOR@', key).replace('@PACKAGE@', sha))
                    else:
                        entry.enable(guest, details, key, sha)
                    sound.bind(guest, proof, token)
                    if not boot:
                        for step in PREPARE:
                            print('NEKO_ROUTE', step, flush=True)
                            data['preflight'][step] = entry.observe(guest, step)
                        entry.check_inputs(data['preflight'])
                    play(guest, boot, data, work / 'game.ppm', previews, report)
                    ui.check(guest, "printf 'neko\\n' | sudo -S -p '' umount /mnt/xaudio\nsudo -n rmdir /mnt/xaudio")
                    guest.poweroff(timeout=90)
                    data['boots'][boot]['off'] = True
                    atomic_json(report, data)
                except Exception:
                    if guest.process.poll() is None:
                        guest.qmp.screenshot(previews / 'openttd-route-failure.png')
                    raise
        require(hashes == vm.verify_images()[1] and sources() == data['sources'], 'Changed game test inputs')
        data['result'] = 'observed'
        validate(data)
        atomic_json(report, data)
        print('NEKO_ROUTE_OBSERVED', vm.sha256_file(report))


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--verify', type=Path)
    mode.add_argument('--package', type=Path)
    for name in ('cache', 'modules', 'probes'):
        parser.add_argument('--' + name, type=Path)
    parser.add_argument('--download', action='store_true')
    parser.add_argument('--commit')
    parser.add_argument('--timeout', type=int, default=540)
    opts = parser.parse_args()
    inputs = (opts.cache, opts.modules, opts.probes)
    if opts.verify:
        if opts.download or any(inputs):
            parser.error('Report verification never opens a game or package')
        print(json.dumps(replay(opts.verify, validate, lambda d: verify_sources(d, opts.commit),
                                bool(opts.commit)), sort_keys=True))
    else:
        if opts.commit or not all(inputs) or not 180 <= opts.timeout <= 1800:
            parser.error('Provide --package --cache --modules --probes and a timeout of 180–1800 s per boot')
        run(opts)


if __name__ == '__main__':
    main()
