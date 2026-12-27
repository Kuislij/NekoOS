#!/usr/bin/env python3
"""Real GTK + Thunar on a disposable disk. No unapproved EXE in the graphical scenario."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

sys.path.insert(0, '/mnt')
from exercise import MEDIA, SAVE, event, output, require, sha

HOME = Path.home()
FILES = HOME / 'Downloads/Neko  Игра'
GAME = FILES / 'Game.exe'
STATE = HOME / '.neko-windows'
CHECK = HOME / 'viewer-check'
TOOL = '/usr/local/bin/neko'
VIEWER = '/usr/local/bin/neko-windows-open'
MIME = 'application/vnd.microsoft.portable-executable'
ASSOCIATION = HOME / '.config/mimeapps.list'
DESKTOP = 'neko-windows-open.desktop'
REF = json.loads((MEDIA / 'reference.json').read_bytes())
CANCEL = 'Запуск Windows-программы'
UNKNOWN = 'Сведения о файле Windows'
WINDOW = 'Orbit Tiles 1.0'


def read_plan(path, *args):
    result = json.loads(output(TOOL, 'plan', '--json', '--', str(path), *args))
    require(result['schema'] == 1 and not result['isolated'] and not result['automatic_download']
            and not result['windows_guest'] and result['arguments'] == list(args), 'Plan contract changed')
    return result


def selection():
    return subprocess.check_output(['gio', 'mime', MIME], env=dict(os.environ, LC_ALL='C.UTF-8'),
                                   timeout=10, encoding='utf-8').splitlines()[0]


def check_no_effect():
    require(not STATE.exists() and not (FILES / SAVE).exists(), 'Unexpected execution before consent')
    require(selection() == (CHECK / 'previous').read_text(), 'Selection changed during inspection')


def missing():
    FILES.mkdir(parents=True)
    CHECK.mkdir()
    (FILES / '.neko-test-root').write_bytes(b'NekoOS QA 1')
    shutil.copyfile(MEDIA / 'x64/kit/Game.exe', GAME)
    (CHECK / 'previous').write_text(selection())
    if ASSOCIATION.exists():
        shutil.copyfile(ASSOCIATION, CHECK / 'mime.original')
    choice = read_plan(GAME)
    require(choice['verified_build'] and not choice['runtime_available'] and not choice['can_launch']
            and choice['confirmation'] is None, 'Absent runtime should prevent execution')
    check_no_effect()
    (CHECK / 'missing').write_text(choice['sha256'])


def reject(token, path, *args):
    run = subprocess.run([TOOL, 'launch', '--accept', token, '--', str(path), *args],
                         stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
    require(run.returncode == 125 and run.stderr and not run.stdout, 'Stale token was accepted')
    check_no_effect()


def negative_checks(facts):
    # Package installation may register Wine's desktop file. Compare the
    # viewer with the actual post-install default, before it inspects a file.
    (CHECK / 'previous').write_text(selection())
    plan = read_plan(GAME)
    require(plan['can_launch'] and plan['verified_build'] and plan['runtime'] == 'wine-11.18-1'
            and plan['kind'] == 'portable' and plan['sha256'] == (CHECK / 'missing').read_text(), 'Unknown game')
    sample = CHECK / 'Game.exe'
    shutil.copyfile(GAME, sample)
    token = read_plan(sample)['confirmation']
    sample.chmod(0o600 if (sample.stat().st_mode & 0o077) else 0o640)
    reject(token, sample)
    token = read_plan(sample)['confirmation']
    reject(token, sample, '--save')
    reject(token, GAME)
    shutil.copyfile(MEDIA / 'x86/kit/Game.exe', sample)
    reject(token, sample)
    copied = read_plan(sample)
    require(copied['machine'] == 'x86' and copied['sha256'] != plan['sha256']
            and copied['profile'] != plan['profile'] and copied['can_launch'], 'Confused equal filenames')
    renamed = CHECK / 'Программа без названия.EXE'
    shutil.copyfile(GAME, renamed)
    candidate = read_plan(renamed)
    require(candidate['can_launch'] and candidate['name'] == plan['name'], 'File name was used as identity')
    disguised = CHECK / 'Setup.msi'
    shutil.copyfile(GAME, disguised)
    info = read_plan(disguised)
    require(info['format'] == 'pe-gui' and not info['suffix_matches'] and not info['can_launch'], 'Mismatched type')
    installer = read_plan(MEDIA / 'x64/kit/Setup.exe')
    require(installer['kind'] == 'installer' and not installer['can_launch'], 'Unapproved installer')
    versions = [read_plan(MEDIA / 'x86/kit' / file)['version'] for file in ('NekoPad.exe', 'NekoPad2.exe')]
    require(versions == ['1.0', '1.1'], 'Application version not distinguished')
    for arch in ('x86', 'x64'):
        package = read_plan(MEDIA / 'runner' / f'notice-{arch}.msi')
        require(package['format'] == 'msi' and package['kind'] == 'installer' and package['machine'] == arch
                and not package['can_launch'] and not package['verified_build'], 'Unsupported MSI decision')
    sample.write_bytes(b'MZ' + bytes(8))
    require(read_plan(sample)['format'] == 'invalid', 'Truncated file was classified incorrectly')
    with sample.open('wb') as sparse:
        sparse.truncate(1024 * 1024 * 1024)
    require(read_plan(sample)['format'] == 'too-large', 'Unexpected handling of 1 GiB sparse file')
    link = CHECK / 'link.exe'
    link.symlink_to(GAME)
    pipe = CHECK / 'pipe.exe'
    os.mkfifo(pipe)
    for path in (link, pipe):
        proc = subprocess.run([TOOL, 'plan', '--json', '--', str(path)], capture_output=True, timeout=4)
        require(proc.returncode == 125 and not proc.stdout, 'Expected a direct regular file')
    sample.write_bytes(GAME.read_bytes() + b'new build')
    unknown = read_plan(sample)
    require(not unknown['verified_build'] and not unknown['can_launch'] and unknown['kind'] == 'unknown'
            and unknown['confirmation'] is None and unknown['format'] == 'pe-gui', 'Trusted an unknown build')
    check_no_effect()
    with subprocess.Popen([VIEWER, str(sample)], stdin=subprocess.DEVNULL) as dialog:
        try:
            focus(UNKNOWN)
            print('NEKO_UNKNOWN_DIALOG', flush=True)
            require(dialog.wait(timeout=45) == 0, 'Unknown dialog did not close')
        finally:
            if dialog.poll() is None:
                dialog.terminate()
    check_no_effect()
    facts.update(no_runtime=True, same_name=True, new_version=True, unknown=True, damaged=True, oversized=True,
                 mismatch=True, symlink=True, fifo=True, no_launch=True, denied_after_change=True,
                 denied_after_chmod=True, renamed=True, x86=True, installer=True, stale_token=True, msi=['x86', 'x64'])
    output('gio', 'mime', MIME, DESKTOP)
    require(selection().endswith(DESKTOP), 'Expected the disposable user handler')


def restore():
    require(selection().endswith(DESKTOP), 'Lost the chosen handler')
    if (CHECK / 'mime.original').is_file():
        shutil.copyfile(CHECK / 'mime.original', ASSOCIATION)
    else:
        ASSOCIATION.unlink()
    require(selection() == (CHECK / 'previous').read_text(), 'Could not restore user association')


def wait_for(predicate, seconds=45):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.2)
    print(output('wmctrl', '-lx'), flush=True)
    raise RuntimeError('Timed out waiting for desktop action')


def find(title):
    for line in output('wmctrl', '-l').splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4 and parts[3].startswith(title):
            return parts[0]
    return None


def focus(title, seconds=45):
    window = wait_for(lambda: find(title), seconds)
    output('xdotool', 'windowactivate', '--sync', window)
    time.sleep(0.5)
    require(int(output('xdotool', 'getactivewindow')) == int(window, 16), 'Window was not active')
    return window


def double_click():
    window = focus(FILES.name)
    output('xdotool', 'key', '--clearmodifiers', 'ctrl+1')
    time.sleep(0.5)
    # The first icon is the EXE. The save folder sorts ahead of it after reboot.
    x = 380 if (FILES / SAVE).is_file() else 245
    output('xdotool', 'mousemove', '--window', window, str(x), '110')
    time.sleep(0.4)
    output('xdotool', 'click', '--repeat', '2', '--delay', '100', '1')
    return focus(CANCEL, 20)


def exercise_game(stage, facts):
    plan = read_plan(GAME)
    require(plan['can_launch'] and not os.access(GAME, os.X_OK) and selection().endswith(DESKTOP),
            'Wrong association, executable bit or application')
    require(plan['sha256'] == REF['fixture']['binaries']['x64']['Game.exe'], 'Unexpected game')
    save = FILES / SAVE
    profile = STATE / ('named-' + plan['profile']) / plan['runtime']
    subprocess.run(['thunar', '--new-window', str(FILES)], check=True, timeout=15)
    window = focus(FILES.name)
    output('wmctrl', '-i', '-r', window, '-e', '0,60,65,650,510')
    time.sleep(1)
    if stage == 'install':
        require(not STATE.exists(), 'Folder view created a profile')
        double_click()
        print('NEKO_CANCEL_DIALOG', flush=True)
        wait_for(lambda: not find(CANCEL))
        require(not STATE.exists() and not save.exists() and selection().endswith(DESKTOP), 'Cancel changed state')
        facts.update(cancel=True)
    else:
        require(save.is_file() and (profile / 'prefix/system.reg').is_file(), 'State missing after restart')
    double_click()
    print('NEKO_LAUNCH_DIALOG', flush=True)
    wid = focus(WINDOW, 150)
    exe = Path('/proc', output('xdotool', 'getwindowpid', wid), 'exe').resolve(strict=True)
    require(exe.is_relative_to('/usr') and 'wine' in exe.name, 'Unexpected game loader')
    output('wmctrl', '-i', '-r', wid, '-e', '0,695,205,-1,-1')
    print('NEKO_GAME_READY', flush=True)
    if stage == 'install':
        wait_for(lambda: find(WINDOW + ' · Сохранено'))
    wait_for(lambda: save.is_file() and sha(save.read_bytes()) == REF['samples']['x64']['save_sha256'])
    time.sleep(0.4)
    print('NEKO_GAME_VERIFIED', flush=True)
    wait_for(lambda: not find(WINDOW))
    wait_for(lambda: profile.is_dir() and not list(profile.glob('request-*')))
    if stage == 'reopen':
        result = subprocess.run([TOOL, 'run', '--profile', plan['profile'], '--cwd', str(FILES),
                                 str(GAME), '--verify'], capture_output=True, timeout=120)
        require(result.returncode == 0 and not result.stdout and not result.stderr, 'Game could not load its save')
        restore()
        facts.update(association_restored=True)
    facts.update(game=sha(save.read_bytes()), profile=plan['profile'], original=sha(GAME.read_bytes()),
                 double_click=True, no_chmod=True, loaded=True, loader=str(exe))


def archive(phase):
    source = MEDIA / 'runner/7za.exe'
    if not source.exists():
        return None
    target = CHECK / '7za.exe'
    if phase == 'install':
        shutil.copyfile(source, target)
    expected = 'c136b1467d669a725478a6110ebaaab3cb88a3d389dfa688e06173c066b76fcf'
    require(sha(target.read_bytes()) == expected and not os.access(target, os.X_OK), 'Unexpected historical file')
    entry = 'Тест 01.txt'
    data = 'Архив NekoOS • повторный вход'.encode('utf-8')
    location = CHECK / 'Recovery'
    def run(*args):
        process = subprocess.run([TOOL, 'run', '--profile', 'archive-920', '--cwd', str(CHECK),
                                  str(target), *args], input=b'', capture_output=True, timeout=160)
        require(process.returncode == 0 and b'7-Zip' in process.stdout and b'9.20' in process.stdout,
                f'Archive operation failed {process.returncode} {process.stderr[:96]!r}')
    if phase == 'install':
        (CHECK / entry).write_bytes(data)
        run('a', '-t7z', 'document.7z', entry)
        run('t', 'document.7z')
    else:
        require(not location.exists(), 'Old extraction exists')
        run('x', 'document.7z', '-oRecovery')
        require((location / entry).read_bytes() == data and (CHECK / entry).read_bytes() == data,
                'Historical program lost the Unicode file')
    return expected


def main():
    phase = sys.argv[1]
    require(os.getuid() == 1000 and set(os.listdir('/sys/class/net')) == {'lo'}, 'Expected offline QA session')
    if phase == 'missing':
        missing()
        return
    require(phase in ('install', 'reopen'), 'Unknown desktop test')
    facts = {'offline': True}
    if phase == 'install':
        negative_checks(facts)
    exercise_game(phase, facts)
    facts['archive'] = archive(phase)
    event(**facts)


if __name__ == '__main__':
    main()
