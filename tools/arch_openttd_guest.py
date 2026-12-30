"""Use Thunar in the disposable, offline desktop. Never run the installer as an administrator."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from archive import activate, command, mouse, require, wait, window

HOME = Path('/home/neko')
MEDIA = Path('/mnt/center/openttd')
DOWNLOADS = HOME / 'Downloads'
RUNNER = '/usr/local/lib/nekoos/windows/neko'
MAIN = 'openttd-16.0-windows-win64'
SETUP = DOWNLOADS / (MAIN + '.exe')
PACK = DOWNLOADS / 'Transport' / (MAIN + '.zip')
EXE = PACK.parent / MAIN / 'openttd.exe'
BASE = HOME / '.local/share/nekoos/windows'


def isolated():
    require(os.getuid() == os.geteuid() == 1000 and Path.home() == HOME
            and Path('/sys/class/dmi/id/product_name').read_text().strip() == 'NekoGameQA'
            and command('systemd-detect-virt') in ('kvm', 'qemu')
            and [p.name for p in Path('/sys/class/net').iterdir()] == ['lo']
            and command('findmnt', '-rn', '-o', 'SOURCE', '/') == '/dev/vda3'
            and HOME.resolve() == HOME and DOWNLOADS.resolve() == DOWNLOADS,
            'Expected the disposable game desktop')


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def key(*keys):
    mouse('key', '--clearmodifiers', '--delay', '100', *keys)
    time.sleep(.28)


def close(folder):
    if window(folder.name + ' - Thunar'):
        activate(folder.name + ' - Thunar')
        key('alt+F4')
        wait(lambda: not window(folder.name + ' - Thunar'), 'Thunar did not close')


def download():
    require(MEDIA.resolve(strict=True) == MEDIA and os.statvfs(MEDIA).f_flag & os.ST_RDONLY,
            'Use the read-only verified medium')
    DOWNLOADS.mkdir(exist_ok=True)
    require(not os.path.lexists(SETUP) and not os.path.lexists(PACK.parent), 'Previous download')
    PACK.parent.mkdir(mode=0o700)
    for dest in SETUP, PACK:
        shutil.copyfile(MEDIA / dest.name, dest)
        require(digest(dest) == digest(MEDIA / dest.name), 'Changed download')


def extract():
    require(list(PACK.parent.iterdir()) == [PACK], 'Unexpected folder contents')
    subprocess.run(['thunar', str(PACK.parent)], check=True, timeout=16)
    handle = activate(PACK.parent.name + ' - Thunar')
    command('wmctrl', '-i', '-r', handle, '-e', '0,32,55,650,510')
    key('ctrl+1')
    time.sleep(.6)
    mouse('mousemove', '--window', handle, '245', '110', 'click', '3')
    time.sleep(.65)
    key('End', 'Up', 'Up', 'Up', 'Return')
    wait(lambda: EXE.is_file() and not window('xarchiver.'), 'The plugin did not extract OpenTTD')
    time.sleep(.75)
    with zipfile.ZipFile(PACK) as data:
        expected = {f.filename: hashlib.sha256(data.read(f)).hexdigest() for f in data.infolist()
                    if not f.is_dir()}
    actual = {}
    for path in EXE.parent.rglob('*'):
        require(not path.is_symlink() and (path.is_dir() or path.is_file()), 'Unexpected entry')
        if path.is_file():
            actual[str(path.relative_to(PACK.parent))] = digest(path)
    require(actual == expected and digest(PACK) == digest(MEDIA / PACK.name), 'Changed extraction')
    close(PACK.parent)
    # OpenTTD accepts the upstream tar files directly in baseset. Never
    # extract paths from a tar, or give the game access to the Internet.
    base = EXE.parent / 'baseset'
    require(base.resolve(strict=True) == base, 'Missing baseset directory')
    for name in ('opengfx-8.0', 'opensfx-1.0.3'):
        with zipfile.ZipFile(MEDIA / (name + '-all.zip')) as data:
            require(data.namelist() == [name + '.tar'], 'Unexpected baseset layout')
            with data.open(name + '.tar') as src, (base / (name + '.tar')).open('xb') as dest:
                shutil.copyfileobj(src, dest)
    return {'zip': digest(PACK), 'files': len(expected), 'exe': digest(EXE), 'bytes': EXE.stat().st_size,
            'execute_bit': os.access(EXE, os.X_OK), 'basesets': {p.name: digest(p) for p in base.glob('*.tar')}}


def select(file):
    info = command('gio', 'info', '-a', 'standard::content-type', file)
    mime, = [line.split(': ', 1)[1] for line in info.splitlines()
             if line.strip().startswith('standard::content-type: ')]
    require(mime in ('application/vnd.microsoft.portable-executable', 'application/x-msdownload')
            and command('gio', 'mime', mime).splitlines()[0].endswith(': org.nekoos.Windows.desktop'),
            'Different EXE handler')
    subprocess.run(['thunar', str(file.parent)], check=True, timeout=16)
    activate(file.parent.name + ' - Thunar')
    time.sleep(.6)
    key('ctrl+l')
    mouse('type', '--clearmodifiers', '--delay', '12', str(file))
    key('Return')


def denial(file, expect):
    plan = subprocess.run([RUNNER, 'local', 'plan', 'launch', '', '--', file], stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=40)
    require(plan.returncode != 0 and expect in plan.stderr.decode(), 'Expected refusal was not reproduced')
    select(file)
    wait(lambda: command('xdotool', 'getactivewindow', 'getwindowname') == 'NekoOS', 'No refusal window')
    require(not (BASE / 'stage').exists() and not list(BASE.glob('.session-*')),
            'Unexpected session on refusal')
    return {'sha256': digest(file), 'reason': expect, 'refused': True, 'session': False}


def main():
    isolated()
    action, = sys.argv[1:]
    if action == 'download':
        download()
        result = {'archive': digest(PACK), 'setup': digest(SETUP)}
    elif action == 'setup':
        result = denial(SETUP, 'Найдена заявка повышенных прав')
    elif action == 'extract':
        result = extract()
    elif action == 'limit':
        # This ZIP marks a Windows PE as executable on Unix. Disallow
        # direct Unix execution on our private copy before pressing Enter.
        original = digest(EXE)
        if os.access(EXE, os.X_OK):
            EXE.chmod(0o600)
        require(not os.access(EXE, os.X_OK) and digest(EXE) == original, 'Changed original game bytes')
        result = denial(EXE, '16 МиБ на файл')
    elif action in ('close-setup', 'close-limit'):
        require(command('xdotool', 'getactivewindow', 'getwindowname') == 'NekoOS', 'Missing refusal')
        key('Escape')
        close(SETUP.parent if action == 'close-setup' else EXE.parent)
        result = {'closed': True}
    else:
        raise ValueError('Unknown scenario')
    print(json.dumps(result, ensure_ascii=True, separators=(',', ':')))


if __name__ == '__main__':
    main()
