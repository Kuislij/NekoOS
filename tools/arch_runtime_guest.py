"""Disposable, offline game seat. Never execute the runtime from a user's Steam library."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess as sp
import sys
import time
import zipfile

from arch_steam_guest import DATA, HOME, Failure, active, call, check, plan, running, save, wait

GRAPHICS = Path('/usr/local/lib/nekoos/graphics')
RUNTIME = HOME / 'SteamLinuxRuntime_sniper'
RUN = RUNTIME / 'run'
GAME = HOME / 'openttd-15.3-linux-generic-amd64'
EXECUTABLE = GAME / 'openttd'
SAVES = HOME / '.local/share/openttd/save'


def digest(path, size=None):
    info = path.lstat()
    check(stat.S_ISREG(info.st_mode) and path == path.resolve() and 0 < info.st_size <= 200_000_000
          and (size is None or info.st_size == size), 'file')
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def prepare(expected, first):
    # The four pinned inputs are regular files in the root of the fresh HOME volume.
    # No software is installed as root in the VM. Leave game and runtime separate.
    for name, entry in expected['inputs'].items():
        check(digest(HOME.parent / name, entry['size']) == entry['sha256'], 'archive')
    if first:
        for folder, archive in ((RUNTIME, 'runtime'), (GAME, 'game')):
            check(not os.path.lexists(folder), 'profile')
            call('/usr/bin/tar', '--no-same-owner', '-xJf', HOME.parent / archive, '-C', HOME, timeout=100)
        for key in ('graphics', 'sound'):
            with zipfile.ZipFile(HOME.parent / key) as archive:
                item, = archive.infolist()
                record = expected['bases'][item.filename]
                check(item.file_size == record['size'] and Path(item.filename).name == item.filename, 'bases')
                with (GAME / 'baseset' / item.filename).open('xb') as f:
                    f.write(archive.read(item))
    for name, record in expected['bases'].items():
        check(digest(GAME / 'baseset' / name, record['size']) == record['sha256'], 'bases')
    for name, value in expected['valve'].items():
        check(digest(RUNTIME / name) == value, 'valve')
    check(digest(EXECUTABLE) == expected['program'], 'game')
    for name, value in expected['helpers'].items():
        src, dst = GRAPHICS / name, HOME / name
        check(digest(src) == value, 'helper')
        if first:
            with src.open('rb') as original, dst.open('xb') as copy:
                shutil.copyfileobj(original, copy)
            dst.chmod(0o700)
        check(digest(dst) == value, 'helper')


def inspect_runtime(version, inside):
    tool = RUNTIME / 'pressure-vessel/bin/steam-runtime-system-info'
    prefix = [RUN, '--'] if inside else []
    # Only retain the whitelisted fields. In particular do not save messages, paths,
    # environment or device UUIDs from the system information program.
    report = json.loads(call(*prefix, tool, '--no-libraries', timeout=100))
    origin = report['container']
    if inside:
        check(origin['type'] == 'pressure-vessel' and origin['host']['os-release']['id'] == 'nekoos'
              and report['runtime']['version'] == version, 'container')
    else:
        check(origin['type'] == 'none' and origin['bubblewrap_ok'] is True, 'desktop')
    result = {'context': origin['type'], 'version': version if inside else None, 'checks': {}}
    for bits, arch in (('32', 'i386-linux-gnu'), ('64', 'x86_64-linux-gnu')):
        info = report['architectures'][arch]
        check(info['can-run'] is True, 'abi')
        for label, key in (('opengl', 'glx/gl'), ('vulkan', 'x11/vulkan')):
            item = info['graphics-details'][key]
            check(item.get('exit-status', 0) == 0 and not item.get('terminating-signal'), 'draw')
            result['checks'][label + bits] = dict(renderer=item['renderer'], version=item['version'],
                                                  issues=item.get('issues', []))
    return result


def foreground(exe):
    pid = call('xdotool', 'getactivewindow', 'getwindowpid')
    check(pid.isdecimal() and len(pid) <= 8, 'focus')
    proc = Path('/proc') / pid
    check(proc.stat().st_uid == 1000 and os.readlink(proc / 'exe') == str(exe), 'task')
    check(os.readlink(proc / 'ns/mnt') != os.readlink('/proc/self/ns/mnt')
          and 'VARIANT_ID="com.valvesoftware.steamruntime.platform-amd64_i386-sniper"'
          in (proc / 'root/usr/lib/os-release').read_text().splitlines(), 'namespace')
    return proc


def measure(frames, system, bits, api):
    program = HOME / ('probe32' if bits == 32 else 'probe')
    label = 'OpenGL' if api == 'opengl' else 'Vulkan'
    expected = f'Пробел или щелчок   ·   {label} {bits} бит'
    with sp.Popen([RUN, '--', program, '--render', api, '--interactive'], cwd=HOME, stdin=sp.DEVNULL,
                  stdout=sp.PIPE, stderr=sp.DEVNULL) as proc:
        try:
            wait(lambda: active() == expected or proc.poll() is not None, 45, 'focus', .06)
            check(proc.poll() is None, 'render')
            foreground(program)
            # Keyboard and pointer events must come from the virtual monitor.
            raw, _ = proc.communicate(timeout=50)
        finally:
            if proc.poll() is None:
                proc.terminate()
    return frames.parse(raw.decode('utf-8'), proc.returncode, bits, api, True, system)


def stored(slot):
    path = SAVES / (slot + '.sav')
    check(path.is_file() and path.stat().st_uid == 1000 and 1024 < path.stat().st_size < 16 * 1024**2, 'save')
    return dict(size=path.stat().st_size, sha256=digest(path))


def session(first):
    old = None if first else stored('northroad')
    check(not (SAVES / 'onward.sav').exists() and (not first or not SAVES.exists()), 'save')
    with sp.Popen([RUN, '--', EXECUTABLE, '-m', 'null'], cwd=GAME, stdin=sp.DEVNULL,
                  stdout=sp.DEVNULL, stderr=sp.DEVNULL) as game:
        try:
            wait(lambda: active() == 'OpenTTD 15.3' or game.poll() is not None, 45, 'launch', .1)
            check(game.poll() is None, 'play')
            proc = foreground(EXECUTABLE)
            # Verify a real process in the runtime and a device opened by the game itself.
            libraries = sorted({Path(line.split()[-1]).name for line in (proc / 'maps').read_text().splitlines()
                                if 'libgallium-' in line or 'libGLX_mesa.' in line or 'libvulkan_lvp.' in line})
            nodes = sorted({name for link in (proc / 'fd').iterdir()
                            if (name := os.path.realpath(link)).startswith('/dev/dri/')})
            save('playing')
            code = game.wait(timeout=210)
        finally:
            if game.poll() is None:
                game.terminate()
    check(code == 0 and not running('openttd'), 'close')
    initial = stored('northroad')
    check(first or old == initial, 'changed')
    files = {'northroad': initial}
    if not first:
        files['onward'] = stored('onward')
    return dict(files=files, libraries=libraries, nodes=nodes, code=code, container=True)


def exercise(phase):
    check(phase in ('intel', 'nvidia') and os.getuid() == os.geteuid() == 1000
          and Path('/usr/share/nekoos/steam-profile').is_file() and not DATA.exists()
          and os.listdir('/sys/class/net') == ['lo'] and not running('steam')
          and not running('steamwebhelper'), 'identity')
    check(call('xdotool', 'getdisplaygeometry') == '1280 800', 'geometry')
    with zipfile.ZipFile('/home/qa.py') as bundle:
        expected = json.loads(bundle.read('expected.json'))
    first = phase == 'intel'
    state = plan()
    check(state['cpu'] and state['writable'] and state['launcher'] and not state['client'], 'client')
    save('install', phase=phase, libraries=state['libraries'])
    prepare(expected, first)
    save('system', direct=inspect_runtime(expected['version'], False))
    save('runtime', inside=inspect_runtime(expected['version'], True))
    sys.path.insert(0, str(GRAPHICS))
    import frames
    system = frames.context()
    output = [measure(frames, system, bits, api) for bits, api in frames.CASES]
    save('frames', cases=output, system=system)
    result = session(first)
    check(not DATA.exists() and not running('steam') and os.listdir('/sys/class/net') == ['lo'], 'client')
    save('done', game=result)


def main():
    os.umask(0o077)
    try:
        exercise(sys.argv[1])
    except Failure as err:
        save('failed', error=str(err))
    except Exception:
        spot = sys.exc_info()[2]
        while spot.tb_next and spot.tb_next.tb_frame.f_code.co_filename == __file__:
            spot = spot.tb_next
        save('failed', error='unexpected', line=spot.tb_lineno)
    finally:
        call('sync', timeout=30)
        call('xfce4-session-logout', '--halt', optional=True)


if __name__ == '__main__' and Path(sys.argv[0]) == Path('/home/qa.py') and Path.home() == HOME:
    main()
