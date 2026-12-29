"""Ordinary Xfce input inside the disposable offline test VM only."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time

PACKAGED = Path(__file__).parent == Path('/home/neko/.preview-local')
TOOLS = Path(__file__).parent if PACKAGED else Path('/usr/local/share/nekoos/windows-qa')
sys.path.insert(0, str(TOOLS))
import boundary
import integration as ui
from exercise import BOOT, HOME, MENU, NEKO, digest, focus_frame, package_view, require, wait_for, x
from integration import accept, cancel, focus, key, output, visible

MEDIA = Path('/mnt/center/local') if PACKAGED else Path('/mnt/local')
STATE = HOME / '.local-evidence'
SECRET = STATE / 'neighbour.txt'
BASE = HOME / '.local/share/nekoos' / ('windows' if PACKAGED else 'qa-local')
LIBRARY = HOME / 'Windows Apps'
DOWNLOADS = HOME / 'Downloads'
PORTABLE = {'x86': DOWNLOADS / 'Карманный блокнот', 'x64': DOWNLOADS / 'Полевой блокнот'}
SETUP = DOWNLOADS / 'Готовый комплект'
MSI = DOWNLOADS / 'Отдельный пакет'
TARGET = LIBRARY / 'Leaf QA831'
OTHER = LIBRARY / 'Other QA832'
PLAN = 'Открыть программу'
RUNNING = 'Подготовка приложения'
WIZARD = 'Мастер программы'
SOURCE = json.loads((TOOLS / 'fixture.json').read_bytes())
PROGRAMS = SOURCE['fixture']['binaries']
PROFILES = {}
RESULTS = []
CHECKS = {}
NEGATIVE = []
boundary.HELPER = HOME / '.local-window-check'
if PACKAGED:
    NEKO = '/usr/local/lib/nekoos/windows/neko'
    ui.OPENER = 'org.nekoos.Windows.desktop'
    boundary.HELPER = TOOLS / 'clipboard'
SCREENS = []


def displays():
    pattern = 'X2[0-9][0-9]' if PACKAGED else 'X104'
    return [s for s in Path('/tmp/.X11-unix').glob(pattern)
            if not s.is_symlink() and s.is_socket() and s.stat().st_uid == os.getuid()]


@contextlib.contextmanager
def occupied():
    # Reserve only the disposable guest's otherwise empty display range.
    # This never connects to or replaces an existing X11 socket.
    with contextlib.ExitStack() as stack:
        for number in (range(200, 300) if PACKAGED else (104,)):
            path = Path('/tmp/.X11-unix') / ('X' + str(number))
            require(not os.path.lexists(path), 'Unexpected running test display')
            guard = stack.enter_context(socket.socket(socket.AF_UNIX))
            guard.bind(str(path))
            stack.callback(path.unlink)
        yield


def passed(*names):
    for name in names:
        require(name not in CHECKS, 'Repeated check ' + name)
        CHECKS[name] = True
        print('NEKO_LOCAL_CHECK', name, flush=True)


def shot(label):
    x('mousemove', '12', '38')
    time.sleep(.45)
    print('NEKO_LOCAL_SHOT', label, flush=True)
    time.sleep(1.6)


def review(file):
    doc = json.loads(output(NEKO, 'local', 'plan', 'launch', '', '--', file))
    require(doc['unverified'] is True and doc['origin'] == 'local' and doc['file'] == str(file)
            and doc['sha256'] == digest(file) and doc['enough'] and doc['runtime'] == 'wine-11.18-1'
            and doc['permissions'] == ['input-copy', 'private-data', 'private-window']
            and set(doc['denied']) == {'host-home', 'host-displays', 'host-devices',
                                      'host-clipboard', 'network', 'host-admin'}, 'Incomplete review')
    contents = [file] if file.parent == DOWNLOADS else list(file.parent.rglob('*'))
    require(doc['scope'] == ('selection' if file.parent == DOWNLOADS else 'folder')
            and len(contents) == doc['entries'] == len(doc['files'])
            and {r['path']: r.get('sha256') for r in doc['files']} ==
                {str(p.relative_to(file.parent)): digest(p) if p.is_file() else None for p in contents},
            'The inventory does not match the reviewed input')
    return doc


def close(folder):
    if visible(folder.name):
        focus(folder.name)
        key('alt+F4')
        wait_for(lambda: not visible(folder.name), 'Thunar did not close', 8)


def thunar(file, *, first=False, expected=PLAN):
    require(file.is_file() and not os.access(file, os.X_OK), 'Expected a non-executable local file')
    require(ui.default(ui.mime(file)).endswith(': ' + ui.OPENER), 'Wrong desktop association')
    items = sorted((p for p in file.parent.iterdir() if not p.name.startswith('.')),
                   key=lambda p: (not p.is_dir(), p.name.casefold()))
    require(file in items and len(items) <= 2, 'Unexpected test folder contents')
    if not visible(file.parent.name):
        subprocess.run(['thunar', str(file.parent)], check=True, timeout=16)
    win = focus(file.parent.name)
    output('wmctrl', '-i', '-r', win, '-e', '0,32,55,650,510')
    key('ctrl+1')
    time.sleep(.65)
    if first:
        shot('thunar')
    x('mousemove', '--window', win, str(245 + items.index(file) * 134), '110')
    time.sleep(.2)
    x('click', '--repeat', '2', '--delay', '90', '1')
    return focus(expected)


def idle():
    wait_for(lambda: not list(BASE.glob('.session-*')) and not visible(RUNNING), 'Wine session not released', 55)
    require(not (BASE / 'stage').exists() and not (BASE / 'pending.json').exists()
            and not displays() and SECRET.read_bytes() == b'Outside\n',
            'Pending transaction, leaked display or changed neighbour')


def refused(reason, preview=None):
    focus('NekoOS', 55)
    if preview:
        shot(preview)
    cancel('NekoOS')
    idle()
    NEGATIVE.append(reason)
    print('NEKO_LOCAL_REFUSED', reason, flush=True)


def nested(caption):
    def locate():
        authority = list(BASE.glob('.session-*/authority'))
        sockets = displays()
        if len(authority) == len(sockets) == 1:
            env = dict(os.environ, DISPLAY=':' + sockets[0].name[1:], XAUTHORITY=str(authority[0]))
            handles = x('search', '--onlyvisible', '--name', '^Leaf', env=env, optional=True)
            for h in (handles or '').splitlines():
                if x('getwindowname', h, env=env, optional=True) == caption:
                    return env, h
        if visible('NekoOS'):
            raise RuntimeError('Controller error before ' + caption)
    env, handle = wait_for(locate, 'Missing ' + caption, 120)
    SCREENS.append(env['DISPLAY'])
    frame = focus_frame(packaged=PACKAGED)
    require(not x('search', '--onlyvisible', '--name', '^NekoOS QA Outside$', env=env, optional=True),
            'Shared desktop was visible inside the private display')
    return env, handle, frame


def process_list(name):
    result = []
    ending = '/' + name.lower()
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit():
            continue
        try:
            args = (entry / 'cmdline').read_bytes().split(b'\0')
            if not args or not args[0].lower().endswith(name.lower().encode()):
                continue
            if any(line.lower().endswith(ending) for line in (entry / 'maps').read_text(errors='replace').splitlines()):
                result.append(entry)
        except OSError:
            continue
    return result


def separation(proc):
    root = proc / 'root'
    if PACKAGED:
        package_view(root)
    namespaces = ('net', 'mnt', 'pid', 'ipc', 'user')
    require(all(os.readlink(proc / 'ns' / k) != os.readlink('/proc/self/ns/' + k) for k in namespaces),
            'Shared root, processes or network')
    caps = next(row for row in (proc / 'status').read_text().splitlines() if row.startswith('CapEff:'))
    sockets = displays()
    require(int(caps.split()[1], 16) == 0 and os.listdir(root / 'home') == ['check']
            and len(sockets) == 1 and os.listdir(root / 'tmp/.X11-unix') == [sockets[0].name]
            and not (root / 'home/neko').exists() and not (root / 'mnt/center').exists()
            and not (root / 'mnt/local').exists() and not (root / 'run/user').exists()
            and not any((root / 'dev' / d).exists() for d in ('vda', 'vdb', 'vdc', 'input', 'dri', 'snd', 'kvm'))
            and {s.split(':')[0].strip() for s in (proc / 'net/dev').read_text().splitlines()[2:]} <= {'lo'},
            'Unexpected privileges, devices, home, sockets or network')
    return {k: os.readlink(proc / 'ns' / k) for k in namespaces}


def running(file, arch, *, wizard=False):
    work = BASE / 'stage/work' / file.name
    require(digest(work) == digest(file) == PROGRAMS[arch]['Wizard.exe' if wizard else 'Leaf.exe']
            and not os.path.samefile(work, file), 'A different program or the original directory was used')

    def both():
        procs = process_list(file.name)
        if len(procs) == (1 if wizard else 2):
            return procs
    procs = wait_for(both, 'Unconfirmed parent and child images', 10)
    groups = []
    for proc in procs:
        require(os.path.samefile(proc / 'root/work' / file.name, work), 'Wrong active program')
        groups.append(separation(proc))
    require(all(g == groups[0] for g in groups), 'Process left the shared private session')
    if wizard:
        require(not list((work.parent / 'Install').iterdir()), 'Installer wrote before the wizard completed')
        return groups[0]
    else:
        require(sum(b'--page' in (p / 'cmdline').read_bytes() for p in procs) == 1,
                'Editor child missing')
    return len(procs)


def menu(file):
    entries = [p for p in MENU.glob('neko-local-*.desktop') if 'Name=' + file.parent.name + '\n' in p.read_text()]
    require(len(entries) == 1, 'Expected one application shortcut')
    entry = entries[0]
    output('desktop-file-validate', entry)
    require('--local ' in entry.read_text() and str(file) not in entry.read_text(), 'Shortcut bypasses viewer')
    key('alt+F3')
    finder = wait_for(lambda: x('search', '--onlyvisible', '--class', 'appfinder', optional=True),
                      'Missing application finder', 14)
    x('windowactivate', '--sync', finder.splitlines()[-1])
    key('ctrl+a')
    x('type', '--clearmodifiers', '--delay', '90', 'QA831')
    time.sleep(1)
    shot('menu')
    key('Return')
    focus(PLAN)


def edit(case, file, arch, book, before, after, *, label=None):
    preview = review(file)
    require(preview['machine'] == arch and preview['format'] == 'pe-gui'
            and preview['sha256'] == PROGRAMS[arch]['Leaf.exe'], 'Unexpected original EXE')
    identity = preview['profile']
    which = {'menu': 'installed', 'folder': 'installed', 'renamed': 'x86'}.get(case, case)
    require(PROFILES.setdefault(which, identity) == identity, 'Different data after rename, menu or login')
    store = BASE / 'profiles' / identity / 'note.txt'
    require((store.read_text() if store.exists() else '') == before
            and len(preview['saved_files']) == int(bool(before)), 'Wrong saved note before launch')
    if case == 'menu':
        menu(file)
    else:
        thunar(file)
    key('ctrl+Return')
    title = f'Leaf {arch} | {book} | {before or "empty"}'
    env, handle, frame = nested(title)
    count = running(file, arch)
    if case == 'x86':
        require(visible('NekoOS QA Outside'), 'Missing clipboard witness')
        key('ctrl+v')
    else:
        key('ctrl+a')
    x('type', '--clearmodifiers', '--delay', '100', after)
    time.sleep(.5)
    if label:
        shot(label)
    require(x('getactivewindow') == frame and x('getwindowname', handle, env=env) == title, 'Editor lost focus')
    if case == 'x86':
        key('ctrl+a', 'ctrl+c')
    key('ctrl+s')
    idle()
    require(not visible('NekoOS') and store.read_text() == after and not (file.parent / 'note.txt').exists(),
            'Missing or misplaced document')
    latest = review(file)
    require(latest['profile'] == identity and latest['saved_files'] ==
            [{'path': 'note.txt', 'size': len(after), 'sha256': digest(store)}], 'Document inventory changed')
    RESULTS.append(dict(case=case, arch=arch, book=book, before=before, after=after,
                        profile=identity, exe=digest(file), note=digest(store), processes=count))
    close(file.parent)

def preparation():
    require(not BASE.exists() and not STATE.exists() and not TARGET.exists() and not OTHER.exists(),
            'Need a disposable clean profile')
    STATE.mkdir()
    ui.ARTIFACTS.mkdir()
    SECRET.write_bytes(b'Outside\n')
    kinds = [ui.mime(MEDIA / 'x86/Leaf.exe'), ui.mime(MEDIA / 'x86/Notebook.msi')]
    ui.remember(kinds)
    if not PACKAGED:
        for kind in kinds:
            output('gio', 'mime', kind, ui.OPENER)
    ui.check_associations(kinds)
    (STATE / 'kinds').write_text(json.dumps(kinds))
    DOWNLOADS.mkdir(exist_ok=True)
    file = DOWNLOADS / 'Single.exe'
    sibling = DOWNLOADS / 'Unrelated.txt'
    require(not file.exists() and not sibling.exists(), 'Occupied Downloads')
    shutil.copyfile(MEDIA / 'x86/Leaf.exe', file)
    sibling.write_bytes(b'Not selected')
    require([item['path'] for item in review(file)['files']] == [file.name], 'Exposed neighbouring downloads')
    passed('single')
    for arch, book in (('x86', 'Pocket'), ('x64', 'Field')):
        folder = PORTABLE[arch]
        folder.mkdir()
        shutil.copyfile(MEDIA / arch / 'Leaf.exe', folder / 'Leaf.exe')
        (folder / 'book.txt').write_text(book)
    file = PORTABLE['x86'] / 'Leaf.exe'
    token = review(file)['confirmation']
    thunar(file, first=True)
    shot('review')
    # Starting at the default Cancel button, traverse the controls. Space
    # toggles the inventory expander, Escape cancels the unchanged request.
    key('Tab', 'Tab', 'Tab', 'space')
    shot('files')
    cancel(PLAN)
    require(not BASE.exists() and not visible(RUNNING) and not process_list(file.name)
            and not (file.parent / 'note.txt').exists(), 'Program ran while reviewing')
    passed('cancel')
    thunar(file)
    shutil.copyfile(MEDIA / 'x64/Leaf.exe', file)
    require(review(file)['confirmation'] != token, 'Replaced program retained approval')
    key('ctrl+Return')
    refused('changed_bytes', 'stale')
    shutil.copyfile(MEDIA / 'x86/Leaf.exe', file)
    passed('changed_bytes')
    thunar(file)
    hidden = file.parent / '.added'
    hidden.write_bytes(b'After review')
    require(review(file)['confirmation'] != token, 'Changed folder retained approval')
    key('ctrl+Return')
    refused('changed_set')
    hidden.unlink()
    passed('changed_set')
    close(file.parent)
    MSI.mkdir()
    pack = MSI / 'Notebook.msi'
    blob = (MEDIA / 'x86' / pack.name).read_bytes()
    pack.write_bytes(blob[:len(blob) // 2])
    thunar(pack, expected='NekoOS')
    refused('damaged_msi', 'damaged')
    pack.write_bytes(blob)
    require(review(pack)['format'] == 'msi', 'Original package rejected')
    passed('damaged_msi')
    close(MSI)
    manifest = file.parent / '.app.manifest'
    manifest.write_bytes(b'<requestedExecutionLevel level="requireAdministrator"/>')
    thunar(file, expected='NekoOS')
    refused('manifest')
    manifest.unlink()
    passed('manifest')
    thunar(file)
    # Reserve the nested display address after the user has seen the plan.
    # No system helper, policy or user file is changed to simulate failure.
    with occupied():
        key('ctrl+Return')
        focus('NekoOS', 55)
        shot('blocked')
        cancel('NekoOS')
        require(not process_list(file.name) and not list((BASE / 'profiles').iterdir()),
                'Missing isolation fell back to the desktop')
    idle()
    NEGATIVE.append('missing_isolation')
    passed('missing_isolation')
    close(file.parent)
    require(sibling.read_bytes() == b'Not selected', 'An unrelated file changed')
    with boundary.entry(False):
        edit('x86', file, 'x86', 'Pocket', '', 'March', label='x86')
    passed('private_clipboard', 'private_window')
    edit('x64', PORTABLE['x64'] / 'Leaf.exe', 'x64', 'Field', '', 'June', label='x64')
    require(PROFILES['x86'] != PROFILES['x64'], 'Same filename merged profiles')
    passed('same_name', 'different_arch')


def observe_msi(start, package, wizard=None):
    """Observe the child while Xfce handles the keypress, even for a short MSI."""
    digest_before = digest(package)
    watching, stop = threading.Event(), threading.Event()
    counts = dict(arguments=0, image=0, package=0)

    def observe():
        watching.set()
        while not stop.is_set():
            for proc in Path('/proc').iterdir():
                if not proc.name.isdigit():
                    continue
                try:
                    command = (proc / 'cmdline').read_bytes().lower()
                    if b'notebook.msi' not in command:
                        continue
                    counts['arguments'] += 1
                    if not any(row.lower().endswith('/msiexec.exe')
                               for row in (proc / 'maps').read_text(errors='replace').splitlines()):
                        continue
                    counts['image'] += 1
                    active = proc / 'root/work/Notebook.msi'
                    if not os.path.samefile(active, BASE / 'stage/work/Notebook.msi'):
                        continue
                    counts['package'] += 1
                    require(digest(active) == digest_before and not os.path.samefile(active, package),
                            'Wrong MSI or access to original installer')
                    group = separation(proc)
                    require(wizard is None or group == wizard, 'MSI left the wizard session')
                    print('NEKO_LOCAL_MSI private', 'wizard' if wizard else 'direct', flush=True)
                    return True
                except (FileNotFoundError, ProcessLookupError, PermissionError):
                    continue
            stop.wait(.01)
        return False

    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(observe)
        try:
            require(watching.wait(5), 'MSI observer unavailable')
            start()
            deadline = time.monotonic() + 120
            while not result.done() and time.monotonic() < deadline:
                if visible('NekoOS') or visible('Программа установлена'):
                    break
                time.sleep(.12)
        finally:
            stop.set()
        require(result.result(timeout=5), f'No verified MSI process inside the isolated session {counts}')


def install(file, destination, arch, action):
    preview = review(file)
    is_msi = file.suffix.lower() == '.msi'
    require(preview['machine'] == arch and preview['format'] == ('msi' if is_msi else 'pe-gui')
            and not destination.exists(), 'Unexpected setup media or destination')
    thunar(file)
    if is_msi:
        shot('msi')
    key('ctrl+i')
    focus('Папка программы')
    key('ctrl+a')
    x('type', '--clearmodifiers', '--delay', '80', destination.name)
    key('Return')
    focus(WIZARD)
    if action == 'install' and not is_msi:
        shot('install')
    if is_msi:
        observe_msi(lambda: accept(WIZARD), file)
    else:
        accept(WIZARD)
        nested('Leaf Setup ' + arch)
        group = running(file, arch, wizard=True)
        if action == 'cancel':
            key('Escape')
            idle()
            require(not destination.exists() and not visible('NekoOS'), 'Cancelled wizard published an app')
            NEGATIVE.append('cancel_wizard')
            passed('cancel_wizard')
            close(file.parent)
            return
        if action == 'install':
            shot('wizard')
            observe_msi(lambda: x('key', '--clearmodifiers', 'Left', 'Return'),
                        file.with_name('Notebook.msi'), group)
        if action == 'missing':
            x('key', '--clearmodifiers', 'Left', 'Return')
            refused('missing_package')
            require(not destination.exists() and not list(MENU.glob('neko-local-*.desktop')),
                    'Failed wizard published an application')
            passed('missing_package')
            close(file.parent)
            return
    focus('Программа установлена', 155)
    if not is_msi:
        shot('installed')
    cancel('Программа установлена')
    idle()
    require(preview['tree'] == review(file)['tree'] and
            {p.name for p in destination.iterdir()} == {'Leaf.exe', 'book.txt'} and
            digest(destination / 'Leaf.exe') == PROGRAMS[arch]['Leaf.exe'] and
            (destination / 'book.txt').read_bytes() == b'Station', 'Wrong output or changed source')
    approved = review(destination / 'Leaf.exe')
    require(approved['installed'] and approved['name'] == destination.name, 'Incomplete installation')
    PROFILES['other' if is_msi else 'installed'] = approved['profile']
    passed('direct_msi' if is_msi else 'wizard_msi')
    close(file.parent)


def setup():
    preparation()
    SETUP.mkdir()
    wizard = SETUP / 'Wizard.exe'
    pack = SETUP / 'Notebook.msi'
    shutil.copyfile(MEDIA / 'x64/Wizard.exe', wizard)
    install(wizard, TARGET, 'x64', 'missing')
    shutil.copyfile(MEDIA / 'x64/Notebook.msi', pack)
    install(wizard, TARGET, 'x64', 'cancel')
    install(wizard, TARGET, 'x64', 'install')
    edit('installed', TARGET / 'Leaf.exe', 'x64', 'Station', '', 'North', label='document')
    install(MSI / 'Notebook.msi', OTHER, 'x86', 'install')
    require(len(set(PROFILES.values())) == 4, 'Folder mixture')
    for folder in (SETUP, MSI):
        for file in folder.iterdir():
            require(file.is_file() and file.name in ('Wizard.exe', 'Notebook.msi'), 'Unexpected installer file')
            file.unlink()
        folder.rmdir()
    (STATE / 'saved').write_text(json.dumps(dict(boot=BOOT.read_text().strip(), profiles=PROFILES)))
    passed('drop_media')


def reopen():
    require(not Path('/dev/vdb').exists() and not MEDIA.exists() and not SETUP.exists() and not MSI.exists(),
            'Installation sources still attached')
    state = json.loads((STATE / 'saved').read_text())
    require(state['boot'] != BOOT.read_text().strip(), 'Expected a new boot')
    PROFILES.update(state['profiles'])
    passed('no_media')
    source = PORTABLE['x86'] / 'Leaf.exe'
    moved = source.with_name('Note.exe')
    source.rename(moved)
    edit('renamed', moved, 'x86', 'Pocket', 'March', 'April', label='renamed')
    passed('renamed')
    file = TARGET / 'Leaf.exe'
    edit('menu', file, 'x64', 'Station', 'North', 'South', label='resumed')
    edit('folder', file, 'x64', 'Station', 'South', 'West', label='folder')
    passed('menu_then_folder')
    thunar(file)
    key('ctrl+d')
    cancel('Удаление программы')
    require(file.is_file() and len(list(MENU.glob('neko-local-*.desktop'))) == 2, 'Cancelled deletion applied')
    passed('removal_cancel')
    thunar(file)
    key('ctrl+d')
    focus('Удаление программы')
    shot('remove')
    accept('Удаление программы')
    cancel('Программа удалена')
    idle()
    require(not TARGET.exists() and len(list(MENU.glob('neko-local-*.desktop'))) == 1, 'Removal incomplete')
    passed('removed')
    edit('other', OTHER / 'Leaf.exe', 'x86', 'Station', '', 'East')
    passed('other_install')
    for name, note in [('installed', 'West'), ('other', 'East'), ('x86', 'April'), ('x64', 'June')]:
        require((BASE / 'profiles' / PROFILES[name] / 'note.txt').read_text() == note,
                'Wrong save after removal')
    passed('saves_kept')
    ui.restore(json.loads((STATE / 'kinds').read_text()))
    passed('restored_handler')


def run(stage):
    require(os.getuid() == os.geteuid() == 1000 and HOME == Path.home()
            and set(os.listdir('/sys/class/net')) == {'lo'} and TOOLS.resolve() == TOOLS,
            'Offline test session required')
    if PACKAGED:
        require(not Path('/usr/local/share/nekoos/windows-qa').exists()
                and not Path('/usr/local/bin/neko').exists()
                and Path('/usr/local/lib/nekoos/apps/windows-control').is_file(),
                'Preview must use the installed worker only')
        if stage == 'documents':
            require(not Path(NEKO).exists() and not MEDIA.exists(), 'Component or media is still available')
            profiles = json.loads((STATE / 'saved').read_bytes())['profiles']
            for name, note in [('installed', 'West'), ('other', 'East'), ('x86', 'April'), ('x64', 'June')]:
                require((BASE / 'profiles' / profiles[name] / 'note.txt').read_text() == note,
                        'Lost data after removing Windows support')
            idle()
            return
    require(stage in ('install', 'reopen'), 'Unknown test stage')
    if stage == 'install':
        setup()
    else:
        reopen()
    idle()
    require(not process_list('Leaf.exe') and not process_list('Wizard.exe') and not process_list('Note.exe'),
            'Leftover Windows process')
    passed('no_leaks')
    event = dict(stage=stage, boot=BOOT.read_text().strip(), profiles=PROFILES, edits=RESULTS, checks=CHECKS,
                 refusals=NEGATIVE, uid=os.getuid(), display=SCREENS if PACKAGED else ':104',
                 runtime=output('pacman', '-Q', 'wine'),
                 manual_runtime_settings=0)
    print('NEKO_LOCAL_EVENT_' + stage, json.dumps(event, separators=(',', ':')), flush=True)


if __name__ == '__main__':
    run(*sys.argv[1:])
