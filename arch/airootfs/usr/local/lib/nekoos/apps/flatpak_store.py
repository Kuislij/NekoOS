"""The private, per-user Flathub installation used by NekoOS.

Only this module imports libflatpak. Querying the native catalogue works on
generations where the optional component has never been installed.
"""
import base64
import configparser
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

import neko_session

SOURCE = 'neko-flathub'
ORIGIN = 'https://dl.flathub.org/repo/'
# Public key in https://dl.flathub.org/repo/flathub.flatpakrepo
KEY_SHA256 = '8bdc20abc4e19c0796460beb5bfe0e7aa4138716999e19c6f2dbdd78cc41aeaa'
KEYS = ['6E5C05D979C76DAF93C081354184DD4D907A7CAE', '54A6CDDD8919FB204200D8AC562702E9E3ED7EE8']
MOUSEPAD = 'org.xfce.mousepad'
VIEWER = 'org.xfce.ristretto'
RUNTIME = 'runtime/org.freedesktop.Platform/x86_64/26.08'
PLATFORM_RU = 'runtime/org.freedesktop.Platform.Locale/x86_64/26.08'
APPS = {MOUSEPAD: ('Mousepad', 'mousepad'), VIEWER: ('Ristretto', 'ristretto')}
LANGUAGES = {app: f'runtime/{app}.Locale/x86_64/stable' for app in APPS}
# libflatpak reports sizes for the entire multilingual extension, even for
# a subpath. Sizes below are the measured deployments of the reviewed /ru.
RUSSIAN = {
    PLATFORM_RU: ('557338797c901f501857b534e7b6433289e1183535e2280726acf4557693098c', 17478656),
    LANGUAGES[MOUSEPAD]: ('27930c1f01b1f88a304bc06f1ffa4bd8c9c2bc200db237ca7b248bef4aff2b5c', 112128),
    LANGUAGES[VIEWER]: ('b634cbb887a6baa156621476d3e3a2cf3524139ed1410f810b1bbc6274884e3b', 85504),
}
# Previous /ru deployments remain readable. They can never be the target
# of a new download, even if an old commit still has a valid signature.
PREVIOUS_RU = {
    LANGUAGES[MOUSEPAD]: '3808c4e0e714c3002d85da3592f1e8fa6dcb6e3753217fcaff7325cbf646346f',
    LANGUAGES[VIEWER]: '08d28365603737b97766f697f43e7b4660f25ac11defbf02d9c22a50fd7d54de',
}
# An upstream release and a signed OSTree commit are distinct version axes.
# The first entry may be installed or selected as an update. Older, explicitly
# reviewed commits are recognised on existing installations only.
BUILDS = {
    MOUSEPAD: {
        'b8acef40af8747d3f107f7cbb301f8c4e8a1269544183e2ba58b3c7068873bd3': '0.7.1',
        'b97765084ffe28366e126533ebae38fc2420f5997c863c45548e5019df60964b': '0.7.1',
        '450dd6e10260e53bdb373cdea688771861de824f5a78539f59809c0165d9b46b': '0.7.0',
    },
    VIEWER: {
        'd802101658103969d8aa180c01df7014f7176c0881114d0cdaeff2c58f4126f9': '0.14.1',
        '4e3876b81b024de5d9a0837ef1d92f6b004f5d36fadf622fa5dd6a4fd58ab4b6': '0.14.1',
    },
}
CHECKSUM = re.compile(r'[a-f0-9]{64}')
SPACE_RESERVE = 512 * 1024 * 1024
TRUST = 'Проверка источника Flathub не пройдена. Изменения заблокированы.'
REVIEW = 'Сборка, зависимости или разрешения изменились. Нужна новая проверка NekoOS.'
NETWORK = 'Источник не ответил. Проверьте сеть и повторите запрос.'
SPACE = 'Недостаточно места в домашней папке для загрузки, установки и резерва Flatpak.'
CHANGED = 'План изменился. Откройте его заново и проверьте версии и размеры.'
SUBSET = 'Не совпадает состав перевода. Нужен проверенный набор /ru.'
INCOMPLETE = 'План Flatpak неполный. Проверьте приложение, переводы и общую платформу.'


def require(condition, reason=REVIEW):
    if not condition:
        raise RuntimeError(reason)


def require_current(key, digest, expected):
    require(isinstance(digest, str) and CHECKSUM.fullmatch(digest))
    require(digest == expected, f'{REVIEW} {key} · {digest[:12]}, ожидалась {expected[:12]}.')


def ref(identity):
    require(identity in APPS, 'Для этой программы нет проверенной сборки Flatpak.')
    return f'app/{identity}/x86_64/stable'


def directory():
    return neko_session.base('XDG_DATA_HOME', '.local/share') / 'nekoos/flatpak'


def verify_file(path, limit):
    st = path.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and st.st_nlink == 1
            and 0 < st.st_size <= limit and not st.st_mode & 0o022, TRUST)


def parse_key(payload):
    require(len(payload) <= 32768, TRUST)
    config = configparser.ConfigParser(interpolation=None)
    try:
        config.read_string(payload.decode('utf-8'))
        repo = config['Flatpak Repo']
        require(repo['Url'] == ORIGIN, TRUST)
        key = base64.b64decode(repo['GPGKey'], validate=True)
    except (configparser.Error, KeyError, ValueError) as error:
        raise RuntimeError(TRUST) from error
    require(hashlib.sha256(key).hexdigest() == KEY_SHA256, TRUST)
    return key


def fetch_key():
    result = subprocess.run(['/usr/bin/curl', '-q', '--proto', '=https', '--fail', '--silent',
                             '--retry', '2', '--retry-delay', '1', '--connect-timeout', '8',
                             '--max-time', '12', '--max-filesize', '32768',
                             '--', ORIGIN + 'flathub.flatpakrepo'], capture_output=True, timeout=40)
    require(result.returncode == 0, NETWORK if result.returncode in (6, 7, 22, 28, 52, 55, 56) else TRUST)
    return parse_key(result.stdout)


def verify_config(config):
    expected = f'remote "{SOURCE}"'
    require(set(config.sections()) == {'core', expected} and not config.defaults(), TRUST)
    remote = config[expected]
    # OSTree uses case-sensitive key names. Do not ignore a conflicting key,
    # an alternate content URL, a mirror list, or an alternate keyring.
    require(remote.get('url') == ORIGIN and remote.get('gpg-verify') == 'true'
            and remote.get('gpg-verify-summary') == 'true'
            and set(remote) <= {'url', 'gpg-verify', 'gpg-verify-summary', 'xa.title', 'xa.comment',
                                'xa.description', 'xa.icon', 'xa.homepage', 'xa.default-branch'}
            and config['core'].get('mode') == 'bare-user-only'
            and not set(config['core']).intersection({'parent', 'alternates', 'collection-id'}), TRUST)


def verify_origin(root):
    repo = root / 'repo'
    path = repo / 'config'
    ring = repo / (SOURCE + '.trustedkeys.gpg')
    try:
        require(repo.resolve() == repo, TRUST)
        verify_file(path, 32768)
        verify_file(ring, 32768)
        config = configparser.ConfigParser(interpolation=None, delimiters=('=',), strict=True)
        config.optionxform = str
        config.read_string(path.read_text())
        verify_config(config)
        # Importing a key adds local trust packets. Compare the full set of
        # fingerprints in the actual GPG keyring, not its serialised bytes.
        with tempfile.TemporaryDirectory() as home:
            keys = subprocess.run(['/usr/bin/gpg', '--no-options', '--homedir', home, '--batch',
                                   '--no-autostart', '--with-colons', '--show-keys', '--', str(ring)],
                                  capture_output=True, timeout=8, env={'PATH': '/usr/bin', 'LC_ALL': 'C'})
        rows = [line.split(':') for line in keys.stdout.decode('utf-8').splitlines()]
        require(keys.returncode == 0 and [r[0] for r in rows if r[0] in ('pub', 'sub', 'sec', 'ssb')] == ['pub', 'sub']
                and [r[9] for r in rows if r[0] == 'fpr'] == KEYS
                and all(r[1] not in ('r', 'e', 'd', 'i') for r in rows if r[0] in ('pub', 'sub')), TRUST)
    except (OSError, configparser.Error, ValueError, IndexError, subprocess.SubprocessError) as error:
        raise RuntimeError(TRUST) from error


def check_overrides(root, identity):
    # The plan is valid only for the permissions we actually present. A
    # pre-existing user or administrator override requires separate review.
    for path in (root, Path('/var/lib/flatpak')):
        overrides = path / 'overrides'
        require(not overrides.is_symlink() and not any(os.path.lexists(overrides / file)
                for file in ('global', identity)), 'Обнаружены местные исключения Flatpak. Проверьте разрешения.')


def parse_metadata(identity, text):
    config = configparser.ConfigParser(interpolation=None, delimiters=('=',), strict=True)
    config.optionxform = str
    try:
        config.read_string(text)
        app = config['Application']
        require(app['name'] == identity and app['runtime'] == RUNTIME.split('/', 1)[1]
                and app['command'] == APPS[identity][1])
        context = config['Context']
        require(set(context) == {'shared', 'sockets', 'filesystems'})
        sockets = {'fallback-x11', 'wayland'}
        sections = {'Application', 'Context', 'Build'}
        if identity == VIEWER:
            sections.update(('Environment', 'Session Bus Policy'))
            sockets.add('session-bus')
            require(dict(config['Session Bus Policy']) == {'org.freedesktop.FileManager1': 'talk'}
                    and dict(config['Environment']) == {
                        'GDK_PIXBUF_MODULE_FILE': '/app/lib/gdk-pixbuf-2.0/2.10.0/loaders.cache'})
        require(not config.defaults() and all(s in sections or s in
                (f'Extension {identity}.Locale', f'Extension {identity}.Debug') for s in config.sections()))
        require(context['shared'] == 'ipc;' and set(context['sockets'].rstrip(';').split(';')) == sockets
                and set(context['filesystems'].rstrip(';').split(';')) == {'host', 'xdg-run/gvfs'})
    except (configparser.Error, KeyError, ValueError) as error:
        raise RuntimeError(REVIEW) from error


def ticket(plan):
    data = json.dumps(plan, sort_keys=True, ensure_ascii=True, separators=(',', ':')).encode()
    return hashlib.sha256(data).hexdigest()


def no_default_route():
    """Only refine an ambiguous download error. Never relax a trust decision."""
    try:
        for protocol in ('-4', '-6'):
            routes = subprocess.run(['/usr/bin/ip', protocol, 'route', 'show', 'default'],
                                    capture_output=True, timeout=3)
            if routes.returncode or routes.stdout.strip():
                return False
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def flatpak_modules(root):
    # libflatpak caches the location for the lifetime of the process.
    os.environ['FLATPAK_USER_DIR'] = str(root)
    try:
        import gi
        gi.require_version('Flatpak', '1.0')
        from gi.repository import Flatpak, GLib, Gio
    except (ValueError, ImportError) as error:
        raise RuntimeError('Поддержка Flatpak недоступна на этом поколении.') from error
    return Flatpak, GLib, Gio


class Store:
    def __init__(self, client, *, create=False):
        self.root = directory()
        self.russian = (os.environ.get('LC_ALL') or os.environ.get('LC_MESSAGES') or
                        os.environ.get('LANG', '')).split('_', 1)[0].lower() == 'ru'
        require(os.geteuid() != 0, 'Устанавливайте приложения из сеанса пользователя.')
        client.safe_parent(self.root / 'repo', create=True)
        st = self.root.lstat()
        require(st.st_uid == os.geteuid() and not st.st_mode & 0o022, TRUST)
        repo = self.root / 'repo'
        require(repo.resolve() == repo and not (repo / 'config').is_symlink(), TRUST)
        # A first visit without network must not leave a half-configured
        # installation which prevents the next attempt.
        key = fetch_key() if create and not (repo / 'config').exists() else None
        self.fp, self.glib, self.gio = flatpak_modules(self.root)
        try:
            self.installation = self.fp.Installation.new_user(None)
            require(self.installation.get_is_user()
                    and self.installation.get_path().get_path() == str(self.root), TRUST)
            remotes = self.installation.list_remotes(None)
            if create and not remotes:
                require(not self.installation.list_installed_refs(None), TRUST)
                remote = self.fp.Remote.new(SOURCE)
                remote.set_url(ORIGIN)
                remote.set_gpg_verify(True)
                remote.set_gpg_key(self.glib.Bytes.new(key or fetch_key()))
                require(self.installation.add_remote(remote, False, None), TRUST)
            self.verify()
        except self.glib.Error as error:
            raise RuntimeError(TRUST) from error

    def verify(self):
        verify_origin(self.root)
        remotes = self.installation.list_remotes(None)
        require(len(remotes) == 1, TRUST)
        item = remotes[0]
        require(item.get_name() == SOURCE and item.get_url() == ORIGIN and item.get_gpg_verify()
                and not (item.get_disabled() or item.get_filter() or item.get_collection_id()), TRUST)

    def installed(self):
        rows = {}
        try:
            for item in self.installation.list_installed_refs(None):
                key = item.format_ref()
                require(item.get_origin() == SOURCE and key not in rows, TRUST)
                digest = item.get_commit()
                require(isinstance(digest, str) and CHECKSUM.fullmatch(digest))
                if key in RUSSIAN:
                    require(item.get_subpaths() == ['/ru'], SUBSET)
                    require(digest in (RUSSIAN[key][0], PREVIOUS_RU.get(key)),
                            f'Неизвестный перевод {digest[:12]}. Нужна проверка NekoOS.')
                elif key != RUNTIME:
                    identity = item.get_name()
                    require(key == ref(identity) and digest in BUILDS[identity])
                    parse_metadata(identity, item.load_metadata(None).get_data().decode())
                rows[key] = digest
        except (self.glib.Error, UnicodeError) as error:
            raise RuntimeError(REVIEW) from error
        return rows

    def unused(self):
        try:
            return {r.format_ref() for r in self.installation.list_unused_refs('x86_64', None)}
        except self.glib.Error as error:
            raise RuntimeError(REVIEW) from error

    def cleanup(self, before):
        if not before or any(key.startswith('app/') for key in before):
            return set()
        allowed = {RUNTIME, *RUSSIAN}
        return set(before) if set(before) <= allowed.intersection(self.unused()) else set()

    def languages(self, operation, identity, before):
        if operation == 'cleanup':
            return set(before).intersection(RUSSIAN)
        if operation == 'remove':
            return {LANGUAGES[identity]}.intersection(before)
        locales = {PLATFORM_RU, LANGUAGES[identity]}
        wanted = locales.difference(before) if self.russian else set()
        if operation == 'update':
            wanted.update(key for key in locales & before.keys() if before[key] != RUSSIAN[key][0])
        return wanted

    def issue(self, error):
        fp, gio = self.fp, self.gio
        if error.matches(fp.error_quark(), fp.Error.OUT_OF_SPACE):
            return SPACE
        if error.matches(fp.error_quark(), fp.Error.UNTRUSTED) or error.domain in (
                'g-tls-error-quark', 'ostree-gpg-error-quark', 'ostree-sign-error-quark'):
            return TRUST
        if error.matches(gio.io_error_quark(), gio.IOErrorEnum.CANCELLED):
            return 'Запрос отменён. Проверьте перечень установленных приложений.'
        if error.matches(fp.error_quark(), fp.Error.RUNTIME_USED):
            return 'Платформа ещё нужна другой программе.'
        if no_default_route():
            return NETWORK
        if (error.domain in ('g-resolver-error-quark', 'soup-session-error-quark', 'soup-http-error-quark')
                or any(error.matches(gio.io_error_quark(), code) for code in (
                    gio.IOErrorEnum.TIMED_OUT, gio.IOErrorEnum.HOST_UNREACHABLE, gio.IOErrorEnum.HOST_NOT_FOUND,
                    gio.IOErrorEnum.NETWORK_UNREACHABLE, gio.IOErrorEnum.CONNECTION_REFUSED))):
            return NETWORK
        if error.matches(fp.error_quark(), fp.Error.REF_NOT_FOUND):
            return 'В источнике нет этой версии. Проверьте актуальность каталога.'
        return 'Flatpak не завершил операцию. Повторите проверку. Переход на другую сборку отключён.'

    def operations(self, transaction, operation, identity, before):
        rows = []
        extra = self.languages(operation, identity, before)
        allowed = {ref(identity), RUNTIME, *extra}
        expected = set(before) if operation == 'cleanup' else {ref(identity), *extra}
        for item in transaction.get_operations():
            key, remote = item.get_ref(), item.get_remote()
            kind = item.get_operation_type().value_nick
            require(key in allowed, 'В плане Flatpak есть лишняя или повторная зависимость.')
            allowed.remove(key)
            if operation in ('remove', 'cleanup'):
                require(kind == 'uninstall' and key in before and key in expected)
                digest = before[key]
                size = footprint = 0
            else:
                require(remote == SOURCE, TRUST)
                require(kind in ('install', 'update') and (kind == 'update') == (key in before), CHANGED)
                digest = item.get_commit()
                require(isinstance(digest, str) and CHECKSUM.fullmatch(digest))
                if key in extra:
                    require(item.get_subpaths() == ['/ru'], SUBSET)
                    require_current(key, digest, RUSSIAN[key][0])
                else:
                    require(not item.get_subpaths(), 'Flatpak предложил только часть приложения или платформы.')
                if key == ref(identity):
                    require_current(key, digest, next(iter(BUILDS[identity])))
                    require(item.get_metadata() is not None, 'Не удалось прочитать разрешения приложения.')
                    parse_metadata(identity, item.get_metadata().to_data()[0])
                size, footprint = item.get_download_size(), item.get_installed_size()
                require(0 < size < 2**32 and 0 < footprint < 2**33,
                        'Flatpak не подтвердил объём загрузки или установки.')
            entry = {'action': kind, 'ref': key, 'commit': digest, 'download_bytes': size,
                     'installed_bytes': footprint}
            if key in extra and kind != 'uninstall':
                entry.update(subpaths=['/ru'], full_download_bytes=size, full_installed_bytes=footprint,
                             download_bytes=0, installed_bytes=RUSSIAN[key][1])
            rows.append(entry)
        planned = {r['ref'] for r in rows}
        require(extra <= planned and (operation == 'update' or expected <= planned), INCOMPLETE)
        if operation in ('install', 'update'):
            require(RUNTIME in before or RUNTIME not in allowed, INCOMPLETE)
        return rows

    def transact(self, identity, operation, generation, *, reviewed=None, progress=None, cancellable=None):
        """Resolve again under the app lock. Returning False from ready aborts before deployment."""
        application = ref(identity)
        check_overrides(self.root, identity)
        before = self.installed()
        require(operation in ('install', 'update', 'remove', 'cleanup'))
        if operation == 'cleanup':
            require(self.cleanup(before), 'Платформа занята или уже удалена.')
        else:
            require((application not in before) == (operation == 'install'), CHANGED)
        result = {}
        errors = []

        def ready(transaction):
            try:
                self.verify()
                require(before == self.installed(), CHANGED)
                check_overrides(self.root, identity)
                steps = self.operations(transaction, operation, identity, before)
                result.update(id=identity, operation=operation, generation=generation, source=SOURCE,
                              before=before, operations=steps, runtime=RUNTIME, permissions=permissions(identity),
                              download_bytes=sum(r['download_bytes'] for r in steps),
                              language_download_max_bytes=sum(r.get('full_download_bytes', 0) for r in steps),
                              installed_bytes=sum(r['installed_bytes'] for r in steps))
                if not steps or reviewed is None:
                    return False
                require(ticket(result) == reviewed, CHANGED)
                required = result['download_bytes'] + result['language_download_max_bytes'] + result['installed_bytes']
                require(not required or shutil.disk_usage(self.root).free >= required + SPACE_RESERVE, SPACE)
                return True
            except Exception as error:
                # Exceptions must never escape a PyGObject signal handler.
                errors.append(error)
                return False

        def started(_, item, report):
            if progress:
                report.set_update_frequency(250)
                report.connect('changed', lambda indicator: progress(item.get_ref(), indicator.get_progress()))
                progress(item.get_ref(), 0)

        def failed(_, item, error, details):
            errors.append(RuntimeError(self.issue(error)))
            return False

        completed = False
        try:
            t = self.fp.Transaction.new_for_installation(self.installation, cancellable)
            t.set_no_interaction(True)
            t.set_disable_related(True)
            t.set_disable_auto_pin(True)
            t.set_default_arch('x86_64')
            t.connect('add-new-remote', lambda *_: False)
            t.connect('ready', ready)
            t.connect('new-operation', started)
            t.connect('operation-error', failed)
            if operation == 'install':
                t.add_install(SOURCE, application, None)
            elif operation == 'update':
                t.add_update(application, None, None)
            elif operation == 'remove':
                t.add_uninstall(application)
            elif RUNTIME in before:
                t.add_uninstall(RUNTIME)
            for key in sorted(self.languages(operation, identity, before)):
                if operation == 'update' and key in before:
                    t.add_update(key, ['/ru'], None)
                elif operation in ('install', 'update'):
                    t.add_install(SOURCE, key, ['/ru'])
                else:
                    t.add_uninstall(key)
            completed = t.run(cancellable)
        except self.glib.Error as error:
            if not errors and not (result and error.matches(self.fp.error_quark(), self.fp.Error.ABORTED)):
                raise RuntimeError(self.issue(error)) from error
        if errors:
            raise errors[0]
        require(result, 'Flatpak не вернул проверяемый план.')
        if reviewed:
            require(ticket(result) == reviewed and completed and result['operations'], CHANGED)
            self.installation.drop_caches(None)
            expected = before.copy()
            for step in result['operations']:
                if step['action'] == 'uninstall':
                    del expected[step['ref']]
                else:
                    expected[step['ref']] = step['commit']
            require(self.installed() == expected, 'После операции список установленных программ отличается от плана.')
        return {**result, 'ticket': ticket(result), 'applied': bool(reviewed),
                'free_bytes': shutil.disk_usage(self.root).free}


def permissions(identity):
    ref(identity)
    return {'selected_file': 'read-write' if identity == MOUSEPAD else 'read', 'filesystem': 'portal',
            'personal_files': False, 'network': False, 'x11': True, 'ipc': True, 'session_bus': 'filtered',
            'clipboard': 'x11', 'profile': '~/.var/app/' + identity}
