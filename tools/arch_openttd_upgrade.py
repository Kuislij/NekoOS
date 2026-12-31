"""Verify the same portable game on a new Windows handler and after a system-only rollback."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_openttd_roundtrip as route
from arch_openttd_roundtrip import bundle, entry, preview, sound, ui, vm
import arch_preview_upgrade as update
from arch_report import object_fields, replay, require, same, verify_blob
from arch_update import atomic_json
import windows_preview_report as proof

OLD, NEW = '0.1.0-5', '0.1.0-6'
STAGES = ('original', 'candidate', 'rollback')
HELPERS = {**route.HELPERS, 'shortcut.py': 'tools/arch_openttd_upgrade_guest.py'}
SOURCES = tuple(dict.fromkeys(('tools/arch_openttd_upgrade.py', 'tools/arch_preview_upgrade.py',
                               'tools/windows_preview_report.py', *HELPERS.values(), *route.SOURCES,
                               *bundle.sources_for(OLD))))
CANCEL = r'''
key Escape
wait_panel 'доступно обновление'
state upgrade
grep -Fxq 'source=0.1.0-5' "$plan"
test "$(pacman -Q neko-windows)" = 'neko-windows 0.1.0-5'
test "$(cat /var/lib/nekoos-windows-preview.receipt)" = '@PREVIOUS@'
sha256sum -c "$HOME/.preview-handlers"
key ctrl+u
focus_title "$dialog"
'''


def sources():
    return {path: vm.sha256_file(vm.ROOT / path) for path in SOURCES}


def disks(template, selected, index):
    if index == 0:
        return template
    # Roll back only the OS. Keep the candidate's newer saves and preferences.
    return dict(system=selected[0]['system'], data=selected[index-1]['data'])


def prepare(work, args, data):
    media = []
    previous = None
    for name, folder, version in (('old', args.previous, OLD), ('new', args.package, NEW)):
        base = work / name
        base.mkdir(mode=0o700)
        content = {'sources': data['sources']}
        options = argparse.Namespace(**{**vars(args), 'package': folder})
        anchor, payload, details, key, sha = entry.prepare(base, options, content, version=version,
                                                         helpers=HELPERS, previous_release=previous)
        if previous is not None:
            require(data['inputs'] == content['inputs'], 'Game changed between releases')
        proof.release(details, bundle.reviewed(vm.ROOT, version), verify_signature=True)
        data['inputs'], data['package'] = content['inputs'], content['package']
        data['components'][name] = details
        data['media'][name] = dict(anchor=key, packages=sha)
        media.append((anchor, payload))
        previous = details
    return media


def extra(guest, action):
    require(action in ('create', 'find', 'review', 'last', 'third'), 'Unknown shortcut operation')
    raw = ui.line(guest, 'NEKO_MENU', f'''desktop_environment
export LC_ALL=C.UTF-8
observed=$(python3 -IB /mnt/center/openttd/shortcut.py {action})''')
    require(0 < len(raw) < 2048, 'Invalid shortcut record')
    return json.loads(raw, object_pairs_hook=object_fields)


def boot(index, current, media, module, data, logs, previews, report, timeout):
    key = STAGES[index]
    variant = 'new' if index == 1 else 'old'
    details = data['components'][variant]
    prior = data['components']['old']['trust']['release.tsv']
    release = details['trust']['release.tsv']
    anchor, package = (data['media'][variant][k] for k in ('anchor', 'packages'))
    directory = current['system'].parent
    patch, checksum = module
    token, socket = uuid.uuid4().hex, directory / 'q.sock'
    cmd = sound.command(current['system'], socket, (*media[index == 1], patch), token)
    drive = str(current['data']).replace(',', ',,')
    cmd += ['-drive', f'file={drive},format=qcow2,if=none,id=profiles,discard=unmap',
            '-device', 'virtio-blk-pci,drive=profiles,serial=NEKOHOME']
    record = data['records'][key]
    record.update(checks=[], captures={})
    with vm.Guest(cmd, logs / f'arch-openttd-upgrade-{key}.log', timeout=timeout) as guest:
        guest.wait_for_shell()
        guest.qmp = vm.QMP(socket)

        def shot(name):
            time.sleep(.45)
            path = previews / f'{key}-{name}.png'
            require(guest.qmp.screenshot(path) == (1280, 800), 'Unexpected desktop resolution')
            record['captures'][name] = vm.sha256_file(path)

        def check(name, script):
            print('NEKO_GAME_UPDATE', key, name, flush=True)
            script = (script.replace('@NEW@', release).replace('@PREVIOUS@', prior)
                      .replace('@ANCHOR@', anchor).replace('@PACKAGE@', package))
            ui.check(guest, script)
            record['checks'].append(name)

        def observer(g, step):
            if step == 'review' and index:
                record['shortcut'] = extra(g, 'find')
                shot('finder')
                plan = extra(g, 'review')
                shot('review')
                return plan
            if index == 2 and step in ('load', 'again'):
                return extra(g, 'last' if step == 'load' else 'third')
            return route.observe(g, step)

        try:
            mount = (update.MOUNT_DATA.replace('@DEV@', 'vde')
                     .replace('@SECTORS@', str(2048 * update.DATA_MIB)))
            check('desktop', vm.DESKTOP_CHECK)
            check('profile-disk', r'''test "$(readlink -f /dev/disk/by-id/virtio-NEKOHOME)" = /dev/vde
test "$(cat /sys/class/dmi/id/product_name)" = NekoGameQA
test "$(findmnt -rn -o SOURCE /)" = /dev/vda3
''' + mount.replace('@SEED@', update.IMPORT_HOME.replace('/dev/vdd', '/dev/vde') if not index else ''))
            installed = preview.common(details)
            if index == 0:
                entry.enable(guest, details, anchor, package)
                data['preflight'] = {k: entry.observe(guest, k) for k in route.PREPARE}
                entry.check_inputs(data['preflight'])
                record['shortcut'] = extra(guest, 'create')
            elif index == 1:
                change = preview.common(details, upgrade=True)

                def pair(script):
                    return script.replace('0.1.0-1', OLD).replace('0.1.0-2', NEW)

                check('prepare', change + pair(update.PREPARE))
                check('confirm', change + update.CONFIRM)
                shot('update')
                check('cancel', change + CANCEL)
                check('approve', change + update.APPROVE)
                check('installed', installed + pair(update.FINISHED))
            else:
                check('recover', installed + route.RESTORE + r'''
test "$(cat /var/lib/nekoos-windows-preview.receipt)" = '@PREVIOUS@'
test "$(pacman -Q neko-windows)" = 'neko-windows 0.1.0-5'
pacman -Qkk neko-windows
LC_ALL=C pacman -Q | grep -v '^neko-windows ' | cmp "$HOME/.preview-others" -
sha256sum -c "$HOME/.preview-handlers"
open_panel включено
close_panel
''')
            record['version'] = ui.line(guest, 'NEKO_COMPONENT', 'observed=$(pacman -Q neko-windows)')
            sound.bind(guest, checksum, token)
            route.play(guest, index, data, directory / 'game.ppm', previews, report, observer=observer)
            check('release', "printf 'neko\\n' | sudo -S -p '' umount /mnt/xaudio\nsudo -n rmdir /mnt/xaudio")
            guest.poweroff(timeout=90)
            data['boots'][index]['off'] = True
        except Exception:
            if guest.process.poll() is None:
                guest.qmp.screenshot(previews / f'failure-{key}.png')
            raise


def validate_sources(data):
    require(set(data['components']) == set(data['media']) == {'old', 'new'}, 'Expected two releases')
    old, new = (data['components'][k] for k in ('old', 'new'))
    require('predecessor' not in old and new['predecessor'] == old['trust']['release.tsv']
            and old['signer'] != new['signer'] and old['trust']['release.tsv'] != new['trust']['release.tsv'],
            'Unbound or identical releases')
    for key, version in (('old', OLD), ('new', NEW)):
        component = data['components'][key]
        proof.checksums(data['media'][key], ('anchor', 'packages'))
        proof.release(component, bundle.reviewed(vm.ROOT, version))
        require(component['packages'][bundle.COMPONENT]['version'] == version
                and component['base'] == bundle.BASE and component['inputs'] ==
                {path: data['sources'][path] for path in bundle.sources_for(version)}, 'Wrong component or inputs')
    require(len({v for r in data['media'].values() for v in r.values()}) == 4
            and all(old['packages'][p] == new['packages'][p] for p in old['packages'] if p != bundle.COMPONENT),
            'Changed dependency or repeated medium')


def validate_copy(data):
    proof.checksums(data['template'], ('system', 'data'))
    require(data['template']['system'] == data['images']['system-template.img'] and set(data['records']) == set(STAGES),
            'Wrong disk template or missing stage')
    views = []
    steps = ([], ['prepare', 'confirm', 'cancel', 'approve', 'installed'], ['recover'])
    shots = ([], ['update', 'finder', 'review'], ['finder', 'review'])
    for i, stage in enumerate(STAGES):
        record = data['records'][stage]
        shortcut = record['shortcut']
        require(set(record) == {'parents', 'files', 'shortcut', 'version', 'checks', 'captures'}
                and record['version'] == 'neko-windows ' + (NEW if i == 1 else OLD)
                and record['checks'] == ['desktop', 'profile-disk', *steps[i], 'release']
                and set(shortcut) == {'sha256', 'exe'} and vm.valid_digest(shortcut['sha256'])
                and shortcut['exe'] == entry.kit.EXE and shortcut == data['records']['original']['shortcut'],
                'Wrong handler, shortcut or confirmation sequence')
        proof.checksums(record['files'], ('system', 'data'))
        proof.checksums(record['captures'], shots[i])
        require(record['parents'] == disks(data['template'], views, i), 'Stale HOME or wrong system')
        views.append(record['files'])
    require(len({value for view in [data['template'], *views] for value in view.values()}) == 8,
            'No distinct disk state for each step')


def validate_game(data):
    a, b, c = data['boots']
    images = data['captures']
    require(set(images) == {'start', 'drive', 'switch', 'saved', 'restored', 'continued', 'returned', 'resumed'},
            'Incomplete visual evidence')
    route.validate_restore([a, b], {k: v for k, v in images.items() if k not in ('returned', 'resumed')})
    route.validate_boot(c, 2)
    require(len({s['boot']['id'] for s in (a, b, c)}) == 3 and b['review']['profile'] == c['review']['profile']
            and same(b['leave'], c['stored']) and same(b['again'], c['live'])
            and all(same(c['again'][path], info) for path, info in b['again'].items())
            and len({f['sha256'] for f in c['again'].values()}) == 3, 'Save or profile changed across rollback')
    for name in ('returned', 'resumed'):
        proof.checksums(images[name], ('png', *route.FIGURES))
    require(images['returned']['png'] != images['resumed']['png']
            and all(images['continued'][k] == images['returned'][k] != images['resumed'][k]
                    for k in route.FIGURES), 'Expected the newest save after rollback and another trip')


def validate(data):
    require(set(data) == {'schema', 'suite', 'result', 'sources', 'components', 'media', 'records', 'preflight',
                          'boots', 'captures', 'audio', 'network', 'physical_gpu', 'admin', 'portable', 'images',
                          'template', 'package', 'inputs', 'build'}
            and same(data['schema'], 1) and data['suite'] == 'openttd-upgrade' and data['result'] == 'observed'
            and data['portable'] is True and all(data[k] is False for k in ('network', 'physical_gpu', 'audio', 'admin')),
            'Invalid scope of update test')
    route.validate_kit(data, SOURCES)
    validate_sources(data)
    validate_copy(data)
    validate_game(data)
    return dict(result='observed', boots=3, portable=True, versions=[OLD, NEW, OLD], saves=3, wine='11.18-1')


def verify_sources(data, commit):
    for path in SOURCES:
        verify_blob(commit, path, data['sources'][path])
    for key, version in (('old', OLD), ('new', NEW)):
        proof.release(data['components'][key], bundle.reviewed(vm.ROOT, version), verify_signature=True)


def run(args):
    root = vm.ROOT
    require(sys.platform == 'linux' and os.geteuid() and root.resolve() == root
            and not str(root).startswith('/mnt/') and vm.acceleration()[1] == 'kvm',
            'Use a Linux user with KVM and Linux storage')
    arch = vm.safe_directory(root / 'build/arch')
    logs = vm.safe_directory(root / 'build/logs', create=True)
    previews = vm.safe_directory(root / 'out/previews/openttd-upgrade', create=True)
    report = logs / 'arch-openttd-upgrade.json'
    modules, probes = args.modules.absolute(), args.probes.absolute()
    data = dict(schema=1, suite='openttd-upgrade', result='incomplete', sources=sources(),
                components={}, media={}, records={}, preflight={}, boots=[{}, {}, {}], captures={},
                audio=False, network=False, physical_gpu=False, admin=False, portable=True)
    with vm.file_lock(arch / '.test.lock'), vm.file_lock(arch / '.build.lock', shared=True), \
            tempfile.TemporaryDirectory(prefix='ou-', dir=root / 'build') as name:
        work = Path(name)
        atomic_json(report, data)
        images, hashes, mode = vm.verify_images()
        require(mode == 'grub' and hashes['packages.lock'] == bundle.BASE, 'Need reviewed desktop')
        data['images'] = hashes
        data['build'] = sound.trial.wine.published(modules, pair=sound.trial.PAIR)
        media = prepare(work, args, data)
        module = sound.media(work, modules, probes, 'neko', data['sources'])
        blank = work / 'profiles.img'
        subprocess.run(['mkfs.ext4', '-q', '-F', '-m', '0', '-E', 'root_owner=1000:1000',
                        '-L', 'NEKOPROFILES', blank, f'{update.DATA_MIB}M'], check=True, timeout=60)
        template = dict(system=images / 'system-template.img', data=blank)
        data['template'] = update.fingerprints(template)
        selected = []
        for index, key in enumerate(STAGES):
            parents = disks(template, selected, index)
            record = data['records'][key] = dict(parents=update.fingerprints(parents))
            current = update.pair(work / key, parents, initial=not index)
            atomic_json(report, data)
            boot(index, current, media, module, data, logs, previews, report, args.timeout)
            require(record['parents'] == update.fingerprints(parents) and data['sources'] == sources()
                    and all(update.fingerprints(paths) == data['records'][stage]['files']
                            for stage, paths in zip(STAGES, selected)), 'A previous disk or source changed')
            record['files'] = update.fingerprints(current)
            selected.append(current)
            atomic_json(report, data)
        require(hashes == vm.verify_images()[1], 'Base template changed')
        data['result'] = 'observed'
        result = validate(data)
        atomic_json(report, data)
        print('NEKO_GAME_UPDATE_OBSERVED', result, vm.sha256_file(report))


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--verify', type=Path)
    mode.add_argument('--package', type=Path)
    for name in ('cache', 'modules', 'probes', 'previous'):
        parser.add_argument('--' + name, type=Path)
    parser.add_argument('--download', action='store_true')
    parser.add_argument('--commit')
    parser.add_argument('--timeout', type=int, default=540)
    opts = parser.parse_args()
    inputs = (opts.cache, opts.modules, opts.probes, opts.previous)
    if opts.verify:
        if opts.download or any(inputs):
            parser.error('Report verification never opens a game or package')
        print(json.dumps(replay(opts.verify, validate, lambda d: verify_sources(d, opts.commit),
                                bool(opts.commit)), sort_keys=True))
    else:
        if opts.commit or not all(inputs) or not 180 <= opts.timeout <= 1800:
            parser.error('Provide --previous --package --cache --modules --probes and a timeout of 180–1800 s per boot')
        run(opts)


if __name__ == '__main__':
    main()
