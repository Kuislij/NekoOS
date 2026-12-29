"""Inside an offline test VM only. Reopen Linux-side data with both Wine releases."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

sys.path.insert(0, '/mnt')
from exercise import DOCUMENT, SAVE, MEDIA, output, require, sha
from profiles import FIRST, SECOND, fresh, prefix, settings
from run_tests import LAUNCHER, Runner, until

HOME = Path('/home/neko')
SAVES = HOME / 'Saves'
PROJECT = SAVES / 'editor'
PUZZLE = SAVES / 'puzzle'
ENTRY = HOME / '.local/share/applications/neko-return.desktop'
DESKTOP = """[Desktop Entry]
Type=Application
Name=NekoPad QA
Exec=/usr/bin/python3 -IB /mnt/review.py open %f
Terminal=false
Categories=Utility;TextEditor;
MimeType=text/plain;
"""
VERSIONS = {'baseline': FIRST, 'damaged': SECOND, 'candidate': SECOND, 'restored': FIRST}
EDITOR = 'Installed/NekoPad.exe'
SLOT = Path('Save/slot.txt')


def register():
    ENTRY.parent.mkdir(parents=True, exist_ok=True)
    with ENTRY.open('x') as out:
        out.write(DESKTOP)
    output('desktop-file-validate', str(ENTRY))
    output('update-desktop-database', str(ENTRY.parent))
    output('gio', 'mime', 'text/plain', ENTRY.name)


def open_document(arguments):
    """Test handler accepts only the known document, including the GIO %f argument."""
    job = Runner('x64')
    require(arguments in ([], [str(PROJECT / DOCUMENT)]), 'Wrong association argument')
    job.verify_file(EDITOR, 'NekoPad2.exe')
    runtime = output('pacman', '-Q', 'wine').replace(' ', '-')
    require(runtime in (FIRST, SECOND), 'Unexpected Wine version')
    receipt = job.root / ('association' if arguments else 'menu')
    with receipt.open('x') as out:
        out.write(runtime)
    os.execv(LAUNCHER, [*job.base, '--runtime', runtime, '--cwd', str(PROJECT),
                        '--status', str(receipt) + '.json', '--', str(job.root / EDITOR)])


def x(*args):
    return output('xdotool', *args)


def window():
    result = subprocess.run(['xdotool', 'search', '--onlyvisible', '--name', '^NekoPad 1.1 .*Тест 01.txt$'],
                            capture_output=True, text=True, timeout=8)
    if result.returncode == 0:
        wid, = result.stdout.splitlines()
        return wid


def activate(job, version, stage, method):
    doc = PROJECT / DOCUMENT
    menu = method == 'menu'
    command = ['gtk-launch', ENTRY.stem] if menu else ['gio', 'open', str(doc)]
    receipt = job.root / method
    status = Path(str(receipt) + '.json')
    for f in (receipt, status):
        if f.exists():
            require(f.is_file() and not f.is_symlink() and f.parent == HOME / 'runner-qa/x64',
                    'Unexpected previous test result')
            f.unlink()
    before = doc.read_bytes()
    print('NEKO_REVIEW_LAUNCH', stage, method, flush=True)
    require(not window(), 'Found a previous editor')
    subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    until(window, 90)
    wid = window()
    require(receipt.read_text() == version, 'The wrong launcher or profile was used')
    x('windowactivate', '--sync', wid)
    time.sleep(.5)
    require(x('getactivewindow') == wid, 'No keyboard focus')
    write = stage == 'candidate' and menu
    if write:
        x('mousemove', '--window', wid, '120', '80', 'click', '1')
        x('key', '--clearmodifiers', 'ctrl+End', 'space', '0', '6', '0')
    x('mousemove', '--window', wid, '525', '237', 'click', '1')
    until(lambda: 'Сохранено' in x('getwindowname', wid), 9)
    require(doc.read_bytes() == before + (b' 060' if write else b''), 'Unexpected saved bytes')
    if not menu:
        print('NEKO_REVIEW_SHOT_' + stage, flush=True)
        time.sleep(2)
    # Ask the WM to close the observed editor, even if a notification arrives.
    # Do not signal Wine or regard a saved document alone as a successful exit.
    require(x('getactivewindow') == wid and
            'WM_DELETE_WINDOW' in output('xprop', '-id', wid, 'WM_PROTOCOLS'),
            'The editor is no longer ready for Close')
    output('wmctrl', '-i', '-c', wid)
    until(lambda: status.is_file() and status.stat().st_size, 45)
    # Saving changes the title. Check the original X11 ID, not the old title.
    until(lambda: int(wid) not in {int(line.split()[0], 16)
                                  for line in output('wmctrl', '-l').splitlines()}, 10)
    outcome = json.loads(status.read_bytes())
    print('NEKO_REVIEW_EXIT', stage, method, outcome['kind'], outcome['win32'], outcome['shell'], flush=True)
    require(set(outcome) == {'schema', 'kind', 'win32', 'shell'} and
            all(type(outcome[n]) is int for n in ('schema', 'shell')) and
            (outcome['win32'] is None or type(outcome['win32']) is int) and
            outcome['kind'] in ('program', 'runner-error', 'launch-error', 'interrupted', 'timeout', 'unavailable'),
            'Unknown graphical process outcome')
    return outcome


def install(job):
    job.install()
    job.case('reopen', EDITOR, '--verify')


def folder_data(pad, game, initial):
    # Mount points themselves may appear to Windows as reparse points. Put
    # regular data directories below the mount, never relax the Win32 checks.
    for job, stored, name in ((pad, PROJECT, DOCUMENT.parent), (game, PUZZLE, SLOT.parent)):
        if initial:
            stored.mkdir(mode=0o700)
            shutil.copyfile(job.root / '.neko-test-root', stored / '.neko-test-root')
            shutil.copytree(job.root / name, stored / name)
            if job is game:
                shutil.copytree(job.root / 'Data', stored / 'Data')
        require(stored.is_dir() and stored.resolve() == stored and stored.stat().st_dev == SAVES.stat().st_dev,
                'Save folder missing from the test data disk')
        require((stored / name).resolve() == stored / name and
                (stored / name).stat().st_dev != job.root.stat().st_dev, 'Files still on the system disk')
    require((PUZZLE / 'Data/Карта  01.txt').read_text() == 'Весна', 'Changed game data')


def use_data(job, stage, program, action, code=0):
    root = PROJECT if job.arch == 'x64' else PUZZLE
    _, status, _ = job.invoke(stage, ['--cwd', str(root), '--', str(job.root / program), action], code=code)
    return status['win32']


def start_game(job):
    job.root.mkdir(mode=0o700, parents=True)
    (job.root / '.neko-test-root').write_bytes(b'NekoOS QA 1')
    shutil.copyfile(MEDIA / 'lantern/x86/Game.exe', job.root / 'Game.exe')
    (job.root / 'Data').mkdir()
    (job.root / 'Data/Карта  01.txt').write_text('Весна')
    job.invoke('first', ['Game.exe', '--first'])


def save_state(job, version, stage):
    folder = job.finish(version)
    require(folder == prefix(job, version), 'Wrong application profile')
    if stage != 'restored':
        with (folder / 'drive_c/neko-version-data').open('xb') as f:
            f.write(os.urandom(32))
    return settings(folder)


def review(stage):
    version = VERSIONS[stage]
    pad, game = Runner('x64'), Runner('x86')
    jobs = (pad, game)
    initial = stage == 'baseline'
    prior = {} if initial else {j.arch: settings(prefix(j, FIRST)) for j in jobs}
    require(all(not prefix(j, SECOND).parent.exists() for j in jobs), 'Not a clean copy of the old profile')
    if initial:
        install(pad)
        start_game(game)
        register()
    folder_data(pad, game, initial)
    doc, save = PROJECT / DOCUMENT, PUZZLE / SLOT
    pad.verify_file(EDITOR, 'NekoPad2.exe')
    pad.verify_file('Installed/Game.exe', 'Game.exe')
    game_sha = sha((game.root / 'Game.exe').read_bytes())
    ref = json.loads((MEDIA / 'lantern/reference.json').read_bytes())
    require(game_sha == ref['fixture']['binaries']['x86']['Game.exe'], 'Unexpected x86 game')
    require(ENTRY.read_text() == DESKTOP and output('pgrep', '-u', '1000', '-x', 'xfce4-session'), 'No Xfce shortcut')
    seen = dict(uid=os.getuid(), network=sorted(os.listdir('/sys/class/net')), kernel=output('uname', '-r'),
                desktop='xfce', wine=output('pacman', '-Q', 'wine'), wine_binary=output('wine', '--version'),
                ntsync=output('pacman', '-Q', 'ntsync-autoload'), profiles=[j.profile for j in jobs],
                before_document=sha(doc.read_bytes()), before_save=sha(save.read_bytes()))
    fault = stage == 'damaged'
    if fault:
        # Only the disposable negative-control disk is damaged. The application
        # itself must return the Win32 error when reading this particular file.
        require(save.is_file() and save.resolve() == save and save.stat().st_nlink == 1,
                'Fault target is not the independent test save')
        save.write_bytes(b'Not a valid Lantern save\n')
    seen['open_save'] = use_data(game, stage + '-open', 'Game.exe', '--verify', 72 if fault else 0)
    active = {}
    if not fault:
        if stage == 'candidate':
            install(fresh('x64'))
            use_data(game, 'next', 'Game.exe', '--second')
        orbit = use_data(pad, stage + '-orbit', 'Installed/Game.exe', '--verify')
        require('standard::content-type: text/plain' in output('gio', 'info', '-a', 'standard::content-type', str(doc))
                and output('gio', 'mime', 'text/plain').splitlines()[0].endswith(': ' + ENTRY.name),
                'Document association lost')
        seen.update(editor_image=sha((pad.root / EDITOR).read_bytes()), puzzle_image=game_sha,
                    orbit_save=sha((PROJECT / SAVE).read_bytes()), orbit_open=orbit,
                    shortcut=ENTRY.name, association='text/plain', profile_version=version)
        for method in ('menu', 'association'):
            seen[method + '_exit'] = activate(pad, version, stage, method)
            seen[method + '_write'] = True
        checked = use_data(game, stage + '-final', 'Game.exe', '--verify')
        seen.update(after_document=sha(doc.read_bytes()), after_save=sha(save.read_bytes()),
                    verify_save=checked)
        active = {j.arch: save_state(j, version, stage) for j in jobs}
    else:
        game.finish(version)
    if version == SECOND:
        seen['registry_preserved'] = prior == {j.arch: settings(prefix(j, FIRST)) for j in jobs}
    else:
        seen['registry_preserved'] = (all(not prefix(j, SECOND).parent.exists() for j in jobs) and
                                      all(active[k]['canary'] == prior[k]['canary'] for k in prior))
    print('NEKO_REVIEW_RESULT', json.dumps(dict(stage=stage, observations=seen, previous=prior, active=active,
          boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()), separators=(',', ':')), flush=True)


if __name__ == '__main__':
    require(os.getuid() == 1000 and Path.home() == HOME and os.listdir('/sys/class/net') == ['lo']
            and SAVES.is_mount() and SAVES.stat().st_uid == 1000 and Path('/mnt/review.py').samefile(__file__),
            'An offline test image and test data partition are required')
    if sys.argv[1] == 'open':
        open_document(sys.argv[2:])
    else:
        stage, = sys.argv[1:]
        review(stage)
