"""Exercise an explicit Xfce user shortcut and an existing game profile in a disposable desktop."""
import json
import os
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import operate
import play
from play import EXE, active, closed, command, digest, isolated, key, require, wait_for, x

MENU = Path.home() / '.local/share/applications'
ENTRY = MENU / 'neko-game-qa59.desktop'
TITLE = 'OpenTTDQA59'
HANDLER = '/usr/local/bin/neko-windows-open'
DATA = f"""[Desktop Entry]
Type=Application
Name={TITLE}
Categories=Game;
Terminal=false
Icon=applications-games
Exec={HANDLER} {EXE}
"""


def shortcut(create=False):
    require(closed() and re.fullmatch(r'[/a-zA-Z0-9._-]+', str(EXE)) and EXE.resolve(strict=True) == EXE,
            'Expected the fixed QA path')
    packaged = Path('/usr/local/share/applications/org.nekoos.Windows.desktop').read_text()
    require('Exec=' + HANDLER + ' %f' in packaged.splitlines(), 'Changed registered executable')
    if create:
        MENU.mkdir(parents=True, mode=0o700, exist_ok=True)
    require(MENU.resolve(strict=True) == MENU and MENU.stat().st_uid == os.getuid(), 'Wrong user menu')
    if create:
        # A manually added user shortcut to the same portable file, never a package install.
        with ENTRY.open('x') as out:
            out.write(DATA)
    require(ENTRY.resolve(strict=True) == ENTRY and ENTRY.read_text() == DATA
            and ENTRY.stat().st_uid == os.getuid() and ENTRY.stat().st_nlink == 1, 'Shortcut changed')
    command('desktop-file-validate', ENTRY)
    return dict(sha256=digest(ENTRY), exe=digest(EXE))


def search():
    result = shortcut()
    key('alt+F3')
    finder = wait_for(lambda: x('search', '--onlyvisible', '--class', 'appfinder', optional=True),
                      'Missing application finder', 14)
    x('windowactivate', '--sync', finder.splitlines()[-1])
    key('ctrl+a')
    x('type', '--clearmodifiers', '--delay', '90', TITLE)
    time.sleep(1.2)
    require(active() and closed(), 'Game started before selection')
    return result


def choose(file):
    require(file == EXE and x('getactivewindow') in
            x('search', '--onlyvisible', '--class', 'appfinder').splitlines(), 'Expected Xfce application finder')
    key('Return')


if __name__ == '__main__':
    isolated()
    step, = sys.argv[1:]
    actions = dict(create=lambda: shortcut(True), find=search, review=lambda: play.review(choose),
                   last=lambda: operate.load(1), third=lambda: operate.save(2))
    print(json.dumps(actions[step](), separators=(',', ':'), ensure_ascii=True))
