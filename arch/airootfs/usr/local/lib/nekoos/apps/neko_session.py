"""Reconcile user launchers with the running root. User documents never belong to a generation."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
from urllib.parse import urlsplit

GENERATION = Path('/usr/share/nekoos/managed-generation')
PACMAN_LOCK = Path('/var/lib/pacman/db.lck')
BROWSERS = {'org.mozilla.firefox': ('firefox', 'Firefox'), 'io.gitlab.librewolf-community': ('librewolf', 'LibreWolf')}
ID = re.compile('gen-[a-f0-9]{32}')
VERSION = re.compile('[0-9][a-zA-Z0-9._+~-]{0,80}')
ORIGIN = 'neko-apps-v1'


def active():
    try:
        info = GENERATION.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_size > 64:
        raise RuntimeError('Некорректная метка системного поколения.')
    name = GENERATION.read_text().strip()
    if not ID.fullmatch(name):
        raise RuntimeError('Некорректное системное поколение.')
    return name


def base(variable, fallback):
    path = Path(os.environ.get(variable) or Path.home() / fallback)
    if not path.is_absolute() or '..' in path.parts:
        raise RuntimeError('Неподходящий путь к данным пользователя.')
    return path


def profile(identity, version):
    if identity not in BROWSERS or not VERSION.fullmatch(version):
        raise ValueError('Нет проверенного профиля для этой версии.')
    return base('XDG_DATA_HOME', '.local/share') / 'nekoos/profiles' / identity / 'arch' / version


def launcher(identity):
    package, name = BROWSERS[identity]
    return (f'[Desktop Entry]\nType=Application\nName={name}\nIcon={package}\n'
            f'TryExec=/usr/bin/{package}\nExec=/usr/local/bin/neko-apps open {identity} -- %U\n'
            'Terminal=false\nCategories=Network;WebBrowser;\n'
            'MimeType=text/html;application/xhtml+xml;x-scheme-handler/http;x-scheme-handler/https;\n'
            f'X-NekoOS-Owner={ORIGIN}\n').encode()


def regular(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1


def update_entry(client, path, content, wanted):
    safe = regular(path)
    if safe is not None:
        if not safe or path.stat().st_size != len(content) or path.read_bytes() != content:
            return 'user'
        if not wanted:
            path.unlink()
            client.sync_directory(path.parent)
        return 'active' if wanted else 'absent'
    if not wanted:
        return 'absent'
    # Publish a complete new desktop entry without replacing one that appeared
    # after the check. Existing user launchers (including edits) always win.
    write(client, path, content, replace=False)
    return 'active'


def write(client, path, content, *, replace):
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix='.neko-')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(temp, path)
        else:
            os.link(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)
    client.sync_directory(path.parent)


def save(client, path, record):
    client.safe_parent(path, create=True)
    exists = regular(path)
    if exists is not None:
        if not exists:
            raise RuntimeError('Небезопасный путь к журналу программ.')
        previous = client.read_json(path)
        if not isinstance(previous, dict) or previous.get('owner') != ORIGIN:
            raise RuntimeError('Текущий журнал создан другой программой.')
        if previous == record:
            return
    write(client, path, (json.dumps(record, sort_keys=True, indent=2) + '\n').encode(), replace=bool(exists))


def reconcile(client, catalog):
    generation = active()
    if not generation:
        raise RuntimeError('Сверка поколений доступна в управляемой VM.')
    if os.geteuid() == 0:
        raise RuntimeError('Запускайте сверку от имени владельца сеанса.')
    state = base('XDG_STATE_HOME', '.local/state') / 'nekoos/apps'
    entries = base('XDG_DATA_HOME', '.local/share') / 'applications'
    with client.pin_lock(state / 'reconcile.lock'):
        if os.path.lexists(PACMAN_LOCK):
            raise RuntimeError('Занята база пакетов. Повторите сверку после завершения операции.')
        installed = client.installed_apps(catalog)
        ready = {}
        for app in installed:
            ident = app['id']
            decision = client.preference(catalog, ident, 'plan')
            selected = decision.get('selected') or {}
            if app.get('provider') == 'flatpak':
                app['can_open'] = selected.get('revision') == app['commit'] and client.can_open(decision)
                app['profile'] = str(Path.home() / '.var/app' / ident)
                continue
            app['provider'] = 'arch'
            app['can_open'] = (selected.get('package_version') == app['version']
                               and client.installed_launcher(decision) is not None)
            if app['can_open'] and ident in BROWSERS:
                app['profile'] = str(profile(ident, app['version']))
                ready[ident] = app
        client.safe_parent(entries / 'mimeinfo.cache', create=True)
        if os.path.lexists(PACMAN_LOCK) or generation != active():
            raise RuntimeError('Поколение или база пакетов изменились во время сверки.')
        status = {}
        for ident, (package, _) in BROWSERS.items():
            entry = entries / (package + '.desktop')
            status[ident] = update_entry(client, entry, launcher(ident), ident in ready)
        if 'neko-flatpak' in catalog['interfaces']:
            import neko_flatpak
            status.update(neko_flatpak.reconcile(client, catalog, entries))
        # Rebuild the MIME cache even after a crash between file publication and
        # state commit. Never rewrite a user's mimeapps.list or desktop override.
        if regular(entries / 'mimeinfo.cache') is False:
            raise RuntimeError('Небезопасный путь к кэшу ассоциаций.')
        subprocess.run(['/usr/bin/update-desktop-database', str(entries)], check=True,
                       timeout=10, env={'PATH': '/usr/bin', 'LC_ALL': 'C'}, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        record = {'format': 1, 'owner': ORIGIN, 'generation': generation,
                  'installed': installed, 'launchers': status}
        save(client, state / 'generations' / (generation + '.json'), record)
        save(client, state / 'current.json', record)
        return record


def browser_args(identity, version, urls):
    if len(urls) > 16:
        raise ValueError('Слишком много адресов.')
    targets = []
    for url in urls:
        if not url.isprintable() or len(url) > 8192 or url.startswith(('-', '//')):
            raise ValueError('Некорректный адрес или путь к файлу.')
        # Both gtk-launch and gio launch can expand a local %U as an
        # absolute filename. Keep # and ? in the filename, never as URL syntax.
        if url.startswith('/'):
            url = Path(url).as_uri()
        parts = urlsplit(url)
        remote = (url.lower().startswith(('https://', 'http://')) and parts.hostname and parts.username is None
                  and parts.password is None)
        local = (url.lower().startswith('file:') and parts.netloc in ('', 'localhost')
                 and parts.path.startswith('/') and not parts.path.startswith('//'))
        if not (len(url) <= 8192 and (remote or local)):
            raise ValueError('Поддерживаются только файлы и адреса HTTP или HTTPS без данных входа.')
        targets.append(url)
    folder = profile(identity, version)
    return ['/usr/bin/' + BROWSERS[identity][0], '--profile', str(folder), *targets]


def open_browser(client, identity, version, urls):
    args = browser_args(identity, version, urls)
    folder = Path(args[2])
    client.safe_parent(folder / 'prefs.js', create=True)
    info = folder.lstat()
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise RuntimeError('Проверьте владельца и разрешения профиля.')
    # Never silently migrate an older profile or pass --allow-downgrade.
    subprocess.Popen(args, cwd=Path.home(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
