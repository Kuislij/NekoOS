"""Steam for Linux in the opt-in games profile. No account data, launch options or elevation."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess

IDENTITY = 'com.valvesoftware.Steam'
NAME = 'Steam'
PUBLISHER = 'Valve'
SUMMARY = 'Игры для Linux · загрузчик Valve'
PACKAGE = 'steam'
CHANNEL = 'multilib'
INTERFACES = ('multilib',)
DISCLOSURE = ('Steam подключится к серверам Valve. С учётом распаковки оставьте не менее 6 ГиБ. '
              'Игры будут храниться в домашней папке.\n\n'
              'Входите в аккаунт только в окне Steam. Клиент обновляется отдельно от NekoOS.')
VERSION = '1.0.0.87-3'
# Leave room for extraction and the first self-update on top of Valve's 5 GB.
MINIMUM = 6 * 1024**3
PROFILE = Path('/usr/share/nekoos/steam-profile')
LIBRARIES = {'OpenGL': 'libGL.so.1', 'Vulkan': 'libvulkan.so.1', 'PulseAudio': 'libpulse.so.0',
             'PipeWire': 'libpipewire-0.3.so.0', 'SDL': 'libSDL3.so.0', 'glibc': 'libc.so.6',
             'JSON-GLib': 'libjson-glib-1.0.so.0'}
# Files from Arch multilib's signed steam-1.0.0.87-3, snapshot 2026/09/29.
FILES = {
    'bin/steam': '8b7af08f22f285e6ab08c2a50e2df2433626365beeb52eca682777eaa1856bd4',
    'lib/steam/bin_steam.sh': '98e391905f8f00c294f63c3581477af7053b064dede46c70795d7e2f6ffa6b49',
    'share/applications/steam.desktop': 'ac227a3f9e0a23f19c716d1a7232ba0c0e86472834c17bbad7fbce411c6d6183',
    'lib/steam/bootstraplinux_ubuntu12_32.tar.xz': 'fba17e3c7550bfcd35bc7f60e04a0f7ba4dad21ce8c8a5704d257c37ce1c9c36',
}


def intact_files(root, files):
    for name, digest in files.items():
        path = root / name
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
                or not 0 < info.st_size <= 24 * 1024**2):
            return False
        with path.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != digest:
                return False
    return True


def launcher_intact(root=Path('/usr')):
    return ((root / 'lib/steam/steam').resolve(strict=True) == root / 'lib/steam/bin_steam.sh'
            and intact_files(root, FILES))


def installed_library(data, name, bits):
    """Files are an installation hint only. Never load a client's library into the checker."""
    try:
        target = (data / name).resolve(strict=True)
        if data not in target.parents:
            return False
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size < 4096:
            return False
        with target.open('rb') as stream:
            header = stream.read(20)
        elf, cpu = (1, 3) if bits == 32 else (2, 62)
        return header[:6] == b'\x7fELF' + bytes([elf, 1]) and header[16:20] == bytes([3, 0, cpu, 0])
    except (OSError, RuntimeError):
        return False


def libraries(root=Path('/usr')):
    """Validate ELF class and machine, without dlopen or running executables in HOME."""
    result = {}
    for bits, folder, elf, cpu in ((32, 'lib32', 1, 3), (64, 'lib', 2, 62)):
        status = result[str(bits)] = {}
        for name, soname in LIBRARIES.items():
            path = root / folder / soname
            try:
                with path.open('rb') as library:
                    header = library.read(20)
                status[name] = (len(header) == 20 and header[:6] == b'\x7fELF' + bytes([elf, 1])
                                and header[16:20] == bytes([3, 0, cpu, 0]))
            except OSError:
                status[name] = False
    return result


def has_address():
    """Local check only. No DNS, server request or public IP in the result."""
    try:
        result = subprocess.run(['/usr/bin/ip', '-j', 'address', 'show', 'up', 'scope', 'global'],
                                check=True, capture_output=True, timeout=2)
        devices = json.loads(result.stdout)
        return any(rec.get('family') in ('inet', 'inet6') and rec.get('scope') == 'global'
                   for dev in devices for rec in dev.get('addr_info', []))
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        return None


def has_processor(path=Path('/proc/cpuinfo')):
    """Valve lists SSE3 (Linux flag pni) and CMPXCHG16B for x86_64."""
    try:
        flags = [set(line.split(':', 1)[1].split()) for line in path.read_text().splitlines()
                 if line.partition(':')[0].strip() == 'flags' and ':' in line]
    except (OSError, ValueError):
        return False
    return bool(flags) and all({'cx16', 'pni'} <= row for row in flags)


def storage(home):
    """Check only the default library. Do not enumerate games or read Steam configuration."""
    share = home / '.local/share'
    if Path(os.environ.get('XDG_DATA_HOME') or share) != share:
        raise ValueError('unsupported XDG location')
    steam = share / 'Steam'
    library = steam / 'steamapps'
    settings = home / '.steam'
    for path in (home, home / '.local', share, steam, library, settings):
        if os.path.lexists(path) and (path.is_symlink() or not path.is_dir() or path.stat().st_uid != os.getuid()):
            raise ValueError('unverified library')
    # The upstream launcher prefers the link to a previous installation,
    # then tries a legacy folder. A size check of the wrong disk is unsafe.
    for path in (settings / 'steam', settings / 'root', home / 'Steam'):
        if os.path.lexists(path) and path.resolve(strict=True) != steam:
            raise ValueError('non-default data location')
    parent = next(p for p in (library, steam, share, home / '.local', home) if p.is_dir())
    roots = {home, parent, *(p for p in (steam, settings) if p.is_dir())}
    available = min(shutil.disk_usage(p).free for p in roots)
    writable = all(os.access(p, os.W_OK | os.X_OK) and
                   not os.statvfs(p).f_flag & (os.ST_NOEXEC | os.ST_RDONLY) for p in roots)
    # The bootstrap itself contains steam.sh and ubuntu12_32/steam. Only the
    # downloaded client supplies both of these additional libraries.
    client = (installed_library(steam, 'ubuntu12_32/steamclient.so', 32) and
              installed_library(steam, 'linux64/steamclient.so', 64) and
              (steam / 'ubuntu12_64/steamwebhelper').is_file() and
              (steam / 'ubuntu12_32/steam-runtime/run.sh').is_file() and
              not (steam / 'ubuntu12_32/steam-runtime.tmp').exists())
    return dict(free_bytes=available, writable=writable, library=library.is_dir(), client=client)


def status():
    state = dict(ready=False, client=False, library=False, writable=False, free_bytes=0, libraries=libraries(),
                 cpu=has_processor(), address=None, launcher=False)
    if os.geteuid() == 0:
        return dict(state, note='Запускайте Steam от обычного пользователя.')
    try:
        if PROFILE.read_text().strip() != '2026/09/29' or not launcher_intact():
            return dict(state, note='Сборка загрузчика Steam изменилась. Проверьте игровой профиль.')
        state['launcher'] = True
        state.update(storage(Path.home()))
    except (OSError, ValueError, RuntimeError):
        return dict(state, note='Не удалось проверить загрузчик или стандартную папку библиотеки Steam.')
    if not state['cpu']:
        return dict(state, note='Проверьте поддержку SSE3 и CMPXCHG16B в процессоре и настройках виртуальной машины.')
    missing = [f'{name} {bits}' for bits, entries in state['libraries'].items()
               for name, available in entries.items() if not available]
    if missing:
        return dict(state, note='Нужны библиотеки для запуска Steam — ' + ', '.join(missing) + '.')
    if not state['writable']:
        return dict(state, note='Проверьте права на запись и запуск в папке библиотеки Steam.')
    if not state['client'] and state['free_bytes'] < MINIMUM:
        return dict(state, note='Для первого запуска Steam освободите не менее 6 ГиБ в домашней папке.')
    state['address'] = has_address()
    if not state['client'] and state['address'] is False:
        return dict(state, note='Для первой загрузки нужен интернет. Подключитесь к сети и нажмите F5.')
    note = ('Обновления клиента и игр загружает Steam.' if state['client'] else
            'Клиент загрузится с серверов Valve в домашнюю папку. Для игр нужно дополнительное место. '
            'После загрузки нажмите F5.')
    return dict(state, ready=True, note=note)


def describe(state):
    if not state['launcher']:
        return 'Проверьте пакет загрузчика', state['note']
    title = 'Найдены файлы клиента Steam' if state['client'] else 'Установлен загрузчик Valve'
    if not state['ready']:
        title = 'Запуск из центра приложений приостановлен'
    summary = ['Игры для Linux   ·   Arch / multilib', '']
    for bits, values in state['libraries'].items():
        good = ', '.join(name for name, found in values.items() if found)
        summary.append(f'{bits} бита   ·   {good or "нет библиотек"}')
    if state['cpu']:
        summary.append('Процессор   ·   SSE3, CMPXCHG16B')
    if state['writable']:
        summary.append('Библиотека   ·   ' + ('папка найдена' if state['library'] else 'можно создать'))
    summary.extend(['', 'Игры   ·   ~/.local/share/Steam/steamapps', 'Настройки   ·   ~/.steam', '',
                    'Steam и игры работают с правами вашего пользователя. Им доступны файлы, '
                    'сеть, графика, звук, окна X11, буфер обмена и шина сеанса.',
                    'Проверка библиотек не подтверждает ускорение. Для проверки OpenGL и Vulkan '
                    'откройте «Графика NekoOS» → «Кадры».'])
    return title, '\n'.join(summary)
