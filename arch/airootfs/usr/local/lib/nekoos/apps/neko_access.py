"""Disclose launch policy separately from compatibility and exercise a single-use text preview."""
import contextlib
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import tempfile

PREVIEW = 'org.nekoos.TextPreview'
LIMIT = 256 * 1024
RESOURCES = ('selected-file', 'user-files', 'network', 'x11', 'session-bus', 'system-bus',
             'audio', 'gpu', 'clipboard', 'control-sockets')
OWNERS = {
    'com.valvesoftware.Steam': ['~/.local/share/Steam', '~/.steam'],
    'com.discordapp.Discord': ['~/.config/discord'],
    'org.xfce.Thunar': ['~/.config/Thunar', '~/.config/xfce4'],
    'org.xfce.mousepad': ['~/.config/Mousepad', '~/.config/xfce4'],
    'org.xfce.ristretto': ['~/.config/ristretto', '~/.config/xfce4'],
    'org.mozilla.firefox': ['~/.mozilla/firefox', '~/.config/mozilla/firefox'],
    'io.gitlab.librewolf-community': ['~/.librewolf'],
}
ADAPTERS = {
    'arch': 'Программа работает с правами вашего пользователя. X11 не изолирует буфер обмена.',
    'aur': 'Рецепт и готовая программа требуют разных проверок. Сборка и запуск пока отключены.',
    'flatpak': 'Нужны фактические разрешения, порталы и местные исключения. Запуск пока отключён.',
    'debian': 'Отдельный корень Debian не ограничивает доступ к сеансу. Запуск пока отключён.',
    'ubuntu': 'Отдельный корень Ubuntu не ограничивает доступ к сеансу. Запуск пока отключён.',
}


def disclosure(identity, variant):
    source = variant['provider']
    native = source == 'arch'
    if source == 'flatpak' and 'neko-flatpak' in variant.get('requires', ()):
        from flatpak_store import permissions
        access = permissions(identity)
        allowed = dict.fromkeys(RESOURCES, 'unknown')
        allowed.update({'selected-file': access['selected_file'], 'user-files': 'portal-only',
                        'network': 'blocked', 'x11': 'shared', 'clipboard': 'shared',
                        'session-bus': 'filtered', 'gpu': 'blocked', 'audio': 'blocked'})
        return {'mode': 'neko-flatpak', 'requested': list(variant['access']), 'requested_by': 'neko-launcher',
                'profile': [access['profile']], 'allowed': allowed, 'verified': None,
                'note': 'Запуск через NekoOS ограничивает доступ к файлам. X11 и буфер обмена остаются общими.'}
    return {'mode': 'native-user' if native else 'adapter-unavailable',
            'profile': OWNERS.get(identity, []) if native else [],
            'requested': list(variant['access']), 'requested_by': 'catalog',
            'allowed': dict.fromkeys(RESOURCES, 'user-permissions' if native else 'unknown'),
            'verified': None, 'note': ADAPTERS[source]}


def denied(policy, deny):
    # Lack of evidence is not a promise that a resource is blocked.
    return any(key in policy['requested'] or policy['allowed'].get(key) != 'blocked' for key in deny)


def describe(policy):
    if policy['mode'] == 'neko-flatpak':
        permission = 'чтение и запись' if policy['allowed']['selected-file'] == 'read-write' else 'только чтение'
        return '\n'.join([policy['note'], 'Профиль — ' + policy['profile'][0],
                          'Портал документа — ' + permission + '. Внешняя сеть отключена, D-Bus фильтруется.'])
    if policy['mode'] == 'native-user':
        return '\n'.join([policy['note'], 'Данные — ' + (', '.join(policy['profile']) or 'профиль не уточнён'),
                          'Возможны доступ к файлам, сети, X11, D-Bus, звуку, GPU, буферу обмена '
                          'и сокетам сеанса. Действуют системные права. Изоляция не проверена.'])
    if policy['mode'] == 'preview':
        return '\n'.join([policy['note'], 'Профиль временный. Домашняя папка, внешняя сеть, X11, '
                          'D-Bus, звук, GPU, буфер обмена и сокеты сеанса не передаются.',
                          'Проверка с отзывом пройдена.' if policy['verified'] else 'Ограничения не проверены.'])
    return policy['note'] + ' Профиль и разрешения не проверены.'


def preview_policy(check=False):
    return {'mode': 'preview', 'profile': ['temporary'], 'requested': ['selected-file'],
            'requested_by': 'preview', 'allowed': {**dict.fromkeys(RESOURCES, 'blocked'),
                                                   'selected-file': 'one-read-only-copy'},
            'note': 'Штатный просмотр UTF-8 читает копию одного файла до 256 КиБ. Доступ действует один запуск.',
            'verified': verify() if check else None}


# This fixed reader runs in the new namespaces. There is no user-supplied
# command line, interpreter script, home mount, agent or display connection.
READER = r'''
import errno, json, os, socket, sys
from pathlib import Path
document = Path('/document')
if len(sys.argv) == 1:
    text = document.read_bytes().decode('utf-8-sig')
    if '\x00' in text:
        raise ValueError('binary document')
    print(json.dumps(''.join(c if c.isprintable() or c in '\n\t' else '\ufffd' for c in text)))
else:
    controls = Path(sys.argv[1])
    hidden = []
    for path in (controls / 'private', controls / '.config/closed', Path('/run/user'), Path('/run/dbus'),
                 Path('/dev/dri'), Path('/dev/snd'), Path('/tmp/.X11-unix')):
        try:
            path.stat()
        except (FileNotFoundError, PermissionError):
            hidden.append(True)
        else:
            hidden.append(False)
    blocked = True
    with socket.socket(socket.AF_UNIX) as client:
        try:
            client.connect(str(controls / 'agent.sock'))
        except (FileNotFoundError, PermissionError):
            pass
        else:
            blocked = False
    readonly = False
    if document.exists():
        try:
            with document.open('ab'):
                pass
        except OSError as exc:
            readonly = exc.errno in (errno.EROFS, errno.EPERM, errno.EACCES)
    print(json.dumps(dict(read=document.exists() and document.read_bytes() == b'NekoOS preview\n',
                          absent=not document.exists(), readonly=readonly, controls_hidden=all(hidden[:2]),
                          session_paths_hidden=all(hidden[2:]), control_socket_blocked=blocked,
                          only_loopback=[name for _, name in socket.if_nameindex()] == ['lo'],
                          clean_environment=not any(k in os.environ for k in (
                              'DISPLAY', 'WAYLAND_DISPLAY', 'XAUTHORITY', 'DBUS_SESSION_BUS_ADDRESS',
                              'SSH_AUTH_SOCK', 'NEKO_TEST_SECRET', 'PULSE_SERVER', 'XDG_RUNTIME_DIR')))))
'''


@contextlib.contextmanager
def snapshot(path):
    if path is None:
        yield None
        return
    flags = os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY | os.O_NOCTTY
    try:
        # Validate the opened object. A rename cannot replace it afterwards.
        with os.fdopen(os.open(path, flags), 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT:
                raise ValueError('Нужен обычный файл UTF-8 до 256 КиБ.')
            data = stream.read(LIMIT + 1)
    except OSError:
        raise ValueError('Не удалось прочитать обычный файл без символьной ссылки.') from None
    if len(data) > LIMIT:
        raise ValueError('Размер текста превышает 256 КиБ.')
    with os.fdopen(os.memfd_create('neko-preview', os.MFD_CLOEXEC), 'w+b') as copy:
        copy.write(data)
        copy.seek(0)
        yield copy.fileno()


def invoke(path, *, controls=None):
    if os.geteuid() == 0:
        raise RuntimeError('Запускайте просмотр без sudo.')
    args = ['/usr/bin/bwrap', '--unshare-all', '--unshare-user', '--disable-userns',
            '--assert-userns-disabled', '--new-session', '--die-with-parent', '--cap-drop', 'ALL',
            '--clearenv', '--setenv', 'HOME', '/home/preview', '--setenv', 'LC_ALL', 'C.UTF-8',
            '--ro-bind', '/usr/lib', '/usr/lib', '--ro-bind', '/usr/lib64', '/usr/lib64',
            '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64',
            '--ro-bind', '/usr/bin/python3', '/usr/bin/python3', '--dev', '/dev', '--tmpfs', '/tmp',
            '--dir', '/home/preview', '--chdir', '/home/preview']
    with snapshot(path) as fd:
        if fd is not None:
            args.extend(['--ro-bind-data', str(fd), '/document'])
        args.extend(['--remount-ro', '/', '--', '/usr/bin/python3', '-IBS', '-c', READER])
        if controls is not None:
            args.append(str(controls))
        try:
            process = subprocess.run(args, cwd='/', env={'PATH': '/usr/bin', 'LC_ALL': 'C'},
                                     pass_fds=(fd,) if fd is not None else (), timeout=8,
                                     stdin=subprocess.DEVNULL, capture_output=True)
        except (OSError, subprocess.TimeoutExpired):
            raise RuntimeError('Не удалось запустить ограниченный просмотр. Файл не открыт.') from None
        if process.returncode:
            raise RuntimeError('Просмотр остановлен. Проверьте UTF-8, bubblewrap и поддержку пространств имён.')
        return json.loads(process.stdout)


def preview(path):
    result = invoke(path)
    if not isinstance(result, str):
        raise RuntimeError('Неожиданный ответ просмотрщика.')
    return result


def verify():
    with tempfile.TemporaryDirectory(prefix='neko-check-', dir='/tmp') as tmp, socket.socket(socket.AF_UNIX) as agent:
        home = Path(tmp)
        (home / '.config').mkdir()
        for name in ('private', '.config/closed'):
            (home / name).write_bytes(os.urandom(24))
        agent.bind(str(home / 'agent.sock'))
        agent.listen(1)
        selected = home / 'selected.txt'
        selected.write_text('NekoOS preview\n')
        if preview(selected) != 'NekoOS preview\n':
            raise RuntimeError('Просмотр не прочитал разрешённый документ.')
        granted = invoke(selected, controls=home)
        revoked = invoke(None, controls=home)
        checks = ('controls_hidden', 'session_paths_hidden', 'control_socket_blocked',
                  'only_loopback', 'clean_environment')
        if not (granted['read'] and granted['readonly'] and not granted['absent']
                and revoked['absent'] and not revoked['read']
                and all(group[k] is True for group in (granted, revoked) for k in checks)):
            raise RuntimeError('Не подтверждены ограничения просмотра.')
        return {'scope': 'preview-self-test', 'granted': granted, 'revoked': revoked}
