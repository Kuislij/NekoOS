"""Control only the disposable NekoOS Xfce session using its ordinary desktop input."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

sys.path.insert(0, '/mnt/packages')
from exercise import (BOOT, DATA, DOC, EDITED, HOME, MEDIA, ORIGINAL, ROOT, X64, X86,
                      digest, editor_window, entry, launch, local_https, require, show, state, wait_for, x)

DOWNLOADS = HOME / 'Downloads/Набор  NekoOS'
EXE = DOWNLOADS / 'Программы  EXE/Setup.exe'
MSI = DOWNLOADS / 'Установка  MSI/Редактор  1.msi'
UPDATE = DOWNLOADS / 'Обновление  EXE/Setup.exe'
ASSOCIATION = HOME / '.config/mimeapps.list'
ARTIFACTS = HOME / '.integration-qa'
OPENER = 'neko-windows-open.desktop'
PREVIOUS = 'org.xfce.mousepad.desktop'
MENU = 'neko-windows-apps'
MANAGER = 'Программы Windows'
SETUP = 'Установка Windows-программы'
DONE = 'Программа установлена'
COMPONENT = 'Загрузка компонента'
RESTART = 'Перезапуск среды Windows'
LOCALE = dict(os.environ, LC_ALL='C.UTF-8')


def output(*args):
    return subprocess.check_output(args, timeout=16, env=LOCALE).decode().strip()


def shot(label):
    if label not in ('open-with', 'properties', 'association'):
        x('mousemove', '12', '38')
    time.sleep(.45)
    print('NEKO_XFCE_SHOT', label, flush=True)
    time.sleep(1.55)


def key(*args):
    x('key', '--clearmodifiers', *args)
    time.sleep(.28)


def windows():
    # A progress dialog can disappear between XQueryTree and XGetProperty.
    # Never infer absence or a successful close from an incomplete snapshot.
    for _ in range(5):
        state = subprocess.run(['wmctrl', '-l'], env=LOCALE, capture_output=True, timeout=6)
        if state.returncode == 0:
            return state.stdout.decode().splitlines()
        require(b'BadWindow' in state.stderr, 'Cannot read the Xfce window list')
        time.sleep(.10)
    raise RuntimeError('No complete Xfce window list')


def visible(title):
    for line in windows():
        parts = line.split(None, 3)
        if len(parts) == 4 and (parts[3] == title or parts[3].startswith(title + ' - Thunar')):
            return str(int(parts[0], 16))


def focus(title, timeout=20):
    print('NEKO_XFCE_FOCUS', title, flush=True)
    window = wait_for(lambda: visible(title), 'Missing window ' + title, timeout)
    x('windowactivate', '--sync', window)
    time.sleep(.35)
    require(x('getactivewindow') == window, 'Wrong keyboard focus ' + title)
    return window


def accept(title, label=None, timeout=30):
    focus(title, timeout)
    if label:
        shot(label)
    key('ctrl+Return')
    wait_for(lambda: not visible(title), 'Still open ' + title, 8)


def cancel(title, label=None):
    focus(title)
    if label:
        shot(label)
    key('Escape')
    wait_for(lambda: not visible(title), 'Could not cancel ' + title, 8)


def mime(path):
    raw = output('gio', 'info', '-a', 'standard::content-type', path)
    names = [s.split(': ', 1)[1] for s in raw.splitlines() if s.strip().startswith('standard::content-type: ')]
    require(len(names) == 1 and names[0] in ('application/vnd.microsoft.portable-executable',
                                            'application/x-ms-dos-executable', 'application/x-msi'),
            f'Unexpected file type {names}')
    return names[0]


def default(kind):
    return output('gio', 'mime', kind).splitlines()[0]


def snapshot():
    return ASSOCIATION.read_bytes() if ASSOCIATION.is_file() else None


def associations():
    return [mime(EXE), mime(MSI)]


def check_associations(kinds):
    require(len(set(kinds)) == 2 and all(default(k).endswith(': ' + OPENER) for k in kinds), 'Lost the user selection')


def set_previous(kinds):
    # A distinct, harmless user choice. Never launch either installer in Mousepad.
    for kind in kinds:
        output('gio', 'mime', kind, PREVIOUS)
        require(default(kind).endswith(': ' + PREVIOUS), 'Failed to select the previous handler')


def remember(kinds):
    data = snapshot()
    if data is not None:
        (ARTIFACTS / 'before').write_bytes(data)
    (ARTIFACTS / 'defaults').write_text(json.dumps({k: default(k) for k in kinds}))


def restore(kinds):
    check_associations(kinds)
    set_previous(kinds)
    old = ARTIFACTS / 'before'
    if old.exists():
        ASSOCIATION.write_bytes(old.read_bytes())
    else:
        ASSOCIATION.unlink()
    require(json.loads((ARTIFACTS / 'defaults').read_text()) == {k: default(k) for k in kinds},
            'Previous handlers did not return')


def folder(file):
    require(not os.access(file, os.X_OK) and list(file.parent.iterdir()) == [file], 'Unexpected input folder')
    subprocess.run(['thunar', str(file.parent)], check=True, timeout=20)
    win = focus(file.parent.name)
    output('wmctrl', '-i', '-r', win, '-e', '0,32,55,650,510')
    key('ctrl+1')
    time.sleep(.55)
    return win


def click(file, button='1'):
    win = focus(file.parent.name)
    x('mousemove', '--window', win, '245', '110')
    time.sleep(.25)
    if button == '1':
        x('click', '--repeat', '2', '--delay', '90', '1')
    else:
        x('click', button)
    time.sleep(.45)


def missing():
    require(not DATA.exists() and not Path('/usr/bin/wine').exists(), 'Not a clean test')
    ARTIFACTS.mkdir()
    for path, name in ((EXE, 'Setup1.exe'), (MSI, 'Pad-x86-1.msi'), (UPDATE, 'Setup2.exe')):
        path.parent.mkdir(parents=True)
        shutil.copyfile(MEDIA / name, path)
    original = snapshot()
    with subprocess.Popen(['/usr/local/bin/neko-windows-open', EXE]) as proc:
        try:
            cancel('Установка недоступна', 'no-runtime')
            require(proc.wait(8) == 0, 'Runtime notice did not close')
        finally:
            if proc.poll() is None:
                proc.terminate()
    require(not DATA.exists() and snapshot() == original, 'Runtime notice modified state')
    return dict(refused=True, writes=False)


def properties(win):
    x('mousemove', '--window', win, '245', '110', 'click', '1')
    key('alt+Return')
    props = wait_for(lambda: x('getactivewindow') if x('getactivewindow') != win else None, 'No properties', 6)
    name = x('getwindowname', props)
    require('Свойства' in name or 'Properties' in name, 'Unexpected properties dialog ' + name)
    return props


def inspect(kinds):
    remember(kinds)
    before = snapshot()
    win = folder(EXE)
    properties(win)
    shot('properties')
    key('Escape')
    click(EXE, '3')
    shot('open-with')
    require(snapshot() == before and not DATA.exists(), 'Folder or properties caused execution')
    # Select Thunar's first context action, "Open with Windows application viewer".
    x('mousemove_relative', '--', '42', '16', 'click', '1')
    cancel(SETUP)
    require(snapshot() == before and not DATA.exists(), 'Explicit viewer changed default')
    set_previous(kinds)
    time.sleep(1.5)
    props = properties(focus(EXE.parent.name))
    x('mousemove', '--window', props, '545', '162', 'click', '1')
    shot('association')
    # Stock Wine is a separate choice. Only proceed after confirming the
    # selected desktop ID, before Thunar receives any double-click.
    key('Down', 'Down', 'Return')
    wait_for(lambda: default(kinds[0]).endswith(': ' + OPENER), 'Could not change EXE handler in Thunar', 6)
    key('Escape')
    require(default(kinds[1]).endswith(': ' + PREVIOUS), 'EXE choice also changed MSI')
    output('gio', 'mime', kinds[1], OPENER)
    check_associations(kinds)
    require(not DATA.exists(), 'Changing the association caused execution')
    time.sleep(.8)


def install():
    kinds = associations()
    inspect(kinds)
    with local_https() as server:
        click(EXE)
        cancel(SETUP, 'plan')
        click(EXE)
        accept(SETUP)
        cancel(COMPONENT, 'component')
        require(not server.requests and not DATA.exists(), 'Cancelled action caused execution')
        click(EXE)
        accept(SETUP)
        accept(COMPONENT)
        editor_window(X64, '^NekoPad 1.0 Setup$')
        shot('wizard')
        key('Return')
        focus(DONE, 220)
        cancel(DONE)
        state('1.0')
        launch(X64, '1.0', 'saved', save=True, capture=shot)
        require(DOC.read_text() == EDITED, 'No edits')
        folder(MSI)
        click(MSI)
        cancel(SETUP, 'msi')
        require(not (DATA / X86).exists(), 'Cancelled MSI modified disk')
        click(MSI)
        accept(SETUP)
        focus(DONE, 230)
        cancel(DONE)
        state('1.0', app=X86)
        folder(UPDATE)
        click(UPDATE)
        accept(SETUP)
        editor_window(X64, '^NekoPad 1.1 Setup$')
        key('Return')
        focus(RESTART, 175)
        cancel(RESTART, 'restart')
        state('1.0', pending='restart')
        require(server.requests == [['Pad-x64-1.msi', 'ok'], ['NekoSupport.dll', 'ok'], ['Pad-x64-2.msi', 'ok']],
                'Unexpected dependency requests')
    check_associations(kinds)
    require(DOC.read_text() == EDITED, 'Document changed before restart')
    return dict(associations=kinds, previous=PREVIOUS, selected=OPENER, document=digest(DOC),
                sources={str(path.relative_to(DOWNLOADS)): digest(path) for path in (EXE, MSI, UPDATE)},
                requests=server.requests, versions=[show(X64)['current'], show(X86)['current']],
                checks=dict.fromkeys(('properties', 'open_with', 'double_click', 'cancel_exe', 'cancel_component',
                                      'cancel_msi', 'direct_msi', 'wizard', 'saved', 'queue_restart'), True))


def manager():
    subprocess.run(['gtk-launch', MENU], check=True, timeout=15)
    focus(MANAGER)


def cleared(app, version):
    info = show(app)
    return info['pending'] is None and info['current'] == version


def remove(app, shot_name=None):
    focus(MANAGER)
    key('ctrl+d')
    if shot_name:
        cancel('Удаление приложения')
        require(show(app)['current'] == '1.0', 'Cancelled removal took effect')
        focus(MANAGER)
        key('ctrl+d')
    accept('Удаление приложения', shot_name)
    wait_for(lambda: cleared(app, None), 'Removal failed')
    state(None, app=app)


def reopen():
    boot = BOOT.read_bytes()
    kinds = associations()
    check_associations(kinds)
    state('1.0', pending='restart')
    state('1.0', app=X86)
    manager()
    key('ctrl+p')
    accept(RESTART, 'resume')
    focus(DONE, 200)
    cancel(DONE)
    state('1.1', '1.0')
    versions = [show(X64)['current']]
    cancel(MANAGER)
    launch(X64, '1.1', 'updated', capture=shot)
    manager()
    shot('manager')
    key('ctrl+r')
    accept('Возврат предыдущей версии', 'rollback')
    wait_for(lambda: cleared(X64, '1.0'), 'No rollback')
    state('1.0', '1.1')
    versions.append(show(X64)['current'])
    cancel(MANAGER)
    launch(X64, '1.0')
    manager()
    remove(X64, 'remove')
    remove(X86)
    versions.extend([show(X64)['current'], show(X86)['current']])
    cancel(MANAGER)
    restore(kinds)
    require(BOOT.read_bytes() == boot and DOC.read_text() == EDITED and not entry(X64).exists()
            and not entry(X86).exists() and (DATA / X86 / DOC.relative_to(ROOT)).read_text() == ORIGINAL,
            'Removal changed documents, session or menu')
    return dict(associations=kinds, restored=PREVIOUS, document=digest(DOC), versions=versions,
                checks=dict.fromkeys(('resume', 'same_login', 'launch', 'rollback', 'remove', 'restore_association',
                                      'kept_documents', 'no_launchers'), True))


if __name__ == '__main__':
    require(Path.home() == HOME and os.getuid() == os.geteuid() == 1000 and Path('/mnt').is_mount()
            and sorted(os.listdir('/sys/class/net')) == ['lo'], 'Disposable guest required')
    stage = sys.argv[1]
    try:
        row = {'missing': missing, 'install': install, 'reopen': reopen}[stage]()
    except Exception:
        print(windows(), flush=True)
        raise
    print('NEKO_XFCE_EVENT_' + stage, json.dumps(dict(row, uid=1000, stage=stage), separators=(',', ':')), flush=True)
