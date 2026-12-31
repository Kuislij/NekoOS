"""Inputs for the fixed OpenTTD 16.0 fixture, only inside an offline NekoGameQA VM."""
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import play
from play import BASE, EXE, active, closed, game, isolated, key, require, wait_for, x
from open import digest

SAVE = Path('Documents/OpenTTD/save')
NAMES = ('trips', 'trips2', 'trips3')
FULL = [0, 0, 1280, 800]


def geometry():
    require(active() == 'Программа Windows' and game() is not None, 'Expected the active Windows game')
    props = x('getactivewindow', 'getwindowgeometry', '--shell')
    data = dict(s.split('=', 1) for s in props.splitlines())
    return [int(data[k]) for k in ('X', 'Y', 'WIDTH', 'HEIGHT')]


def point(a, b, click=True):
    x('mousemove', str(a), str(b), 'sleep', '0.19', *(['click', '1'] if click else []))
    time.sleep(.34)


def drag(x1, y1, x2, y2):
    x('mousemove', str(x1), str(y1), 'sleep', '0.12', 'mousedown', '1', 'sleep', '0.2',
      'mousemove', str((x1+x2)//2), str((y1+y2)//2), 'sleep', '0.24',
      'mousemove', str(x2), str(y2), 'sleep', '0.22', 'mouseup', '1')
    time.sleep(.4)


def map_settings():
    # The game's public console fixes the scenario, never creates a route or changes the balance.
    key('grave')
    for command in ('setting_newgame map_x 7', 'setting_newgame map_y 7', 'setting_newgame terrain_type 0',
                    'setting_newgame starting_year 1970', 'setting_newgame town_name 0', 'newgame 123'):
        keys = [{' ': 'space', '_': 'underscore'}.get(c, c) for c in command]
        x('key', '--delay', '48', *keys, 'Return')
    time.sleep(5)
    key('F1')


def start():
    time.sleep(2)
    a, b, w, h = geometry()
    require((w, h) == (960, 600), 'Different starting resolution')
    point(a+399, b+348)  # decline anonymous statistics
    time.sleep(.7)
    key('alt+Return')
    time.sleep(2)
    require(geometry() == FULL, 'Fullscreen toggle did not work')
    key('alt+Return')
    time.sleep(1.3)
    left, top, w, h = geometry()
    require((w, h) == (960, 600), 'Failed to restore original window')
    map_settings()

    def move(px, py, click=True):
        point(left+px, top+py, click)

    # Centre on the first town from the town directory.
    move(208, 13)
    move(232, 38)
    move(601, 512, False)
    move(62, 109)
    time.sleep(1.3)
    key('Delete')
    move(110, 501, False)
    # Choose the road tool and build stops on the existing streets.
    move(695, 12)
    move(740, 61)
    move(89, 540, False)
    move(700, 57)
    move(340, 257, False)
    move(728, 191)
    key('F1')
    move(342, 258)
    move(676, 300)
    move(646, 57)
    key('F1')
    move(386, 444, False)
    # Build and enter a depot, buy a bus and open its orders.
    move(656, 192)
    key('F1')
    move(383, 444)
    key('Delete')
    move(384, 444)
    move(857, 558, False)
    move(68, 144)
    move(820, 552, False)
    move(439, 342)
    move(371, 36)
    move(7, 36)
    move(875, 517, False)
    drag(left+142, top+161, left+142, top+395)
    move(300, 461)
    move(342, 258)
    move(676, 300)
    move(908, 502, False)
    return dict(window=[left, top, w, h])


def drive():
    a, b, w, h = geometry()
    require((w, h) == (960, 600), 'Unexpected bus orders window')
    point(a+22, b+414)
    point(a+146, b+524)
    point(a+300, b+483)
    drag(a+138, b+412, a+410, b+62)
    point(a+914, b+534, False)
    time.sleep(1.4)
    key('alt+Return')
    time.sleep(2.2)
    point(1212, 733, False)
    return dict(fullscreen=geometry())


def switch():
    require(geometry() == FULL, 'Not in fullscreen')
    key('alt+Tab')
    wait_for(lambda: active() == EXE.parent.name + ' - Thunar', 'Did not return to Thunar', 6)
    return dict(thunar=True)


def finances():
    require(geometry() == FULL, 'Cannot reach the bottom status line')
    point(1045, 790)
    point(1189, 716, False)
    return dict(fullscreen=geometry())


def back():
    require(active() == EXE.parent.name + ' - Thunar', 'Selection changed')
    key('alt+Tab')
    time.sleep(1.2)
    return finances()


def pause():
    require(geometry() == FULL, 'Unexpected focus')
    key('F1')
    time.sleep(.5)
    return dict(fullscreen=geometry())


def saved(folder):
    result = {}
    for path in sorted(folder.glob('*.sav')):
        require(path.is_file() and not path.is_symlink() and path.name in (n + '.sav' for n in NAMES)
                and 0 < path.stat().st_size <= 1024**2, 'Unexpected save file')
        result[path.name] = dict(bytes=path.stat().st_size, sha256=digest(path))
    return result


def stored():
    require(closed() and game() is None, 'Profile not committed')
    profile, = (BASE / 'profiles').iterdir()
    store = profile / '.neko-private-v1' / SAVE
    require(store.resolve(strict=True) == store and os.getuid() == store.stat().st_uid,
            'Unsafe private data location')
    return dict(profile=profile.name, files=saved(store))


def live():
    require(geometry() == FULL, 'Unexpected save mode')
    return saved(game() / 'root/home/check' / SAVE)


def save(which):
    name = NAMES[which]
    require(len(live()) == which, 'Would overwrite a saved game')
    key('Delete', 'F3')
    point(623, 573)
    point(326, 572)
    x('type', '--delay', '38', name)
    point(1099, 738, False)
    point(575, 594)
    time.sleep(1.6)
    result = live()
    require(name + '.sav' in result, 'Game did not create its save')
    return result


def leave():
    require(geometry() == FULL, 'Wrong exit mode')
    key('ctrl+q')
    time.sleep(.42)
    point(710, 434)
    wait_for(closed, 'Application session left running')
    return stored()


def load(which=0):
    require(which in (0, 1) and list(live()) == [n + '.sav' for n in NAMES[:which+1]], 'Wrong save set')
    point(602, 329)
    point(1179, 745, False)
    if which:
        # Filter by the new save's name, independent of copied file timestamps.
        point(405, 251)
        x('type', '--delay', '80', NAMES[which])
        time.sleep(.45)
        point(294, 295)
    else:
        point(294, 330)
    point(1159, 655, False)
    point(911, 607)
    time.sleep(1.5)
    return finances()


def resume():
    require(geometry() == FULL, 'Wrong restored session')
    key('Delete', 'F1')
    time.sleep(.6)
    return finances()


def boot():
    # Keep only a digest of a transient guest ID to distinguish real boots.
    return dict(id=digest(Path('/proc/sys/kernel/random/boot_id')))


if __name__ == '__main__':
    isolated()
    step, = sys.argv[1:]
    actions = dict(boot=boot, start=start, drive=drive, switch=switch, back=back, pause=pause,
                   save=lambda: save(0), leave=leave, stored=stored, live=live, load=load,
                   resume=resume, again=lambda: save(1))
    print(json.dumps(actions[step](), separators=(',', ':'), ensure_ascii=True))
