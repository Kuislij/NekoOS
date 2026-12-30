#!/usr/bin/env python3
"""Offline catalog and explicit, limited transactions on the NekoOS development disk."""
import argparse
from contextlib import contextmanager
import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile

# The installed launcher uses an isolated interpreter without script search paths.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import arch_app
import neko_access
import neko_session


CATALOG = Path(__file__).with_name('catalog.json')
MANAGED_RELEASE = Path('/usr/share/nekoos/managed-release')
LIBREWOLF = 'io.gitlab.librewolf-community'
STEAM = 'com.valvesoftware.Steam'
DISCORD = 'com.discordapp.Discord'
GAMES_PROFILE = Path('/usr/share/nekoos/steam-profile')
CLIENTS = (STEAM, DISCORD)
TESTING_SNAPSHOT = '2026/10/01'
TESTING_VERSIONS = {'org.mozilla.firefox': '157.0', LIBREWOLF: '157.0.0_1'}
SOURCES = ('arch', 'aur', 'ubuntu', 'debian', 'flatpak')
LAUNCHERS = {
    STEAM: ('steam', 'steam.desktop'),
    DISCORD: ('discord', 'discord.desktop'),
    'org.xfce.Thunar': ('thunar', 'thunar.desktop'),
    'org.xfce.ristretto': ('ristretto', 'org.xfce.ristretto.desktop'),
    'org.xfce.mousepad': ('mousepad', 'org.xfce.mousepad.desktop'),
    LIBREWOLF: ('librewolf', 'librewolf.desktop'),
    'org.mozilla.firefox': ('firefox', 'firefox.desktop')
}
ALIASES = {
    STEAM: ['стим', 'игры', 'библиотека игр', 'games'],
    DISCORD: ['дискорд', 'чат', 'звонки', 'discord'],
    'org.xfce.Thunar': ['files', 'file manager', 'тунар', 'папки', 'файлы', 'проводник'],
    'org.xfce.ristretto': ['photos', 'image viewer', 'ристретто', 'фото', 'картинки', 'изображения'],
    'org.xfce.mousepad': ['text editor', 'мауспад', 'блокнот', 'текст'],
    'org.mozilla.firefox': ['browser', 'браузер', 'интернет', 'файрфокс'],
    LIBREWOLF: ['browser', 'браузер', 'интернет', 'либревульф'],
}
APP_ID = re.compile(r'[a-zA-Z][a-zA-Z0-9_-]*(?:\.[a-zA-Z][a-zA-Z0-9_-]*){2,}')
TOKEN = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9+@._:~-]{0,191}')
FIELDS = {'provider', 'channel', 'package', 'publisher', 'edition', 'architecture', 'upstream',
          'revision', 'package_version', 'requires', 'features', 'access', 'availability', 'trust',
          'compatibility', 'checked_on', 'evidence'}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def tokens(items):
    return (isinstance(items, list) and all(isinstance(item, str) and TOKEN.fullmatch(item) for item in items)
            and len(set(items)) == len(items))


def text(value):
    return isinstance(value, str) and value.isprintable() and value.strip() and len(value) <= 500


def validate(value):
    check(isinstance(value, dict) and set(value) == {'format', 'target', 'interfaces', 'applications'}
          and type(value['format']) is int and value['format'] == 1 and text(value['target'])
          and tokens(value['interfaces']) and isinstance(value['applications'], list), 'Invalid application catalog')
    identities = set()
    packages = {}
    for app in value['applications']:
        check(isinstance(app, dict) and set(app) == {'id', 'name', 'publisher', 'summary', 'versions', 'variants'}
              and isinstance(app['id'], str) and APP_ID.fullmatch(app['id'])
              and all(text(app[key]) for key in ('name', 'publisher', 'summary'))
              and tokens(app['versions']) and app['versions'] and isinstance(app['variants'], list),
              'Invalid application identity')
        check(app['id'].casefold() not in identities, 'Ambiguous application ID')
        identities.add(app['id'].casefold())
        builds = set()
        for variant in app['variants']:
            check(isinstance(variant, dict) and set(variant) == FIELDS and
                  all(text(variant[key]) for key in FIELDS - {'requires', 'features', 'access'}) and
                  all(tokens(variant[key]) for key in ('requires', 'features', 'access')) and
                  all(TOKEN.fullmatch(variant[key]) for key in ('channel', 'package', 'edition', 'architecture',
                                                              'package_version', 'revision', 'upstream')),
                  'Invalid package fields')
            check(variant['provider'] in SOURCES and variant['upstream'] in app['versions']
                  and variant['availability'] in ('present', 'absent', 'unavailable')
                  and variant['trust'] in ('verified', 'unknown', 'invalid')
                  and variant['compatibility'] in ('verified', 'unknown', 'incompatible'),
                  'Unknown version mapping or package status')
            stamp = variant['checked_on']
            check(datetime.date.fromisoformat(stamp).isoformat() == stamp, 'Invalid verification date')
            key = tuple(variant[k] for k in ('provider', 'channel', 'package', 'architecture'))
            check(packages.setdefault(key, app['id']) == app['id'], 'A package maps to two applications')
            build = (*key, variant['package_version'])
            check(build not in builds, 'Duplicate application build')
            builds.add(build)
    return value


def catalog_for_snapshot(snapshot):
    """Keep package identity and launcher checks specific to the selected root."""
    catalog = validate(read_json(CATALOG))
    if snapshot == arch_app.SNAPSHOT:
        return catalog
    check(snapshot == TESTING_SNAPSHOT, 'Каталог для этого снимка ещё не проверен.')
    catalog['target'] = 'NekoOS x86_64 · ' + snapshot
    for identity, upstream in TESTING_VERSIONS.items():
        app = lookup(catalog, identity)
        item, = app['variants']
        check(item['provider'] == 'arch' and item['package'] == LAUNCHERS[identity][0],
              'Unexpected Arch catalog mapping')
        app['versions'] = [upstream]
        item.update(upstream=upstream, package_version=upstream + '-1', revision='1',
                    checked_on='2026-12-27', evidence='docs/validation-managed-apps-2026-12-27.md')
    return validate(catalog)


def local_snapshot():
    if MANAGED_RELEASE.exists():
        lines = MANAGED_RELEASE.read_text().splitlines()
        snapshots = [line[9:] for line in lines if line.startswith('snapshot=')]
        check(len(snapshots) == 1, 'Невозможно определить снимок управляемой системы.')
        return arch_app.SNAPSHOT if snapshots[0] == 'imported' else snapshots[0]
    return arch_app.SNAPSHOT


def local_catalog():
    snapshot = local_snapshot()
    catalog = catalog_for_snapshot(snapshot)
    if GAMES_PROFILE.is_file() and snapshot == arch_app.SNAPSHOT and not Path('/run/archiso').exists():
        import client_catalog
        check(GAMES_PROFILE.read_text().strip() == snapshot, 'Для этого снимка нет профиля Steam.')
        check(set(CLIENTS) == set(client_catalog.CLIENTS), 'Неполный каталог загрузчиков.')
        client_catalog.enrich(catalog, LAUNCHERS)
        return validate(catalog)
    if snapshot == TESTING_SNAPSHOT and Path('/usr/bin/flatpak').is_file():
        import neko_flatpak
        return neko_flatpak.enrich(sys.modules[__name__], catalog)
    return catalog


def version_compare(provider, left, right):
    """Compare within one packaging system. Never order versions from different providers."""
    check(provider in SOURCES and all(isinstance(v, str) and TOKEN.fullmatch(v) for v in (left, right)),
          'Invalid version comparison')
    if left == right:
        return 0
    if provider == 'flatpak':
        return None  # Unrelated commit IDs have no intrinsic order.
    try:
        if provider in ('arch', 'aur'):
            result = subprocess.run(['vercmp', left, right], text=True, capture_output=True, timeout=5)
            if result.returncode or not re.fullmatch(r'-?\d+', result.stdout.strip()):
                return None
            number = int(result.stdout.strip())
            return (number > 0) - (number < 0)
        for operator, outcome in (('lt', -1), ('gt', 1), ('eq', 0)):
            result = subprocess.run(['dpkg', '--compare-versions', left, operator, right],
                                    capture_output=True, timeout=5)
            if result.returncode not in (0, 1) or result.stderr:
                return None
            if result.returncode == 0:
                return outcome
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def search(catalog, query):
    terms = query.casefold().split()
    rows = []
    for app in catalog['applications']:
        labels = [app[field] for field in ('id', 'name', 'publisher', 'summary')]
        labels.extend(source_aliases(catalog, app['id']))
        labels.extend(ALIASES.get(app['id'], ()))
        labels.extend(item['package'] for item in app['variants'])
        if all(any(term in label.casefold() for label in labels) for term in terms):
            row = {key: app[key] for key in ('id', 'name', 'publisher', 'summary')}
            row['packages'] = sorted({item['package'] for item in app['variants']})
            rows.append(row)
    return sorted(rows, key=lambda row: row['id'])


def source_aliases(catalog, identity):
    if 'neko-flatpak' in catalog['interfaces']:
        import neko_flatpak
        if neko_flatpak.available(catalog, identity):
            return ['Flatpak', 'Flathub', 'Флатпак']
    return []


def lookup(catalog, identity):
    # A name match or publisher string alone never authorizes selecting a package.
    return next((app for app in catalog['applications'] if app['id'] == identity), None)


def assess(app, variant, interfaces, architecture='x86_64', edition='desktop', exact=None,
           minimum=None, require=(), deny=()):
    rejected = []
    if variant['publisher'] != app['publisher']:
        rejected.append('publisher')
    if variant['edition'] != edition:
        rejected.append('edition')
    arch = variant['architecture']
    if variant['provider'] in ('ubuntu', 'debian'):
        arch = {'amd64': 'x86_64', 'arm64': 'aarch64', 'all': 'any'}.get(arch, arch)
    if arch not in (architecture, 'any'):
        rejected.append('architecture')
    if exact and exact != variant['upstream']:
        rejected.append('version_conflict')
    if minimum:
        versions = app['versions']  # Explicit reviewed order of upstream releases.
        if minimum not in versions:
            rejected.append('unknown_version')
        elif versions.index(variant['upstream']) < versions.index(minimum):
            rejected.append('version_conflict')
    if set(variant['requires']) - set(interfaces):
        rejected.append('missing_interface')
    if set(require) - set(variant['features']):
        rejected.append('missing_feature')
    policy = neko_access.disclosure(app['id'], variant)
    if variant['provider'] == 'arch' and app['id'] in neko_session.BROWSERS and neko_session.active():
        policy['profile'] = [str(neko_session.profile(app['id'], variant['package_version']))]
        policy['note'] += ' У этой сборки собственный профиль. Данные прежней версии остаются отдельно.'
    if neko_access.denied(policy, deny):
        rejected.append('access')
    if variant['availability'] != 'present':
        rejected.append(variant['availability'])
    if variant['trust'] != 'verified':
        rejected.append('trust_' + variant['trust'])
    if variant['compatibility'] != 'verified':
        rejected.append('compatibility_' + variant['compatibility'])
    return {**variant, 'reasons': rejected, 'permissions': policy}


def card(catalog, identity, **requirements):
    app = lookup(catalog, identity)
    if app is None:
        return {'status': 'not_found', 'id': identity, 'variants': []}
    variants = [assess(app, item, catalog['interfaces'], **requirements) for item in app['variants']]
    return {**app, 'target': catalog['target'], 'variants': variants, 'status': 'found'}


PIN_FIELDS = ('provider', 'channel', 'package', 'publisher', 'architecture', 'edition', 'upstream',
              'revision', 'package_version')


def unique_keys(items):
    result = dict(items)
    if len(result) != len(items):
        raise RuntimeError('Ambiguous metadata with duplicate keys')
    return result


def safe_parent(path, create=False):
    for directory in reversed(path.parents):
        if create:
            directory.mkdir(mode=0o700, exist_ok=True)
        if not stat.S_ISDIR(directory.lstat().st_mode):
            raise RuntimeError(f'Unsafe directory: {directory}')


def read_json(path):
    safe_parent(path)
    if not stat.S_ISREG(path.lstat().st_mode):
        raise RuntimeError(f'Unsafe file: {path}')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 4 * 1024 * 1024:
            raise RuntimeError(f'Unsafe file: {path}')
        return json.load(stream, object_pairs_hook=unique_keys)


@contextmanager
def pin_lock(path):
    safe_parent(path, create=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, 'a+b') as handle:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RuntimeError('Unsafe preference lock')
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another process is changing this preference') from None
        yield


def sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_pin(path, record):
    fd, filename = tempfile.mkstemp(dir=path.parent, prefix='.preference-')
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(record, stream, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        # No replacement, even if a file appeared after checking the pin.
        os.link(filename, path)
    finally:
        os.unlink(filename)
    sync_directory(path.parent)


def pin_path(identity):
    check(isinstance(identity, str) and APP_ID.fullmatch(identity) and len(identity) <= 188, 'Invalid application ID')
    base = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    check(base.is_absolute() and '..' not in base.parts, 'Invalid XDG_CONFIG_HOME')
    return base / 'nekoos' / 'apps' / (identity + '.json')


def read_pin(path, identity):
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    data = read_json(path)
    check(isinstance(data, dict) and set(data) == {'format', 'id', *PIN_FIELDS}
          and type(data['format']) is int and data['format'] == 1 and data['id'] == identity
          and data['provider'] in SOURCES and text(data['publisher'])
          and all(isinstance(data[k], str) and TOKEN.fullmatch(data[k]) for k in PIN_FIELDS if k != 'publisher'),
          'Invalid application pin')
    return data


def pinned(identity, item):
    return {'format': 1, 'id': identity, **{key: item[key] for key in PIN_FIELDS}}


def order_tuple(value):
    items = tuple(value.split(','))
    check(len(items) == len(SOURCES) and set(items) == set(SOURCES),
          'Use each provider once in --order: ' + ','.join(SOURCES))
    return items


def choose_build(group, versions):
    """Choose inside a single provider, never compare unrelated package names or channels."""
    keys = {(item['channel'], item['package']) for item in group}
    if len(keys) != 1:
        return None, 'choice_required'
    chosen = group[0]
    for item in group[1:]:
        comparison = version_compare(item['provider'], item['package_version'], chosen['package_version'])
        if comparison is None:
            return None, 'unknown_version'
        if comparison == 0:
            return None, 'choice_required'
        # A conflicting mapping between upstream and native order needs human review.
        upstream_diff = versions.index(item['upstream']) - versions.index(chosen['upstream'])
        if upstream_diff * comparison < 0:
            return None, 'unknown_version'
        if comparison > 0:
            chosen = item
    return chosen, 'selected'


def plan(catalog, identity, pin=None, order=SOURCES, source=None, allow_aur=False,
         package=None, channel=None, package_version=None, **requirements):
    check(not package_version or source, 'Use --source with --package-version')
    check(not package or source, 'Use --source with --package')
    result = card(catalog, identity, **requirements)
    result.update(selected=None, pin=pin, order=list(order), migration=None, confirmation_required=False)
    if result['status'] == 'not_found':
        return result
    variants = result['variants']
    explicit_change = pin and source and pin['provider'] != source
    locked = pin and not explicit_change
    relevant = []
    for item in variants:
        reasons = item['reasons']
        if item['provider'] == 'aur' and not allow_aur:
            reasons.append('aur_disabled')
            continue
        if source and item['provider'] != source:
            reasons.append('other_source')
            continue
        if locked and pinned(identity, item) != pin:
            reasons.append('not_pinned')
            continue
        if ((package and item['package'] != package) or (channel and item['channel'] != channel)
                or (package_version and item['package_version'] != package_version)):
            reasons.append('other_build')
            continue
        relevant.append(item)
    usable = [item for item in relevant if not item['reasons']]
    failures = {reason for item in relevant for reason in item['reasons']}
    if 'trust_invalid' in failures:
        result['status'] = 'trust_invalid'
    elif usable:
        first = min((item['provider'] for item in usable), key=order.index)
        group = [item for item in usable if item['provider'] == first]
        chosen, result['status'] = choose_build(group, result['versions'])
        if chosen:
            result['selected'] = chosen
            result['confirmation_required'] = not (locked or source)
            for item in usable:
                if item is not chosen:
                    item['reasons'].append('older_build' if item in group else 'lower_priority')
            if explicit_change:
                result['migration'] = {
                    'from': pin, 'to': pinned(identity, chosen),
                    'steps': ['Закрыть программу и сохранить профиль и прежнюю сборку.',
                              'Проверить новую сборку и импорт на отдельной копии профиля.',
                              'Подтвердить переключение после проверки запуска и файлов.'],
                    'rollback': 'Закрыть новую сборку и вернуть прежнего поставщика и сохранённый профиль.'
                }
    elif locked and not relevant:
        result['status'] = 'pinned_unavailable'
    elif not relevant:
        result['status'] = 'aur_disabled' if any('aur_disabled' in v['reasons'] and
                                                (not source or source == 'aur') for v in variants) else 'absent'
    else:
        priority = ('unavailable', 'version_conflict', 'unknown_version', 'trust_unknown', 'publisher',
                    'architecture', 'edition', 'missing_interface', 'missing_feature', 'access',
                    'compatibility_unknown', 'compatibility_incompatible', 'absent')
        result['status'] = next(reason for reason in priority if reason in failures)
    return result


def preference(catalog, identity, operation, **options):
    path = pin_path(identity)
    if operation == 'plan':
        current = read_pin(path, identity)
        if not current and not options.get('source') and 'neko-flatpak' in catalog['interfaces']:
            import neko_flatpak
            options['source'] = neko_flatpak.default_provider(sys.modules[__name__], catalog, identity)
        return plan(catalog, identity, current, **options)
    with pin_lock(path.with_suffix('.lock')):
        current = read_pin(path, identity)
        if operation == 'unpin':
            if current:
                path.unlink()
                sync_directory(path.parent)
            return {'id': identity, 'status': 'unpinned', 'previous': current}
        check(operation == 'pin' and options.get('source') in SOURCES, 'Explicit --source required')
        result = plan(catalog, identity, current, **options)
        if result['selected'] is not None:
            selection = pinned(identity, result['selected'])
            if current and current != selection:
                result['status'] = 'change_requires_unpin'
            else:
                if not current:
                    write_pin(path, selection)
                result.update(status='pinned', pin=selection)
        return result


def launcher_owner(path, package, version):
    """Recheck the exact installed version and the owner on every use."""
    for args, expected in ((['-Q', '--', package], package + ' ' + version),
                           (['-Qqo', '--', str(path)], package)):
        result = subprocess.run(['/usr/bin/pacman', *args], capture_output=True, text=True, timeout=5)
        if result.returncode or result.stdout.strip() != expected:
            return False
    return True


def installed_launcher(record):
    """Only allow packaged system launchers, independent of user-supplied desktop overrides."""
    spec = LAUNCHERS.get(record['id'])
    variant = record.get('selected')
    if not spec or not variant or record.get('migration') or os.geteuid() == 0:
        return None
    package, filename = spec
    if variant['provider'] != 'arch' or variant['package'] != package or variant['reasons']:
        return None
    path = Path('/usr/share/applications') / filename
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            return None
        if not launcher_owner(path, package, variant['package_version']):
            return None
    except (OSError, subprocess.SubprocessError):
        return None
    return path


def can_open(record):
    item = record.get('selected') or {}
    if item.get('provider') == 'flatpak' and 'neko-flatpak' in item.get('requires', ()):
        return not item['reasons'] and not record.get('migration') and os.geteuid() != 0
    return installed_launcher(record) is not None


def launch(catalog, identity, urls=()):
    record = preference(catalog, identity, 'plan')
    item = record.get('selected') or {}
    if item.get('provider') == 'flatpak' and can_open(record):
        import neko_flatpak
        return neko_flatpak.open_app(sys.modules[__name__], identity, urls, item['revision'])
    path = installed_launcher(record)
    if not path:
        raise RuntimeError('Подходящая установленная сборка не найдена. Проверьте версию и источник.')
    if identity in CLIENTS:
        check(not urls and GAMES_PROFILE.is_file() and not Path('/run/archiso').exists(),
              'Клиент доступен только в игровом профиле без параметров.')
        import client_catalog
        state = client_catalog.CLIENTS[identity].status()
        check(state['ready'], state['note'])
    if identity in neko_session.BROWSERS and neko_session.active():
        return neko_session.open_browser(sys.modules[__name__], identity, record['selected']['package_version'], urls)
    files = []
    if urls:
        if len(urls) != 1 or not source_aliases(catalog, identity):
            raise RuntimeError('Для этой программы открытие выбранного документа не поддерживается.')
        import neko_flatpak
        files.append(str(neko_flatpak.document_path(urls[0])))
    subprocess.run(['/usr/bin/gio', 'launch', str(path), *files], check=True, timeout=15, cwd=Path.home(),
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


MESSAGES = {
    'publisher': 'другой издатель', 'edition': 'другая редакция',
    'architecture': 'другая архитектура', 'version_conflict': 'не подходит версия',
    'unknown_version': 'сравнение версий не проверено', 'missing_interface': 'не хватает интерфейса',
    'missing_feature': 'функция не подтверждена', 'access': 'противоречит ограничениям доступа',
    'absent': 'пакет отсутствует', 'unavailable': 'источник недоступен',
    'trust_invalid': 'ошибка подписи, выбор остановлен', 'trust_unknown': 'доверие не проверено',
    'compatibility_unknown': 'совместимость не проверена',
    'compatibility_incompatible': 'обнаружена несовместимость',
    'aur_disabled': 'рецепты AUR отключены', 'other_source': 'выбран другой источник',
    'other_build': 'запрошена другая сборка', 'older_build': 'есть более новая сборка',
    'not_pinned': 'отличается от закреплённой сборки', 'lower_priority': 'источник ниже в списке',
    'choice_required': 'уточните пакет, канал и версию сборки',
    'pinned_unavailable': 'закреплённая сборка недоступна',
    'change_requires_unpin': 'сначала проверьте перенос профиля и снимите прежнее закрепление',
    'selected': 'предложена сборка', 'pinned': 'сборка закреплена',
    'unpinned': 'закрепление снято', 'not_found': 'программа не найдена'
}


PROVIDER_NAMES = {'arch': 'Arch', 'aur': 'AUR', 'ubuntu': 'Ubuntu', 'debian': 'Debian', 'flatpak': 'Flatpak'}
DISPLAY_NAMES = {
    'steam-launcher': 'запуск загрузчика Valve', 'discord-launcher': 'запуск загрузчика Discord',
    'audio': 'звук', 'gpu': 'графика',
    'neko-flatpak': 'Flatpak и порталы', 'selected-file': 'выбранный документ', 'clipboard': 'буфер X11',
    'x11': 'X11', 'gtk3': 'GTK 3', 'dbus': 'D-Bus', 'network': 'сеть', 'session-bus': 'шина сеанса',
    'user-files': 'файлы пользователя', 'browse-home': 'домашняя папка', 'create-folder': 'создание папок',
    'version-query': 'определение версии', 'open-file': 'открытие файла', 'open-window': 'открытие окна'
}


def readable(items):
    return ', '.join(DISPLAY_NAMES.get(item, item) for item in items) or 'нет сведений'


def decision(record):
    if record.get('id') in CLIENTS and 'bootstrap' in record.get('desktop', {}):
        import client_catalog
        return client_catalog.CLIENTS[record['id']].describe(record['desktop']['bootstrap'])
    status = record['status']
    if status in ('not_found', 'unpinned'):
        return MESSAGES[status].capitalize() + '.', ''
    selected = record.get('selected')
    if selected:
        prefix = 'Закреплено' if record.get('pin') and not record.get('migration') else 'Подходит'
        heading = prefix + ' · ' + PROVIDER_NAMES[selected['provider']] + ' / ' + selected['channel']
    else:
        heading = 'Варианты' if status == 'found' else MESSAGES[status].capitalize()
    sections = []
    if record.get('migration'):
        transfer = record['migration']
        heading = 'Смена источника требует подтверждения'
        sections.append('\n'.join([*transfer['steps'], 'Возврат — ' + transfer['rollback']]))
        if status == 'change_requires_unpin':
            sections.append(MESSAGES[status].capitalize() + '.')
    for item in record['variants']:
        source = PROVIDER_NAMES[item['provider']]
        lines = [f"{source} · {item['package']} {item['package_version']} · {item['architecture']}"]
        if item['reasons']:
            lines.append('Ограничения — ' + ', '.join(MESSAGES[reason] for reason in item['reasons']))
        lines.extend([f"Программа {item['upstream']} · ревизия пакета {item['revision']}", '',
                      'Проверено — ' + readable(item['features']),
                      'Требуется — ' + readable(item['requires']),
                      'В карточке указаны — ' + readable(item['access']),
                      neko_access.describe(item['permissions']), '',
                      'Дата проверки — ' + item['checked_on']])
        sections.append('\n'.join(lines))
    if not sections:
        sections.append('Сведения о сборках отсутствуют.')
    return heading, '\n\n'.join(sections)


def describe(record):
    if 'results' in record:
        return '\n'.join(f"{row['id']}  {row['name']} · {row['publisher']} — {row['summary']}"
                         for row in record['results']) or 'Программа не найдена.'
    heading, details = decision(record)
    if not details:
        return heading
    return '\n'.join([f"{record['name']} · {record['publisher']}  ({record['id']})", record['summary'],
                      record['target'], heading, details])


def installed_apps(catalog, listing=None):
    if listing is None:
        listing = arch_app.query('/usr/bin/pacman', '-Q')
    packages = dict(line.split(' ', 1) for line in listing.splitlines())
    rows = [{'id': app['id'], 'name': app['name'], 'package': package, 'version': packages[package]}
            for app in catalog['applications'] if app['id'] in LAUNCHERS
            for package, _ in [LAUNCHERS[app['id']]] if package in packages]
    for app in catalog['applications']:
        for item in app['variants']:
            if item['provider'] == 'flatpak' and 'neko-flatpak' in item['requires']:
                rows.append({'id': app['id'], 'name': app['name'] + ' (Flatpak)', 'provider': 'flatpak',
                             'package': app['id'], 'version': item['package_version'], 'commit': item['revision']})
    return rows


def desktop_mode():
    if Path('/run/archiso').exists():
        return 'live'
    if MANAGED_RELEASE.exists():
        return 'managed'
    return 'disk'


def overview(catalog):
    mode = desktop_mode()
    listing = arch_app.query(arch_app.PACMAN, '-Q') if mode == 'managed' else None
    versions = installed_apps(catalog, listing)
    installed = {}
    for app in versions:
        installed.setdefault(app['id'], app)
    rows = []
    for row in search(catalog, ''):
        identity = row['id']
        present = installed.get(identity)
        aliases = source_aliases(catalog, identity)
        if not present and not aliases and not (identity == arch_app.IDENTITY and mode == 'disk'):
            continue
        rows.append({**row, 'aliases': ALIASES.get(identity, []) + aliases, 'installed': bool(present),
                     'version': present['version'] if present else None})
        if identity in CLIENTS:
            rows[-1]['bootstrap'] = True
    notes = {'live': 'Сеанс Live работает в памяти. Чтобы обновить его, загрузите новый проверенный образ.',
             'managed': 'Обновление всей системы подготовьте в менеджере NekoOS после выключения этой VM. '
                        'Предыдущее поколение можно вернуть вместе с текущими документами.',
             'disk': 'Отдельное обновление системных библиотек отключено. Для обновления всего снимка '
                     'и возврата к предыдущей версии используйте управляемую VM.'}
    updates = {'online_check': False, 'summary': notes[mode], 'installed': versions}
    if STEAM in installed:
        updates['summary'] = ('Steam и Discord обновляют клиенты самостоятельно. Для системных пакетов игрового '
                              'профиля пока нет проверенного обновления NekoOS.')
    if mode == 'managed' and LIBREWOLF in installed:
        import neko_managed
        updates.update(neko_managed.update_preview(local_snapshot(), listing))
    return {'target': catalog['target'], 'mode': mode, 'results': rows, 'free_bytes': shutil.disk_usage('/').free,
            'updates': updates}


def desktop_card(record, catalog=None):
    mode = desktop_mode()
    selected = record.get('selected')
    result = {'mode': mode, 'free_bytes': shutil.disk_usage('/').free, 'transaction': None}
    if catalog and source_aliases(catalog, record.get('id')):
        result['sources'] = True
        result['free_bytes'] = shutil.disk_usage(Path.home()).free
        if selected and selected['provider'] == 'flatpak':
            return {**result, 'note': 'Запуск через Flatpak. Для выбора документа откройте «Источники».'}
        return {**result, 'note': 'Открыть, установить или сменить сборку можно в разделе «Источники».'}
    if not selected or record.get('migration') or selected['provider'] != 'arch':
        return {**result, 'note': 'Проверьте источник, доступы, версию и доверие к сборке.'}
    if mode == 'live':
        return {**result, 'note': 'Live · изменения пакетов отключены. Файлы этого сеанса временные.'}
    if record.get('id') in CLIENTS and GAMES_PROFILE.is_file():
        import client_catalog
        state = client_catalog.presentation(record['id'])
        result['bootstrap'] = state
        result.update(free_bytes=state['free_bytes'], note=state['note'])
        return result
    if mode == 'managed':
        return {**result, 'note': 'Изменения пакетов готовятся на отдельном диске в менеджере NekoOS.'}
    if record.get('id') != arch_app.IDENTITY:
        return {**result, 'note': 'Входит в состав системы. Обновляется вместе с NekoOS.'}
    try:
        operation = 'remove' if record['can_open'] else 'install'
        plan = arch_app.request(operation, record)
        if not plan['change']:
            return {**result, 'note': 'Проверьте системный ярлык и версию пакета.'}
        result['transaction'] = plan
        result['note'] = ('Обнаружена прерванная запись. Будут повторно проверены файлы программы.'
                          if plan['recovery'] else 'Меняется один пакет. Ваши фотографии сохранятся.')
    except RuntimeError as error:
        result['note'] = str(error)
    except subprocess.CalledProcessError:
        result['note'] = 'Не удалось согласовать зависимости. Проверьте снимок и журнал pacman.'
    except (OSError, subprocess.SubprocessError):
        result['note'] = 'Не удалось проверить базу пакетов. Повторите проверку позже.'
    return result


def describe_transaction(item):
    if not item['change']:
        return 'Изменений нет. Нужное состояние уже достигнуто.'
    action = 'Установка' if item['operation'] == 'install' else 'Удаление'
    return '\n'.join((['Прервана запись Ristretto. Перед повтором проверим блокировку и неполные файлы.']
                       if item.get('recovery') and not item['applied'] else []) + [
        f"{action} · Arch extra · {item['package']} {item['version']} · {item['snapshot']}",
        f"Загрузить {item['download_bytes']} байт. Изменение на диске {item['installed_delta_bytes']:+d} байт.",
        'Другие пакеты не меняются. Файлы пользователя сохраняются.',
        'Готово.' if item['applied'] else 'Это план. Для выполнения повторите команду с --confirm.'
    ])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='operation', required=True)
    if GAMES_PROFILE.is_file():
        commands.add_parser('games', allow_abbrev=False)
    find = commands.add_parser('search')
    find.add_argument('query', nargs='?', default='')
    find.add_argument('--json', action='store_true')
    opening = commands.add_parser('open', allow_abbrev=False)
    opening.add_argument('identity')
    opening.add_argument('urls', nargs='*')
    session = commands.add_parser('reconcile', allow_abbrev=False)
    session.add_argument('--json', action='store_true')
    session.add_argument('--quiet', action='store_true')
    preview = commands.add_parser('preview', allow_abbrev=False)
    preview.add_argument('file', type=Path)
    access = commands.add_parser('access', allow_abbrev=False)
    access.add_argument('identity')
    access.add_argument('--check', action='store_true')
    access.add_argument('--json', action='store_true')
    commands.add_parser('list').add_argument('--json', action='store_true')
    commands.add_parser('overview').add_argument('--json', action='store_true')
    transfer = commands.add_parser('request-update', allow_abbrev=False)
    transfer.add_argument('--ticket', required=True)
    transfer.add_argument('--json', action='store_true')
    adapter = commands.add_parser('flatpak', allow_abbrev=False)
    adapter.add_argument('action')
    adapter.add_argument('identity')
    adapter.add_argument('document', nargs='?')
    adapter.add_argument('--confirm', metavar='TICKET')
    adapter.add_argument('--json', action='store_true')
    for action in ('install', 'remove'):
        transaction = commands.add_parser(action, allow_abbrev=False)
        transaction.add_argument('identity')
        transaction.add_argument('--confirm', action='store_true')
        transaction.add_argument('--graphical', action='store_true')
        transaction.add_argument('--json', action='store_true')
    for operation in ('show', 'plan', 'pin', 'unpin'):
        sub = commands.add_parser(operation)
        sub.add_argument('identity')
        sub.add_argument('--json', action='store_true')
        if operation == 'unpin':
            continue
        if operation == 'plan':
            sub.add_argument('--desktop', action='store_true')
        sub.add_argument('--architecture', default='x86_64')
        sub.add_argument('--edition', default='desktop')
        sub.add_argument('--require', action='append', default=[])
        sub.add_argument('--deny', action='append', default=[])
        versions = sub.add_mutually_exclusive_group()
        versions.add_argument('--version', dest='exact')
        versions.add_argument('--minimum')
        if operation != 'show':
            sub.add_argument('--source', choices=SOURCES, required=operation == 'pin')
            sub.add_argument('--package')
            sub.add_argument('--channel')
            sub.add_argument('--package-version')
            sub.add_argument('--allow-aur', action='store_true', help='Consider recipes without building them')
            sub.add_argument('--order', type=order_tuple, default=SOURCES)
    args = vars(parser.parse_args(argv))
    operation = args.pop('operation')
    machine = args.pop('json', False)
    desktop = args.pop('desktop', False)
    if operation == 'flatpak':
        if local_snapshot() != TESTING_SNAPSHOT or not Path('/usr/bin/flatpak').is_file():
            raise RuntimeError('Включите поддержку Flatpak в менеджере управляемой VM.')
        import neko_flatpak
        return neko_flatpak.command(sys.modules[__name__], machine=machine, **args)
    if operation == 'request-update':
        import neko_managed
        try:
            result = neko_managed.send_request(args['ticket'])
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
            if not machine:
                raise
            message = str(exc) if isinstance(exc, RuntimeError) else 'Не удалось передать план. Нажмите F5.'
            print(json.dumps({'operation': operation, 'sent': False, 'error': message}, ensure_ascii=False))
            return 1
        print(json.dumps(result) if machine else 'План отправлен. Сохраните работу и выключите NekoOS через меню Xfce.')
        return 0
    if operation == 'preview':
        print(neko_access.preview(args['file']))
        return 0
    catalog = local_catalog() if operation != 'unpin' else None
    if operation == 'games':
        check(os.geteuid() != 0 and lookup(catalog, STEAM), 'Откройте Steam в личном игровом профиле.')
        import game_window
        return game_window.run()
    if operation == 'reconcile':
        state = neko_session.reconcile(sys.modules[__name__], catalog)
        if not args['quiet']:
            print(json.dumps(state, ensure_ascii=False) if machine else
                  f"Поколение {state['generation']} · программ из каталога {len(state['installed'])}")
        return 0
    if operation == 'access':
        identity = args['identity']
        if identity == neko_access.PREVIEW:
            policy = neko_access.preview_policy(args['check'])
        else:
            check(not args['check'], 'Проверка изоляции доступна только для org.nekoos.TextPreview.')
            item = preference(catalog, identity, 'plan').get('selected')
            check(item, 'Нет выбранного способа запуска. Откройте карточку программы.')
            policy = item['permissions']
        print(json.dumps({'id': identity, **policy}, ensure_ascii=False) if machine else neko_access.describe(policy))
        return 0
    if operation == 'open':
        launch(catalog, **args)
        return 0
    if operation == 'overview':
        result = overview(catalog)
        print(json.dumps(result, ensure_ascii=False) if machine else describe(result))
        return 0
    if operation == 'list':
        rows = installed_apps(catalog)
        print(json.dumps({'installed': rows}, ensure_ascii=False) if machine else
              '\n'.join(f"{r['id']}  {r['package']} {r['version']}" for r in rows) or 'Нет установленных программ из каталога.')
        return 0
    if operation in ('install', 'remove'):
        record = preference(catalog, args['identity'], 'plan', source='arch')
        try:
            result = arch_app.request(operation, record, args['confirm'], args['graphical'])
        except (RuntimeError, OSError, subprocess.SubprocessError) as error:
            if not (machine and args['graphical']):
                raise
            message = str(error) if isinstance(error, RuntimeError) else 'Не удалось выполнить операцию. Проверьте сеть и состояние пакетов.'
            print(json.dumps({'operation': operation, 'applied': False, 'error': message}, ensure_ascii=False))
            return 1
        print(json.dumps(result, ensure_ascii=False) if machine else describe_transaction(result))
        return 0
    if operation == 'search':
        record = {'target': catalog['target'], 'results': search(catalog, **args)}
    elif operation == 'show':
        record = card(catalog, **args)
    else:
        record = preference(catalog, operation=operation, **args)
    rendered = describe(record)
    if machine:
        if operation in ('plan', 'pin'):
            record['can_open'] = can_open(record)
        if desktop:
            record['desktop'] = desktop_card(record, catalog)
        heading, details = ('', '') if 'results' in record else decision(record)
        print(json.dumps({**record, 'explanation': rendered, 'heading': heading, 'details': details},
                         ensure_ascii=False, indent=2))
    else:
        print(rendered)
    return 0 if record.get('status') in (None, 'found', 'selected', 'pinned', 'unpinned') else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f'NEKO_APPS_ERROR: {exc}')
