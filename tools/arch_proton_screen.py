"""Control the Russian OpenTTD 16.0 win64 test fixture from the private VM screen."""
import hashlib
import time

import arch_input as controls
from arch_report import require, same
import arch_virgl_game as game
import arch_vm as vm

SIZE = (1280, 800)
SLOTS = {'default': 'hillroad', 'opengl': 'seaside', 'rollback': 'returntrip'}
# References are for the unmodified OpenGFX 8.0 at 1x, only on the QA display.
# A saved fullscreen window can reserve the top 27 px until an Alt+Tab.
# Menus and dialogs round their own positions differently. The bottom bar stays fixed.
AREAS = {
    'prompt': (350, 410, 580, 46),
    'scaled': (519, 207, 235, 213),
    'menu': (519, 207, 235, 213),
    'tab': (420, 144, 122, 21),
    'adapter': (263, 502, 650, 21),
    'balance': (960, 783, 166, 15),
    'pause': (535, 783, 203, 15),
    'date': (145, 783, 185, 15),
    'save': (276, 179, 718, 23),
    'terrain': (543, 427, 73, 53),
    'quit': (467, 369, 346, 45),
    'load': (278, 179, 650, 23),
    'info': (648, 282, 248, 51),
    'toolbar': (260, 0, 736, 32),
    'fullscreen': (263, 430, 340, 46),
}
EXPECTED = {
    'prompt': 'ccbebcc39a4b685c83bdff6db10f71e0263025266a15bf781e8762f96f3709ac',
    'scaled': 'de7ecc6f153e54d0b83bc2e24696e5de29c909166aef71d3c91f26dbef83e723',
    'menu': 'f44eda98e8d080dd24b1f9c080b8adae825b57fd330d4b99f76733a76779b64c',
    'tab': '8a94c3225a6a881794cad71ab69466121456cbb344b6972d2235f95e5c0e26d2',
    'fullscreen': '3b38784a57bc3bbc5cc4a3c21b7e4696c853572be5fdb73a30bbd43cb4507eb8',
    'balance': '6cbe050ade25f2f9587bab92348e23b35360255dda67476f14992e3840051a50',
    'pause': '16059402d977e37c25d57f7ce930f8b3b721af2a7ba41045e05e7e084cb10b7b',
    'toolbar': '03708d7b9d309274193a22d36ed92231fd0c8b9eee58a0440736026cebe7a3e1',
    'save': '67d8723d178c46065e1263e7985989b73adc95f411bb5d475279796ebceae5c5',
    'quit': '377a3f8658cb55df8829876f842d1def4f429542d7782d13d4f68d69db08bc2c',
    'load': '1805292896bfcbab195bf3914d12b881480b223724c7126c30110ec51044975e',
    'info': '9ea12cb5ae562687633b5b510c65935c0eb6dea7a5eb96ee74816a93d77bdcde',
    'dxvk': '8a49393cb0f1094668bb89d8e76d2ee73de7530e09cae6ef12d111e25242100d',
    'wined3d': '7d03423064d03d5bb8c0ebaed19c7ea8a3362baeae12375b296eb0350bc0f009',
    'initial': '7c7f3a1141aaf8f3677735fcff7695d964acf788c473895d60aea79c2635e0ac',
    'terrain': '14f3ec1f283d0906777ac567030affdc315b41a87b24ec41478869f0ce9ba846',
    'road': 'aeb2aaba61b607d372e4e3053558672158762869032a3dabaf693ca3656ce84e',
}
PLAY = ('toolbar', 'balance', 'pause', 'road', 'date')


def stages(phase):
    first = phase == 'default'
    return {**({'prompt': ('prompt',)} if first else {}),
            'menu': ('menu',), 'graphics': ('tab', 'fullscreen', 'adapter'), 'back': ('menu',),
            **({'start': ('toolbar', 'terrain', 'initial'), 'built': PLAY} if first else
               {'list': ('load',), 'selected': ('load', 'info'), 'restored': PLAY, 'continued': PLAY}),
            'return': PLAY, 'dialog': ('save',), 'saved': PLAY, 'quit': ('quit',)}


def reference(key, phase):
    if key == 'adapter':
        return EXPECTED['wined3d' if phase == 'opengl' else 'dxvk']
    return EXPECTED[key]


def offsets(keys):
    if 'prompt' in keys or 'scaled' in keys:
        return (0,)
    if 'toolbar' in keys:
        return (0, 27)
    return (0, 13, 14)


def sample(raw, key, shift):
    if key == 'road':
        # Stay inside two separate sections of asphalt, away from moving costs and growing grass.
        data = b''.join(raw[p:p+3] for start, stop in ((548, 605), (666, 710)) for x in range(start, stop)
                        for dy in range(169, 180) for p in (3 * (1280 * (x // 2 + dy + shift) + x),))
    else:
        x, y, w, h = AREAS['balance' if key == 'initial' else key]
        if key not in ('initial', 'balance', 'pause', 'date'):
            y += shift
        data = b''.join(raw[3*(1280*j+x):3*(1280*j+x+w)] for j in range(y, y+h))
    return hashlib.sha256(data).hexdigest()


def locate(image, keys, phase):
    width, height, raw = game.ppm(image)
    require((width, height) == SIZE, 'Unexpected game resolution')
    for dy in offsets(keys):
        parts = {}
        for key in keys:
            value = sample(raw, key, dy)
            if key != 'date' and value != reference(key, phase):
                break
            parts[key] = value
        else:
            return dict(shift=dy, parts=parts)
    return None


def verify(frames, phase):
    expected = stages(phase)
    if phase == 'rollback' and 'scaled' in frames:
        expected['scaled'] = ('scaled',)
    require(set(frames) == set(expected), 'Unexpected or missing game stage')
    for name, keys in expected.items():
        frame = frames[name]
        require(set(frame) == {'shift', 'parts', 'sha256'} and vm.valid_digest(frame['sha256'])
                and type(frame['shift']) is int and frame['shift'] in offsets(keys), 'Invalid frame ' + name)
        parts = frame['parts']
        require(set(parts) == set(keys) and all(vm.valid_digest(parts[k]) if k == 'date' else
                same(parts[k], reference(k, phase)) for k in keys), 'Unexpected observed state at ' + name)
    date = frames['saved']['parts']['date']
    before = 'built' if phase == 'default' else 'continued'
    require(date == frames['return']['parts']['date'] == frames[before]['parts']['date'],
            'Paused game changed during switch or save')
    if phase != 'default':
        require(frames['restored']['parts']['date'] != date, 'Game clock did not advance')


def chord(qmp, modifier, key):
    """Hold the modifier across separate input events and at least one game update."""
    def send(code, down):
        event = dict(type='key', data=dict(down=down, key=dict(type='qcode', data=code)))
        qmp.execute('input-send-event', {'events': [event]})

    send(modifier, True)
    try:
        time.sleep(.28)
        send(key, True)
        try:
            time.sleep(.12)
        finally:
            send(key, False)
        time.sleep(.18)
    finally:
        send(modifier, False)


def play(session, screen, phase, end, folder):
    qmp = session.qmp
    frames = {}
    checks = stages(phase)

    def record(name, image, info):
        target = folder / f'proton-{phase}-{name}.png'
        game.write(target, image)
        frames[name] = dict(sha256=vm.sha256_file(target), **info)

    def shot(name, *, save=True):
        print('NEKO_PROTON_GAME', phase, name, flush=True)
        deadline = min(end, time.monotonic() + (255 if not frames else 23))
        image = None
        while session.process.poll() is None and time.monotonic() < deadline:
            image = screen.screen()
            info = locate(image, checks[name], phase)
            if info is not None:
                if save:
                    record(name, image, info)
                return info['shift']
            # On the return to DXVK a 773-line menu may be stretched to 800.
            # Only act on this exact game screen. Require a crisp menu afterwards.
            if phase == 'rollback' and name == 'menu' and not frames:
                scaled = locate(image, ('scaled',), phase)
                if scaled:
                    record('scaled', image, scaled)
                    print('NEKO_PROTON_GAME', phase, 'reset-fullscreen', flush=True)
                    for _ in range(2):
                        chord(qmp, 'alt', 'ret')
                        time.sleep(1.7)
                    move()
                    deadline = min(end, time.monotonic() + 23)
            time.sleep(.2)
        # No screenshots before a reviewed in-game screen in this boot.
        if frames and image is not None and session.process.poll() is None:
            game.write(folder / f'proton-{phase}-failure.png', image)
        raise RuntimeError('No matching OpenTTD screen at ' + phase + '/' + name)

    def move(x=1200, y=720):
        controls.pointer(qmp, SIZE, x, y)

    def click(x, y):
        move(x, y)
        controls.click(qmp)
        time.sleep(.5)

    if phase == 'default':
        shot('prompt')
        click(490, 444)  # decline optional statistics on the offline guest
        chord(qmp, 'alt', 'ret')
        time.sleep(1.2)
    move()
    shot('menu', save=False)
    # Let the guest take a two-second X11 sample before the first settings change.
    time.sleep(4)
    shift = shot('menu')
    click(632, 451 + shift)
    click(453, 158 + shift)
    move()
    shift = shot('graphics')
    click(248, 116 + shift)
    move()
    shift = shot('back')
    if phase == 'default':
        qmp.key('grave_accent')
        time.sleep(.65)
        qmp.type_ascii('newgame 123')
        qmp.key('ret')
        shot('start')
        time.sleep(2)
        chord(qmp, 'shift', 'f8')
        time.sleep(.6)
        qmp.key('3')
        time.sleep(.5)
        move(520, 442)
        controls.button(qmp, 'left', True)
        time.sleep(.2)
        move(643, 504)
        move(766, 566)
        controls.button(qmp, 'left', False)
        time.sleep(.6)
        qmp.key('delete')
        time.sleep(4)
        qmp.key('f1')
        move()
        shot('built')
    else:
        click(602, 329 + shift)
        move()
        shift = shot('list')
        click(405, 248 + shift)
        qmp.type_ascii(SLOTS['default' if phase == 'opengl' else 'opengl'])
        time.sleep(.6)
        click(306, 292 + shift)
        move()
        shift = shot('selected')
        click(911, 598 + shift)
        move()
        shot('restored')
        qmp.key('f1')
        time.sleep(5)
        qmp.key('f1')
        shot('continued')
    chord(qmp, 'alt', 'tab')
    deadline = min(end, time.monotonic() + 12)
    while session.process.poll() is None and time.monotonic() < deadline:
        if locate(screen.screen(), PLAY, phase) is None:
            time.sleep(.8)
            if locate(screen.screen(), PLAY, phase) is None:
                break
        time.sleep(.15)
    else:
        raise RuntimeError('Game never yielded the display')
    chord(qmp, 'alt', 'tab')
    time.sleep(1.5)
    move()
    shot('return')
    qmp.key('f3')
    shift = shot('dialog')
    click(625, 587 + shift)
    click(452, 587 + shift)
    qmp.type_ascii(SLOTS[phase])
    click(532, 609 + shift)
    move()
    shot('saved')
    time.sleep(1)
    chord(qmp, 'ctrl', 'q')
    shift = shot('quit')
    click(710, 434 + shift)
    verify(frames, phase)
    return frames
