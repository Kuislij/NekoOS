#!/usr/bin/env python3
"""A single, reviewed Arch transaction for the ordinary NekoOS development VM.

The privileged entry point never accepts a URL, a filename, environment-based
configuration, a catalog, or a program name from the caller. It rechecks the
guest, base package set and payload independently before invoking pacman.
"""
import base64
import fcntl
import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile

IDENTITY = 'org.xfce.ristretto'
PACKAGE = 'ristretto'
VERSION = '0.14.0-1'
FILENAME = f'{PACKAGE}-{VERSION}-x86_64.pkg.tar.zst'
SNAPSHOT = '2026/09/29'
BYTES = 275178
INSTALLED_BYTES = 1102258
SHA256 = 'b3f610d0a0bd5c67c5216efcdc2a49ef71ab6e15e0a2e882dd561efbf6ede2a0'
BASE = '851f00bef00610d7694cc7d50c1f8c7b55c39301ce7756b7c189580de7a96473'
DATABASES = {
    'core': 'bb477fc11a9f3c19f3da2eced7869ab98c84c7d33dece62807458fdca43d018a',
    'extra': '399231e477e0aaf0afe0a79dd1cd82695236ba8259e454219b4254898112aed1',
}
# The detached Arch package signature from the pinned extra.db entry.
SIGNATURE = base64.b64decode(
    'iHUEABYKAB0WIQQEKYl95fO9rFN6MGltQr3RFuAGjwUCaa2UEgAKCRBtQr3RFuAGj/5SAQDk5euy0de8'
    'TQ/339yTayPR1nEhvurenoOOkFuxWFOwMAD+NBg6oId4Dfq37RaIGWmOXBXXJrhZZij+zwnfdBOYEgc=',
    validate=True)
HELPER = Path('/usr/local/lib/nekoos/apps/arch_app.py')
ENV = {'PATH': '/usr/bin', 'LC_ALL': 'C', 'HOME': '/', 'LANG': 'C'}
PACMAN = '/usr/bin/pacman'
MIRRORS = ('archive.archlinux.org', 'umea.archive.pkgbuild.com')
LOCK = Path('/run/nekoos-apps.lock')


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def query(*args):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=25, text=True, env=ENV, stdin=subprocess.DEVNULL).stdout


def package_state(output):
    """Match the entire reference install, allowing only our single addition."""
    reference = []
    installed = False
    for line in output.splitlines(keepends=True):
        if line.startswith(PACKAGE + ' '):
            require(not installed and line == f'{PACKAGE} {VERSION}\n', 'Другая сборка Ristretto.')
            installed = True
        else:
            reference.append(line)
    require(hashlib.sha256(''.join(reference).encode()).hexdigest() == BASE,
            'Состав системы изменился. Для этой сборки нет проверенного плана.')
    return installed


def check_guest():
    root = Path('/etc/os-release').read_text().splitlines()
    require('ID=nekoos' in root and 'BUILD_ID=arch-desktop-dev' in root, 'Нужна дисковая VM NekoOS.')
    require(query('/usr/bin/systemd-detect-virt', '--vm').strip() in ('kvm', 'qemu'),
            'Эта операция доступна только в тестовой VM QEMU.')
    require(query('/usr/bin/findmnt', '-n', '-o', 'SOURCE,FSTYPE', '/').split() == ['/dev/vda3', 'ext4']
            and not os.path.ismount('/home') and not Path('/run/archiso').exists(),
            'Нужна обычная дисковая VM. Live и управляемые поколения исключены.')
    require(not os.path.lexists('/var/lib/pacman/db.lck'), 'База pacman занята.')
    for repo, digest in DATABASES.items():
        path = Path('/var/lib/pacman/sync') / (repo + '.db')
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022
                and 0 < info.st_size <= 32 * 1024**2 and hashlib.sha256(path.read_bytes()).hexdigest() == digest,
                f'База {repo} отличается от снимка {SNAPSHOT}.')
    return package_state(query(PACMAN, '-Q'))


def preview(operation):
    require(operation in ('install', 'remove'), 'Недопустимая операция.')
    installed = check_guest()
    changed = (operation == 'install') != installed
    if changed and not installed:
        output = query(PACMAN, '-Sp', '--needed', '--noconfirm', '--print-format', '%r|%n|%v|%h|%f',
                       '--', 'extra/ristretto')
        require(output.strip() == f'extra|{PACKAGE}|{VERSION}|{SHA256}|{FILENAME}',
                'План pacman отличается от проверенного. Требуется отдельное рассмотрение зависимостей.')
        require(shutil.disk_usage('/').free >= INSTALLED_BYTES + BYTES + 64 * 1024**2,
                'Недостаточно места для пакета и служебных файлов.')
    if changed and installed:
        output = query(PACMAN, '-Rp', '--print-format', '%n|%v', '--', PACKAGE)
        require(output.strip() == f'{PACKAGE}|{VERSION}', 'Невозможно удалить только Ristretto.')
    return {'operation': operation, 'id': IDENTITY, 'source': 'arch', 'snapshot': SNAPSHOT,
            'package': PACKAGE, 'version': VERSION, 'installed': installed, 'change': changed,
            'download_bytes': BYTES if changed and not installed else 0,
            'installed_delta_bytes': (0 if not changed else -INSTALLED_BYTES if installed else INSTALLED_BYTES),
            'extra_packages': [], 'sha256': SHA256}


def payload(data):
    require(len(data) == BYTES and hashlib.sha256(data).hexdigest() == SHA256,
            'Проверка размера или SHA-256 Ristretto не прошла.')
    return data


def download():
    # Runs before sudo, without cookie jars, user curl configuration or executable content.
    for mirror in MIRRORS:
        url = f'https://{mirror}/repos/{SNAPSHOT}/extra/os/x86_64/{FILENAME}'
        response = subprocess.run(['/usr/bin/curl', '-q', '--fail', '--location', '--silent', '--show-error',
                                   '--proto', '=https', '--proto-redir', '=https', '--connect-timeout', '10',
                                   '--max-time', '90', '--max-filesize', str(BYTES), '--write-out',
                                   '%{response_code}', '--', url], capture_output=True, timeout=100)
        code = response.stdout[-3:]
        if response.returncode == 0 and code == b'200':
            return payload(response.stdout[:-3])
        if response.returncode in (5, 6, 7, 18, 28, 52, 55, 56, 92) or (
                response.returncode == 22 and (code in (b'404', b'408', b'410', b'429') or code.startswith(b'5'))):
            continue
        raise RuntimeError('Получение Ristretto остановлено. Проверьте соединение и сертификат.')
    raise RuntimeError('Оба архива недоступны. Повторите позже.')


def request(operation, record, confirm=False):
    require(os.geteuid() != 0, 'Запускайте neko-apps от обычного пользователя.')
    selected = record.get('selected') or {}
    require(record.get('id') == IDENTITY and not record.get('migration') and not selected.get('reasons')
            and [selected.get(k) for k in ('provider', 'channel', 'package', 'package_version', 'architecture')]
            == ['arch', 'extra', PACKAGE, VERSION, 'x86_64'], 'Для этой программы нет проверенной операции.')
    plan = preview(operation)
    if not confirm or not plan['change']:
        return {**plan, 'applied': False}
    require(Path(__file__).resolve() == HELPER, 'Изменять пакеты можно только из установленного клиента.')
    data = download() if operation == 'install' else b''
    # sudo authenticates on the controlling terminal. No sudoers rule or stored password.
    subprocess.run(['/usr/bin/sudo', '--', '/usr/bin/python3', '-IB', str(HELPER), operation],
                   input=data, stdout=sys.stderr, check=True)
    require(check_guest() == (operation == 'install'), 'Итоговый состав пакетов не подтверждён.')
    return {**plan, 'applied': True}


def apply(operation, data):
    require(operation in ('install', 'remove'), 'Недопустимая операция.')
    require(os.geteuid() == 0 and Path(__file__).resolve() == HELPER, 'Нужен системный помощник NekoOS.')
    if operation == 'install':
        payload(data)
    else:
        require(not data, 'Удаление не принимает данные.')
    fd = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, 'rb') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(preview(operation)['change'], 'Состав пакетов уже изменился. Повторите проверку.')
        with tempfile.TemporaryDirectory(dir='/var/tmp', prefix='neko-app-') as name:
            folder = Path(name)
            config = folder / 'pacman.conf'
            config.write_text('[options]\nArchitecture = auto\nCheckSpace\n'
                              'SigLevel = Required TrustedOnly\nLocalFileSigLevel = Required TrustedOnly\n')
            args = [PACMAN, '--config', str(config), '--noconfirm']
            if operation == 'install':
                archive = folder / FILENAME
                archive.write_bytes(data)
                (folder / (FILENAME + '.sig')).write_bytes(SIGNATURE)
                args += ['-U', '--', str(archive)]
            else:
                args += ['-R', '--', PACKAGE]
            # No network repositories in this operation. pacman retains its database
            # lock, file conflict checks, dependency checks and trusted keyring.
            subprocess.run(args, cwd='/', env=ENV, stdin=subprocess.DEVNULL, check=True)
        require(check_guest() == (operation == 'install'), 'Проверьте журнал pacman.')


if __name__ == '__main__':
    try:
        require(len(sys.argv) == 2 and not sys.stdin.isatty(), 'Используйте neko-apps.')
        os.chdir('/')
        apply(sys.argv[1], sys.stdin.buffer.read(BYTES + 1))
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_ARCH_APP_FAILED: {error}')
