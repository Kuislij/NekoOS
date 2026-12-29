"""Managed sources, file handoff and user consent shared by the CLI and GTK."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import time
from urllib.parse import unquote, urlsplit

import flatpak_store as store
import neko_session

ACTIONS = ('status', 'install', 'update', 'remove', 'cleanup', 'use-arch', 'use-flatpak', 'open', 'window')
BINARY = '/usr/bin/flatpak'
RESTRICT = ('--nofilesystem=host:reset', '--nosocket=session-bus', '--no-talk-name=org.freedesktop.FileManager1',
            '--nodevice=all', '--unshare=network', '--env=GTK_USE_PORTAL=1')
TITLE = {'install': 'Установка', 'update': 'Обновление', 'remove': 'Удаление',
         'cleanup': 'Очистка общей платформы', 'use-arch': 'Переход на Arch', 'use-flatpak': 'Переход на Flatpak'}
BUSY = 'Сохраните файлы и закройте программу перед изменением источника или версии.'
PIN = 'Сначала снимите закрепление в карточке программы.'
ORIGIN = 'nekoos-flatpak-v1'


def supported(client):
    if os.geteuid() == 0 or not Path(BINARY).is_file() or not neko_session.active():
        return False
    import neko_managed
    try:
        version = client.local_snapshot()
        listing = client.arch_app.query('/usr/bin/pacman', '-Q')
        snapshot, package_set = neko_managed.current({'snapshot': version, 'facts': {
            'PACKAGES': hashlib.sha256(listing.encode()).hexdigest()}})
        return snapshot == client.TESTING_SNAPSHOT and 'flatpak' in package_set
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return False


def source_path(client, identity):
    store.ref(identity)
    pin = client.pin_path(identity)
    return pin.parent / 'sources' / pin.name


def source_choice(client, identity):
    path = source_path(client, identity)
    if not os.path.lexists(path):
        return None
    store.require(neko_session.regular(path) and
                  client.read_json(path) == {'owner': ORIGIN, 'id': identity, 'provider': 'flatpak'},
                  'Файл выбора источника изменён. Проверьте настройки программы.')
    return 'flatpak'


def choose(client, identity, provider):
    path = source_path(client, identity)
    old = source_choice(client, identity)
    if provider == 'flatpak' and not old:
        client.safe_parent(path, create=True)
        client.write_pin(path, {'owner': ORIGIN, 'id': identity, 'provider': provider})
    elif provider == 'arch' and old:
        path.unlink()
        client.sync_directory(path.parent)


def local(client):
    if not os.path.lexists(store.directory() / 'repo/config'):
        return {}
    return store.Store(client).installed()


def enrich(client, catalog):
    """Expose installed builds only. Network activity requires opening a plan."""
    if not supported(client):
        return catalog
    catalog['interfaces'].append('neko-flatpak')
    try:
        installed = local(client)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        # The Arch catalogue and recovery must be usable with a damaged remote.
        return catalog
    for identity in store.APPS:
        commit = installed.get(store.ref(identity))
        if not commit or store.RUNTIME not in installed:
            continue
        app = client.lookup(catalog, identity)
        try:
            store.check_overrides(store.directory(), identity)
        except RuntimeError:
            continue
        version = store.BUILDS[identity][commit]
        if version not in app['versions']:
            app['versions'].append(version)
        app['variants'].append({
            'provider': 'flatpak', 'channel': store.SOURCE, 'package': identity,
            'publisher': 'Xfce', 'architecture': 'x86_64', 'edition': 'desktop', 'upstream': version,
            'revision': commit, 'package_version': version + '-' + commit[:12], 'requires': ['neko-flatpak', 'x11'],
            'features': ['open-file'], 'access': ['selected-file', 'session-bus', 'x11', 'clipboard'],
            'availability': 'present', 'trust': 'verified', 'compatibility': 'verified',
            'checked_on': '2026-12-29', 'evidence': 'docs/flatpak.md'})
    return client.validate(catalog)


def default_provider(client, catalog, identity):
    if not available(catalog, identity):
        return None
    if source_choice(client, identity):
        return 'flatpak'
    app = client.lookup(catalog, identity)
    if any(v['provider'] == 'flatpak' for v in app['variants']):
        # A reviewed Arch package in a repository is not necessarily installed.
        if not native(client, catalog, identity):
            return 'flatpak'
    return None


def available(catalog, identity):
    return identity in store.APPS and 'neko-flatpak' in catalog['interfaces']


def native(client, catalog, identity):
    plan = client.plan(catalog, identity, source='arch')
    return plan['selected']['package_version'] if client.installed_launcher(plan) else None


def version(identity, rows):
    return store.BUILDS[identity].get(rows.get(store.ref(identity)))


def build_label(current, *, latest=False):
    """Keep the upstream version and the signed revision visible together."""
    identity = current['id']
    if latest:
        commit = next(iter(store.BUILDS[identity]))
    else:
        commit = current['installed'].get(store.ref(identity))
        if not commit:
            return None
    store.require(commit in store.BUILDS[identity])
    return store.BUILDS[identity][commit] + ' · ' + commit[:12]


def state(client, identity):
    store.ref(identity)
    store.require(supported(client), 'Включите поддержку Flatpak в менеджере управляемой VM.')
    store.check_overrides(store.directory(), identity)
    rows = local(client)
    generation = neko_session.active()
    pin = client.read_pin(client.pin_path(identity), identity)
    arch = native(client, client.catalog_for_snapshot(client.TESTING_SNAPSHOT), identity)
    flatpak = version(identity, rows)
    choice = source_choice(client, identity)
    if pin:
        chosen = pin['provider']
    else:
        chosen = choice or ('arch' if arch else 'flatpak' if flatpak else None)
    if chosen == 'arch' and not arch or chosen == 'flatpak' and not flatpak:
        chosen = None
    return {'id': identity, 'generation': generation, 'arch': arch, 'flatpak': flatpak,
            'selected': chosen, 'pin': pin, 'preference': choice, 'installed': rows,
            'latest': next(iter(store.BUILDS[identity].values())), 'runtime': store.RUNTIME,
            'permissions': store.permissions(identity), 'free_bytes': shutil.disk_usage(Path.home()).free,
            'cleanup': bool(rows and not any(k.startswith('app/') for k in rows)
                            and store.Store(client).cleanup(rows))}


def ensure_idle(identity):
    result = subprocess.run(['/usr/bin/pgrep', '-u', str(os.geteuid()), '-x', store.APPS[identity][1]],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    store.require(result.returncode == 1, BUSY)


def operate(client, identity, action, *, reviewed=None, progress=None, cancellable=None):
    """Return a plan, or re-resolve and apply only its exact confirmation token."""
    store.ref(identity)
    store.require(action in TITLE and (reviewed is None or store.CHECKSUM.fullmatch(reviewed)), store.CHANGED)
    lock = client.pin_path(identity)
    with client.pin_lock(lock.parent / 'flatpak.lock'), client.pin_lock(lock.with_suffix('.lock')):
        current = state(client, identity)
        if current['pin'] and action != 'cleanup':
            store.require(action == 'install' and current['pin']['provider'] == 'arch', PIN)
        if action in ('use-arch', 'use-flatpak'):
            target = action[4:]
            store.require(current[target] and current['selected'] != target and current['arch'] and current['flatpak'],
                          'Для переключения установите обе версии.')
            plan = {key: value for key, value in current.items() if key != 'free_bytes'}
            plan['operation'] = action
            ticket = store.ticket(plan)
            if reviewed:
                store.require(reviewed == ticket, store.CHANGED)
                ensure_idle(identity)
                choose(client, identity, target)
            result = {**plan, 'ticket': ticket, 'applied': bool(reviewed)}
        else:
            if action == 'remove':
                store.require(not current['preference'], 'Сначала вернитесь к сборке Arch.')
            if reviewed and action in ('update', 'remove'):
                ensure_idle(identity)
            backend = store.Store(client, create=action == 'install')
            result = backend.transact(identity, action, current['generation'], reviewed=reviewed,
                                      progress=progress, cancellable=cancellable)
    if result['applied']:
        # The transaction has already committed, even if a custom launcher prevents
        # integration. Preserve that distinction for a repair on the next login.
        try:
            neko_session.reconcile(client, client.local_catalog())
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            result['menu_warning'] = 'Изменения применены. Повторите сверку меню при следующем входе.'
    return result


def launcher(identity):
    name = store.APPS[identity][0]
    icon = identity if identity == store.MOUSEPAD else 'image-x-generic'
    category = 'Utility;TextEditor;' if identity == store.MOUSEPAD else 'Graphics;Viewer;'
    return (f'[Desktop Entry]\nType=Application\nName={name} (Flatpak)\nIcon={icon}\n'
            f'TryExec={BINARY}\nExec=/usr/local/bin/neko-apps flatpak open {identity} -- %f\n'
            f'Terminal=false\nCategories={category}\nX-NekoOS-Owner={ORIGIN}\n').encode()


def reconcile(client, catalog, entries):
    result = {}
    for identity in store.APPS:
        item = client.lookup(catalog, identity)
        ready = bool(item and any(v['provider'] == 'flatpak' and v['channel'] == store.SOURCE
                                  for v in item['variants']))
        path = entries / ('org.nekoos.Flatpak.' + store.APPS[identity][0] + '.desktop')
        if ready or os.path.lexists(path):
            result['flatpak/' + identity] = neko_session.update_entry(client, path, launcher(identity), ready)
    return result


def document_path(item):
    if item.startswith('file:'):
        uri = urlsplit(item)
        store.require(uri.netloc in ('', 'localhost') and not (uri.query or uri.fragment), 'Нужен локальный файл.')
        item = unquote(uri.path, errors='strict')
    file = Path(item)
    store.require(file.is_absolute() and file.resolve() == file and stat.S_ISREG(file.lstat().st_mode)
                  and all(c.isprintable() for c in str(file)), 'Выберите обычный локальный файл без ссылок.')
    return file


@contextmanager
def portal(identity, file):
    """Use a unique transient grant. Never revoke another application's document."""
    if not file:
        yield []
        return
    path = document_path(file)
    access = '--allow-write' if identity == store.MOUSEPAD else '--forbid-write'
    command = [BINARY, 'document-export', '--unique', '--transient', '--allow-read', access,
               '--forbid-delete', '--forbid-grant-permission', '--app=' + identity, '--', str(path)]
    result = subprocess.run(command, capture_output=True, timeout=20, text=True)
    store.require(result.returncode == 0, 'Портал не открыл выбранный файл. Проверьте сеанс и права на документ.')
    exported = Path(result.stdout.removesuffix('\n'))
    base = Path('/run/user') / str(os.geteuid()) / 'doc'
    token = exported.parent.name
    store.require(exported.parent.parent == base and re.fullmatch('[a-zA-Z0-9_-]{1,128}', token),
                  'Получен неизвестный путь портала.')
    try:
        store.require(exported.name == path.name and exported.is_file(), 'Документ недоступен через портал.')
        yield [str(exported)]
    finally:
        result = subprocess.run([BINARY, 'document-unexport', '--doc-id', '--', token],
                                capture_output=True, timeout=15)
        store.require(result.returncode == 0, 'Портал не подтвердил отзыв доступа. Завершите сеанс.')


@contextmanager
def thumbnails(identity, args):
    """Run Ristretto's own signed thumbnail service with the same restricted grants.

    The private installation is deliberately absent from the desktop's global
    D-Bus service search path. Do not copy its unrestricted activation command.
    """
    if identity != store.VIEWER:
        yield
        return
    from gi.repository import Gio, GLib
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def active():
        return bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                             'NameHasOwner', GLib.Variant('(s)', (identity + '.Thumbnailer1',)), None,
                             Gio.DBusCallFlags.NONE, 1500, None).unpack()[0]

    helper = None
    try:
        if not active():
            helper = subprocess.Popen([*args, '--command=/app/lib/tumbler-1/tumblerd', identity],
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, cwd=Path.home())
            end = time.monotonic() + 6
            while helper.poll() is None and time.monotonic() < end and not active():
                time.sleep(.1)
        yield
    finally:
        if helper and helper.poll() is None:
            helper.terminate()
            try:
                helper.wait(timeout=5)
            except subprocess.TimeoutExpired:
                helper.kill()
                helper.wait()


def open_app(client, identity, urls=(), expected=None):
    store.ref(identity)
    store.require(len(urls) <= 1, 'Выберите один документ.')
    current = state(client, identity)
    rows = current['installed']
    commit = rows.get(store.ref(identity))
    pin = current['pin']
    store.require(commit and store.RUNTIME in rows and (not expected or expected == commit), store.CHANGED)
    store.require(not pin or (pin['provider'] == 'flatpak' and pin['revision'] == commit), PIN)
    # Reject dispatch to an existing instance. Otherwise the launcher might
    # revoke its grant before the other process had opened the document.
    if urls:
        ensure_idle(identity)
    args = [BINARY, 'run', '--user', '--arch=x86_64', '--branch=stable',
            '--commit=' + commit, '--runtime-commit=' + rows[store.RUNTIME], *RESTRICT]
    with portal(identity, urls[0] if urls else None) as files, thumbnails(identity, args):
        result = subprocess.run([*args, identity, *files], stdin=subprocess.DEVNULL, cwd=Path.home())
        store.require(result.returncode == 0, 'Не удалось запустить Flatpak. Проверьте источник и платформу.')


def size(amount):
    return f'{amount / 2**20:.1f} МиБ'


def access_text(identity):
    mode = 'чтение и запись' if identity == store.MOUSEPAD else 'только чтение'
    return ('Flatpak получает выбранный документ через портал (' + mode + '). '
            'Внешняя сеть и прямой доступ ко всей домашней папке отключены. '
            'Сеанс D-Bus фильтруется. X11, IPC и буфер обмена общие.')


def describe(plan):
    identity = plan['id']
    name = store.APPS[identity][0]
    operation = plan.get('operation')
    if not operation:
        lines = [f"{name}   ·   Arch {plan['arch'] or '—'}   ·   Flatpak {build_label(plan) or '—'}",
                 'Источник запуска — ' + (plan['selected'] or 'не выбран'),
                 'Flathub   ·   ' + build_label(plan, latest=True) + '   ·   Freedesktop 26.08   ·   x86_64',
                 'Профиль — ' + plan['permissions']['profile'], access_text(identity)]
    elif operation in ('use-arch', 'use-flatpak'):
        lines = [TITLE[operation] + '   ·   ' + name,
                 f"Arch {plan['arch']}   ·   Flatpak {build_label(plan)}",
                 '', 'Кнопка «Открыть» в центре приложений будет запускать выбранную сборку.',
                 'Обе сборки останутся установленными. У каждой свои настройки. '
                 'Чтобы продолжить работу, откройте тот же документ.', '',
                 access_text(identity) if operation == 'use-flatpak' else
                 'Сборка Arch работает с правами вашего пользователя и имеет доступ к файлам и сети.']
    elif operation in ('remove', 'cleanup'):
        if operation == 'cleanup':
            lines = ['Удалить платформу Freedesktop 26.08?', 'Она больше не нужна установленным программам NekoOS.']
        else:
            lines = ['Удалить ' + name + ' из Flatpak?', 'Профиль и документы останутся в домашней папке.',
                     'Общая платформа сохраняется. Очистить её можно отдельно, когда она свободна.']
    elif not plan['operations']:
        lines = ['Доступных проверенных обновлений нет.']
    else:
        lines = [TITLE[operation] + '   ·   ' + name + '   ·   Flathub',
                 'Источник — ' + store.ORIGIN, 'Среда — Freedesktop 26.08, x86_64']
        for item in plan['operations']:
            if item.get('subpaths'):
                if item['action'] == 'update':
                    lines.append('Русский перевод   ·   ' + item['commit'][:12])
                continue
            title = ('Платформа' if item['ref'] == store.RUNTIME else
                     name + ' ' + store.BUILDS[identity][item['commit']])
            old = plan['before'].get(item['ref'])
            revision = (old[:12] + ' → ' if old else '') + item['commit'][:12]
            lines.append(f"{title}   ·   {revision}   ·   {size(item['download_bytes'])}")
        if plan['language_download_max_bytes']:
            lines.append('Дополнительно загрузятся только русские переводы. '
                         'Сервер указывает размер всех языков вместе, точный объём загрузки переводов неизвестен.')
        lines.extend([f"Загрузка без переводов {size(plan['download_bytes'])}. "
                      f"На диске с переводами {size(plan['installed_bytes'])}.",
                      'Профиль — ' + plan['permissions']['profile'], access_text(identity)])
    if 'free_bytes' in plan:
        lines.append('Свободно в домашней папке ' + size(plan['free_bytes']) + '.')
    if plan.get('applied'):
        lines.append(plan.get('menu_warning') or 'Изменения применены.')
    return '\n'.join(lines)


def command(client, *, action, identity, document=None, confirm=None, machine=False):
    store.ref(identity)
    store.require(action in ACTIONS and (action == 'open' or document is None)
                  and (action in TITLE or confirm is None), 'Недопустимая операция с Flatpak.')
    if action == 'window':
        import flatpak_window
        return flatpak_window.run(client, identity)
    if action == 'open':
        open_app(client, identity, [document] if document else [])
        return 0
    plan = state(client, identity) if action == 'status' else operate(client, identity, action, reviewed=confirm)
    if machine:
        print(json.dumps(plan, ensure_ascii=False))
    else:
        print(describe(plan))
        if not confirm and (plan.get('operations') or action.startswith('use-')):
            print('Для подтверждения повторите команду с --confirm ' + plan['ticket'])
    return 0
