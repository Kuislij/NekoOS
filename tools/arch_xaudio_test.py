"""A/B test of Wine XAudio2 with and without a virtual playback device, offline."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import uuid

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_openttd as entry
from arch_openttd import bundle, preview, vm
from arch_report import object_fields, replay, require, same, verify_blob
from arch_update import atomic_json
import arch_xaudio_build as trial
import arch_xaudio_vm as sound

DESKTOP = '0.1.0-3'
REFERENCE = 'docs/validation/xaudio-windows-2026-12-31.json'
REFERENCE_SHA = '6a50a9de9769c99ae6bdd48c2124295ab07ed5219007430cb1005392e3244ed1'
SOURCES = tuple(dict.fromkeys(('tools/arch_xaudio_test.py', REFERENCE, *sound.SOURCES,
                               'tools/arch_openttd.py', 'tools/arch_graphics_test.py',
                               'tools/arch_report.py', 'tools/arch_update.py', *preview.HARNESS,
                               *bundle.sources_for(DESKTOP))))


def sources():
    return {path: vm.sha256_file(vm.ROOT / path) for path in SOURCES}


def reference():
    file = vm.ROOT / REFERENCE
    require(vm.sha256_file(file) == REFERENCE_SHA, 'Unexpected Windows reference')
    data = json.loads(file.read_bytes(), object_pairs_hook=object_fields)
    require(data['source'] == trial.SOURCE_SHA and same(
        data['output'], {arch: sound.expected(arch, True, 'neko') for arch in trial.PROBES}),
        'Windows reference does not exercise both opens')
    return data['output']


def package():
    info = bundle.reviewed(vm.ROOT, DESKTOP)
    name = info['package']
    return dict(filename=name, **info['builds'][0][name])


def validate(data):
    require(set(data) == {'schema', 'suite', 'result', 'sources', 'images', 'package', 'build', 'runs',
                          'network', 'capture', 'windows_no_device', 'physical_audio'}
            and same(data['schema'], 1) and data['suite'] == 'xaudio-output' and data['result'] == 'compared'
            and all(data[k] is False for k in ('capture', 'network', 'windows_no_device', 'physical_audio')),
            'Invalid scope of audio test')
    require(set(data['images']) == set(vm.IMAGE_NAMES) and data['images']['packages.lock'] == bundle.BASE
            and set(data['sources']) == set(SOURCES) and data['sources'][REFERENCE] == REFERENCE_SHA
            and data['sources'][trial.PATCH] == trial.SHA and data['sources'][trial.SOURCE] == trial.SOURCE_SHA
            and all(vm.valid_digest(v) for key in ('images', 'sources') for v in data[key].values())
            and same(data['package'], package()), 'Changed QA inputs')
    trial.wine.validate(data['build'], pair=trial.PAIR)
    expected = reference()
    require(set(data['runs']) == set(trial.PAIR.modules), 'Missing Wine variant')
    for variant, run in data['runs'].items():
        sound.check_probes(run, variant)
        require(same({arch: run['output-' + arch] for arch in trial.PROBES}, expected),
                'Unexpected result with playback')
    return dict(result='compared', boots=2, probes=8, output='matched-windows',
                missing='spurious-success-to-80070490', physical_audio=False)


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
    report = logs / 'arch-xaudio.json'
    modules, probes = args.modules.absolute(), args.probes.absolute()
    data = dict(schema=1, suite='xaudio-output', result='incomplete', sources=sources(), runs={},
                package=package(), network=False, capture=False, windows_no_device=False, physical_audio=False)
    reference()
    with vm.file_lock(arch / '.test.lock'), vm.file_lock(arch / '.build.lock', shared=True), \
            tempfile.TemporaryDirectory(prefix='sound-', dir=root / 'build') as name:
        work = Path(name)
        atomic_json(report, data)
        images, hashes, mode = vm.verify_images()
        require(mode == 'grub' and hashes['packages.lock'] == bundle.BASE, 'Need reviewed desktop')
        data['images'] = hashes
        data['build'] = trial.wine.published(modules, pair=trial.PAIR)
        stage = work / 'stage'
        stage.mkdir(mode=0o700)
        details = bundle.stage(root, args.package.absolute(), stage, version=DESKTOP)
        anchor, key = preview.media(work, stage, 'trust', '12M')
        payload, digest = preview.media(work, stage, 'packages', '112M')
        for variant in trial.PAIR.modules:
            folder = work / variant
            folder.mkdir(mode=0o700)
            target, proof = sound.media(folder, modules, probes, variant, data['sources'])
            disk, socket = folder / 'system.qcow2', folder / 'q.sock'
            vm.create_qcow(disk, images / 'system-template.img')
            token = uuid.uuid4().hex
            cmd = sound.command(disk, socket, (anchor, payload, target), token)
            checks = data['runs'][variant] = {}
            with vm.Guest(cmd, logs / f'arch-xaudio-{variant}.log', timeout=args.timeout) as guest:
                guest.wait_for_shell()
                guest.qmp = vm.QMP(socket)
                entry.enable(guest, details, key, digest)
                sound.bind(guest, proof, token)
                for step in sound.STEPS:
                    print('NEKO_XAUDIO', variant, step, flush=True)
                    checks[step] = sound.observe(guest, step)
                    atomic_json(report, data)
                guest.poweroff(timeout=70)
            sound.check_probes(checks, variant)
        require(sources() == data['sources'] and vm.verify_images()[1] == hashes, 'QA inputs changed')
        data['result'] = 'compared'
        summary = validate(data)
        atomic_json(report, data)
        print(json.dumps(summary, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--package', type=Path)
    mode.add_argument('--verify', type=Path)
    parser.add_argument('--modules', type=Path)
    parser.add_argument('--probes', type=Path)
    parser.add_argument('--timeout', type=int, default=540)
    parser.add_argument('--commit')
    args = parser.parse_args()
    if args.verify:
        if args.modules or args.probes:
            parser.error('Report verification never opens a module kit')
        print(json.dumps(replay(args.verify, validate, lambda d: verify_sources(d, args.commit),
                                bool(args.commit)), sort_keys=True))
    else:
        if args.commit or not args.modules or not args.probes or not 120 <= args.timeout <= 1800:
            parser.error('Need --modules, --probes and a timeout from 120 to 1800 seconds')
        run(args)


if __name__ == '__main__':
    main()
