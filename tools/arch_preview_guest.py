"""Observe the installed component from the ordinary desktop of an offline test VM."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

CHECK = Path(__file__).resolve().parent
sys.path.insert(0, str(CHECK))
import archive
import integration as ui
from exercise import HOME, MENU, digest, package_view, require, wait_for, x
from integration import accept, cancel, focus, key, output, visible

WORKER = '/usr/local/lib/nekoos/windows/neko'
MARKER = Path('/usr/local/share/nekoos/windows/local-enabled')
BASE = HOME / '.local/share/nekoos/windows'
SECRET = HOME / 'Личный документ.txt'
DOWNLOAD = HOME / 'Downloads/Отдельный архив'
PORTABLE = DOWNLOAD / 'Мир  Весна/Game.exe'
SETUP = HOME / 'Downloads/Зимняя папка/Setup.exe'
INSTALLED = HOME / 'Windows Apps/Lantern 984/Game.exe'
PLAN = 'Открыть программу'
SAVED = CHECK / 'saved.json'
EVENTS = []
ORIGINAL = json.loads((CHECK / 'reference.json').read_bytes())['fixture']['binaries']


def shot(name):
    x('mousemove', '12', '38')
    time.sleep(.4)
    print('NEKO_PREVIEW_SHOT', name, flush=True)
    time.sleep(1.7)


def plan(file, arch):
    result = json.loads(output(WORKER, 'local', 'plan', 'launch', '', '--', file))
    require(result['origin'] == 'local' and result['unverified'] is True and result['machine'] == arch
            and result['sha256'] == digest(file) == ORIGINAL[arch][file.name] and result['enough']
            and result['format'] == 'pe-gui' and result['runtime'] == 'wine-11.18-1'
            and result['permissions'] == ['input-copy', 'private-data', 'private-window']
            and set(result['denied']) == {'host-home', 'host-displays', 'host-devices',
                                          'host-clipboard', 'network', 'host-admin'}, 'Changed permissions')
    return result


def launch(file):
    items = [p for p in file.parent.iterdir() if not p.name.startswith('.')]
    require(not os.access(file, os.X_OK) and len(items) == 2 and sum(p.is_dir() for p in items) == 1
            and ui.default(ui.mime(file)).endswith(': org.nekoos.Windows.desktop'), 'No explicit EXE association')
    if not visible(file.parent.name):
        subprocess.run(['thunar', str(file.parent)], check=True, timeout=16)
    window = focus(file.parent.name)
    output('wmctrl', '-i', '-r', window, '-e', '0,32,55,650,510')
    key('ctrl+1')
    time.sleep(.65)
    x('mousemove', '--window', window, '379', '110')
    time.sleep(.24)
    x('click', '--repeat', '2', '--delay', '90', '1')
    focus(PLAN)


def close(folder):
    if visible(folder.name):
        focus(folder.name)
        key('alt+F4')
        wait_for(lambda: not visible(folder.name), 'Thunar remained open', 10)


def entry():
    shortcuts = [p for p in MENU.glob('neko-local-*.desktop') if 'Name=Lantern 984\n' in p.read_text()]
    require(len(shortcuts) == 1, 'Expected one published application')
    item = shortcuts[0]
    output('desktop-file-validate', item)
    require('Exec=/usr/local/bin/neko-windows-open --local ' in item.read_text()
            and str(INSTALLED) not in item.read_text(), 'Shortcut skipped approval')
    return digest(item)


def menu(*, capture=True):
    entry()
    key('alt+F3')
    finder = wait_for(lambda: x('search', '--onlyvisible', '--class', 'appfinder', optional=True),
                      'Missing application finder', 14)
    x('windowactivate', '--sync', finder.splitlines()[-1])
    key('ctrl+a')
    x('type', '--clearmodifiers', '--delay', '85', '984')
    time.sleep(1)
    if capture:
        shot('menu')
    key('Return')
    focus(PLAN)


def idle():
    wait_for(lambda: not list(BASE.glob('.session-*')) and not visible('Подготовка приложения')
             and not (BASE / 'stage').exists(), 'Private session still active', 70)
    require(not (BASE / 'pending.json').exists() and not visible('NekoOS')
            and SECRET.read_bytes() == b'Outside\n', 'Pending changes, modified neighbour or session error')


def window(caption, file):
    # Only the fresh authority belonging to this disposable player's own
    # session is used, never a login cookie or an existing host display.
    def locate():
        auth = list(BASE.glob('.session-*/authority'))
        sockets = [s for s in Path('/tmp/.X11-unix').glob('X2[0-9][0-9]') if s.is_socket()]
        if len(auth) == len(sockets) == 1:
            env = dict(os.environ, DISPLAY=':' + sockets[0].name[1:], XAUTHORITY=str(auth[0]))
            handles = x('search', '--onlyvisible', '--name', '^Lantern', env=env, optional=True)
            for handle in (handles or '').splitlines():
                if x('getwindowname', handle, env=env, optional=True) == caption:
                    return env, handle, sockets[0].name
        if visible('NekoOS'):
            raise RuntimeError('Controller error before ' + caption)

    env, handle, socket = wait_for(locate, 'Missing ' + caption, 140)
    frame = wait_for(lambda: x('search', '--onlyvisible', '--class', '^NekoWindow$', optional=True),
                     'Missing private frame', 10)
    require(len(frame.split()) == 1, 'Not one private frame')
    x('windowactivate', '--sync', frame)
    time.sleep(.4)
    require(x('getactivewindow') == frame, 'Wrong keyboard focus')
    with MARKER.open('rb') as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            raise RuntimeError('Active program did not hold the removal guard')
    work = BASE / 'stage/work' / file.name
    require(digest(work) == digest(file) and not os.path.samefile(file, work), 'Different or shared input')

    def process():
        for path in Path('/proc').glob('[0-9]*'):
            try:
                if path.stat().st_uid == os.getuid() and any(
                        row.lower().endswith('/' + file.name.lower()) for row in (path / 'maps').read_text().splitlines()):
                    return path
            except (OSError, UnicodeError):
                continue

    proc = wait_for(process, 'Missing mapped Windows executable', 10)
    root = proc / 'root'
    revision = output('/usr/bin/pacman', '-Q', 'neko-windows').strip()
    require(revision in ('neko-windows 0.1.0-1', 'neko-windows 0.1.0-2'), 'Unexpected Windows component')
    package_view(root, previous=revision == 'neko-windows 0.1.0-1')
    require(os.path.samefile(root / 'work' / file.name, work)
            and os.readlink(proc / 'ns/net') != os.readlink('/proc/self/ns/net')
            and os.readlink(proc / 'ns/mnt') != os.readlink('/proc/self/ns/mnt')
            and os.listdir(root / 'home') == ['check'] and not (root / 'home/neko').exists()
            and not (root / 'mnt/center').exists() and os.listdir(root / 'tmp/.X11-unix') == [socket]
            and 'NoNewPrivs:\t1' in (proc / 'status').read_text(), 'Unexpected session boundary')
    return env, handle, frame


def inventory(folder):
    return {str(p.relative_to(folder)): digest(p) for p in sorted(folder.rglob('*')) if p.is_file()}


def play(case, file, start, end, *, during=None):
    arch, season = ('x86', 'Весна') if file == PORTABLE else ('x64', 'Зима')
    review = plan(file, arch)
    before = inventory(file.parent)
    if case in ('menu', 'again'):
        menu(capture=case == 'menu')
    else:
        launch(file)
    prefix = 'Lantern 1.0 | ' + season + ' | '
    key('ctrl+Return')
    env, handle, frame = window(prefix + start + (' | OK' if start != '1.0' else ''), file)
    if during:
        subprocess.run(['/usr/bin/bash', str(during)], check=True, timeout=160)
        # Verify the original game survived, and can still save a change.
        require(x('getwindowname', handle, env=env) == prefix + start + ' | OK', 'Lost running game')
        x('windowactivate', '--sync', frame)
        time.sleep(.5)

    def state(s):
        wait_for(lambda: x('getwindowname', handle, env=env, optional=True) == prefix + s,
                 'Failed to reach ' + s, 9)
        require(x('getactivewindow') == frame, 'Input left the application')

    for press, value in {
        ('1.0', '1.2'): [('Right', '1.1'), ('Right', '1.2')],
        ('1.2', '2.3'): [('Return', '2.0'), ('Right', '2.1'), ('Right', '2.2'), ('Right', '2.3')],
        ('2.3', '2.2'): [('Left', '2.2')],
        ('2.2', '2.1'): [('Left', '2.1')],
    }[start, end]:
        key(press)
        state(value)
    key('s')
    state(end + ' | OK')
    if case in ('portable', 'menu', 'again'):
        shot('play-' + case)
    key('Escape')
    idle()
    require(not Path('/tmp/.X11-unix/X' + env['DISPLAY'][1:]).exists() and inventory(file.parent) == before,
            'Leftover display or changed original')
    store = BASE / 'profiles' / review['profile']
    save = store / 'Save/slot.txt'
    require(save.read_bytes() == f'Lantern 1.0\n{season}\n{end.replace(".", " ")}\n'.encode()
            and inventory(store) == {'Save/slot.txt': digest(save)}
            and plan(file, arch)['profile'] == review['profile'], 'Lost progress')
    EVENTS.append(dict(case=case, arch=arch, profile=review['profile'], binary=review['sha256'],
                       before=start, after=end, save=digest(save), private_session=True, active_lock=True))
    close(file.parent)


def extract():
    DOWNLOAD.mkdir(parents=True)
    file = DOWNLOAD / 'Архив.zip'
    shutil.copyfile('/mnt/center/lantern/x86/game.zip', file)
    original = digest(file)
    ui.folder(file)
    ui.click(file)
    archive.activate('xarchiver.')
    require(not BASE.exists() and not PORTABLE.exists(), 'Preview created files')
    key('alt+F4')
    wait_for(lambda: not archive.window('xarchiver.'), 'Preview did not close')
    ui.click(file, '3')
    x('key', '--clearmodifiers', '--delay', '100', 'End', 'Up', 'Up', 'Up', 'Return')
    wait_for(lambda: PORTABLE.is_file(), 'No extracted program')
    time.sleep(.65)
    require(digest(PORTABLE) == ORIGINAL['x86']['Game.exe'] and digest(file) == original,
            'Changed program during extraction')
    close(DOWNLOAD)
    launch(PORTABLE)
    shot('review')
    cancel(PLAN)
    require(not BASE.exists(), 'Cancelled preview created a profile')
    launch(PORTABLE)
    data = PORTABLE.parent / 'Data/Карта  01.txt'
    original = data.read_bytes()
    data.write_bytes(b'changed')
    key('ctrl+Return')
    cancel('NekoOS')
    require(not list(BASE.glob('.session-*')) and not (BASE / 'stage').exists()
            and not list((BASE / 'profiles').glob('*')), 'Changed files were executed')
    data.write_bytes(original)
    close(PORTABLE.parent)


def install():
    folder = SETUP.parent
    payload = folder / 'Payload'
    payload.mkdir(parents=True)
    (folder / '.neko-test-root').write_bytes(b'NekoOS QA 1')
    shutil.copyfile('/mnt/center/lantern/x64/Setup.exe', SETUP)
    shutil.copyfile('/mnt/center/lantern/x64/Game.exe', payload / 'Game.exe')
    (payload / 'Часть  1.dat').write_text('Зима')
    before = plan(SETUP, 'x64')
    launch(SETUP)
    key('ctrl+i')
    focus('Папка программы')
    key('ctrl+a')
    x('type', '--clearmodifiers', '--delay', '80', INSTALLED.parent.name)
    key('Return')
    accept('Мастер программы')
    window('Lantern 1.0 Setup', SETUP)
    require(not INSTALLED.parent.exists(), 'Publishing before the wizard completed')
    shot('wizard')
    key('Return')
    focus('Программа установлена', 110)
    cancel('Программа установлена')
    idle()
    require(digest(INSTALLED) == ORIGINAL['x64']['Game.exe']
            and before['tree'] == plan(SETUP, 'x64')['tree'], 'Wrong installed program or changed setup')
    entry()
    close(folder)


def snapshot():
    return dict(shortcut=entry(), profiles=inventory(BASE / 'profiles'), folders=inventory(INSTALLED.parent),
                portable=inventory(PORTABLE.parent), secret=digest(SECRET))


def main(stage):
    require(os.getuid() == 1000 and HOME == Path.home() and list(Path('/sys/class/net').iterdir()) == [
            Path('/sys/class/net/lo')], 'Only the disposable offline test account is supported')
    if stage == 'play':
        require(not SECRET.exists() and not BASE.exists() and not INSTALLED.parent.exists(), 'Expected clean inputs')
        SECRET.write_bytes(b'Outside\n')
        extract()
        play('portable', PORTABLE, '1.0', '1.2')
        install()
        play('installed', INSTALLED, '1.0', '1.2')
    else:
        require(not Path('/dev/vdb').exists() and snapshot() == json.loads(SAVED.read_bytes()),
                'Changed game, shortcut, document or save')
        if stage == 'resume':
            play('folder', INSTALLED, '1.2', '2.3')
            play('menu', INSTALLED, '2.3', '2.2')
            play('portable-resumed', PORTABLE, '1.2', '2.3')
        elif stage == 'again':
            play('again', INSTALLED, '2.2', '2.1', during=CHECK / 'busy.sh')
            play('archive-again', PORTABLE, '2.3', '2.2')
        elif stage in ('after-removal', 'final'):
            require(not Path(WORKER).exists() and not MARKER.exists(), 'Worker still present')
        else:
            raise RuntimeError('Unknown preview stage')
    data = snapshot()
    require(len(data['profiles']) == 2, 'Expected one save per game')
    SAVED.write_text(json.dumps(data))
    print('NEKO_PREVIEW_PLAY_' + stage, json.dumps(dict(events=EVENTS, shortcut=data['shortcut'],
          saves=sorted(data['profiles'].values()), document=data['secret']), sort_keys=True), flush=True)


if __name__ == '__main__':
    main(*sys.argv[1:])
