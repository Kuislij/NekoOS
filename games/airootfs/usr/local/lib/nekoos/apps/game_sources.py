"""Read a local Steam manifest or request advertised platforms for one explicit, public AppID."""
from contextlib import contextmanager
from datetime import date
from fractions import Fraction
import http.client
import json
import os
from pathlib import Path
import re
import stat

STORE = 'store.steampowered.com'
NUM = r'[1-9][0-9]{0,9}'
STORE_LINK = re.compile(r'https://store\.steampowered\.com/app/(' + NUM + r')(?:/[^\s?#]*)?(?:[?#]\S*)?')
MANIFEST = re.compile(r'appmanifest_(' + NUM + r')\.acf')
MAX_FILE = 512 * 1024


def appid(text):
    if isinstance(text, str) and len(text) <= 1024:
        value = text.strip()
        match = STORE_LINK.fullmatch(value)
        if match:
            value = match[1]
        if re.fullmatch(NUM, value) and int(value) <= 2**32 - 1:
            return value
    raise ValueError('Вставьте ссылку на игру из магазина Steam или её числовой AppID.')


def title(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 160 or not value.isprintable() or not value.strip():
        raise ValueError('Название игры не удалось прочитать.')
    return value.strip()


class Unique(dict):
    def __setitem__(self, key, value):
        if key in self:
            raise ValueError('Повторяющийся ключ.')
        super().__setitem__(key, value)


def unique(pairs):
    result = Unique()
    for key, value in pairs:
        result[key] = value
    return result


def platforms(identity, raw):
    key = appid(identity)
    if not raw or len(raw) > MAX_FILE:
        raise ValueError('Недопустимый размер ответа Steam.')
    try:
        doc = json.loads(raw.decode('utf-8'), object_pairs_hook=unique)
        row = doc[key]
        item = row['data']
        support = item['platforms']
        if (set(doc) != {key} or row['success'] is not True or item['type'] != 'game'
                or type(item['steam_appid']) is not int or item['steam_appid'] != int(key)
                or type(support['linux']) is not bool or type(support['windows']) is not bool):
            raise ValueError()
        return dict(id=key, name=title(item['name']), linux=support['linux'],
                    windows=support['windows'], checked=date.today().isoformat())
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ValueError('Steam не подтвердил платформы этой игры. Проверьте страницу магазина.') from None


def fetch(identity):
    """No login, cookies, user URLs, redirects or user-controlled request headers."""
    key = appid(identity)
    link = f'/api/appdetails?appids={key}&filters=basic,platforms'
    connection = http.client.HTTPSConnection(STORE, timeout=7)
    try:
        connection.request('GET', link, headers={'Accept': 'application/json', 'User-Agent': 'NekoOS/1'})
        response = connection.getresponse()
        if response.status != 200 or response.headers.get_content_type() != 'application/json':
            raise ValueError('Магазин не вернул данные. Повторите позже или откройте страницу игры.')
        return platforms(key, response.read(MAX_FILE + 1))
    except (OSError, http.client.HTTPException):
        raise ValueError('Не удалось связаться со Steam. Локальные результаты доступны без сети.') from None
    finally:
        connection.close()


@contextmanager
def owned_directory(home, relative, create=False, *, volume=None, stay_on_device=False):
    """Walk known components beneath the user's actual home without following links."""
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open(home, flags)
    try:
        info = os.fstat(fd)
        if volume is not None:
            if (create or info.st_dev != volume or info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022):
                raise ValueError('Проверьте точку подключения библиотеки.')
        elif info.st_uid != os.getuid():
            raise ValueError('Чужая домашняя папка.')
        if stay_on_device:
            volume = info.st_dev
        for component in relative.split('/'):
            if not component or component in ('.', '..'):
                raise ValueError('Недопустимая папка.')
            if create:
                try:
                    os.mkdir(component, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            if (info.st_uid != os.getuid() or info.st_mode & 0o022
                    or volume is not None and info.st_dev != volume):
                raise ValueError('Проверьте владельца и права доступа к папке.')
        yield fd
    finally:
        os.close(fd)


def read_file(path, limit, directory=None):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY, dir_fd=directory)
    with os.fdopen(fd, 'rb', buffering=0) as stream:
        info = os.fstat(fd)
        if (info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode)
                or info.st_mode & 0o022 or not 0 < info.st_size <= limit):
            raise ValueError('Проверьте размер, тип и владельца выбранного файла.')
        data = stream.read(limit + 1)
        if len(data) != info.st_size or os.fstat(fd).st_mtime_ns != info.st_mtime_ns:
            raise ValueError('Файл изменился во время чтения. Повторите после завершения записи.')
        return data


# Local ACF is a snapshot, not a live Steam API. These are decimal in KeyValues.
# Only consume known installation fields. Flag meanings and fixtures are documented
# in docs/research/graphics-games.md. A set "installed" bit can coexist with an update.
TRANSFER_FIELDS = frozenset(('stateflags', 'bytestodownload', 'bytesdownloaded', 'bytestostage',
                             'bytesstaged', 'targetbuildid'))
# Only these flags are interpreted. A future bit or an unrelated operation
# (e.g. backup or decryption) must not be mistaken for an idle installation.
REMOVING = (1 << 0) | (1 << 11)
UPDATE_REQUIRED = 1 << 1
INSTALLED = 1 << 2
DAMAGED = (1 << 5) | (1 << 7)
RUNNING = 1 << 6
UPDATING = (1 << 8) | (1 << 10) | (1 << 23)
PAUSED = 1 << 9
VALIDATING = 1 << 17
DOWNLOADING = 1 << 20
PREPARING = (1 << 18) | (1 << 19) | (1 << 21) | (1 << 22)
SUPPORTED = (REMOVING | UPDATE_REQUIRED | INSTALLED | DAMAGED | RUNNING | UPDATING | PAUSED
             | VALIDATING | DOWNLOADING | PREPARING)
PHASES = {
    'listed': 'Steam отмечает игру как установленную',
    'paused': 'Загрузка или обновление на паузе',
    'downloading': 'Загрузка файлов',
    'preparing': 'Подготовка файлов',
    'update': 'Есть незавершённое обновление',
    'verify': 'Проверка файлов',
    'files': 'Проверьте целостность файлов в Steam',
    'removed': 'Игра удаляется или не установлена',
    'incomplete': 'Установка ещё не завершена',
    'unknown': 'Состояние установки неясно',
    'missing': 'Запись игры недоступна на диске',
}


def installation(row, build):
    facts = {}
    unknown = dict(phase='unknown')
    for key, value in row.items():
        field = key.lower()
        if field not in TRANSFER_FIELDS:
            continue
        if field in facts or type(value) is not str or not re.fullmatch(r'0|[1-9][0-9]{0,19}', value):
            return unknown
        number = int(value)
        if number >= 2**(32 if field == 'stateflags' else 64):
            return unknown
        facts[field] = number
    if not facts:
        return None  # Older manifests may have no transfer information at all.
    flags = facts.get('stateflags')
    status = {}
    for key, total, done in (('download', 'bytestodownload', 'bytesdownloaded'),
                             ('staging', 'bytestostage', 'bytesstaged')):
        if total not in facts and done not in facts:
            continue
        if total not in facts or done not in facts or facts[done] > facts[total]:
            return unknown
        if facts[total]:
            status[key] = facts[done] * 100 // facts[total]
    target = facts.get('targetbuildid')
    if target and str(target) != build:
        status['target'] = str(target)
    # Do not infer the platform, ownership or launchability from the on-disk manifest.
    if not flags or flags & ~SUPPORTED:
        phase = 'unknown'
    elif flags & REMOVING:
        phase = 'removed'
    elif flags & PAUSED:
        phase = 'paused'
    elif flags & VALIDATING:
        phase = 'verify'
    elif flags & DOWNLOADING:
        phase = 'downloading'
    elif flags & PREPARING:
        phase = 'preparing'
    elif flags & DAMAGED:
        phase = 'files'
    elif flags & UPDATE_REQUIRED or 'target' in status:
        phase = 'update'
    elif any(status.get(k, 100) < 100 for k in ('download', 'staging')) or flags & UPDATING:
        phase = 'incomplete'
    elif flags in (INSTALLED, INSTALLED | RUNNING) and build and int(build) > 0:
        return dict(phase='listed')
    else:
        phase = 'unknown'
    return dict(phase=phase, **status)


def status_text(item):
    state = item.get('installation')
    if not state:
        return 'В записи нет сведений о загрузке'
    parts = [PHASES[state['phase']]]
    if 'target' in state:
        parts.append('новая сборка ' + state['target'])
    if 'download' in state:
        parts.append(f"скачано {state['download']} %")
    if 'staging' in state:
        parts.append(f"подготовлено {state['staging']} %")
    return '  ·  '.join(parts)


def manifest(key, data):
    import vdf
    doc = vdf.loads(data.decode('utf-8-sig'), mapper=Unique, merge_duplicate_keys=False)
    row = doc['AppState']
    identity = Unique()
    for field, value in row.items():
        if field.lower() in ('appid', 'buildid'):
            identity[field.lower()] = value
    if appid(key) != identity['appid']:
        raise ValueError('Идентификаторы не совпадают.')
    build = identity.get('buildid', '')
    if (not isinstance(build, str) or not re.fullmatch(r'[0-9]{0,20}', build)
            or (build and int(build) >= 2**64)):
        raise ValueError('Неизвестный номер сборки.')
    # Never include paths, owners, playtime, raw flags or other properties.
    item = dict(id=key, name=title(row['name']), build=build)
    state = installation(row, build)
    if state:
        item['installation'] = state
    return item


STEAM = '.local/share/Steam'
LOCAL_ERRORS = (OSError, ValueError, SyntaxError, KeyError, TypeError, AttributeError,
                IndexError, RecursionError, ImportError)
MAX_LIBRARIES = 16


def library_paths(home):
    """Steam is the sole source of additional roots. Never look up unlisted drives."""
    primary = home / STEAM
    paths = [primary]
    try:
        with owned_directory(home, STEAM + '/steamapps') as folder:
            raw = read_file('libraryfolders.vdf', MAX_FILE, folder)
        import vdf
        doc = vdf.loads(raw.decode('utf-8-sig'), mapper=Unique, merge_duplicate_keys=False)
        if len(doc) != 1 or next(iter(doc)).lower() != 'libraryfolders':
            raise ValueError
        records = next(iter(doc.values()))
        if not isinstance(records, dict):
            raise ValueError
    except FileNotFoundError:
        return paths, False
    except LOCAL_ERRORS:
        return paths, True
    missed = False
    for slot, item in records.items():
        if not re.fullmatch('[0-9]+', slot):
            continue  # older files also contain statistics
        # Older library entries were strings. Newer clients keep a record per drive.
        name = item.get('path') if isinstance(item, dict) else item
        if not isinstance(name, str) or not name.isprintable() or not 1 <= len(name) <= 4096:
            missed = True
            continue
        path = Path(name)
        if path.anchor != '/' or '..' in path.parts or not 2 <= len(path.parts) <= 32:
            missed = True
            continue
        if path not in paths:
            if len(paths) == MAX_LIBRARIES:
                missed = True
                break
            paths.append(path)
    return paths, missed


def external_volume(path):
    """Allow only existing local mounts in the user's removable-media area or /mnt."""
    import pwd
    user = pwd.getpwuid(os.getuid()).pw_name
    bases = (Path('/run/media') / user, Path('/media') / user, Path('/mnt'))
    with open('/proc/self/mountinfo', 'rb') as stream:
        return local_mount(path, bases, stream)


def local_mount(path, bases, stream):
    matches = {}
    for index, line in enumerate(stream):
        if index >= 4096:
            raise ValueError
        fields, _, tail = line.partition(b' - ')
        row = fields.split()
        name = os.fsdecode(row[4].replace(b'\\040', b' ').replace(b'\\134', b'\\'))
        mount = Path(name)
        if path.is_relative_to(mount) and any(base in mount.parents for base in bases):
            if mount in matches:
                raise ValueError
            matches[mount] = (tail.split()[0], row[2])
    if not matches:
        raise ValueError
    mount = max(matches, key=lambda p: len(p.parts))
    kind, device = matches[mount]
    if kind not in (b'ext2', b'ext3', b'ext4', b'btrfs', b'xfs', b'f2fs', b'ntfs3', b'exfat'):
        raise ValueError
    major, minor = device.split(b':')
    return mount, os.makedev(int(major), int(minor))


@contextmanager
def steamapps(home, library):
    data = library / 'steamapps'
    if data.is_relative_to(home):
        root, device = home, None
    else:
        root, device = external_volume(data)
    # The registered path must not silently cross onto an unrelated filesystem.
    # Keep the client's own Steam directory compatible with a separate data partition.
    with owned_directory(root, data.relative_to(root).as_posix(), volume=device,
                         stay_on_device=library != home / STEAM) as folder:
        yield folder


SPACE_UNITS = {'ГиБ': 1024**3, 'ГБ': 1000**3, 'МиБ': 1024**2, 'МБ': 1000**2}


def required_space(text, unit):
    """Keep the typed amount exact until the final display rounding."""
    if len(text) > 24:
        raise ValueError
    text = text.strip()
    if not text:
        return None
    if not re.fullmatch(r'[0-9]{1,6}(?:[.,][0-9]{1,3})?', text):
        raise ValueError
    whole, _, part = text.replace(',', '.').partition('.')
    value = int(whole) * 1000 + int(part.ljust(3, '0'))
    if not value:
        raise ValueError
    return Fraction(value * SPACE_UNITS[unit], 1000)


def space_amount(size, unit, *, shortage=False):
    """Never round up free space or understate a shortage."""
    scale = SPACE_UNITS[unit]
    value = -(-size * 100 // scale) if shortage else size * 100 // scale
    if size and not value:
        return f'< 0,01 {unit}'
    whole, part = divmod(value, 100)
    number = f'{whole},{part:02}'.rstrip('0').rstrip(',')
    return f'{number} {unit}'


def _space(home, path):
    with steamapps(home, path) as folder:
        info = os.fstat(folder)
        fs = os.fstatvfs(folder)
        if fs.f_frsize <= 0 or fs.f_bavail > fs.f_blocks:
            raise ValueError
        free = max(0, fs.f_bavail) * fs.f_frsize
        state = 'ok'
        if fs.f_flag & os.ST_RDONLY:
            state = 'readonly'
        elif fs.f_flag & os.ST_NOEXEC:
            state = 'noexec'
        elif not os.access('.', os.W_OK | os.X_OK, dir_fd=folder, effective_ids=True):
            state = 'denied'
        elif fs.f_files > 0 and fs.f_favail == 0:
            state = 'noinodes'
        # An unplugged volume can stay alive through an open descriptor.
        # Check the registered name again before showing this measurement.
        with steamapps(home, path) as current:
            if not os.path.samestat(info, os.fstat(current)):
                raise ValueError
        return info.st_dev, state, free


def library_space(home=None):
    """One local snapshot. Do not visit game files or substitute HOME for missing media."""
    home = home or Path.home()
    paths, skipped = library_paths(home)
    rows, volumes = [], {}
    for number, path in enumerate(paths, 1):
        if number == 1:
            name = 'Основная'
        elif path.is_relative_to(home):
            name = '~/' + str(path.relative_to(home))
        else:
            name = str(path)
        # Only the local dialog receives the name. Never persist these measurements.
        row = dict(name=name, state='missing', free=None, shared=None)
        try:
            device, state, free = _space(home, path)
        except FileNotFoundError:
            if number == 1:
                row['state'] = 'unprepared'
        except LOCAL_ERRORS:
            pass
        else:
            row.update(state=state, free=free, shared=volumes.get(device))
            volumes.setdefault(device, number)
        rows.append(row)
    return rows, skipped


def local_games(home=None):
    """Read only on request, with one scan budget shared by all Steam libraries."""
    home = home or Path.home()
    paths, skipped = library_paths(home)
    found = {}
    visited = set()
    seen = scanned = total = 0
    for path in paths:
        if scanned > 8192 or seen >= 512 or total >= 16 * 1024**2:
            skipped = True
            break
        try:
            with steamapps(home, path) as folder:
                info = os.fstat(folder)
                identity = (info.st_dev, info.st_ino)
                if identity in visited:
                    continue
                visited.add(identity)
                with os.scandir(folder) as entries:
                    for entry in entries:
                        scanned += 1
                        if scanned > 8192 or seen >= 512 or total >= 16 * 1024**2:
                            skipped = True
                            break
                        match = MANIFEST.fullmatch(entry.name)
                        if not match:
                            continue
                        seen += 1
                        key = match[1]
                        try:
                            data = read_file(entry.name, min(MAX_FILE, 16 * 1024**2 - total), folder)
                            total += len(data)
                            item = manifest(key, data)
                        except LOCAL_ERRORS:
                            skipped = True
                            continue
                        if key in found and found[key] != item:
                            # Never bind an old trial to a build picked by directory order.
                            found[key] = None
                            skipped = True
                        else:
                            found[key] = item
        except FileNotFoundError:
            skipped |= path != home / STEAM
        except LOCAL_ERRORS:
            skipped = True
    games = [v for v in found.values() if v is not None]
    return sorted(games, key=lambda x: (x['name'].casefold(), x['id'])), skipped
