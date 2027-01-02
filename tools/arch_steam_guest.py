"""QA inside a disposable Xfce profile. No Steam account, screenshots or raw Valve diagnostics."""
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

HOME = Path('/home/frost')
DATA = HOME / '.local/share/Steam'
APP = '/usr/local/bin/neko-apps'
CARD = 'Steam — Приложения NekoOS'
DIALOG = 'Steam — Загрузка клиента'
REPORT = HOME / 'steam-qa.json'
FACTS = {}


class Failure(Exception):
    pass


def check(ok, error):
    if not ok:
        raise Failure(error)


def call(*args, timeout=10, data=None, optional=False):
    # Never include the output of a command in an exception or in the QA log.
    result = subprocess.run(args, input=data, capture_output=True, timeout=timeout)
    if result.returncode:
        if optional:
            return ''
        raise Failure('command')
    return result.stdout.decode('utf-8', 'replace').strip()


def wait(test, seconds, error, interval=.3):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = test()
        if value:
            return value
        time.sleep(interval)
    raise Failure(error)


def save(step, **values):
    FACTS.update(step=step, **values)
    with REPORT.open('w') as stream:
        json.dump(FACTS, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())


def active():
    return call('xdotool', 'getactivewindow', 'getwindowname', optional=True)


def key(title, name):
    check(active() == title, 'focus')
    call('xdotool', 'key', '--clearmodifiers', name)
    time.sleep(.35)


def plan():
    raw = call(APP, 'plan', 'com.valvesoftware.Steam', '--json', '--desktop')
    entry = json.loads(raw)
    check(entry['can_open'] is True and entry['selected']['provider'] == 'arch'
          and entry['selected']['package'] == 'steam', 'source')
    return entry['desktop']['bootstrap']


def find_card():
    subprocess.Popen([APP], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    title = wait(lambda: title if (title := active()).endswith(' — Приложения NekoOS') else '', 40, 'catalog')
    key(title, 'ctrl+f')
    call('xdotool', 'type', '--clearmodifiers', 'steam')
    wait(lambda: active() == CARD, 15, 'card')
    time.sleep(.6)
    check(active() == CARD, 'focus')


def cancel_first():
    # A second launcher uses the same controls. Never start, initialize or sign in to Discord.
    other = 'Discord — Приложения NekoOS'
    other_dialog = 'Discord — Загрузка клиента'
    key(CARD, 'ctrl+f')
    check(active() == CARD, 'focus')
    call('xdotool', 'type', '--clearmodifiers', 'discord')
    wait(lambda: active() == other, 15, 'other')
    key(other, 'ctrl+g')
    key(other, 'ctrl+o')
    wait(lambda: active() == other_dialog, 10, 'other')
    key(other_dialog, 'Escape')
    wait(lambda: active() == other, 5, 'other')
    check(not (HOME / '.config/discord').exists(), 'other')
    key(other, 'ctrl+f')
    check(active() == other, 'focus')
    call('xdotool', 'type', '--clearmodifiers', 'steam')
    wait(lambda: active() == CARD, 15, 'card')
    time.sleep(.6)
    key(CARD, 'ctrl+o')
    wait(lambda: active() == DIALOG, 10, 'dialog')
    key(DIALOG, 'Escape')
    wait(lambda: active() == CARD, 5, 'cancel')
    time.sleep(2)
    check(not DATA.exists() and not running('steam'), 'cancel')


def running(name):
    return bool(call('pgrep', '-u', str(os.getuid()), '-x', name, optional=True))


def steam_window():
    # Return only a classification. X11 titles, contents and process IDs stay in this guest.
    ids = call('xprop', '-root', '_NET_CLIENT_LIST', optional=True)
    for window in re.findall(r'0x[0-9a-f]+', ids):
        names = call('xprop', '-id', window, 'WM_CLASS', optional=True).casefold()
        if 'steamwebhelper' not in names:
            continue
        pid = call('xdotool', 'getwindowpid', window, optional=True)
        if not pid.isdecimal():
            continue
        try:
            owner = Path('/proc') / pid
            if owner.stat().st_uid != 1000 or (owner / 'comm').read_text().strip() != 'steamwebhelper':
                continue
        except OSError:
            continue
        if '_NET_WM_STATE_HIDDEN' in call('xprop', '-id', window, '_NET_WM_STATE', optional=True):
            continue
        title = call('xdotool', 'getwindowname', window, optional=True).casefold()
        geometry = call('xdotool', 'getwindowgeometry', '--shell', window, optional=True)
        size = dict(line.split('=', 1) for line in geometry.splitlines() if '=' in line)
        if int(size.get('WIDTH', 0)) < 420 or int(size.get('HEIGHT', 0)) < 250:
            continue
        if 'steam' in title and any(t in title for t in ('sign in', 'вход', 'войти', 'login')):
            return 'sign-in'
        if title == 'steam':
            return 'client'
    return None


def client_ready():
    if not running('steam') or not running('steamwebhelper'):
        return None
    return steam_window()


def audio():
    # Route a short silent stream to the virtual sound card. Do not open a microphone.
    sink = call('pactl', 'get-default-sink')
    check(sink.startswith('alsa_output.'), 'sink')
    call('paplay', '--raw', '--rate=48000', '--format=s16le', '--channels=2', '--device=' + sink,
         data=bytes(48000))


def frames():
    record = json.loads(call('/usr/local/bin/neko-graphics', '--render', timeout=200))
    modes = []
    for row in record['cases']:
        check(row['status'] == 'passed' and row['mode'] == 'software' and row['class'] == 'cpu'
              and len(row['frame_ns']) == 120 and row['points'] == 27, 'render')
        modes.append(row['api'] + str(row['bits']))
    return modes


def library_card(title):
    """The offline fixture exists only in this fresh disposable account, before installing Steam."""
    import game_sources
    import tempfile
    import vdf
    check(not os.path.lexists(DATA) and not running('steam') and os.listdir('/sys/class/net') == ['lo'],
          'manifest')
    with tempfile.TemporaryDirectory(prefix='Вторая папка ', dir=HOME) as folder:
        extra = Path(folder) / 'steamapps'
        primary = DATA / 'steamapps'
        DATA.mkdir(mode=0o700, parents=True)
        for directory in (primary, extra):
            directory.mkdir(mode=0o700)
        folders = dict(libraryfolders={'0': {'path': str(DATA)}, '1': {'path': folder, 'apps': {'620': '12'}}})
        doc = dict(AppState=dict(appid='620', name='Test', buildid='1', LastOwner='ignored'))
        registry = primary / 'libraryfolders.vdf'
        manifest = extra / 'appmanifest_620.acf'
        raw = vdf.dumps(folders, pretty=True).encode()
        sample = vdf.dumps(doc, pretty=True).encode()
        registry.write_bytes(raw)
        manifest.write_bytes(sample)
        record = ([dict(id='620', name='Test', build='1')], False)
        check(game_sources.local_games() == record, 'manifest')
        dialog = 'Записи Steam на диске'
        key(title, 'ctrl+i')
        wait(lambda: active() == dialog, 10, 'choice')
        key(dialog, 'Return')
        wait(lambda: active() == title, 10, 'choice')
        # The result action is disabled until a game is selected.
        key(title, 'ctrl+1')
        trial = 'Мой результат — Linux'
        wait(lambda: active() == trial, 10, 'choice')
        key(trial, 'Escape')
        wait(lambda: active() == title, 10, 'choice')
        check(registry.read_bytes() == raw and manifest.read_bytes() == sample, 'manifest')
        duplicate = primary / manifest.name
        duplicate.write_bytes(sample)
        check(game_sources.local_games() == record, 'manifest')
        doc['AppState']['buildid'] = '2'
        duplicate.write_bytes(vdf.dumps(doc, pretty=True).encode())
        check(game_sources.local_games() == ([], True), 'manifest')
        duplicate.unlink()
        registry.unlink()
        primary.rmdir()
        DATA.rmdir()
    check(not os.path.lexists(DATA) and game_sources.local_games() == ([], False), 'manifest')


def game_card():
    import game_choice as choices
    import game_sources
    title = 'Версия игры — Steam'
    key(CARD, 'ctrl+g')
    wait(lambda: active() == title, 30, 'choice')
    library_card(title)
    key(title, 'ctrl+l')
    check(active() == title, 'focus')
    call('xdotool', 'type', '--clearmodifiers', '620')
    key(title, 'Return')
    for shortcut, dialog in [('ctrl+1', 'Мой результат — Linux'), ('ctrl+2', 'Мой результат — Windows через Proton'),
                             ('ctrl+m', 'Выбор в Steam'), ('ctrl+h', 'Сравнение в Steam')]:
        key(title, shortcut)
        wait(lambda: active() == dialog, 10, 'choice')
        key(dialog, 'Escape')
        wait(lambda: active() == title, 10, 'choice')
    key(title, 'Escape')
    wait(lambda: active() == CARD, 10, 'choice')
    check(not DATA.exists() and choices.read('620') == (choices.blank('620'), None), 'choice')
    # The independent parser check needs no folders or installed game.
    sample = b'"AppState"\n{\n"appid" "620"\n"name" "Test"\n"buildid" "1"\n"LastOwner" "unused"\n}\n'
    check(game_sources.manifest('620', sample) == dict(id='620', name='Test', build='1'), 'manifest')
    check(game_sources.local_games() == ([], False), 'manifest')


def check_imports(choices, source, stats):
    """Reuse real frame times. Only the two negative renderer headers are synthetic."""
    data = source.read_bytes()
    check(len(data) <= choices.LIMIT and data.endswith(b'\n'), 'log')
    normalized = data.replace(b'\r\n', b'\n')
    record = choices.blank('620')
    choices.add_run(record, 'linux', stats)
    # No note, no raw lines and no launch setting are written to the game profile.
    copy = source.with_name('line-breaks.csv')
    with copy.open('xb') as f:
        f.write(normalized.replace(b'\n', b'\r\n'))
    check(choices.analyze(copy) == stats, 'log')
    try:
        choices.add_run(record, 'proton', choices.analyze(copy, record=record))
    except ValueError as exc:
        check('уже учтён' in str(exc), 'log')
    else:
        raise RuntimeError('log')
    check(not record['trials']['proton']['runs'], 'log')
    first, _, rest = normalized.split(b'\n', 2)
    for name, gpu, reason in [('virtual', b'virgl (D3D12 (NVIDIA))', 'виртуальная'),
                              ('missing', b'unknown', 'модели GPU')]:
        case = source.with_name(name + '.csv')
        with case.open('xb') as f:
            f.write(first + b'\nNekoOS,cpu,' + gpu + b',ram,kernel,driver,default\n' + rest)
        try:
            choices.analyze(case)
        except ValueError as exc:
            check(reason in str(exc), 'log')
        else:
            raise RuntimeError('log')
    check(source.read_bytes() == data, 'log')
    return dict(line_endings='same', duplicate='refused', virtual_header='refused',
                missing_gpu='refused', source_unchanged=True)


def demo():
    import game_choice as choices
    folder = HOME / 'qa-mango'
    folder.mkdir(mode=0o700)
    options = 'autostart_log=3,log_duration=35,log_interval=0,permit_upload=0,output_folder=' + str(folder)
    with subprocess.Popen(['/usr/bin/mangohud', '/usr/bin/vkcube'], start_new_session=True,
                          env=dict(os.environ, MANGOHUD_CONFIG=options), stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as cube:
        try:
            wait(lambda: list(folder.glob('*_summary.csv')) or cube.poll() is not None, 70, 'log')
            check(cube.poll() is None, 'log')
        finally:
            if cube.poll() is None:
                os.killpg(cube.pid, signal.SIGTERM)
                try:
                    cube.wait(6)
                except subprocess.TimeoutExpired:
                    os.killpg(cube.pid, signal.SIGKILL)
    logs = [file for file in folder.glob('*.csv') if not file.name.endswith('_summary.csv')]
    check(len(logs) == 1, 'log')
    stats = choices.analyze(logs[0])
    check(stats['software'] and 30 <= stats['seconds'] <= 45, 'log')
    # Not a benchmark. Prove real per-frame samples went through the installed parser.
    return dict(tool='vkcube', source='MangoHud', frames=stats['frames'], seconds=stats['seconds'],
                renderer='software', imports=check_imports(choices, logs[0], stats))


def system_info():
    """Run Valve's tool after shutdown, in the offline guest, outside any game container."""
    root = DATA / 'steamrt64/pv-runtime/steam-runtime-steamrt/pressure-vessel'
    tool = root / 'bin/steam-runtime-system-info'
    helper = root / 'libexec/steam-runtime-tools-0/i386-linux-gnu-check-vulkan'
    digests = []
    for file in (tool, helper):
        actual = file.resolve(strict=True)
        check(DATA in actual.parents and actual.is_file() and actual.stat().st_uid == os.getuid()
              and actual.stat().st_size <= 16 * 1024**2, 'runtime')
        with actual.open('rb') as stream:
            digests.append(hashlib.file_digest(stream, 'sha256').hexdigest())
    report = json.loads(call(str(tool), '--no-libraries', timeout=100))
    for arch in ('x86_64-linux-gnu', 'i386-linux-gnu'):
        info = report['architectures'][arch]
        check(info['can-run'] is True, 'runtime')
        for kind in ('glx/gl', 'x11/vulkan'):
            case = info['graphics-details'][kind]
            check(case.get('issues') == ['software-rendering']
                  and 'llvmpipe' in (case.get('renderer') or '').lower()
                  and case.get('exit-status', 0) == 0 and not case.get('terminating-signal'), 'runtime')
    return dict(context='guest-system', arch=['x86_64', 'i386'], tests=['glx/gl', 'x11/vulkan'],
                renderer='llvmpipe', tool_sha256=digests[0], i386_vulkan_sha256=digests[1])


MEDIA = Path('/run/media/frost/NEKOSTEAM')
VOLUME = Path('/dev/disk/by-label/NEKOSTEAM')


def volume():
    """Only the disposable, read-only virtual USB fixture may be mounted by this user."""
    wait(VOLUME.exists, 35, 'usb')
    dev = VOLUME.resolve(strict=True)
    check(dev.parent == Path('/dev') and dev.is_block_device(), 'usb-device')
    props = call('udevadm', 'info', '-q', 'property', '-n', str(dev)).splitlines()
    check({'ID_BUS=usb', 'ID_SERIAL_SHORT=NEKOQA65', 'ID_FS_TYPE=ext4', 'ID_FS_LABEL=NEKOSTEAM'}
          .issubset(props), 'usb-id')
    flags = call('lsblk', '-dnro', 'TYPE,RM,RO', str(dev)).split()
    check(flags == ['disk', '1', '1'], 'usb-flags')
    if not MEDIA.is_mount():
        call('udisksctl', 'mount', '--block-device', str(dev), '--no-user-interaction',
             '--options', 'ro,noexec', timeout=20, optional=True)
    wait(MEDIA.is_mount, 10, 'usb-mount')
    check(MEDIA.stat().st_dev == dev.stat().st_rdev != HOME.stat().st_dev and
          os.statvfs(MEDIA).f_flag & os.ST_RDONLY, 'usb-mount')
    return dev


def capacity_from_card(parent, clipboard, dev):
    """Read the visible answers for a large and small request. Never export clipboard text."""
    title = 'Место для игры'
    key(parent, 'ctrl+d')
    wait(lambda: active() == title, 12, 'space-dialog')
    number = r'([0-9]{1,3}(?:,[0-9]{1,2})?) ГиБ'

    def next_answer():
        key(title, 'Tab')
        clipboard.set_text('', -1)
        key(title, 'ctrl+a')
        key(title, 'ctrl+c')
        text = clipboard.wait_for_text() or ''
        clipboard.set_text('', -1)
        return text

    def hundredths(value):
        whole, _, part = value.partition(',')
        return int(whole) * 100 + int(part.ljust(2, '0'))

    def observe(size, word, mounted):
        key(title, 'ctrl+a')
        call('xdotool', 'type', '--clearmodifiers', str(size))
        key(title, 'Tab')  # Units
        answer = next_answer()
        match = re.fullmatch('Свободно ' + number + '  ·  ' + word + ' ' + number, answer)
        check(match, 'space-local')
        free, difference = map(hundredths, match.groups())
        fs = os.statvfs(DATA / 'steamapps')
        actual = fs.f_bavail * fs.f_frsize * 100 // 1024**3
        check(abs(actual - free) <= 1, 'space-local')
        answer = next_answer()
        other = None
        if mounted:
            match = re.fullmatch('Свободно ' + number + '  ·  Только чтение', answer)
            check(match, 'space-external')
            other = hundredths(match[1])
            fs = os.statvfs(MEDIA / 'Library/steamapps')
            check(other == fs.f_bavail * fs.f_frsize * 100 // 1024**3, 'space-external')
        else:
            check(answer == 'Нет доступа. Проверьте подключение диска и права на папку', 'space-detached')
        return free, difference, other

    large, missing, other = observe(40, 'Не хватает', dev is not None)
    if dev:
        call('udisksctl', 'unmount', '--block-device', str(dev), '--no-user-interaction', timeout=20)
        wait(lambda: not MEDIA.is_mount(), 10, 'usb-unmount')
    key(title, 'F5')
    small, left, disconnected = observe(1, 'Останется', False)
    key(title, 'Escape')
    wait(lambda: active() == parent, 10, 'space-dialog')
    return dict(unit='GiB/100', free_first=large, short_40=missing, external_read_only=other,
                free_after_refresh=small, remaining_1=left, external_after_refresh=disconnected)


def choose_from_card(expected, dev):
    # This isolated Xfce desktop has neither a real account nor a host clipboard.
    import gi
    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    from gi.repository import Gdk, Gtk
    clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    find_card()
    title = 'Версия игры — Steam'
    key(CARD, 'ctrl+g')
    wait(lambda: active() == title, 30, 'choice')
    key(title, 'ctrl+i')
    dialog = 'Записи Steam на диске'
    wait(lambda: active() == dialog, 10, 'choice')
    key(dialog, 'Return')
    wait(lambda: active() == title, 10, 'choice')
    clipboard.set_text('', -1)
    key(title, 'ctrl+l')
    key(title, 'ctrl+c')
    check(clipboard.wait_for_text() == expected, 'usb-choice')
    clipboard.set_text('', -1)
    space = capacity_from_card(title, clipboard, dev)
    key(title, 'ctrl+l')
    key(title, 'ctrl+c')
    check(clipboard.wait_for_text() == expected, 'usb-choice')
    clipboard.set_text('', -1)
    key(title, 'Escape')
    wait(lambda: active() == CARD, 10, 'choice')
    return space


def storage(phase):
    sys.path.insert(0, '/usr/local/lib/nekoos/apps')
    import game_sources
    import vdf
    attached = phase != 'detached'
    check(os.listdir('/sys/class/net') == ['lo'] and not running('steam'), 'offline')
    if attached:
        dev = volume()
    else:
        check(not VOLUME.exists() and not MEDIA.is_mount(), 'usb-detached')

    primary = DATA / 'steamapps'
    registry = primary / 'libraryfolders.vdf'
    other = primary / 'appmanifest_621.acf'
    paths = dict(libraryfolders={'0': {'path': str(DATA)}, '1': {'path': str(MEDIA / 'Library')}})
    local = dict(AppState=dict(appid='621', name='Z Local', buildid='2'))
    expected = ((registry, vdf.dumps(paths, pretty=True).encode()), (other, vdf.dumps(local, pretty=True).encode()))
    if phase == 'external':
        check(not os.path.lexists(DATA), 'manifest')
        primary.mkdir(mode=0o700, parents=True)
        for file, raw in expected:
            with file.open('xb') as stream:
                stream.write(raw)
    check(all(file.read_bytes() == raw for file, raw in expected), 'usb-home')
    base = [dict(id='621', name='Z Local', build='2')]
    extra = [dict(id='620', name='A External', build='7')]
    entries = extra + base if attached else base
    check(game_sources.local_games() == (entries, not attached), 'usb-list')
    space = choose_from_card(entries[0]['id'], dev if attached else None)
    check(all(file.read_bytes() == raw for file, raw in expected), 'usb-home')
    check(game_sources.local_games() == (base, True), 'usb-detached')
    check(not running('steam'), 'already-open')
    boot = Path('/proc/sys/kernel/random/boot_id').read_bytes()
    save('done', phase=phase, boot=hashlib.sha256(boot).hexdigest(), uid=os.geteuid(),
         removable=attached, separate_device=attached, read_only=attached, mounted=attached, unmounted=attached,
         count=len(entries), selected='external' if attached else 'local', local_unchanged=True,
         unavailable_after=True, client=False, space=space)


def confirm_focus(pid):
    """Check the input resource independently via libXRes. Never export its PID or XID."""
    import ctypes as c

    class Spec(c.Structure):
        _fields_ = [('client', c.c_ulong), ('mask', c.c_uint)]

    x, res = c.CDLL('libX11.so.6'), c.CDLL('libXRes.so.1')
    ptr = c.c_void_p
    x.XOpenDisplay.argtypes = [c.c_char_p]
    x.XOpenDisplay.restype = ptr
    x.XCloseDisplay.argtypes = [ptr]
    x.XGetInputFocus.argtypes = [ptr, c.POINTER(c.c_ulong), c.POINTER(c.c_int)]
    res.XResQueryClientIds.argtypes = [ptr, c.c_long, c.POINTER(Spec), c.POINTER(c.c_long), c.POINTER(ptr)]
    res.XResGetClientPid.argtypes = [ptr]
    res.XResClientIdsDestroy.argtypes = [c.c_long, ptr]
    res.XResClientIdsDestroy.restype = None
    display = x.XOpenDisplay(None)
    check(display, 'gpu-display')
    count, ids, window, revert = c.c_long(), ptr(), c.c_ulong(), c.c_int()
    try:
        x.XGetInputFocus(display, c.byref(window), c.byref(revert))
        check(window.value > 1, 'gpu-focus')
        spec = Spec(window.value, 2)
        res.XResQueryClientIds(display, 1, c.byref(spec), c.byref(count), c.byref(ids))
        check(ids and count.value == 1 and res.XResGetClientPid(ids) == int(pid), 'gpu-owner')
    finally:
        if ids:
            res.XResClientIdsDestroy(count, ids)
        x.XCloseDisplay(display)


def observe_focus(*args):
    process = subprocess.run(['/usr/local/bin/neko-graphics', '--window-gpu', *args], timeout=20,
                             stdin=subprocess.DEVNULL, capture_output=True)
    check(process.returncode in (0, 1) and len(process.stdout) < 512, 'gpu-probe')
    return process.returncode, json.loads(process.stdout)


def gpu_check():
    """Exercise the ordinary Steam card in a new, offline profile. No Steam client or game."""
    import gi
    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    from gi.repository import Gdk, Gtk
    sys.path.insert(0, '/usr/local/lib/nekoos/apps')
    import game_choice as choices
    check(os.listdir('/sys/class/net') == ['lo'] and not os.path.lexists(DATA), 'offline')
    clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    title = 'Версия игры — Steam'
    dialog = 'Видеокарта игры'
    find_card()
    key(CARD, 'ctrl+g')
    wait(lambda: active() == title, 30, 'choice')
    library_card(title)
    key(title, 'ctrl+k')
    wait(lambda: active() == dialog, 20, 'gpu-dialog')
    owner = call('xdotool', 'getactivewindow')
    check(owner.isdecimal(), 'gpu-dialog')

    def visible():
        # The result is a selectable label just before the action bar on a virtual GPU.
        clipboard.set_text('', -1)
        key(dialog, 'shift+Tab')
        key(dialog, 'ctrl+a')
        key(dialog, 'ctrl+c')
        value = clipboard.wait_for_text() or ''
        clipboard.set_text('', -1)
        key(dialog, 'Tab')
        return value

    def launch(prime):
        # The selector on llvmpipe is deliberately a negative control. It cannot prove offload.
        command = (['/usr/bin/prime-run'] if prime else []) + ['/usr/bin/vkcube', '--wsi', 'xcb']
        hint = 'nvidia' if prime else 'unset'
        key(dialog, 'ctrl+Return')
        with subprocess.Popen(command, env=dict(os.environ, SteamAppId='620'), start_new_session=True,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) as cube:
            try:
                wait(lambda: (win := call('xdotool', 'getactivewindow', optional=True))
                     and win != owner and win.isdecimal(), 4, 'gpu-focus', .1)
                time.sleep(.5)
                pid = call('pgrep', '-u', '1000', '-x', 'vkcube')
                check(pid.isdecimal() and os.getpgid(int(pid)) == cube.pid, 'gpu-target')
                confirm_focus(pid)
                check(observe_focus('621') == (1, dict(status='unavailable', reason='appid')), 'gpu-mismatch')
                code, sample = observe_focus('620')
                confirm_focus(pid)
                check(code == 0 and sample.get('request') == hint and sample.get('scope') == 'steam',
                      'gpu-selector')
                check(sample['local'] is False and sample['activity'] == dict(source='none'), 'gpu-guest')
                check(sample['presentations'] or sample['updates'], 'gpu-motion')
                time.sleep(6)
                check(cube.poll() is None, 'gpu-target')
                call('xdotool', 'windowactivate', '--sync', owner)
                wait(lambda: active() == dialog, 8, 'gpu-dialog')
                summary = visible()
                check('AppID процесса совпал.' in summary, 'gpu-visible')
                check(('Процесс получил параметры NVIDIA PRIME.' if prime else
                       'Параметров NVIDIA PRIME в процессе нет.') in summary, 'gpu-request')
                check('нельзя подтвердить физическую видеокарту.' in summary and
                      ('Окно обновлялось.' in summary or 'показы кадров' in summary), 'gpu-activity')
                return dict(sample=sample, mismatch='refused', visible=True, xres_owner=True)
            finally:
                if cube.poll() is None:
                    os.killpg(cube.pid, signal.SIGTERM)
                    try:
                        cube.wait(6)
                    except subprocess.TimeoutExpired:
                        os.killpg(cube.pid, signal.SIGKILL)

    key(dialog, 'ctrl+Return')
    key(dialog, 'ctrl+Return')
    check(visible() == 'Проверка отменена.', 'gpu-cancel')
    samples = [launch(prime) for prime in (False, True, False)]
    key(dialog, 'Escape')
    wait(lambda: active() == title, 10, 'choice')
    key(title, 'Escape')
    wait(lambda: active() == CARD, 10, 'choice')
    check(not os.path.lexists(DATA) and not running('steam') and
          choices.read('620') == (choices.blank('620'), None), 'gpu-saved')
    save('done', phase='gpu', uid=os.geteuid(), client=False, source='vkcube', samples=samples,
         cancelled=True, library_fixture=True, record_unchanged=True)


def exercise(phase):
    check(os.getuid() == os.geteuid() == 1000 and Path.home() == HOME and
          Path('/usr/share/nekoos/steam-profile').is_file(), 'identity')
    check(phase in ('offline', 'download', 'reopen', 'space', 'external', 'detached', 'reattached', 'gpu'), 'phase')
    check(not running('steam') and not running('steamwebhelper'), 'already-open')
    if phase == 'gpu':
        return gpu_check()
    if phase in ('external', 'detached', 'reattached'):
        return storage(phase)
    if phase == 'download':
        wait(lambda: plan()['address'], 45, 'address', 2)
    state = plan()
    check(state['cpu'] and state['writable'] and state['launcher'], 'launcher')
    check(state['client'] is (phase == 'reopen'), 'client')
    check(state['ready'] is (phase in ('download', 'reopen')), 'ready')
    check(all(all(libs.values()) for libs in state['libraries'].values()), 'abi')
    save('plan', phase=phase, uid=os.geteuid(), libraries=state['libraries'],
         free_mib=state['free_bytes'] // 1024**2, ready=state['ready'], client=state['client'])
    if phase == 'offline':
        sys.path.insert(0, '/usr/local/lib/nekoos/apps')
        check(state['address'] is False and 'F5' in state['note'], 'offline')
        audio()
        save('graphics', sound='virtual-sink', scenes=frames())
        save('mango', demo=demo())
    if phase == 'space':
        check('6 ГиБ' in state['note'], 'space')
    find_card()
    save('card', card=True)
    if phase == 'offline':
        game_card()
        save('choice', comparison='cancelled', manifest='fixture',
             folders=dict(extra=True, selection='local', duplicate='merged', conflict='skipped', cleaned=True))
    if phase in ('space', 'offline'):
        key(CARD, 'ctrl+o')
        time.sleep(2)
        check(active() == CARD and not DATA.exists() and not running('steam'), 'blocked')
        save('done', blocked=True)
        return
    if phase == 'download':
        cancel_first()
        save('cancel', cancelled=True, other_client='discord-cancelled')
        key(CARD, 'ctrl+o')
        wait(lambda: active() == DIALOG, 10, 'dialog')
        key(DIALOG, 'Tab')
        key(DIALOG, 'Return')
    else:
        key(CARD, 'ctrl+o')
    # No key or pointer events after the launcher takes over.
    wait(lambda: running('steam'), 90, 'bootstrap', 1)
    save('bootstrap', bootstrap=True)
    seen = wait(client_ready, 700 if phase == 'download' else 180, 'window', 2)
    time.sleep(10)
    check(client_ready() == seen, 'unstable')
    state = plan()
    check(state['client'] and state['ready'], 'client-files')
    save('window', window=seen, client_process=True, webhelper=True, library=state['library'])
    call('/usr/bin/steam', '-shutdown', timeout=50, optional=True)
    wait(lambda: not running('steam') and not running('steamwebhelper'), 90, 'close', 1)
    if phase == 'reopen':
        save('runtime', diagnostic=system_info())
    save('done', closed=True)


def main():
    os.umask(0o077)
    try:
        exercise(sys.argv[1])
    except Failure as error:
        save('failed', error=str(error))
    except Exception:
        spot = sys.exc_info()[2]
        while spot.tb_next and spot.tb_next.tb_frame.f_code.co_filename == __file__:
            spot = spot.tb_next
        save('failed', error='unexpected', line=spot.tb_lineno)
    finally:
        call('sync', timeout=30)
        call('xfce4-session-logout', '--halt', optional=True)


if __name__ == '__main__' and Path(__file__) == Path('/home/qa.py') and Path.home() == HOME:
    main()
