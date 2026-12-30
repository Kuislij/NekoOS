#!/usr/bin/python3 -IB
"""A single, reviewed Arch transaction for the ordinary NekoOS development VM.

The privileged entry point never accepts a URL, a filename, environment-based
configuration, a catalog, or a program name from the caller. It rechecks the
guest, base package set and payload independently before invoking pacman.
"""
import base64
import fcntl
import hashlib
import io
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import syslog
import tarfile
import tempfile

IDENTITY = 'org.xfce.ristretto'
PACKAGE = 'ristretto'
VERSION = '0.14.0-1'
FILENAME = f'{PACKAGE}-{VERSION}-x86_64.pkg.tar.zst'
SNAPSHOT = '2026/09/29'
BYTES = 275178
INSTALLED_BYTES = 1102258
SHA256 = 'b3f610d0a0bd5c67c5216efcdc2a49ef71ab6e15e0a2e882dd561efbf6ede2a0'
BASE = 'f534ab0320643eb1310e8745f5be0d6ef570c80032705152d0860c4e086a24b4'
BEFORE_VIDEO = 'f054eba8079cd696d5453d9a830ef8177f3e42c3371316aaefad50a9d65f3a33'
BEFORE_LOCK = '18a390d48802f4d8e0312a26b7ce5ff7f68a4d5725c7780b0397a67e170d2ff0'
BEFORE_AUDIO = 'c32a0a7d097989e82621a0da84c3b1f5b3d6d365ed0b09e6278d4468b85f9dac'
BEFORE_ARCHIVES = '851f00bef00610d7694cc7d50c1f8c7b55c39301ce7756b7c189580de7a96473'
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
DB = Path('/var/lib/pacman')
DB_LOCK = DB / 'db.lck'
WITNESS = DB / 'nekoos-ristretto.installing'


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
    approved = (BASE, BEFORE_VIDEO, BEFORE_LOCK, BEFORE_AUDIO, BEFORE_ARCHIVES)
    require(hashlib.sha256(''.join(reference).encode()).hexdigest() in approved,
            'Состав системы изменился. Для этой сборки нет проверенного плана.')
    return installed


def check_environment():
    root = Path('/etc/os-release').read_text().splitlines()
    require('ID=nekoos' in root and 'BUILD_ID=arch-desktop-dev' in root, 'Нужна дисковая VM NekoOS.')
    require(query('/usr/bin/systemd-detect-virt', '--vm').strip() in ('kvm', 'qemu'),
            'Эта операция доступна только в тестовой VM QEMU.')
    require(query('/usr/bin/findmnt', '-n', '-o', 'SOURCE,FSTYPE', '/').split() == ['/dev/vda3', 'ext4']
            and not os.path.ismount('/home') and not Path('/run/archiso').exists(),
            'Нужна обычная дисковая VM. Live и управляемые поколения исключены.')
    for repo, digest in DATABASES.items():
        path = DB / 'sync' / (repo + '.db')
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022
                and 0 < info.st_size <= 32 * 1024**2 and hashlib.sha256(path.read_bytes()).hexdigest() == digest,
                f'База {repo} отличается от снимка {SNAPSHOT}.')


def check_guest():
    check_environment()
    require(not os.path.lexists(DB_LOCK), 'База pacman занята.')
    return package_state(query(PACMAN, '-Q'))


def witnessed_lock():
    """Only our PreTransaction hook links this exact database lock inode."""
    try:
        lock, proof = DB_LOCK.lstat(), WITNESS.lstat()
    except FileNotFoundError:
        return False
    return (stat.S_ISREG(lock.st_mode) and lock.st_uid == 0 and not lock.st_mode & 0o022
            and lock.st_size == 0 and lock.st_nlink == 2 and os.path.samestat(lock, proof))


def partial_files(root, members, uid=0):
    """Inspect all files before removing a single byte. No extraction to disk."""
    found = []
    package_dir = root / 'var/lib/pacman/local' / f'{PACKAGE}-{VERSION}'
    if os.path.lexists(package_dir):
        require(package_dir.resolve() == package_dir and package_dir.is_dir()
                and package_dir.stat().st_uid == uid and not package_dir.stat().st_mode & 0o022
                and {p.name for p in package_dir.iterdir()} <= {'mtree'},
                'Имеется запись pacman. Автоматическая очистка запрещена.')
    for name, contents in members:
        if name == '.MTREE':
            path = package_dir / 'mtree'
        elif name.startswith('usr/'):
            path = root / name
        else:
            continue
        require(path.resolve() == path and '..' not in path.parts, 'Неожиданная ссылка в пути пакета.')
        if not os.path.lexists(path):
            continue
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1
                and not info.st_mode & 0o022 and info.st_size <= len(contents)
                and path.read_bytes() == contents[:info.st_size],
                f'Содержимое {path} изменилось. Файл сохранён.')
        found.append((path, info))
    return found


def recover_install(archive):
    """Roll back an interrupted *new* install only, never a foreign db.lck."""
    check_environment()
    require(witnessed_lock(), 'Нет подтверждения прерванной установки.')
    require(subprocess.run(['/usr/bin/pgrep', '-x', 'pacman'], env=ENV, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL).returncode == 1, 'База pacman занята.')
    # libalpm may enumerate a partial local directory from its name alone.
    # Refuse any other differences even if our lock survived a reboot.
    package_state(query(PACMAN, '-Q'))
    # The archive has already passed the exact size and SHA-256 pin. Check
    # its detached signature before using its contents for recovery as well.
    query('/usr/bin/pacman-key', '--verify', str(archive) + '.sig', str(archive))
    data = subprocess.run(['/usr/bin/zstd', '-dc', '--', str(archive)], env=ENV, check=True,
                          stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, timeout=15).stdout
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as reader:
        files = partial_files(Path('/'), ((item.name, reader.extractfile(item).read())
                                           for item in reader if item.isfile()))
    require(witnessed_lock(), 'Блокировка pacman изменилась.')
    for path, info in files:
        current = path.lstat()
        require(os.path.samestat(info, current) and current.st_ctime_ns == info.st_ctime_ns,
                'Файл изменён во время проверки.')
        path.unlink()
    package_dir = DB / 'local' / f'{PACKAGE}-{VERSION}'
    if package_dir.exists():
        package_dir.rmdir()
    require(witnessed_lock(), 'Блокировка pacman изменилась.')
    DB_LOCK.unlink()
    WITNESS.unlink()
    require(not check_guest(), 'Не удалось восстановить исходный набор пакетов.')


def preview(operation):
    require(operation in ('install', 'remove'), 'Недопустимая операция.')
    interrupted = operation == 'install' and witnessed_lock()
    if interrupted:
        check_environment()
        installed = False
    else:
        installed = check_guest()
    changed = (operation == 'install') != installed
    if changed and not installed and not interrupted:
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
            'recovery': interrupted,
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
                                   '%{response_code}', '--', url], capture_output=True, timeout=100,
                                  env=ENV, stdin=subprocess.DEVNULL, cwd='/')
        code = response.stdout[-3:]
        if response.returncode == 0 and code == b'200':
            return payload(response.stdout[:-3])
        if response.returncode in (5, 6, 7, 18, 28, 52, 55, 56, 92) or (
                response.returncode == 22 and (code in (b'404', b'408', b'410', b'429') or code.startswith(b'5'))):
            continue
        raise RuntimeError('Получение Ristretto остановлено. Проверьте соединение и сертификат.')
    raise RuntimeError('Оба архива недоступны. Повторите позже.')


def audit(operation, status):
    # No paths, downloads, exception data, environment values or arbitrary
    # fields from the caller. This is a user event, not an authority record.
    require(operation in ('install', 'remove') and status in ('started', 'aborted', 'applied'),
            'Недопустимая запись операции.')
    syslog.openlog('neko-apps')
    syslog.syslog(syslog.LOG_INFO, f'package=ristretto operation={operation} result={status}')


def authorize(operation, data, graphical=False):
    require(operation in ('install', 'remove'), 'Недопустимая операция.')
    argv = (['/usr/bin/pkexec', '--disable-internal-agent', str(HELPER), operation] if graphical else
            ['/usr/bin/sudo', '--', '/usr/bin/python3', '-IB', str(HELPER), operation])
    try:
        subprocess.run(argv, input=data, stdout=sys.stderr, check=True, env=ENV, cwd='/')
    except subprocess.CalledProcessError as error:
        if not graphical:
            raise
        if error.returncode == 126:
            raise RuntimeError('Подтверждение отменено. Пакеты не изменились.') from None
        if error.returncode == 127:
            raise RuntimeError('Нет авторизации. Проверьте вход в Xfce и службу polkit.') from None
        raise RuntimeError('Системная проверка не прошла. Обновите карточку и проверьте журнал pacman.') from None


def request(operation, record, confirm=False, graphical=False):
    require(os.geteuid() != 0, 'Запускайте neko-apps от обычного пользователя.')
    selected = record.get('selected') or {}
    require(record.get('id') == IDENTITY and not record.get('migration') and not selected.get('reasons')
            and [selected.get(k) for k in ('provider', 'channel', 'package', 'package_version', 'architecture')]
            == ['arch', 'extra', PACKAGE, VERSION, 'x86_64'], 'Для этой программы нет проверенной операции.')
    plan = preview(operation)
    if not confirm or not plan['change']:
        return {**plan, 'applied': False}
    require(Path(__file__).resolve() == HELPER, 'Изменять пакеты можно только из установленного клиента.')
    if operation == 'install':
        require(any(line.startswith('default ') for family in ('-4', '-6')
                    for line in query('/usr/bin/ip', family, 'route', 'show', 'default').splitlines()),
                'Нет маршрута для загрузки пакета. Проверьте подключение и повторите установку.')
    audit(operation, 'started')
    try:
        data = download() if operation == 'install' else b''
        authorize(operation, data, graphical)
        require(check_guest() == (operation == 'install'), 'Итоговый состав пакетов не подтверждён.')
    except (Exception, KeyboardInterrupt):
        audit(operation, 'aborted')
        raise
    audit(operation, 'applied')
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
        plan = preview(operation)
        require(plan['change'], 'Состав пакетов уже изменился. Повторите проверку.')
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
                if plan.get('recovery'):
                    recover_install(archive)
                    require(preview(operation)['change'], 'Проверьте план после восстановления.')
                require(not os.path.lexists(WITNESS), 'Проверьте оставшуюся запись прерванной установки.')
                # Pacman runs the hook after validating package integrity and
                # file conflicts, before extracting the first file.
                with config.open('a') as stream:
                    stream.write(f'HookDir = /etc/pacman.d/hooks\nHookDir = {folder}\n')
                (folder / '00-neko-ristretto.hook').write_text(
                    '[Trigger]\nOperation = Install\nType = Package\nTarget = ristretto\n'
                    '[Action]\nWhen = PreTransaction\nDescription = Mark NekoOS installation\n'
                    f'Exec = /usr/bin/ln -T {DB_LOCK} {WITNESS}\nAbortOnFail\n')
                args += ['-U', '--', str(archive)]
            else:
                args += ['-R', '--', PACKAGE]
            # No network repositories in this operation. pacman retains its database
            # lock, file conflict checks, dependency checks and trusted keyring.
            try:
                subprocess.run(args, cwd='/', env=ENV, stdin=subprocess.DEVNULL, check=True,
                               pass_fds=(guard.fileno(),))
            finally:
                if operation == 'install' and not os.path.lexists(DB_LOCK) and os.path.lexists(WITNESS):
                    proof = WITNESS.lstat()
                    require(stat.S_ISREG(proof.st_mode) and proof.st_uid == 0 and proof.st_nlink == 1
                            and proof.st_size == 0 and not proof.st_mode & 0o022, 'Некорректная запись установки.')
                    WITNESS.unlink(missing_ok=True)
        require(check_guest() == (operation == 'install'), 'Проверьте журнал pacman.')


if __name__ == '__main__':
    try:
        require(len(sys.argv) == 2 and not sys.stdin.isatty(), 'Используйте neko-apps.')
        os.chdir('/')
        apply(sys.argv[1], sys.stdin.buffer.read(BYTES + 1))
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_ARCH_APP_FAILED: {error}')
