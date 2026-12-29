"""Drive the ordinary Thunar, game, installer and Xfce controls in an offline test VM."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import archive
import integration as ui
from exercise import BOOT, HOME, MENU, NEKO, digest, focus_frame, require, wait_for, x
from integration import accept, cancel, focus, key, output, visible

BASE = HOME / '.local/share/nekoos/qa-games'
INPUT = Path('/mnt/lantern')
PUBLIC = HOME / 'Downloads'
LIBRARY = HOME / 'Games'
PRIVATE = HOME / '.game-evidence'
SECRET = PRIVATE / 'Other.txt'
SPRING = PUBLIC / 'Архив  один/Мир  Весна'
WINTER = PUBLIC / 'Архив  два/Мир  Зима'
MOVED = PUBLIC / 'Перенос  игры'
FIRST = PUBLIC / 'Край  зимы'
OTHER = PUBLIC / 'Путь  весны'
TARGET = LIBRARY / 'Край  зимы QA72'
NEIGHBOUR = LIBRARY / 'Путь  весны QA54'
PLAN = 'Открыть игру'
RUNNING = 'Подготовка приложения'
WIZARD = 'Lantern 1.0 Setup'
SOURCE = json.loads((TOOLS / 'reference.json').read_bytes())
PROGRAMS = SOURCE['fixture']['binaries']
PROFILES = {}
PLAYS = []
COUNTS = {'launch': 0, 'install': 0, 'remove': 0, 'wizard_yes': 0, 'wizard_cancel': 0}


def shot(label):
    x('mousemove', '12', '38')
    time.sleep(.6)
    print('NEKO_PLAY_SHOT', label, flush=True)
    time.sleep(1.6)


def plan(file):
    return json.loads(output(NEKO, 'play', 'plan', 'launch', '', '--', file))


def content(folder):
    result = {}
    for item in folder.rglob('*'):
        require(item.resolve() == item and not item.is_symlink(), 'Unexpected link')
        if item.is_file():
            require(item.stat().st_nlink == 1, 'Unexpected hard link')
            result[str(item.relative_to(folder))] = digest(item)
    return result


def launch_thunar(file, first=False):
    require(file.is_file() and not os.access(file, os.X_OK), 'Expected a non-executable PE')
    names = [p for p in file.parent.iterdir() if not p.name.startswith('.')]
    require(len(names) == 2 and sum(p.is_dir() for p in names) == 1, 'Expected one folder and one EXE')
    require(ui.default(ui.mime(file)).endswith(': ' + ui.OPENER), 'Wrong desktop association')
    if not visible(file.parent.name):
        subprocess.run(['thunar', str(file.parent)], check=True, timeout=16)
    win = focus(file.parent.name)
    output('wmctrl', '-i', '-r', win, '-e', '0,32,55,650,510')
    key('ctrl+1')
    time.sleep(.6)
    if first:
        shot('folder')
    x('mousemove', '--window', win, '379', '110')
    time.sleep(.25)
    x('click', '--repeat', '2', '--delay', '90', '1')
    focus(PLAN)
    return win


def close(folder):
    if visible(folder.name):
        focus(folder.name)
        key('alt+F4')
        wait_for(lambda: not visible(folder.name), 'Thunar did not close', 8)


def extract(arch, folder):
    name = folder.parent / 'Новая  игра.zip'
    name.parent.mkdir(parents=True)
    shutil.copyfile(INPUT / arch / 'game.zip', name)
    original = digest(name)
    ui.folder(name)
    ui.click(name)
    archive.activate('xarchiver.')
    if arch == 'x86':
        shot('archive')
    require(list(name.parent.iterdir()) == [name] and not BASE.exists(), 'Preview created files')
    key('alt+F4')
    wait_for(lambda: not archive.window('xarchiver.'), 'Preview did not close')
    ui.click(name, '3')
    x('key', '--clearmodifiers', '--delay', '100', 'End', 'Up', 'Up', 'Up', 'Return')
    wait_for(lambda: (folder / 'Game.exe').is_file(), 'No extracted game')
    time.sleep(.6)
    require(set(content(folder)) == {'.neko-test-root', 'Data/Карта  01.txt', 'Game.exe'}
            and digest(folder / 'Game.exe') == PROGRAMS[arch]['Game.exe'] and digest(name) == original
            and not BASE.exists(), 'Wrong extraction or unexpected side effects')
    close(name.parent)
    return original


def app_window(caption):
    def locate():
        authority = list(BASE.glob('.session-*/authority'))
        if len(authority) == 1:
            env = dict(os.environ, DISPLAY=':103', XAUTHORITY=str(authority[0]))
            handles = x('search', '--onlyvisible', '--name', '^Lantern', env=env, optional=True)
            for h in (handles or '').splitlines():
                if x('getwindowname', h, env=env, optional=True) == caption:
                    return env, h
        if visible('NekoOS'):
            raise RuntimeError('The launch controller returned an error while waiting for ' + caption)
    env, handle = wait_for(locate, 'No game window ' + caption, 80)
    outer = focus_frame()
    return env, handle, outer


def local(name, arch, installation=False):
    # Check the PE in the private work directory and a matching Wine process
    # inside the guest, while the actual window is waiting for input.
    def mapped():
        for entry in Path('/proc').iterdir():
            if not entry.name.isdigit():
                continue
            try:
                if entry.stat().st_uid != os.getuid():
                    continue
                args = (entry / 'cmdline').read_bytes().split(b'\0')
                if not args or not args[0].lower().endswith(name.lower().encode()):
                    continue
                lines = (entry / 'maps').read_text(errors='replace').splitlines()
                if any(line.lower().endswith('/' + name.lower()) for line in lines):
                    return entry
            except OSError:
                continue
    require(digest(BASE / 'stage/work' / name) == PROGRAMS[arch][name], 'Different executable copy')
    proc = wait_for(mapped, 'Original Windows image not mapped by a local process', 6)
    root = proc / 'root'
    require(os.path.samefile(root / 'work' / name, BASE / 'stage/work' / name)
            and os.readlink(proc / 'ns/net') != os.readlink('/proc/self/ns/net')
            and os.readlink(proc / 'ns/mnt') != os.readlink('/proc/self/ns/mnt')
            and os.listdir(root / 'home') == ['check']
            and os.listdir(root / 'tmp/.X11-unix') == ['X103']
            and not (root / 'home/neko').exists() and not (root / 'mnt/lantern').exists(),
            'Missing namespace separation in the running process')
    require(SECRET.read_bytes() == b'Other application\n' and not (BASE / 'stage/work/Other.txt').exists(),
            'Unexpected input access')
    if installation:
        require(not list((BASE / 'stage/work/Install').iterdir()), 'Installer wrote before consent')


def idle():
    wait_for(lambda: not list(BASE.glob('.session-*')) and not visible(RUNNING), 'Wine session not released', 45)
    require(not (BASE / 'stage').exists() and not (BASE / 'pending.json').exists(), 'Incomplete commit')


def menu(file, via_search):
    entries = [p for p in MENU.glob('neko-game-*.desktop') if 'Name=' + file.parent.name + '\n' in p.read_text()]
    require(len(entries) == 1, 'No unique shortcut')
    entry = entries[0]
    output('desktop-file-validate', entry)
    if via_search:
        key('alt+F3')
        archive.activate('appfinder')
        key('ctrl+a')
        x('type', '--clearmodifiers', '--delay', '100', 'QA72')
        time.sleep(1)
        shot('appfinder')
        key('Return')
    else:
        # A graphical child inherits stdout. A capture pipe would stay open
        # until the very game we need to drive has exited.
        subprocess.run(['gtk-launch', entry.stem], stdout=subprocess.DEVNULL, check=True, timeout=16)
    focus(PLAN)


def play(case, file, start, end, *, label=None, shortcut=False):
    spring = case in ('spring', 'other')
    season, arch = ('Весна', 'x86') if spring else ('Зима', 'x64')
    print('NEKO_PLAY_CASE', case, start, end, flush=True)
    before = content(file.parent)
    preview = plan(file)
    require(preview['sha256'] == PROGRAMS[arch]['Game.exe'] and preview['machine'] == arch,
            'Unexpected Windows program')
    profile = preview['profile']
    which = 'installed' if case in ('menu', 'folder') else case
    require(PROFILES.setdefault(which, profile) == profile, 'Different profile after move/login')
    if shortcut:
        menu(file, case == 'menu')
    else:
        launch_thunar(file)
    t0 = time.monotonic()
    key('ctrl+Return')
    COUNTS['launch'] += 1
    prefix = 'Lantern 1.0 | ' + season + ' | '
    env, win, frame = app_window(prefix + start + (' | OK' if start != '1.0' else ''))

    def state(s):
        wait_for(lambda: x('getwindowname', win, env=env, optional=True) == prefix + s,
                 'Failed to reach ' + s, 9)
        require(x('getactivewindow') == frame, 'Focus left the private game frame')

    press, next_position = {'1.0': ('Right', '1.1'), '1.2': ('Return', '2.0'), '2.3': ('Left', '2.2')}[start]
    x('key', '--clearmodifiers', press)
    state(next_position)
    ms = round(1000 * (time.monotonic() - t0))
    local('Game.exe', arch)
    if start == '1.0':
        key('Right')
        state('1.2')
        if end == '2.3':
            key('Return')
            state('2.0')
    if end == '2.3':
        if start != '2.3':
            key('Right', 'Right')
        key('Right')
        state('2.3')
    key('s')
    state(end + ' | OK')
    fullscreen = None
    if label == 'winter':
        def geometry(handle, display=None):
            raw = x('getwindowgeometry', '--shell', handle, env=display)
            pairs = dict(s.split('=', 1) for s in raw.splitlines() if '=' in s)
            return tuple(int(pairs[k]) for k in ('X', 'Y', 'WIDTH', 'HEIGHT'))
        normal = geometry(win, env)
        screen = tuple(map(int, x('getdisplaygeometry').split()))
        require(screen == tuple(map(int, x('getdisplaygeometry', env=env).split()))
                and normal[2:] != screen, 'Expected a separate matching display')
        key('F11')
        wait_for(lambda: geometry(win, env) == geometry(frame) == (0, 0, *screen)
                 and '_NET_WM_STATE_FULLSCREEN' in output('xprop', '-id', frame, '_NET_WM_STATE'),
                 'Did not fill both the private display and the Xfce desktop', 10)
        fullscreen = dict(desktop=screen, private=geometry(win, env), frame=geometry(frame), normal=normal[2:])
        shot(label)
        key('F11')
        wait_for(lambda: geometry(win, env) == normal and geometry(frame)[2:] == normal[2:]
                 and '_NET_WM_STATE_FULLSCREEN' not in output('xprop', '-id', frame, '_NET_WM_STATE'),
                 'Window did not return to normal size', 10)
    elif label:
        shot(label)
    key('Escape')
    idle()
    require(not visible('NekoOS') and content(file.parent) == before, 'Original changed or game failed')
    save = BASE / 'profiles' / profile / 'Save/slot.txt'
    require(save.read_bytes() == f'Lantern 1.0\n{season}\n{end.replace(".", " ")}\n'.encode(), 'Bad progress')
    require(set(content(save.parent.parent)) == {'Save/slot.txt'}, 'Unexpected profile writes')
    PLAYS.append(dict(case=case, arch=arch, profile=profile, exe=digest(file), save=digest(save),
                      local_process=True, private_mounts=True, private_network=True,
                      fullscreen=fullscreen, control_ms=ms, start=start, end=end))
    close(file.parent)

def preparation():
    require(not BASE.exists() and not PRIVATE.exists() and not TARGET.exists(), 'Test needs a clean desktop')
    PRIVATE.mkdir()
    SECRET.write_bytes(b'Other application\n')
    ui.ARTIFACTS.mkdir()
    kind = ui.mime(INPUT / 'x86/Game.exe')
    ui.remember([kind])
    output('gio', 'mime', kind, ui.OPENER)
    require(ui.default(kind).endswith(': ' + ui.OPENER), 'EXE association not registered for offline test')
    (PRIVATE / 'kind').write_text(kind)
    archives = {arch: extract(arch, folder) for arch, folder in [('x86', SPRING), ('x64', WINTER)]}
    game = SPRING / 'Game.exe'
    launch_thunar(game, first=True)
    shot('plan')
    cancel(PLAN)
    require(not BASE.exists(), 'Cancelling created a profile')
    launch_thunar(game)
    control = SPRING / 'Data/Карта  01.txt'
    original = control.read_bytes()
    control.write_bytes(b'changed')
    key('ctrl+Return')
    focus('NekoOS')
    shot('stale')
    cancel('NekoOS')
    require(not list(BASE.glob('.session-*')) and not (BASE / 'stage').exists()
            and not list((BASE / 'profiles').iterdir()), 'Stale approval executed')
    control.write_bytes(original)
    close(SPRING)
    play('spring', game, '1.0', '1.2', label='spring')
    play('winter', WINTER / 'Game.exe', '1.0', '2.3', label='winter')
    return archives

def install(source, destination, arch, action):
    print('NEKO_PLAY_WIZARD', arch, action, flush=True)
    file = source / 'Setup.exe'
    payload = source / 'Payload'
    if not source.exists():
        payload.mkdir(parents=True)
        (source / '.neko-test-root').write_bytes(b'NekoOS QA 1')
        shutil.copyfile(INPUT / arch / 'Setup.exe', file)
        shutil.copyfile(INPUT / arch / 'Game.exe', payload / 'Game.exe')
    if action != 'missing':
        (payload / 'Часть  1.dat').write_text('Зима' if arch == 'x64' else 'Весна')
    before = content(source)
    launch_thunar(file)
    key('ctrl+i')
    focus('Папка игры')
    key('End')
    x('type', '--clearmodifiers', '--delay', '90', destination.name[len(source.name):])
    key('Return')
    if action == 'install' and arch == 'x64':
        focus('Мастер игры')
        shot('destination')
    accept('Мастер игры')
    COUNTS['install'] += 1
    app_window(WIZARD)
    local('Setup.exe', arch, installation=True)
    require(not destination.exists(), 'Partially installed game visible before completion')
    if action == 'missing':
        shot('missing')
        key('Return')
        cancel('NekoOS')
    elif action == 'cancel':
        key('Escape')
        COUNTS['wizard_cancel'] += 1
    else:
        if arch == 'x64':
            shot('wizard')
        key('Return')
        COUNTS['wizard_yes'] += 1
        focus('Игра установлена', 50)
        if arch == 'x64':
            shot('installed')
            accept('Игра установлена')
            focus(destination.name)
        else:
            cancel('Игра установлена')
    idle()
    require(content(source) == before and not visible('NekoOS'), 'Installer modified a source or failed')
    close(source)
    if action != 'install':
        require(not destination.exists() and not list(MENU.glob('neko-game-*.desktop')), 'Early publication')
        return
    require(digest(destination / 'Game.exe') == PROGRAMS[arch]['Game.exe']
            and (destination / 'Data/Build.txt').read_bytes() == b'Lantern 1.0 | worker'
            and (destination / 'Data/Карта  01.txt').read_bytes() == (payload / 'Часть  1.dat').read_bytes(),
            'Missing worker output or changed executable')
    require(source in (FIRST, OTHER) and source.parent == PUBLIC and source.resolve() == source
            and set(before) == {'Payload/Часть  1.dat', 'Payload/Game.exe', 'Setup.exe', '.neko-test-root'},
            'Unexpected input while cleaning disposable installer')
    shutil.rmtree(source)
    require(not source.exists(), 'Installer source remains')


def setup():
    archives = preparation()
    for action in ('missing', 'cancel', 'install'):
        install(FIRST, TARGET, 'x64', action)
    install(OTHER, NEIGHBOUR, 'x86', 'install')
    PROFILES['other'] = plan(NEIGHBOUR / 'Game.exe')['profile']
    play('installed', TARGET / 'Game.exe', '1.0', '1.2', label='progress')
    require(len(set(PROFILES.values())) == 4 and len(list(MENU.glob('neko-game-*.desktop'))) == 2,
            'Profiles or menu entries were mixed')
    (PRIVATE / 'state').write_text(json.dumps(dict(profiles=PROFILES, boot=BOOT.read_text().strip(),
                                                  neighbour=content(NEIGHBOUR), archives=archives)))
    return dict(archives=archives, checks=dict(cancelled_before_run=True, stale_rejected=True, two_archives=True,
                missing_part=True, cancelled_wizard=True, child=True, removed_sources=True, fullscreen=True))


def reopen():
    require(not Path('/dev/vdb').exists() and not INPUT.exists() and not FIRST.exists() and not OTHER.exists(),
            'Installation sources still attached')
    state = json.loads((PRIVATE / 'state').read_text())
    require(state['boot'] != BOOT.read_text().strip(), 'Expected a new boot')
    PROFILES.update(state['profiles'])
    for arch, folder in [('x86', SPRING), ('x64', WINTER)]:
        require(digest(folder.parent / 'Новая  игра.zip') == state['archives'][arch], 'Source ZIP changed')
    SPRING.rename(MOVED)
    play('spring', MOVED / 'Game.exe', '1.2', '2.3', label='moved')
    play('winter', WINTER / 'Game.exe', '2.3', '2.3')
    game = TARGET / 'Game.exe'
    play('menu', game, '1.2', '2.3', label='continue', shortcut=True)
    play('folder', game, '2.3', '2.3')
    saves = BASE / 'profiles'
    before = content(saves)
    earlier = list(MENU.glob('neko-game-*.desktop'))
    require(len(earlier) == 2, 'Missing installation')
    launch_thunar(game)
    key('ctrl+d')
    cancel('Удаление игры')
    require(game.exists() and all(p.exists() for p in earlier), 'Removal not cancelled')
    launch_thunar(game)
    key('ctrl+d')
    focus('Удаление игры')
    shot('remove')
    accept('Удаление игры')
    COUNTS['remove'] += 1
    cancel('Игра удалена')
    require(not TARGET.exists() and content(NEIGHBOUR) == state['neighbour'] and content(saves) == before,
            'Removal changed another game or progress')
    require(len(list(MENU.glob('neko-game-*.desktop'))) == 1
            and len(list((BASE / 'library').glob('*.json'))) == 1, 'Orphan game entry')
    play('other', NEIGHBOUR / 'Game.exe', '1.0', '1.2', shortcut=True)
    kind = (PRIVATE / 'kind').read_text()
    old = ui.ARTIFACTS / 'before'
    if old.exists():
        ui.ASSOCIATION.write_bytes(old.read_bytes())
    else:
        ui.ASSOCIATION.unlink()
    require(json.loads((ui.ARTIFACTS / 'defaults').read_text()) == {kind: ui.default(kind)}, 'Handler not restored')
    return dict(checks=dict(no_media=True, offline=True, moved=True, menu_then_folder=True,
                            removal=True, saved_after_removal=True, neighbour=True, restored_handler=True))


if __name__ == '__main__':
    stage, = sys.argv[1:]
    require(os.getuid() == 1000 and Path.home() == HOME and os.listdir('/sys/class/net') == ['lo'],
            'Expected the isolated desktop user')
    event = {'install': setup, 'reopen': reopen}[stage]()
    require(SECRET.read_bytes() == b'Other application\n' and os.listdir('/sys/class/net') == ['lo'],
            'Unexpected access or network')
    event.update(stage=stage, uid=os.getuid(), boot=BOOT.read_text().strip(), display=':103',
                 runtime=output('pacman', '-Q', 'wine'), manual_runtime_settings=0,
                 confirmations=COUNTS, profiles=PROFILES, plays=PLAYS)
    print('NEKO_PLAY_EVENT_' + stage, json.dumps(event, separators=(',', ':')), flush=True)
