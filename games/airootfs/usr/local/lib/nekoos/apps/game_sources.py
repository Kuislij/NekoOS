"""Read a local Steam manifest or request advertised platforms for one explicit, public AppID."""
from contextlib import contextmanager
from datetime import date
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
def owned_directory(home, relative, create=False):
    """Walk known components beneath the user's actual home without following links."""
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open(home, flags)
    try:
        if os.fstat(fd).st_uid != os.getuid():
            raise ValueError('Чужая домашняя папка.')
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
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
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


def manifest(key, data):
    import vdf
    doc = vdf.loads(data.decode('utf-8-sig'), mapper=Unique, merge_duplicate_keys=False)
    row = doc['AppState']
    if appid(key) != row['appid']:
        raise ValueError('Идентификаторы не совпадают.')
    build = row.get('buildid', '')
    if not isinstance(build, str) or not re.fullmatch(r'[0-9]{0,20}', build):
        raise ValueError('Неизвестный номер сборки.')
    # ACF may contain account IDs. Only these three fields leave the parser.
    # An ACF file alone does not establish a complete install or which OS was used.
    return dict(id=key, name=title(row['name']), build=build)


def local_games(home=None):
    """On request only. Skip other roots, malformed files, tools we can't identify and excessive input."""
    found = []
    skipped = 0
    total = 0
    try:
        with owned_directory(home or Path.home(), '.local/share/Steam/steamapps') as folder:
            with os.scandir(folder) as entries:
                for index, entry in enumerate(entries):
                    if index >= 8192 or len(found) + skipped >= 512 or total >= 16 * 1024**2:
                        skipped += 1
                        break
                    match = MANIFEST.fullmatch(entry.name)
                    if not match:
                        continue
                    try:
                        data = read_file(entry.name, MAX_FILE, folder)
                        total += len(data)
                        found.append(manifest(match[1], data))
                    except (OSError, ValueError, SyntaxError, KeyError, TypeError, AttributeError,
                            IndexError, RecursionError, ImportError):
                        skipped += 1
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        skipped += 1
    return sorted(found, key=lambda x: (x['name'].casefold(), x['id'])), bool(skipped)
