"""Drive the installed document handler through Thunar, the menu and the private X server."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time

ROOT = Path('/usr/local/share/nekoos/document-qa')
sys.path.insert(0, str(ROOT))
import arch_document_checks
import windows_documents as ref
from boundary import require

HOME = Path('/home/neko')
FOLDER = HOME / 'Text Lab'
FIRST, SECOND, COPY = (FOLDER / name for name in ref.NAMES)
NEIGHBOR = FOLDER / 'Личное.txt'
MERGED = FOLDER / 'merged.txt'
STATE = HOME / '.neko-document-qa'
LAST = STATE / 'last.json'
ENTRY = Path('/usr/local/share/applications/neko-documents.desktop')
ACCESS = 'Доступ к документу'
NOTICE = 'Редактор NekoOS'


def wait(fn, label, timeout=32):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        result = fn()
        if result:
            return result
        time.sleep(.16)
    raise RuntimeError('Missing ' + label)


def x(*args, env=None, optional=False):
    p = subprocess.run(['xdotool', *args], env=env, capture_output=True, timeout=10)
    if optional and p.returncode:
        return ''
    require(p.returncode == 0, 'Xfce input failed ' + str(args))
    return p.stdout.decode().strip()


def visible(title, *, env=None, prefix=False):
    values = x('search', '--onlyvisible', '--name', '^' + title, env=env, optional=True)
    for window in values.splitlines():
        caption = x('getwindowname', window, env=env, optional=True)
        if caption == title or prefix and caption.startswith(title):
            return window


def focus(title, *, prefix=False, timeout=32):
    window = wait(lambda: visible(title, prefix=prefix), title, timeout)
    x('windowactivate', '--sync', window)
    time.sleep(.3)
    require(x('getactivewindow') == window, 'Wrong foreground window for ' + title)
    return window


def key(*args):
    x('key', '--clearmodifiers', '--delay', '90', *args)
    time.sleep(.3)


def type_text(value):
    x('type', '--clearmodifiers', '--delay', '75', '--', value)
    time.sleep(.3)


def shot(label):
    x('mousemove', '12', '38')
    time.sleep(.45)
    print('NEKO_DOCUMENT_SHOT ' + label, flush=True)
    time.sleep(.9)


def launch(source, route):
    if LAST.exists():
        LAST.unlink()
    if route == 'thunar':
        require(list(FOLDER.iterdir()) == [FIRST], 'Expected one icon')
        if not visible(FOLDER.name, prefix=True):
            subprocess.run(['thunar', str(FOLDER)], check=True, timeout=14)
        win = focus(FOLDER.name, prefix=True)
        subprocess.run(['wmctrl', '-i', '-r', win, '-e', '0,32,55,650,510'], check=True, timeout=5)
        key('ctrl+1')
        time.sleep(.5)
        x('mousemove', '--window', win, '245', '110')
        time.sleep(.25)
        x('click', '--repeat', '2', '--delay', '90', '1')
    elif route == 'menu':
        subprocess.run(['gtk-launch', 'neko-documents'], check=True, timeout=10)
        focus('Открыть текст в Windows-редакторе')
        key('ctrl+l')
        key('ctrl+a')
        type_text(str(source))
        key('Return')
    else:
        require(route == 'handler', 'Unexpected source of desktop request')
        subprocess.run(['gio', 'launch', str(ENTRY), str(source)], check=True, timeout=10)
    focus(ACCESS)


def finish(result):
    wait(LAST.is_file, 'controller completion', 45)
    event = json.loads(LAST.read_bytes())
    require(event['result'] == result, 'Unexpected editor result ' + str(event))
    require(not list(STATE.glob('draft-*')) and not list(STATE.glob('screen-*'))
            and not Path('/tmp/.X11-unix/X93').exists(), 'Private session not cleaned')
    return event


def describe_draft():
    # This runs after the private display and the editor have exited.
    # Do not open the editor's output or print its text in the serial log.
    drafts = [p for p in STATE.glob('draft-*') if stat.S_ISDIR(p.lstat().st_mode)]
    require(len(drafts) == 1, 'Expected one pending editor workspace')
    details = []
    for file in drafts[0].iterdir():
        info = file.lstat()
        details.append(dict(owner=info.st_uid, mode=oct(info.st_mode), links=info.st_nlink,
                            size=info.st_size, known=file.name in ref.NAMES,
                            attrs=os.listxattr(file, follow_symlinks=False)))
    print('NEKO_DRAFT_METADATA ' + json.dumps(details), flush=True)


def editor(mode, index):
    focus(ACCESS)
    for _ in range(index):
        key('5')
    key({'read': '1', 'edit': '2', 'project': '3', 'copy': '4'}[mode], 'space')

    def window():
        require(not visible(NOTICE), 'Handler refused the editor')
        files = list(STATE.glob('screen-*/authority'))
        if len(files) == 1:
            env = dict(os.environ, DISPLAY=':93', XAUTHORITY=str(files[0]))
            handle = visible('Neko Notes · ', env=env, prefix=True)
            if handle:
                return env, handle

    env, handle = wait(window, 'editor on isolated display', 125)
    outer = focus('NekoOS QA Project', prefix=True)
    require('Neko Notes' in x('getwindowname', handle, env=env), 'Missing active Windows editor')
    # The window has fixed dimensions and a single text field. Give the
    # keyboard focus through the visible Xephyr window, not a QA save API.
    x('mousemove', '--window', outer, '310', '178')
    x('click', '1')
    time.sleep(.3)
    return outer


def case(name, path, mode, choice, route, *, label=None):
    before = path.read_bytes()
    print('NEKO_DOCUMENT_START', name, flush=True)
    launch(path, route)
    if name == 'direct':
        shot('access')
        NEIGHBOR.write_bytes(b'private')
    outer = editor(mode, choice)
    if name == 'return':
        key('End')
        type_text('x')
    else:
        # This plain single-line EDIT has no application Select All accelerator.
        # Select the complete line through the visible window before typing.
        key('Home', 'shift+End')
        type_text('blocked' if mode in ('read', 'project') else 'changed')
    if label:
        shot(label)
    require(path.read_bytes() == before and x('getactivewindow') == outer, 'Premature original write or lost focus')
    if name == 'conflict':
        path.write_bytes(b'Linux')
    key('ctrl+s')
    if mode in ('read', 'project'):
        focus(NOTICE, timeout=55)
        key('Escape')
        outcome = 'read-only'
    elif name in ('conflict', 'copy'):
        title = 'Две версии документа' if name == 'conflict' else 'Сохранить как'
        dialog = focus(title, timeout=55)
        describe_draft()
        dest = MERGED if name == 'conflict' else COPY
        require(not dest.exists() and path.read_bytes() == (b'Linux' if name == 'conflict' else before),
                'Unexpected publication without confirmation')
        type_text(dest.name)
        shot(name)
        key('Return')
        wait(lambda: LAST.is_file() or visible(title) not in (None, dialog), 'copy response', 20)
        require(LAST.is_file(), 'Editor copy was refused')
        outcome = 'copied'
    else:
        outcome = 'saved'
    result = finish(outcome)
    status = result['status']
    require(result['mode'] == mode and status['parent_neighbor'] == status['child_neighbor'] == int(mode == 'project'),
            'Wrong access seen by parent or child')
    if mode in ('read', 'project'):
        require(status['exit'] == 17 and status['error'] and not status['opened'] and path.read_bytes() == before,
                'Read-only document was writable')
    else:
        require(status == ref.success(result['exe']), 'Different Win32 save status')
    require(NEIGHBOR.read_bytes() == b'private', 'Neighbor changed')
    actual = MERGED if name == 'conflict' else COPY if name == 'copy' else path
    expected = before if mode in ('read', 'project') else b'changedx' if name == 'return' else ref.CONTENT
    saved = actual.read_bytes()
    require(saved == expected, f'Unexpected saved bytes in Linux for {name}: {len(saved)} bytes, {ref.sha(saved)}')
    result.update(case=name, route=route, name=path.name, before=ref.sha(before), document=ref.sha(saved))
    print('NEKO_DOCUMENT_EVENT ' + json.dumps(result, sort_keys=True), flush=True)


def exercise(phase):
    require(phase in ('prepare', 'switch', 'return') and os.getuid() == 1000 and HOME == Path.home() and
            {p.name for p in Path('/sys/class/net').iterdir()} == {'lo'}, 'Unexpected test profile')
    if phase == 'prepare':
        checks = arch_document_checks.exercise(ROOT / 'broker', HOME / '.qa-tiny')
        print('NEKO_DOCUMENT_CHECKS ' + json.dumps(checks), flush=True)
        FOLDER.mkdir(mode=0o700)
        FIRST.write_text('начало')
        # Match Thunar's GIO association on the base desktop, before optional xdg-utils.
        mime = ['gio', 'mime', 'text/plain']
        subprocess.run([*mime, ENTRY.name], check=True, timeout=12)
        association = subprocess.check_output(mime, env=dict(os.environ, LC_ALL='C.UTF-8'),
                                              text=True, timeout=12).splitlines()
        require(association and association[0].endswith(': ' + ENTRY.name), 'QA text handler did not register')
        launch(FIRST, 'thunar')
        key('Escape')
        require(finish('cancelled') == dict(result='cancelled') and FIRST.read_text() == 'начало', 'Cancel failed')
        case('direct', FIRST, 'edit', 0, 'thunar', label='direct')
        case('read', FIRST, 'read', 0, 'handler')
        case('project', FIRST, 'project', 1, 'handler')
    elif phase == 'switch':
        require(FIRST.read_bytes() == ref.CONTENT, 'Lost document after update')
        SECOND.write_text('начало')
        case('conflict', SECOND, 'edit', 1, 'handler', label='replace')
        case('copy', FIRST, 'copy', 2, 'handler')
    else:
        require(FIRST.read_bytes() == COPY.read_bytes() == MERGED.read_bytes() == ref.CONTENT
                and SECOND.read_bytes() == b'Linux', 'Lost one of the files after rollback')
        case('return', COPY, 'edit', 3, 'menu', label='return')
        require(FIRST.read_bytes() == MERGED.read_bytes() == ref.CONTENT and SECOND.read_bytes() == b'Linux'
                and COPY.read_bytes() == b'changedx' and NEIGHBOR.read_bytes() == b'private'
                and set(FOLDER.iterdir()) == {FIRST, SECOND, MERGED, COPY, NEIGHBOR}, 'Unexpected final document set')
    status = dict(phase=phase, boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                  runtime=subprocess.check_output(['pacman', '-Q', 'wine']).decode().strip(), uid=os.getuid())
    print('NEKO_DOCUMENT_PHASE ' + json.dumps(status, sort_keys=True), flush=True)


if __name__ == '__main__':
    exercise(sys.argv[1])
