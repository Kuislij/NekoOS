"""Local checks for the Arch Discord bootstrapper. Do not inspect profiles, messages or accounts."""
import os
from pathlib import Path
import shutil
import stat

import steam_client as checks

IDENTITY = 'com.discordapp.Discord'
NAME = 'Discord'
PUBLISHER = 'Discord'
SUMMARY = 'Чаты и общение · загрузчик Discord'
PACKAGE = 'discord'
CHANNEL = 'extra'
INTERFACES = ('gtk3',)
DISCLOSURE = ('Клиент установится в домашнюю папку и будет обновляться с серверов Discord.\n\n'
              'Входите в аккаунт только в окне Discord.')
VERSION = '1:1.0.160-1'
FILES = {
    'bin/discord': '532008f8ec68b5eb31bdb4fe9dfd6d3c4d00915ed7fc70a65ea96d753c0b7ff3',
    'share/discord/updater_bootstrap': '393faa1cc59c8a9a7aa45577c56599f475fd75fb932cdfdaa790275be22b488e',
    'share/applications/discord.desktop': '811085bd10e9bc67453a8e6fe45ef8e8317daf4f6a316c394f9d98228261b02d',
}


def storage(home):
    config = home / '.config'
    if Path(os.environ.get('XDG_CONFIG_HOME') or config) != config:
        raise ValueError('unsupported XDG location')
    folder = config / 'discord'
    parents = []
    for path in (home, config, folder):
        if os.path.lexists(path):
            if path.is_symlink() or not path.is_dir() or path.stat().st_uid != os.getuid():
                raise ValueError('unexpected client folder')
            parents.append(path)
    writable = all(os.access(p, os.W_OK | os.X_OK) and
                   not os.statvfs(p).f_flag & (os.ST_NOEXEC | os.ST_RDONLY) for p in parents)
    # This is the location tested by the original launcher. No version or login data is inferred.
    host = folder / 'Discord'
    client = False
    if os.path.lexists(host):
        target = host.resolve(strict=True)
        info = target.lstat()
        if folder not in target.parents or not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError('unexpected client path')
        client = os.access(target, os.X_OK)
    return dict(free_bytes=min(shutil.disk_usage(p).free for p in parents), client=client, writable=writable)


def status():
    state = dict(ready=False, client=False, launcher=False, writable=False, free_bytes=0, address=None)
    if os.geteuid() == 0:
        return dict(state, note='Запускайте Discord от обычного пользователя.')
    try:
        if checks.PROFILE.read_text().strip() != '2026/09/29' or not checks.intact_files(Path('/usr'), FILES):
            return dict(state, note='Изменились файлы загрузчика Discord. Проверьте игровой профиль.')
        state['launcher'] = True
        state.update(storage(Path.home()))
    except (OSError, ValueError, RuntimeError):
        return dict(state, note='Проверьте загрузчик Discord и стандартную папку программы.')
    if not state['writable']:
        return dict(state, note='Проверьте права на запись и запуск в папке Discord.')
    if not state['client'] and state['free_bytes'] < 1024**3:
        return dict(state, note='Освободите 1 ГиБ с запасом на загрузку и распаковку Discord.')
    state['address'] = checks.has_address()
    if not state['client'] and state['address'] is False:
        return dict(state, note='Для первой загрузки нужен интернет. Подключитесь к сети и нажмите F5.')
    return dict(state, ready=True, note='Обновления загружает Discord.' if state['client'] else
                'Клиент загрузится с серверов Discord в домашнюю папку. После загрузки нажмите F5.')


def describe(state):
    if not state['launcher']:
        return 'Проверьте пакет загрузчика', state['note']
    title = 'Найдены файлы клиента Discord' if state['client'] else 'Установлен загрузчик Discord'
    if not state['ready']:
        title = 'Запуск из центра приложений приостановлен'
    return title, ('Discord для Linux   ·   Arch / extra\n\n'
                   'Каталог приложения   ·   ~/.config/discord\n'
                   'Клиент и его обновления загружает издатель. Указана версия загрузчика.\n\n'
                   'Discord работает с правами вашего пользователя. Ему доступны файлы, сеть, '
                   'графика, звук, окна X11, буфер обмена и шина сеанса.\n\n'
                   'Микрофон виртуальной машины отключён. Звонки и показ экрана со звуком '
                   'требуют отдельной проверки.')
