"""Integration checks inside the disposable offline Xfce guest. No real user files."""
import contextlib
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import resource
import shutil
import signal
import ssl
import subprocess
import sys
import tempfile
import threading
import time

HOME = Path('/home/neko')
BUNDLE = Path('/mnt/packages')
MEDIA = BUNDLE / 'media'
NEKO = '/usr/local/bin/neko'
DOWNLOADS = HOME / 'Downloads/Мои программы  QA'
X64, X86 = 'neko-pad-x64', 'neko-pad-x86'
DATA = HOME / '.local/share/nekoos/qa-apps'
ROOT = DATA / X64
MENU = HOME / '.local/share/applications'
DOC = ROOT / 'documents/Мои проекты/Тест 01.txt'
ORIGINAL = 'NekoOS • Привет, мир!'
EDITED = ORIGINAL + ' 025'
V1 = DOWNLOADS / 'Setup.exe'
V2 = DOWNLOADS / 'Обновление  2.exe'
MSI = DOWNLOADS / 'Установка  x86.msi'
TLS = HOME / 'qa-tls'
BOOT = Path('/proc/sys/kernel/random/boot_id')
ALLOWED = ('Pad-x64-1.msi', 'Pad-x64-2.msi', 'NekoSupport.dll')


def require(test, reason):
    if not test:
        raise RuntimeError(reason)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def package_view(root, *, previous=False):
    """Observe the running desktop package through /proc/PID/root."""
    db = Path('/var/lib/pacman/local')
    local = root / 'var/lib/pacman/local'
    if previous:
        require(os.path.samefile(local, db)
                and os.path.samefile(root / 'etc/pacman.d/mirrorlist', '/etc/pacman.d/mirrorlist')
                and os.path.samefile(root / 'etc/pacman.conf', '/etc/pacman.conf'),
                'Unexpected package view for the earlier component')
        return
    records = ('wine-11.18-1', 'ntsync-autoload-1-1')
    require(set(os.listdir(local)) == {'ALPM_DB_VERSION', *records}
            and os.listdir(local.parent) == ['local']
            and all(os.path.samefile(local / name / 'desc', db / name / 'desc') for name in records)
            and (root / 'etc/pacman.conf').read_bytes() == b'[options]\nArchitecture = auto\n'
            and not (root / 'etc/pacman.d').exists(),
            'Unexpected pacman configuration or packages visible from the application')


def preview(name):
    time.sleep(.45)
    print('NEKO_SETUP_PREVIEW', name, flush=True)
    time.sleep(1.6)


class Source(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        name = self.path[1:]
        if self.path != '/' + name or name not in ALLOWED:
            self.send_error(404)
            return
        data = (MEDIA / name).read_bytes()
        self.server.requests.append([name, self.server.fault])
        self.send_response(200)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        if self.server.fault == 'cut':
            data = data[:len(data) // 2]
        elif self.server.fault == 'corrupt':
            data = b'?' + data[1:]
        self.wfile.write(data)


@contextlib.contextmanager
def local_https():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(TLS / 'server.crt', TLS / 'server.key')
    (TLS / 'server.key').unlink()
    (TLS / 'server.crt').unlink()
    TLS.rmdir()
    with ThreadingHTTPServer(('127.0.0.1', 28443), Source) as server:
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        server.fault = 'ok'
        server.requests = []
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(10)


def call(*args, expected=0, **kwargs):
    proc = subprocess.run([NEKO, *args], capture_output=True, timeout=360, stdin=subprocess.DEVNULL, **kwargs)
    require(proc.returncode == expected, f'{args[:2]} exit {proc.returncode} {proc.stderr[-900:].decode(errors="replace")}')
    if expected:
        require(not proc.stdout, 'Unexpected success response')
        return proc.stderr.decode()
    return json.loads(proc.stdout)


def plan(file, **kwargs):
    return call('setup', 'plan', '--', file, **kwargs)


def apply(file, info=None):
    info = info or plan(file)
    require(info['confirmation'] and not info['reason'], f'Not installable {info["reason"]}')
    consent = info['requirements']['consent']
    option = ('--allow-component', consent['sha256']) if consent else ()
    return ('setup', 'apply', '--accept', info['confirmation'], *option, '--', file)


def show(app=X64):
    return call('app', 'show', app)


def action(name, app=X64):
    review = call('app', 'plan', name, app)
    require(review['keep_documents'] is True and review['id'] == app and review['action'] == name,
            'Invalid management plan')
    return ('app', name, '--accept', review['confirmation'], app)


def manage(name, app=X64):
    return call(*action(name, app))


def entry(app):
    return MENU / f'neko-qa-{app}.desktop'


def state(current, previous=None, pending=None, app=X64):
    data = show(app)
    menus = list(MENU.glob(f'neko-qa-{app}*.desktop'))
    require((data['current'], data['previous'], (data['pending'] or {}).get('phase')) == (current, previous, pending)
            and data['menu'] == bool(current) and menus == ([entry(app)] if current else []),
            f'Unexpected selection or shortcuts {data}')
    if current:
        subprocess.run(['desktop-file-validate', entry(app)], check=True)
    return data


def wait_for(predicate, reason, seconds=38):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(.15)
    raise RuntimeError(reason)


def x(*args, env=None, optional=False):
    p = subprocess.run(['xdotool', *args], capture_output=True, env=env, timeout=8)
    if p.returncode and optional:
        return None
    require(p.returncode == 0, 'Xfce input failed ' + str(args) + ' ' + repr(p.stderr[-120:]))
    return p.stdout.decode().strip()


def display(app):
    paths = list((DATA / app).glob('.session-*/authority'))
    if len(paths) == 1:
        return dict(os.environ, DISPLAY=':101' if app == X64 else ':102', XAUTHORITY=str(paths[0]))


def editor_window(app, title):
    def locate():
        env = display(app)
        if env:
            ids = x('search', '--onlyvisible', '--name', title, env=env, optional=True)
            if ids:
                require(len(ids.split()) == 1, 'Duplicate application window')
                return env, ids
    env, handle = wait_for(locate, 'Missing ' + title, 80)
    outer = focus_frame()
    return env, handle, outer


def focus_frame(*, packaged=False):
    outer = wait_for(lambda: x('search', '--onlyvisible', '--class', '^NekoWindow$', optional=True),
                     'Missing Xfce application frame', 10)
    require(len(outer.split()) == 1, 'Duplicate Xfce window')
    x('windowactivate', '--sync', outer)
    time.sleep(.25)
    require(x('getactivewindow') == outer, 'Xfce did not focus the application')
    focused = x('getwindowfocus', '-f')
    expected = 'NekoOS' if packaged else 'NekoOS QA Project'
    title = x('getwindowname', focused, optional=True)
    require(focused != outer and title == expected,
            f'Focus was not delivered to the nested application, expected {expected!r}, found {title!r}')
    return outer


def wait_idle(app):
    wait_for(lambda: not list((DATA / app).glob('.session-*')), 'Wine session not released', 35)


def wizard(file, mode, companion=None):
    args = apply(file)
    print('NEKO_SETUP_WIZARD', mode, flush=True)
    with subprocess.Popen([NEKO, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            version = '1.0' if file == V1 else '1.1'
            env, handle, outer = editor_window(X64, '^NekoPad ' + version + ' Setup$')
            require(proc.poll() is None, 'Installer terminated unexpectedly')
            if companion:
                companion()
                require(proc.poll() is None and x('getwindowname', handle, env=env) == 'NekoPad ' + version + ' Setup',
                        'Concurrent launch disturbed setup')
                require(focus_frame() == outer, 'Installer frame was replaced')
            if mode != 'cancel':
                preview(mode)
            x('key', '--clearmodifiers', 'Escape' if mode == 'cancel' else 'Return')
            wait_for(lambda: not x('search', '--onlyvisible', '--name', '^NekoPad ' + version + ' Setup$',
                                   env=env, optional=True), 'The installer did not receive the answer', 7)
            out, err = proc.communicate(timeout=300)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(10)
    require(proc.returncode == 0, f'Setup failed {err.decode(errors="replace")[-950:]}')
    return json.loads(out)


def launch(app, version, shot=None, save=False, capture=preview):
    print('NEKO_SETUP_LAUNCH', app, version, flush=True)
    subprocess.run(['gtk-launch', entry(app).stem], check=True, timeout=12, stdout=subprocess.DEVNULL)
    env, wid, outer = editor_window(app, '^NekoPad ' + version + ' .*Тест 01.txt$')
    if save:
        x('mousemove', '--window', outer, '120', '80', 'click', '1')
        x('key', '--clearmodifiers', 'ctrl+End', 'space', '0', '2', '5')
        x('mousemove', '--window', outer, '525', '237', 'click', '1')
        wait_for(lambda: DOC.read_text() == EDITED, 'NekoPad did not save the modified document', 6)
        require('Сохранено' in x('getwindowname', wid, env=env), 'No save acknowledgement')
    if shot:
        capture(shot)
    x('key', 'alt+F4')
    wait_idle(app)
    if app == X64:
        require(DOC.read_text() == EDITED, 'Lost or overwritten document')


def interrupt_write():
    # A real short write while copying an MSI, without filling a filesystem.
    def limit_file():
        resource.setrlimit(resource.RLIMIT_FSIZE, (8192, 8192))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    args = apply(MSI)
    p = subprocess.run([NEKO, *args], preexec_fn=limit_file, capture_output=True, timeout=15)
    partial = DATA / X86 / 'stage/media/Program.msi'
    require(p.returncode in (125, -signal.SIGXFSZ) and partial.stat().st_size == 8192 < MSI.stat().st_size,
            'Did not stop during copy')
    state(None, pending='preparing', app=X86)
    require(manage('recover', X86)['result'] == 'recover' and not partial.exists(), 'Partial MSI retained')
    return p.returncode


def interrupt_check():
    # Stop the real controller after Wine has started in the new session.
    with subprocess.Popen([NEKO, *action('resume')], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            def started():
                dirs = list(ROOT.glob('.session-*/home'))
                return any(list(d.glob('**/drive_c')) for d in dirs)
            wait_for(started, 'Did not start verification', 60)
            require(show()['pending']['phase'] == 'checking', 'Wrong interruption point')
            proc.kill()
            proc.communicate(timeout=25)
            require(proc.returncode == -signal.SIGKILL, 'No forced stop')
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(10)
    wait_idle(X64)
    state('1.0', pending='checking')
    require(manage('recover')['result'] == 'recover', 'No recovery after first run')
    state('1.0')
    require(not (ROOT / 'stage').exists() and DOC.read_text() == EDITED, 'Invalid first-run recovery')


def companion():
    game = DOWNLOADS / 'Game.exe'
    p = call('plan', '--json', '--', game)
    require(p['can_launch'] and p['kind'] == 'portable' and p['name'] == 'Orbit Tiles', 'No portable launch')
    require('запущены' in call('app', 'open', X64, expected=125), 'Install lock failed')
    with subprocess.Popen([NEKO, 'launch', '--accept', p['confirmation'], '--', game]) as proc:
        try:
            window = wait_for(lambda: x('search', '--onlyvisible', '--name', '^Orbit Tiles 1.0$', optional=True),
                              'No independent game window', 50)
            x('windowactivate', '--sync', window)
            x('key', '--clearmodifiers', 'Right', 'Right', 'Down', 's')
            save = DOWNLOADS / 'Мои проекты/Orbit.sav'
            wait_for(lambda: save.exists() and save.read_bytes() == b'Orbit Tiles 1.0\n2 1\n', 'No game save')
            x('key', 'alt+F4')
            require(proc.wait(18) == 0, 'Game launch failed')
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(10)


def inspect():
    DOWNLOADS.mkdir(parents=True)
    (DOWNLOADS / '.neko-test-root').write_bytes(b'NekoOS QA 1')
    for src, dst in ((MEDIA / 'Setup1.exe', V1), (MEDIA / 'Setup2.exe', V2),
                     (MEDIA / 'Pad-x86-1.msi', MSI), (Path('/mnt/x64/kit/Game.exe'), DOWNLOADS / 'Game.exe')):
        shutil.copyfile(src, dst)
    p = plan(V1)
    req = p['requirements']
    require(p['publisher'] == 'NekoOS QA' and p['architecture'] == 'x64' and p['kind'] == 'exe'
            and p['action'] == 'install' and p['version'] == '1.0' and req['license_action'] == 'review-component'
            and req['consent']['sha256'] == digest(MEDIA / 'NekoSupport.dll') and req['consent']['notice']
            and req['runtime_available'] and req['runtime'] == 'wine-11.18-1' and req['space_ok']
            and not req['network_for_application'] and not req['windows_guest'] and not req['remote']
            and req['free_bytes'] >= req['required_bytes'] > req['program_bytes'] > 0
            and req['download_bytes'] == sum((MEDIA / name).stat().st_size for name in ALLOWED[::2])
            and [part['name'] for part in req['components']] == list(ALLOWED[::2])
            and all(part['architecture'] == 'x64' and not part['cached']
                    and part['sha256'] == digest(MEDIA / part['name']) for part in req['components']),
            f'Unexpected package requirements {p}')
    m = plan(MSI)
    require(m['architecture'] == 'x86' and m['kind'] == 'msi' and m['requirements']['download_bytes'] == 0
            and m['requirements']['components'] == [], 'Wrong direct MSI dependencies')
    small = HOME / 'qa-small'
    limit = plan(V1, env=dict(os.environ, HOME=str(small)))
    require(limit['confirmation'] is None and not limit['requirements']['space_ok']
            and limit['requirements']['free_bytes'] <= 32 * 2**20, 'Small disk not detected')
    call(*apply(V1, p), expected=125, env=dict(os.environ, HOME=str(small)))
    require(not list(small.iterdir()), 'Setup wrote to full disk')
    stale = apply(V1, p)
    reason = call('setup', 'apply', '--accept', p['confirmation'], '--', V1, expected=125)
    require('отдельный компонент' in reason, 'No separate consent')
    call('setup', 'apply', '--accept', p['confirmation'], '--allow-component', '0' * 64, '--', V1, expected=125)
    V1.write_bytes(V2.read_bytes())
    call(*stale, expected=125)
    V1.write_bytes(b'unknown')
    call('setup', 'plan', '--', V1, expected=125)
    V1.write_bytes((MEDIA / 'Setup1.exe').read_bytes())
    call(*stale, expected=125)
    require(not DATA.exists() and not entry(X64).exists(), 'Unexpected write before acceptance')
    return dict(download=req['download_bytes'], required=req['required_bytes'], free=req['free_bytes'],
                small=limit['requirements']['free_bytes'], program=req['program_bytes'])


def install():
    print('NEKO_SETUP_CASE inspection', flush=True)
    measurements = inspect()
    print('NEKO_SETUP_CASE interrupted-write', flush=True)
    code = interrupt_write()
    require(call(*apply(MSI))['result'] == 'installed', 'x86 MSI not installed')
    state('1.0', app=X86)
    launch(X86, '1.0')
    before = BOOT.read_bytes()
    with local_https() as server:
        for fault, text in (('cut', 'HTTPS'), ('corrupt', 'SHA-256')):
            server.fault = fault
            print('NEKO_SETUP_CASE', fault, flush=True)
            reason = call(*apply(V1), expected=125)
            require(text in reason, 'Wrong verification result ' + reason)
            state(None, pending='preparing')
            require(not list((ROOT / 'cache').iterdir()) and (ROOT / 'stage/download.part').is_file(),
                    'Invalid component entered cache')
            manage('recover')
            require(not (ROOT / 'stage').exists(), 'Partial transfer remained')
        server.fault = 'ok'
        require(wizard(V1, 'cancel') == dict(id=X64, result='cancelled', win32=1223), 'Wizard cancellation failed')
        state(None)
        cached = plan(V1)['requirements']
        require(cached['download_bytes'] == 0 and cached['consent'] is None
                and all(part['cached'] for part in cached['components']),
                'Did not reuse verified components')
        require(wizard(V1, 'wizard')['result'] == 'installed', 'EXE with child MSI failed')
        current = state('1.0')
        require(current['inventory']['program_bytes'] == measurements['program'], 'Wrong installed size')
        launch(X64, '1.0', 'saved', save=True)
        require(plan(V2)['requirements']['download_bytes'] == (MEDIA / 'Pad-x64-2.msi').stat().st_size,
                'Shared dependency downloaded again')
        restart = dict(id=X64, result='restart', win32=3010, reboot_linux=False)
        require(wizard(V2, 'update', companion) == restart, 'Missing restart request')
        state('1.0', pending='restart')
        interrupt_check()
        require(wizard(V2, 'retry') == restart and BOOT.read_bytes() == before, 'Did not retry update in place')
        state('1.0', pending='restart')
        requests = server.requests
    require(DOC.read_text() == EDITED, 'Pending restart broke document')
    return dict(stage='install', uid=os.getuid(), measurements=measurements, write_exit=code, requests=requests,
                checks=['no-effects', 'consent', 'small-disk', 'stale-file', 'unknown', 'short-write', 'direct-msi-x86',
                        'gtk-x86', 'cut', 'corrupt', 'cancel-1223', 'cache', 'child-msi-x64', 'dll', 'save',
                        'locked', 'concurrent-game-save', 'restart-3010', 'kill-check', 'recover', 'retry'],
                document=digest(DOC), current='1.0', pending='restart')


def reopen():
    require(not TLS.exists() and DOC.read_text() == EDITED, 'Unexpected state across boot')
    boot = BOOT.read_bytes()
    state('1.0', pending='restart')
    require(manage('resume')['result'] == 'installed', 'Restart request not handled')
    state('1.1', '1.0')
    launch(X64, '1.1', 'reopen')
    old = action('rollback')
    broken = ROOT / 'versions/1.1/NekoSupport.dll'
    broken.write_bytes(b'damaged')
    call('app', 'open', X64, expected=125)
    call(*old, expected=125)
    require(plan(V2)['action'] == 'reinstall' and plan(V2)['requirements']['download_bytes'] == 0,
            'No local repair plan')
    require(wizard(V2, 'repair')['win32'] == 3010, 'No restart during repair')
    require(manage('resume')['result'] == 'installed' and BOOT.read_bytes() == boot,
            'Repair required Linux reboot')
    require(digest(broken) == digest(MEDIA / broken.name), 'Repair failed')
    state('1.1', '1.0')
    call(*old, expected=125)
    restore = action('rollback')
    require(call(*restore)['result'] == 'rollback', 'No rollback')
    call(*restore, expected=125)
    state('1.0', '1.1')
    launch(X64, '1.0', 'rollback')
    inv = show()['inventory']
    require(all(v['valid'] for v in inv['versions']) and len(inv['versions']) == 2, 'Invalid backup')
    before = DOC.read_bytes()
    require(manage('remove')['result'] == 'remove', 'Removal failed')
    empty = state(None)['inventory']
    require(not empty['versions'] and not empty['cache'] and not empty['program_bytes'] and not empty['cache_bytes']
            and not (ROOT / 'stage').exists() and not list(ROOT.glob('.session-*'))
            and not list((ROOT / 'versions').iterdir()) and not list((ROOT / 'cache').iterdir())
            and DOC.read_bytes() == before and not Path('/usr/lib/NekoSupport.dll').exists(), 'Unexpected residue')
    call('app', 'open', X64, expected=125)
    state('1.0', app=X86)
    launch(X86, '1.0')
    require(manage('remove', X86)['result'] == 'remove', 'x86 removal failed')
    state(None, app=X86)
    require((DATA / X86 / DOC.relative_to(ROOT)).read_text() == ORIGINAL and BOOT.read_bytes() == boot,
            'Cross-profile damage')
    return dict(stage='reopen', uid=os.getuid(), document=digest(DOC), current=None, pending=None,
                program_bytes=inv['program_bytes'], cache_bytes=inv['cache_bytes'],
                remaining_bytes=empty['program_bytes'] + empty['cache_bytes'],
                checks=['resume-uefi', 'gtk-1.1', 'damage-blocked', 'offline-reinstall', 'restart-in-place',
                        'stale-approval', 'rollback', 'gtk-1.0', 'remove', 'preserve-files', 'x86-unaffected'])


if __name__ == '__main__':
    require(Path.home() == HOME and os.getuid() == os.geteuid() == 1000 and BUNDLE.is_mount() is False
            and BUNDLE.parent.is_mount() and sorted(os.listdir('/sys/class/net')) == ['lo']
            and sys.argv[1:] in (['install'], ['reopen']), 'Requires the isolated guest')
    result = install() if sys.argv[1] == 'install' else reopen()
    print('NEKO_SETUP_EVENT', json.dumps(result, separators=(',', ':')), flush=True)
