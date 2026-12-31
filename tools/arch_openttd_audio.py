"""Check opt-in, one-way OpenTTD effects playback on a disposable offline NekoOS desktop."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import uuid

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_harbor_vm as recorder
import arch_openttd_roundtrip as route
from arch_openttd_roundtrip import bundle, entry, sound, ui, vm
import arch_openttd_levels as levels
from arch_report import object_fields, replay, require, same, verify_blob
from arch_update import atomic_json

HELPERS = {**route.HELPERS, 'output.py': 'tools/arch_openttd_audio_guest.py',
           'playback.py': 'tools/arch_windows_playback.py'}
SOURCES = tuple(dict.fromkeys(('tools/arch_openttd_audio.py', 'tools/arch_harbor_vm.py',
                               'tools/arch_openttd_levels.py', *route.SOURCES, *HELPERS.values())))


def sources():
    return {path: vm.sha256_file(vm.ROOT / path) for path in SOURCES}


def verify_sources(data, commit):
    for path in SOURCES:
        verify_blob(commit, path, data['sources'][path])


def validate(data):
    require(set(data) == {'schema', 'suite', 'sources', 'result', 'package', 'inputs', 'images', 'build',
                          'preflight', 'reserve', 'play', 'output', 'match', 'network', 'admin',
                          'physical_output', 'profile', 'off'}
            and same(data['schema'], 1) and data['suite'] == 'openttd-playback'
            and data['result'] == 'observed' and data['profile'] == 'disposable-lab' and data['off'] is True
            and all(data[k] is False for k in ('network', 'admin', 'physical_output')),
            'Invalid scope of audio test')
    route.validate_kit(data, SOURCES)
    card, name = data['reserve']['card'], sound.audio.PRIMARY
    require(card in ('0', '1') and same(data['reserve'], dict(
        card=card, output=name, sources=[name + '.monitor'])), 'Expected only one playback device')
    play = data['play']
    require(set(play) == {'running', 'first', 'second', 'scenario', 'drive', 'exit', 'pcm', 'released'}
            and same(play['running'], dict(private=True, sha256=entry.kit.EXE, network=False,
                                           gpu_device=False, audio_device=False))
            and same(play['exit'], 0) and play['released'] is True, 'Wrong game or unsafe session')
    a, b, w, h = play['scenario']['window']
    require(set(play['scenario']) == {'window'} and all(type(n) is int for n in (a, b, w, h))
            and 0 <= a <= 320 and 0 <= b <= 200 and (w, h) == (960, 600)
            and same(play['drive'], dict(fullscreen=[0, 0, *route.screen.SIZE])), 'Unexpected game scenario')
    v = play['first']['volume']
    require(len(v) == 2 and all(type(n) is int and 0 < n <= 100 for n in v)
            and same(play['first'], play['second']) and same(play['first'], dict(
                pcm=True, direct_device=False, input=False, server=False, rate=48000, channels=2,
                bits=16, active=True, volume=v, winealsa=True, xaudio=True)), 'Unexpected output path')
    result = levels.match(play['pcm'], data['output'])
    require(same(data['match'], result), 'Result differs from the measured levels')
    return dict(result='observed', physical_output=False, input=False, profile=data['profile'], **result)


def run(args):
    root = vm.ROOT
    require(sys.platform == 'linux' and os.geteuid() and root.resolve() == root
            and not str(root).startswith('/mnt/') and vm.acceleration()[1] == 'kvm',
            'Use a Linux user with KVM and Linux storage')
    arch = vm.safe_directory(root / 'build/arch')
    logs = vm.safe_directory(root / 'build/logs', create=True)
    report = logs / 'arch-openttd-playback.json'
    modules, probes = args.modules.absolute(), args.probes.absolute()
    data = dict(schema=1, suite='openttd-playback', profile='disposable-lab', result='incomplete',
                sources=sources(), network=False, physical_output=False, admin=False, off=False)
    with vm.file_lock(arch / '.test.lock'), vm.file_lock(arch / '.build.lock', shared=True), \
            tempfile.TemporaryDirectory(prefix='effects-', dir=root / 'build') as name:
        work = Path(name)
        atomic_json(report, data)
        images, hashes, mode = vm.verify_images()
        require(mode == 'grub' and hashes['packages.lock'] == bundle.BASE, 'Need reviewed desktop')
        data['images'] = hashes
        data['build'] = sound.trial.wine.published(modules, pair=sound.trial.PAIR)
        anchor, payload, details, key, sha = entry.prepare(work, args, data, version=route.VERSION, helpers=HELPERS)
        patch, proof = sound.media(work, modules, probes, 'neko', data['sources'])
        disk, socket, wav = work / 'system.qcow2', work / 'q.sock', work / 'output.wav'
        vm.create_qcow(disk, images / 'system-template.img')
        token = uuid.uuid4().hex
        cmd = sound.command(disk, socket, (anchor, payload, patch), token, record_desktop=True)
        with vm.Guest(cmd, logs / 'arch-openttd-playback.log', timeout=args.timeout) as guest:
            guest.wait_for_shell()
            guest.qmp = vm.QMP(socket)
            try:
                entry.enable(guest, details, key, sha)
                sound.bind(guest, proof, token)
                data['reserve'] = sound.observe(guest, 'reserve')
                data['preflight'] = {k: entry.observe(guest, k) for k in route.PREPARE}
                entry.check_inputs(data['preflight'])
                atomic_json(report, data)
                print('NEKO_AUDIO_PLAY', flush=True)
                first = recorder.wav_size(wav)
                value = ui.line(guest, 'NEKO_EFFECTS', '''desktop_environment
export LC_ALL=C.UTF-8
observed=$(python3 -IB /mnt/center/openttd/output.py --playback)''')
                last = recorder.wav_size(wav)
                require(0 < len(value) < 1024**2, 'Unexpected game measurements')
                data['play'] = json.loads(value, object_pairs_hook=object_fields)
                guest.poweroff(timeout=90)
                data['off'] = True
            except Exception:
                if guest.process.poll() is None:
                    guest.qmp.screenshot(root / 'out/previews/openttd-audio-failure.png')
                raise
        data['output'] = recorder.sample_wav(wav, first, last)
        atomic_json(report, data)
        data['match'] = levels.match(data['play']['pcm'], data['output'])
        require(hashes == vm.verify_images()[1] and sources() == data['sources'], 'Changed game test inputs')
        data['result'] = 'observed'
        result = validate(data)
        atomic_json(report, data)
        print('NEKO_AUDIO_OBSERVED', result, vm.sha256_file(report))


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--verify', type=Path)
    mode.add_argument('--package', type=Path)
    for name in ('cache', 'modules', 'probes'):
        parser.add_argument('--' + name, type=Path)
    parser.add_argument('--playback', action='store_true', help='Enable only the virtual output in this test')
    parser.add_argument('--download', action='store_true')
    parser.add_argument('--commit')
    parser.add_argument('--timeout', type=int, default=540)
    opts = parser.parse_args()
    inputs = (opts.cache, opts.modules, opts.probes)
    if opts.verify:
        if opts.playback or opts.download or any(inputs):
            parser.error('Report verification never opens a game or package')
        print(json.dumps(replay(opts.verify, validate, lambda d: verify_sources(d, opts.commit),
                                bool(opts.commit)), sort_keys=True))
    else:
        if opts.commit or not opts.playback or not all(inputs) or not 180 <= opts.timeout <= 1800:
            parser.error('Provide --playback --package --cache --modules --probes and a timeout of 180–1800 s per boot')
        run(opts)


if __name__ == '__main__':
    main()
