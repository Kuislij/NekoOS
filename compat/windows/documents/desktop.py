"""Trusted side of the offline text editor trial. Never run this controller in the Wine sandbox."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import select
import shutil
import stat
import subprocess
import sys
import tempfile

ROOT = Path('/usr/local/share/nekoos/document-qa')
STATE = Path.home() / '.neko-document-qa'
EDITORS = (('x86', 'Direct.exe'), ('x64', 'Swap.exe'), ('x64', 'Direct.exe'), ('x86', 'Swap.exe'))
MODES = {'1': 'read', '2': 'edit', '3': 'project', '4': 'copy'}
sys.path.insert(0, str(ROOT))
import boundary
import windows_documents as reference
from boundary import require


def dialog(kind, text=None):
    cmd = [ROOT / 'prompt', kind]
    if text is not None:
        cmd.append(text)
    result = subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL, capture_output=True)
    require(result.stdout.count(b'\n') <= 1, 'Invalid desktop selection')
    return result.stdout.decode().removesuffix('\n')


def permission(grant, step=None):
    if step is not None:
        require('\n' not in step and len(step.encode()) < 255, 'Invalid grant request')
        grant.stdin.write((step + '\n').encode())
        grant.stdin.flush()
    require(select.select([grant.stdout], [], [], 20)[0], 'No reply from broker')
    value = grant.stdout.readline(64).decode('ascii').strip()
    require(re.fullmatch('[a-z-]+', value), 'Invalid broker status')
    return value


def private(path):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and info.st_mode & 0o077 == 0
            and path.resolve(strict=True) == path, 'Unsafe scratch space')
    return str(path)


def receipt(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        m = os.fstat(fd)
        require(stat.S_ISREG(m.st_mode) and m.st_nlink == 1 and m.st_size <= 256, 'Invalid editor receipt')
        return stream.read(257)


def isolated(work, name, mode, choice):
    arch, program = EDITORS[choice]
    executable = ROOT / arch / program
    require(reference.sha(reference.read(executable)) == reference.APPROVED[arch][program],
            'The test editor changed')
    with tempfile.TemporaryDirectory(prefix='screen-', dir=STATE) as folder, contextlib.ExitStack() as stack:
        tmp = Path(folder)
        home = tmp / 'home'
        home.mkdir(mode=0o700)
        auth = stack.enter_context(boundary.nested(tmp))
        args = ['/usr/bin/bwrap', '--unshare-all', '--unshare-user', '--disable-userns',
                '--assert-userns-disabled', '--new-session', '--die-with-parent', '--cap-drop', 'ALL',
                '--clearenv', '--setenv', 'HOME', '/home/check', '--setenv', 'PATH', '/usr/bin',
                '--setenv', 'LC_ALL', 'C.UTF-8', '--setenv', 'DISPLAY', boundary.DISPLAY,
                '--setenv', 'XAUTHORITY', '/qa/authority', '--ro-bind', str(auth), '/qa/authority',
                '--ro-bind', '/usr', '/usr', '--symlink', 'usr/bin', '/bin', '--symlink', 'usr/bin', '/sbin',
                '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64',
                '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp', '--tmpfs', '/run',
                '--ro-bind', str(boundary.SOCK), str(boundary.SOCK),
                '--bind', private(home), '/home/check',
                '--bind' if mode in ('edit', 'copy') else '--ro-bind', private(work), '/work',
                '--chdir', '/home/check']
        for path in ('/etc/pacman.conf', '/etc/pacman.d/mirrorlist', '/var/lib/pacman/local',
                     '/etc/ld.so.cache', '/etc/fonts', '/etc/nsswitch.conf'):
            args.extend(['--ro-bind', path, path])
        fds = []
        for filename, data in (('passwd', b'check:x:1000:1000:Test:/home/check:/bin/sh\n'),
                               ('group', b'check:x:1000:\n')):
            tmpfile = stack.enter_context(tempfile.TemporaryFile())
            tmpfile.write(data)
            tmpfile.seek(0)
            fds.append(tmpfile.fileno())
            args += ['--ro-bind-data', str(tmpfile.fileno()), '/etc/' + filename]
        args += ['--remount-ro', '/', '--', '/usr/local/bin/neko', 'run', '--profile', 'editor',
                 '--runtime', 'wine', '--cwd', '/work', '--status', '/home/check/status.json', '--',
                 str(executable), '--edit', name, r'Z:\home\check\record.log']
        # Only the two synthetic passwd/group fds are inherited. Wait for bwrap
        # and its PID namespace before inspecting any bytes in the workspace.
        rc = subprocess.run(args, pass_fds=fds, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL).returncode
        require(private(home) == str(home) and private(work) == str(work), 'Session directories changed')
        result = json.loads(receipt(home / 'status.json'))
        require(rc in (0, 17, 19) and result == dict(schema=1, kind='program', win32=rc, shell=rc),
                'Unexpected Windows editor outcome')
        record = None if rc == 19 else reference.parse(receipt(home / 'record.log'))
        if record:
            require(record['exit'] == rc and (rc != 0 or record == reference.success(program)),
                    'Unexpected editor result')
        return dict(arch=arch, exe=program, exit=rc, status=record)


def preserve(work):
    return 'Черновик оставлен в ' + str(work)


@contextlib.contextmanager
def control(path, work):
    with subprocess.Popen([ROOT / 'broker', path, work], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, bufsize=0) as proc:
        try:
            yield proc
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                raise
        require(proc.returncode == 0, 'Broker closed unexpectedly')


def transact(path, work, grant, event):
    require(permission(grant) == 'selected', 'Document unavailable')
    consent = dialog('access', str(path))
    if not consent:
        require(permission(grant, 'cancel') == 'cancelled', 'Unexpected cancel')
        return 'cancelled'
    require(re.fullmatch('[1234] [0123]', consent), 'Missing consent')
    mode, choice = MODES[consent[0]], int(consent[2])
    event.update(mode=mode)
    require(permission(grant, 'edit' if mode == 'copy' else mode) == 'ready', 'Selection changed')
    result = isolated(work, path.name, mode, choice)
    event.update(result)
    if result['exit'] == 19:
        require(permission(grant, 'revoke') == 'revoked', 'Revoke failed')
        return 'cancelled'
    if mode in ('read', 'project'):
        require(permission(grant, 'revoke') == 'revoked', 'Revoke failed')
        dialog('notice', 'Разрешено только чтение. Оригинал остался без изменений.')
        return 'read-only'
    if result['exit'] != 0:
        require(permission(grant, 'revoke') == 'revoked', 'Revoke failed')
        dialog('notice', 'Редактор сообщил об ошибке. ' + preserve(work))
        return 'retained'
    # The editor supplies neither the path nor the decision to grant access.
    # Until Ctrl+S followed by a clean exit there is no publication request.
    status = 'copy' if mode == 'copy' else permission(grant, 'save')
    event['first'] = status
    while status not in ('saved', 'copied'):
        reasons = {'conflict': 'Исходный файл изменился или имя уже занято.',
                   'busy': 'Другой процесс удерживает блокировку.',
                   'denied': 'У файла или папки изменились свойства.',
                   'no-space': 'На диске не хватает места.',
                   'copy': 'Исходный файл останется без изменений.'}
        kind = 'copy' if mode == 'copy' else 'conflict'
        action = dialog(kind, reasons.get(status, 'Не удалось записать файл.'))
        if not action:
            require(permission(grant, 'revoke') == 'revoked', 'Revoke failed')
            dialog('notice', preserve(work))
            return 'retained'
        if action.startswith('copy ') and 0 < len(action[5:].encode()) <= 180:
            status = permission(grant, action)
        elif mode != 'copy' and action == 'retry':
            status = permission(grant, action)
        else:
            status = 'denied'
    return status


def main():
    require(Path(__file__).resolve().parent == ROOT and os.getuid() == os.geteuid() == 1000
            and {p.name for p in Path('/sys/class/net').iterdir()} == {'lo'}
            and 1 <= len(sys.argv) <= 2, 'Offline QA desktop required')
    marker = ROOT / 'enabled'
    info = marker.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022
            and marker.read_bytes() == b'NekoOS document QA 1\n', 'Not the test installation')
    STATE.mkdir(mode=0o700, exist_ok=True)
    private(STATE)
    with (STATE / 'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        value = sys.argv[1] if len(sys.argv) == 2 else dialog('choose')
        if not value:
            return
        path = Path(value)
        require(path.is_absolute() and path.is_relative_to(Path.home()) and '..' not in path.parts,
                'Choose a local document in this QA profile')
        work = Path(tempfile.mkdtemp(prefix='draft-', dir=STATE))
        event = {'result': 'failed'}
        try:
            with control(path, work) as grant:
                event['result'] = transact(path, work, grant, event)
        except (ValueError, RuntimeError, subprocess.SubprocessError, OSError) as exc:
            print(type(exc).__name__, str(exc), file=sys.stderr, flush=True)
            dialog('notice', 'Операция остановлена. ' + preserve(work))
        if event['result'] in ('saved', 'copied', 'cancelled', 'read-only'):
            require(shutil.rmtree.avoids_symlink_attacks, 'No safe cleanup')
            shutil.rmtree(private(work))
        fd, scratch = tempfile.mkstemp(dir=STATE)
        with os.fdopen(fd, 'w') as stream:
            json.dump(event, stream, sort_keys=True)
        os.replace(scratch, STATE / 'last.json')


if __name__ == '__main__':
    main()
