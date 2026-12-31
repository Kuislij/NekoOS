"""Play and recover a native Linux OpenTTD save across two disposable KVM boots."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import time

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_graphics_audit as audit
import arch_graphics_test as ui
import arch_render_kit as kit
import arch_render_test as render
from arch_report import require, same
import arch_snapshot as snapshot
import arch_virgl as lab
import arch_vm as vm
from windows_wind_pixels import png, ppm

ROOT = vm.ROOT
SOURCES = lab.SOURCES + ('tools/arch_virgl_game.py',)
NAMES = ('openttd', 'openttd-opengfx', 'openttd-opensfx')
PLAN = '72c138776c5b0848aa7f2f4d9827f6cfa8baa0be1b0d2b82186c2f441d210a5c'


def verify_plan(plan):
    raw = json.dumps(plan, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    require(hashlib.sha256(raw).hexdigest() == PLAN, 'Unexpected game build, dependency or signer')


def prepare(work, root, args):
    source, output, root, cache = kit.directories(work, root, args.packages)
    config, repos = audit.pins(root)
    stamp = config['REPOSITORY_SNAPSHOT']
    raw = audit.sandbox(root, source, '/usr/bin/pacman', '-Sp', '--needed', '--noconfirm',
                        '--print-format', audit.FORMAT, *NAMES)
    packages = kit.package_rows(raw.decode(), 16 * 1024**2)
    require(set(packages) == {*NAMES, 'fluidsynth'} and sum(r[0]['download'] for r in packages.values()) == 22447735,
            'Unexpected OpenTTD dependency closure')
    for name, (entry, signature) in packages.items():
        urls = snapshot.package_routes([config['PRIMARY'], config['SECONDARY']], stamp, entry['repo'],
                                       name, entry['filename'])
        kit.stage(source / name, urls, entry['sha256'], entry['download'],
                  kit.cached_archive(cache, name, entry['filename']))
        audit.inspect(root, source, name, entry, signature)
    plan = dict(snapshot=stamp, repos=repos, packages={k: v[0] for k, v in packages.items()})
    verify_plan(plan)
    medium, info = kit.pack(work, source, output, plan)
    require(22447735 < info.st_size < 24 * 1024**2, 'Unexpected game medium')
    return medium, dict(sha256=vm.sha256_file(medium), size=info.st_size, plan=plan)

# Lossless 1280 × 800 X11 samples from the reviewed Russian OpenTTD 15.3 UI.
# Exact pixels cover the text, road and balance. Water and date animations stay out.
AREAS = {
    'prompt': (370, 275, 540, 62),
    'menu': (525, 205, 224, 220),
    'settings': (153, 424, 440, 41),
    'adapter': (152, 495, 927, 31),
    'sum': (989, 783, 138, 15),
    'pause': (562, 783, 168, 15),
    'date': (152, 783, 173, 15),
    'item': (270, 301, 174, 15),
    'save': (287, 182, 710, 30),
    'dialogTitle': (467, 369, 346, 45),
}
EXPECTED = {
    'prompt': '30e938924b7ee3aec29e2fb42dd78eea54984dd948ff26febd77fd4da315b27d',
    'menu': '59452689f7b87a6d339112455294b09e05f9fc5c6a21835f10a34a0087b96f50',
    'settings': 'eb7e19d3070b35d43e3d4b0ea9b4dcef6a396227c5a48014ee61c67187da93d4',
    'nvidia': 'c9bd5989d27a5c685c80bfdbc2a93494e48fc46546f555f97911fe256ea051fb',
    'intel': '80de822af1ab084426a19d43ce399a5056a60fc1043c25c1931a4dd6c8a1ca9e',
    'land': '42f1474e56896014a2110a824d92914cf086423b75458d8e68fbd0e3e7c83442',
    'road': '2b0ae1da7cb0f95d0ccc30363e9f7eacaabb46c7856380bc8960cc8e27cce92d',
    'initial': 'eb21d97673db23d1862ef8adbd875902741e148df8d972ad5a2bb8cd8ce3fbac',
    'balance': 'e47dcf2260ae3dad2667b34f137053cac4e1fdff976c33a35c78472974f3bcab',
    'pause': '973361c39bd1de833c66e9c70d10a458bb96a44a2a74955b423aeb17e2e4be35',
    'item': '8f8243cd07e36c06d0ba8b2c3d8b2d881d8212366885bef181930b8fb11b3286',
    'save': '131cd3f9489197961c05df5c9c19d66e047bf770df37516328f5b982a6d11aae',
    'quit': 'c9aab6a567c4402b070fc3276ee1d29994745392478eb77410874463c20e4f2a',
}
STAGES = {
    'intel': ('prompt', 'menu', 'graphics', 'start', 'built', 'saved', 'quit'),
    'nvidia': ('menu', 'graphics', 'list', 'restored', 'continued', 'quit'),
}


def crop(image, area, *, areas=AREAS):
    w, h, raw = ppm(image)
    require((w, h) == lab.display.SIZE, 'Unexpected game display')
    if area == 'ground':
        # Follow the road for 185 columns including lane markings. Grass near the road regrows in game.
        sample = bytearray()
        for x in range(552, 737):
            for dy in range(169, 182):
                start = 3 * ((x//2 + dy) * w + x)
                sample.extend(raw[start:start+3])
        return hashlib.sha256(sample).hexdigest()
    x, y, width, height = areas[area]
    return hashlib.sha256(b''.join(raw[3*(row*w+x):3*(row*w+x+width)] for row in range(y, y+height))).hexdigest()


def capture(screen, name, checks, *, extra=()):
    print('NEKO_OPENTTD', name, flush=True)
    for _ in range(75):
        image = screen.screen()
        if all(crop(image, key) == EXPECTED[value] for key, value in checks.items()):
            fields = {key: crop(image, key) for key in (*checks, *extra)}
            break
        time.sleep(.17)
    else:
        raise RuntimeError(f'No expected {name} screen in OpenTTD')
    # Only the test desktop is visible in the private X server.
    target = ROOT / 'out/previews' / f'virgl-openttd-{name}.png'
    write(target, image)
    return dict(sha256=vm.sha256_file(target), areas=fields)


def write(target, image):
    if os.path.lexists(target):
        vm.safe_regular(target, writable=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as fresh:
        fresh.write(png(image))
    os.replace(fresh.name, target)


def input_game(guest, sequence):
    ui.check(guest, '''desktop_environment
test "$(xdotool getactivewindow getwindowname)" = 'OpenTTD 15.3'
test "$(readlink /proc/$(xdotool getactivewindow getwindowpid)/exe)" = /usr/bin/openttd
xdotool ''' + sequence)


def save_file(guest, filename):
    require(filename in ('NorthRoad', 'Onward'), 'Unexpected slot')
    raw = ui.line(guest, 'NEKO_SAVE', r'''p="$HOME/.local/share/openttd/save/@NAME@.sav"
for i in {1..120}; do if test -s "$p"; then break; fi; sleep .1; done
test "$(readlink -f "$p")" = "$p"
test -f "$p" && test "$(stat -c %u "$p")" = 1000
observed="$(stat -c %s "$p") $(sha256sum <"$p" | cut -d' ' -f1)"'''.replace('@NAME@', filename))
    size, digest = raw.split()
    require(vm.valid_digest(digest) and 1024 < int(size) < 16 * 1024**2, 'Invalid save')
    return dict(size=int(size), sha256=digest)


CLICK = 'sleep .27 click 1 sleep .55 '
PARK = 'mousemove 1150 729 sleep .38'


def save(guest, screen, slot):
    input_game(guest, 'key F3 sleep .6')
    capture(screen, slot + '-dialog', {'save': 'save'})
    input_game(guest, 'mousemove 625 587 ' + CLICK + 'type --delay 85 ' + shlex.quote(slot))
    input_game(guest, 'mousemove 532 606 ' + CLICK + 'sleep 1 ' + PARK)
    return save_file(guest, slot)


def play(guest, screen, record):
    gpu = record['gpu']
    first = gpu == 'intel'
    frames = record['frames'] = {}

    def shot(name, checks, extra=()):
        frames[name] = capture(screen, gpu + '-' + name, checks, extra=extra)

    ui.check(guest, r'''desktop_environment
test "$(pacman -Q openttd)" = 'openttd 15.3-1'
pacman -Qkk openttd
test -z "$(pgrep -u 1000 -x openttd || :)"
test -z "$(pgrep -u 1000 -x wineserver || :)"
xdotool key alt+F3 sleep 1
xdotool type --delay 100 OpenTTD
sleep 1
xdotool key Return
for i in {1..180};do
    [[ $(xdotool getactivewindow getwindowname || :) == 'OpenTTD 15.3' ]] && break
    sleep .2
done
test "$(xdotool getactivewindow getwindowname)" = 'OpenTTD 15.3'
''')
    if first:
        shot('prompt', {'prompt': 'prompt'})
        input_game(guest, 'mousemove 486 356 ' + CLICK + 'key alt+Return sleep 1.5 ' + PARK)
    else:
        input_game(guest, PARK)
    shot('menu', {'menu': 'menu'})
    input_game(guest, 'mousemove 632 451 ' + CLICK + 'mousemove 453 158 ' + CLICK + PARK)
    shot('graphics', {'settings': 'settings', 'adapter': gpu})
    record['process'] = lab.process(guest)
    lab.verify_process(record['process'], '/usr/bin/openttd', 'opengl', 64)
    input_game(guest, 'mousemove 142 120 ' + CLICK + PARK)
    paused = dict(ground='road', sum='balance', pause='pause')
    if first:
        # The game's public console accepts a map seed. Everything after generation uses normal input.
        input_game(guest, 'key grave sleep .6 key --delay 80 n e w g a m e space 1 2 3 Return')
        shot('start', {'ground': 'land', 'sum': 'initial'})
        input_game(guest, 'key Shift_L+F8 sleep .5 key 3 sleep .5 mousemove 520 442 sleep .37 '
                          'mousedown 1 sleep .49 mousemove 643 504 sleep .32 mousemove 766 566 '
                          'sleep .53 mouseup 1 sleep .5 key Delete sleep 4.5 key F1 sleep .5 ' + PARK)
        shot('built', paused, ('date',))
        record['save'] = save(guest, screen, 'NorthRoad')
        shot('saved', paused, ('date',))
    else:
        record['save'] = save_file(guest, 'NorthRoad')
        input_game(guest, 'mousemove 638 324 ' + CLICK + PARK)
        shot('list', {'item': 'item'})
        input_game(guest, 'mousemove 344 307 ' + CLICK + PARK)
        shot('restored', paused, ('date',))
        input_game(guest, 'key F1 sleep 5 key F1 sleep .5')
        shot('continued', paused, ('date',))
        record['next'] = save(guest, screen, 'Onward')
    input_game(guest, 'key ctrl+q sleep .55')
    shot('quit', {'dialogTitle': 'quit'})
    input_game(guest, 'key Return')
    ui.check(guest, '''for i in {1..100}; do if ! pgrep -u 1000 -x openttd >/dev/null; then break; fi; sleep .1; done
test -z "$(pgrep -u 1000 -x openttd || :)"''')
    require(record['save'] == save_file(guest, 'NorthRoad'), 'Original save changed on exit')
    if not first:
        require(record['next'] == save_file(guest, 'Onward'), 'New save changed on exit')


def verify_save(data):
    require(set(data) == {'size', 'sha256'} and vm.valid_digest(data['sha256'])
            and type(data['size']) is int and 1024 < data['size'] < 16 * 1024**2, 'Invalid game save')


def verify_frames(record):
    gpu = record['gpu']
    frames = record['frames']
    require(set(frames) == set(STAGES[gpu]), 'Missing game step')
    checks = {
        'prompt': {'prompt': 'prompt'},
        'menu': {'menu': 'menu'},
        'graphics': {'settings': 'settings', 'adapter': gpu},
        'start': {'ground': 'land', 'sum': 'initial'},
        'list': {'item': 'item'},
        'quit': {'dialogTitle': 'quit'},
    }
    for name in STAGES[gpu]:
        frame = frames[name]
        require(set(frame) == {'sha256', 'areas'} and vm.valid_digest(frame['sha256']), 'Missing game capture')
        fields = frame['areas']
        if name in checks:
            require(same(fields, {key: EXPECTED[ref] for key, ref in checks[name].items()}),
                    'Wrong OpenTTD menu, map or adapter at ' + name)
        else:
            require(vm.valid_digest(fields['date']) and same(fields, dict(
                ground=EXPECTED['road'], sum=EXPECTED['balance'], pause=EXPECTED['pause'], date=fields['date'])),
                'Road, pause state, date or balance changed')


def validate(data):
    require(set(data) == {'schema', 'suite', 'sources', 'profile', 'host', 'images', 'after', 'kit',
                          'kit_after', 'boots', 'result'} and same(data['schema'], 1) and data['result'] == 'passed'
            and data['suite'] == 'virgl-openttd' and same(data['profile'], lab.PROFILE), 'Incomplete game trial')
    lab.verify_host(data['host'])
    ui.digests(data['sources'], SOURCES)
    ui.digests(data['images'], vm.IMAGE_NAMES)
    require(same(data['after'], data['images']) and data['images']['packages.lock'] == lab.wsl.video.BASE,
            'Template or package set changed')
    medium = data['kit']
    require(set(medium) == {'plan', 'size', 'sha256'} and type(medium['size']) is int
            and 22447735 < medium['size'] < 24 * 1024**2 and vm.valid_digest(medium['sha256'])
            and medium['sha256'] == data['kit_after'], 'Unexpected package volume')
    verify_plan(medium['plan'])
    ids = set()
    for gpu, record in zip(STAGES, data['boots'], strict=True):
        expected = {'gpu', 'selectors', 'boot_id', 'edges', 'before', 'after', 'poweroff', 'exit_code', 'shutdown_ms',
                    'kit', 'process', 'frames', 'save'}
        if gpu == 'nvidia':
            expected.add('next')
        require(set(record) == expected, 'Unexpected game trial fields')
        lab.verify_boot(record, gpu, ids)
        lab.verify_process(record['process'], '/usr/bin/openttd', 'opengl', 64)
        verify_save(record['save'])
        verify_frames(record)
    first, second = data['boots']
    require(first['kit'] == medium['sha256'] and second['kit'] is None and first['before'] != first['after']
            and first['after'] == second['before'] == second['after'], 'Unexpected package or settings change')
    verify_save(second['next'])
    require(same(first['save'], second['save']) and first['save']['sha256'] != second['next']['sha256'],
            'Save missing or reused after restart')
    dates = [record['frames'][key]['areas']['date'] for record, key in
             ((first, 'built'), (first, 'saved'), (second, 'restored'), (second, 'continued'))]
    require(dates[0] == dates[1] == dates[2] != dates[3], 'Game did not resume on the saved date and advance')
    return dict(result='passed', game='OpenTTD 15.3', boots=2, native_linux=True, physical_linux=False,
                steam=False, profiles=list(STAGES), saves=2, resumed=True, audio=False)


def exercise(guest, screen, token, record, medium, work, previews):
    if record['kit']:
        ui.check(guest, 'test ! -e "$HOME/.local/share/openttd"\ntest ! -e /usr/bin/openttd')
        render.install_packages(guest, medium, token, 4)
    try:
        play(guest, screen, record)
    except Exception:
        write(previews / 'virgl-openttd-last.png', screen.screen())
        raise


if __name__ == '__main__':
    lab.main(__doc__, 'virgl-openttd', STAGES, SOURCES, prepare, exercise, validate)
