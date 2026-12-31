"""Only send input to reviewed pixels on the private 1280 × 800 game monitor."""
import time

import arch_input as controls
from arch_report import require, same
import arch_virgl_game as game
import arch_vm as vm

# Generic Linux binaries use different fonts and dialog placement from the Arch package.
# The same map, road, and #69 renderer samples are deliberately shared across both tests.
AREAS = {
    'prompt': (350, 298, 585, 97),
    'menu': (525, 205, 224, 220),
    'settings': (157, 421, 510, 48),
    'adapter': (159, 493, 946, 34),
    'sum': (960, 783, 166, 15),
    'pause': (535, 783, 203, 15),
    'date': (145, 783, 185, 15),
    'item': (270, 301, 174, 15),
    'save': (287, 182, 710, 30),
    'quit': (467, 369, 346, 45),
}
EXPECTED = {
    'prompt': 'ee8c1558e1dc75aceb816d8d043f45bb04dacf33503430c4f9a9c2b444497e0f',
    'menu': 'ec2ddf9f611fdd9a15e107e1b2a46beb6d15a214076efbf7b7e4a6bf3f8575ed',
    'settings': '2bea60c340ce521640be0757a7b97f9c17e30b1bac7e698078a2a6922698d1bb',
    'intel': '31e03d1ecda353051ddf284f74db5638f8d98359ac8028b533fb7bd6bd94c964',
    'nvidia': '58294afd5d43b8e96e9fff62090d422f3803eec86a04f27e68640b0e015fdc92',
    'initial': '6543f344e49eee435ded347378ba9e23780a5069cf4997f4458450cd0737af78',
    'balance': '73ce195fab12c78e2785052659c24b0729d53c0bccbea06f6818364310c9411b',
    'pause': '1219c3362b52f1c8f90735147a8bda846cfa5788b472a0d0f3cd673fa4037228',
    'save': '8de416d62b7c1110e542829baa7f978f8250124a4279ca22748ee70bf190db6a',
    'quit': '04613a9677766a5039d99af4d07746c357d411263b08c40764f7a9c8d863c402',
    'land': game.EXPECTED['land'],
    'road': game.EXPECTED['road'],
    'item': 'f5dee97809b2ee9b954039bf5ca4de6af4ead4faa72fd3f54588c346162ddb4a',
    'selected': '13c20e483ebbcb64260cbe1394083ccbafda5eb278832adb40b59b685b49c2af',
}
PAUSED = dict(ground='road', sum='balance', pause='pause')


def stages(gpu):
    return {
        'prompt': {'prompt': 'prompt'},
        'menu': {'menu': 'menu'},
        'graphics': {'settings': 'settings', 'adapter': gpu},
        'back': {'menu': 'menu'},
        'start': {'ground': 'land', 'sum': 'initial'},
        'built': PAUSED, 'dialog': {'save': 'save'}, 'saved': PAUSED,
        'list': {'item': 'item'}, 'selected': {'item': 'selected'}, 'restored': PAUSED, 'continued': PAUSED,
        'next': PAUSED,
        'quit': {'quit': 'quit'},
    }


def fields(name, gpu):
    return {k: EXPECTED[ref] for k, ref in stages(gpu)[name].items()}


def verify(frames, gpu):
    needed = set(game.STAGES[gpu]) | {'dialog', 'back'}
    if gpu == 'nvidia':
        needed.update(('selected', 'next'))
    require(set(frames) == needed, 'Incomplete OpenTTD session')
    for name in needed:
        frame = frames[name]
        expected = fields(name, gpu)
        if stages(gpu)[name] is PAUSED:
            date = frame['areas']['date']
            require(vm.valid_digest(date), 'Missing game date')
            expected['date'] = date
        require(set(frame) == {'sha256', 'areas'} and vm.valid_digest(frame['sha256'])
                and same(frame['areas'], expected), 'Wrong visible game state at ' + name)


def sample(image, area):
    if area == 'prompt':
        # The window manager may center the initial window one or two pixels
        # differently. Shift the entire reference region, never individual pixels.
        x, y, w, h = AREAS['prompt']
        for dx in (0, -1, 1, -2, 2):
            if game.crop(image, area, areas={area: (x+dx, y, w, h)}) == EXPECTED[area]:
                return EXPECTED[area]
        return None
    return game.crop(image, area, areas=AREAS)


def play(session, screen, gpu, end, folder):
    qmp, size = session.qmp, (1280, 800)
    result = {}

    def shot(name):
        print('NEKO_RUNTIME_GAME', gpu, name, flush=True)
        checks = fields(name, gpu)
        until = min(end, time.monotonic() + (35 if not result else 18))
        while session.process.poll() is None and time.monotonic() < until:
            image = screen.screen()
            actual = {k: sample(image, k) for k in checks}
            if actual == checks:
                if stages(gpu)[name] is PAUSED:
                    actual['date'] = sample(image, 'date')
                break
            time.sleep(.2)
        else:
            raise RuntimeError('No matching OpenTTD screen at ' + name)
        file = folder / f'runtime-{gpu}-{name}.png'
        game.write(file, image)
        result[name] = dict(sha256=vm.sha256_file(file), areas=actual)

    def click(x, y):
        controls.pointer(qmp, size, x, y)
        controls.click(qmp)
        time.sleep(.42)

    def park():
        controls.pointer(qmp, size, 1150, 729)

    first = gpu == 'intel'
    if first:
        shot('prompt')
        click(500, 384)  # decline optional telemetry
        qmp.key('alt-ret')
        time.sleep(1)
    park()
    shot('menu')
    click(632, 451)
    click(453, 158)
    park()
    shot('graphics')
    click(152, 120)
    park()
    shot('back')
    if first:
        qmp.key('grave_accent')
        time.sleep(.6)
        qmp.type_ascii('newgame 123')
        qmp.key('ret')
        shot('start')
        qmp.key('shift-f8')
        time.sleep(.5)
        qmp.key('3')
        time.sleep(.5)
        controls.pointer(qmp, size, 520, 442)
        controls.button(qmp, 'left', True)
        controls.pointer(qmp, size, 643, 504)
        controls.pointer(qmp, size, 766, 566)
        controls.button(qmp, 'left', False)
        time.sleep(.5)
        qmp.key('delete')
        time.sleep(4.5)
        qmp.key('f1')
        park()
        shot('built')
    else:
        click(638, 324)
        park()
        shot('list')
        click(344, 307)
        park()
        shot('selected')
        click(905, 594)
        park()
        shot('restored')
        qmp.key('f1')
        time.sleep(5)
        qmp.key('f1')
        time.sleep(.5)
        shot('continued')
    qmp.key('f3')
    shot('dialog')
    click(625, 587)
    click(452, 587)
    qmp.type_ascii('northroad' if first else 'onward')
    click(532, 606)
    time.sleep(1)
    park()
    shot('saved' if first else 'next')
    qmp.key('ctrl-q')
    shot('quit')
    qmp.key('ret')
    verify(result, gpu)
    return result
