"""Exercise the actual Thunar plugin in a disposable Xfce session."""
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import zipfile


HOME = Path('/home/neko')
WORK = HOME / 'Downloads/Архивы  NekoOS'
TOOLS = ('thunar', 'thunar-archive-plugin', 'xarchiver', '7zip')
FORMATS = {'zip': ('application/zip', 'Весна'), '7z': ('application/x-7z-compressed', 'Зима')}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def command(*args, **kwargs):
    return subprocess.check_output(args, timeout=20, **kwargs).decode().strip()


def mouse(*args):
    return command('xdotool', *args)


def wait(read, reason):
    until = time.monotonic() + 25
    while time.monotonic() < until:
        result = read()
        if result:
            return result
        time.sleep(.25)
    raise RuntimeError(reason)


def window(needle):
    # A window can disappear mid-query. Incomplete results cannot prove
    # the dialog actually closed.
    for _ in range(5):
        state = subprocess.run(['wmctrl', '-lx'], capture_output=True, timeout=6)
        if state.returncode == 0:
            break
        require(b'BadWindow' in state.stderr, 'Cannot read Xfce windows')
        time.sleep(.15)
    else:
        raise RuntimeError('No complete Xfce window list')
    for row in state.stdout.decode().splitlines():
        if needle.casefold() in row.casefold():
            return str(int(row.split()[0], 16))


def activate(name):
    win = wait(lambda: window(name), 'Window did not appear: ' + name)
    mouse('windowactivate', '--sync', win)
    require(mouse('getactivewindow') == win, 'Thunar did not receive focus')
    return win


def paths(kind):
    season = FORMATS[kind][1]
    folder = WORK / ('Тест  ' + kind.upper())
    root = 'Мир  ' + season
    archive = folder / ('Игра  ' + season + '.' + kind)
    return folder, root, archive


def files(kind):
    # This is an inert archive layout test. No executable game is supplied.
    return {'Game.exe': b'NekoOS archive placeholder\r\n',
            'Data/Сцена  01.txt': ('Время года — ' + FORMATS[kind][1] + '\r\n').encode(),
            'Data/empty.bin': b'', 'Images/level.bin': bytes(range(256)) * 16}


def fixture(kind):
    folder, root, archive = paths(kind)
    folder.mkdir(parents=True)
    payload = files(kind)
    if kind == 'zip':
        with zipfile.ZipFile(archive, 'x') as out:
            for name, data in payload.items():
                entry = zipfile.ZipInfo(root + '/' + name)
                entry.create_system = 0  # Windows, no Unix mode in the archive
                entry.external_attr = 0x20
                out.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            for name, data in payload.items():
                target = Path(tmp) / root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            command('7z', 'a', '-t7z', archive, root, cwd=tmp)
    before = sha256(archive.read_bytes()).hexdigest()
    (WORK / (kind + '.sha256')).write_text(before)
    require(list(folder.iterdir()) == [archive], 'Unexpected input')
    mime = FORMATS[kind][0]
    info = command('gio', 'info', '-a', 'standard::content-type', archive, env=dict(os.environ, LC_ALL='C.UTF-8'))
    require('standard::content-type: ' + mime in info, 'Wrong content type')
    require(command('gio', 'mime', mime).splitlines()[0].endswith('xarchiver.desktop'), 'No GUI archive handler')
    subprocess.run(['thunar', str(folder)], check=True, timeout=15)
    win = activate(folder.name)
    command('wmctrl', '-i', '-r', win, '-e', '0,32,55,650,510')
    mouse('key', '--clearmodifiers', 'ctrl+1')
    time.sleep(.8)
    mouse('mousemove', '--window', win, '245', '110', 'click', '--repeat', '2', '--delay', '90', '1')
    activate('xarchiver.')
    time.sleep(1)
    require(list(folder.iterdir()) == [archive], 'Viewing created files')


def menu(kind):
    folder, _, archive = paths(kind)
    activate('xarchiver.')
    mouse('key', 'alt+F4')
    wait(lambda: not window('xarchiver.'), 'The preview stayed open')
    win = activate(folder.name)
    mouse('mousemove', '--window', win, '245', '110', 'click', '3')
    time.sleep(.6)
    mouse('key', 'Escape')
    time.sleep(.4)
    require(list(folder.iterdir()) == [archive], 'Cancelling created files')
    mouse('click', '3')
    time.sleep(.7)


def verify(kind):
    folder, root, archive = paths(kind)
    base = folder / root
    require(sha256(archive.read_bytes()).hexdigest() == (WORK / (kind + '.sha256')).read_text(), 'Archive changed')
    expected = files(kind)
    require(set(folder.iterdir()) == {archive, base} and base.is_dir() and not base.is_symlink(),
            'Unexpected archive layout: ' + str(list(folder.iterdir())))
    names = {p.relative_to(base).as_posix() for p in base.rglob('*')}
    require(names == set(expected) | {'Data', 'Images'}, 'Extra or missing entries: ' + str(names))
    for name in names:
        path = base / name
        mode = path.lstat().st_mode
        require(path.resolve() == path and path.stat().st_uid == os.getuid(), 'Wrong owner or link')
        if name in expected:
            require(stat.S_ISREG(mode) and not mode & 0o111 and path.read_bytes() == expected[name],
                    'Wrong file contents or mode: ' + name)
        else:
            require(stat.S_ISDIR(mode), 'Expected directory')
    return {'format': kind, 'folder': root, 'handler': 'xarchiver.desktop', 'uid': os.getuid(),
            'archive_sha256': sha256(archive.read_bytes()).hexdigest(),
            'contents': {key: sha256((base / key).read_bytes()).hexdigest() for key in expected},
            'game_mode': stat.S_IMODE((base / 'Game.exe').stat().st_mode)}


def extract(kind):
    folder, root, _ = paths(kind)
    # The plugin adds Extract Here / Extract To / Create before Properties.
    # Navigate from the end so extra MIME handlers above do not matter.
    mouse('key', '--clearmodifiers', '--delay', '100', 'End', 'Up', 'Up', 'Up', 'Return')
    base = folder / root
    wait(lambda: all((base / name).is_file() for name in files(kind)),
         'No extracted files, inspect the Thunar context action')
    time.sleep(.4)
    verify(kind)
    subprocess.run(['thunar', str(base)], check=True, timeout=15)
    win = activate(root)
    command('wmctrl', '-i', '-r', win, '-e', '0,350,174,670,462')
    mouse('mousemove', '12', '38')
    time.sleep(.6)


if __name__ == '__main__':
    require(Path.home() == HOME and os.getuid() == os.geteuid() == 1000 and not WORK.is_symlink(),
            'Requires a disposable desktop')
    stage, variant = sys.argv[1:]
    require(variant in FORMATS, 'Unsupported archive')
    if stage == 'check':
        print('NEKO_ARCHIVE_TOOLS', json.dumps(dict(line.split() for line in command('pacman', '-Q', *TOOLS).splitlines())))
    elif stage == 'verify':
        print('NEKO_ARCHIVE_FILES', json.dumps(verify(variant)))
    else:
        {'preview': fixture, 'menu': menu, 'extract': extract}[stage](variant)
