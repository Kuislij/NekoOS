"""Run only generated inputs in a disposable, offline NekoOS guest."""
import hashlib
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time

LAB = Path('/opt/neko-native-qa')
MEDIA = Path('/mnt')
LIB = Path('/usr/lib')
OBSERVER = Path('/opt/neko-usage-qa')


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def publish(mode, record):
    print('NEKO_X64', mode, json.dumps(record, separators=(',', ':'), ensure_ascii=True), flush=True)


def isolated(name, status, title=None, grant=None, *, write=False):
    """Mount only the three runtime libraries, worker, approved input and private status file."""
    require(name == Path(name).name and name.endswith('.exe'), 'non-local filename')
    status.touch(mode=0o600, exist_ok=False)
    cmd = ['/usr/bin/bwrap', '--unshare-all', '--unshare-user', '--disable-userns',
           '--assert-userns-disabled', '--as-pid-1', '--new-session', '--die-with-parent',
           '--cap-drop', 'ALL', '--clearenv', '--setenv', 'LD_LIBRARY_PATH', '/usr/lib',
           '--proc', '/proc', '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib', '/lib64',
           '--ro-bind', str(LAB / 'neko-native-qa'), '/neko-native-qa',
           '--ro-bind', str(LAB / name), '/program/' + name,
           '--bind', str(status), '/status', '--dir', '/grant']
    for lib in ('ld-linux-x86-64.so.2', 'libgcc_s.so.1', 'libc.so.6'):
        cmd.extend(['--ro-bind', str(LIB / lib), '/usr/lib/' + lib])
    args = [name]
    if title is not None:
        args.append('Docs\\' + title)
    if grant is not None:
        require(grant.is_file() and not grant.is_symlink() and grant.stat().st_nlink == 1
                and grant.parent == status.parent / 'Docs' and grant.name == title,
                'refusing indirect or unrelated document')
        cmd.extend(['--bind' if write else '--ro-bind', str(grant), '/grant/document'])
    return cmd + ['--remount-ro', '/', '--', '/neko-native-qa', *args]


def rejection_tests(root):
    errors = {'Incompatible.exe': 'unsupported machine: x86',
              'Dependency.exe': 'unsupported DLL: MISSING0.dll',
              'Function.exe': 'unsupported KERNEL32 function: WaitFile',
              'Changed.exe': 'unapproved fixture SHA-256'}
    results = {}
    for name, message in errors.items():
        status = root / ('rejected-' + name)
        attempt = subprocess.run(isolated(name, status), stdin=subprocess.DEVNULL,
                                 capture_output=True, timeout=10)
        require(attempt.returncode == 126 and attempt.stderr == f'neko-native-qa: {message}\n'.encode()
                and not attempt.stdout and not status.stat().st_size, f'bad refusal for {name}')
        results[name] = message
    document = root / 'Docs' / 'Сосед.txt'
    document.parent.mkdir()
    document.write_bytes(b'NekoOS\nneighbour\n')
    title = document.name
    before = document.read_bytes()
    status = root / 'absent'
    denied = subprocess.run(isolated('Append.exe', status, title), input=b'', capture_output=True, timeout=10)
    require(denied.returncode == 2 and json.loads(status.read_bytes())['win32'] == 0x41000002
            and document.read_bytes() == before, 'a document crossed the grant boundary')
    alias = document.with_name('Alias.txt')
    alias.symlink_to(document)
    try:
        isolated('Append.exe', root / 'link', alias.name, alias, write=True)
    except RuntimeError as err:
        require(str(err) == 'refusing indirect or unrelated document', 'unexpected rejection')
    else:
        raise RuntimeError('symlink grant accepted')
    require(before == document.read_bytes(), 'neighbour modified')
    status = root / 'interrupted'
    with subprocess.Popen(isolated('Upper.exe', status), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as process:
        try:
            process.stdin.write(b'wait for input\0')
            process.stdin.flush()
            require(select.select([process.stdout], [], [], 10)[0], 'no response before EOF')
            received = os.read(process.stdout.fileno(), 64)
            require(received == b'WAIT FOR INPUT\0' and process.poll() is None, 'no live filter before cancellation')
            process.terminate()
            process.wait(timeout=5)
            require(process.returncode == -signal.SIGTERM and not status.stat().st_size
                    and select.select([process.stdout], [], [], 5)[0]
                    and process.stdout.read(1) == b'', 'filter survived cancellation or committed success')
        finally:
            if process.poll() is None:
                process.kill()
    return dict(refused=results, ungranted='invisible', symlink='refused', cancellation='pipe-closed',
                response_before_eof_hex=received.hex())


def measure(cmd, cwd, env, stream, timed):
    """Include the same small observer in each timing, including the control paths."""
    start = time.monotonic_ns()
    with subprocess.Popen([str(OBSERVER), *cmd], cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as child:
        try:
            first = b''
            latency = None
            if timed:
                child.stdin.write(stream)
                child.stdin.close()
                child.stdin = None
                require(select.select([child.stdout], [], [], 120)[0], 'no response to input')
                first = os.read(child.stdout.fileno(), 1)
                latency = (time.monotonic_ns() - start) // 1000
            rest, err = child.communicate(None if timed else stream, timeout=120)
            duration = (time.monotonic_ns() - start) // 1000
        finally:
            if child.poll() is None:
                child.kill()
    rss = int((cwd / 'usage-kib').read_bytes())
    return dict(shell=child.returncode, stdout_sha256=sha(first + rest), stderr_sha256=sha(err),
                elapsed_us=duration, first_byte_us=latency, largest_child_kib=rss)


def run_case(mode, work, case):
    with tempfile.TemporaryDirectory(dir=work) as directory:
        cwd = Path(directory)
        name = case['filename']
        title = case['title']
        require(name == Path(name).name and name.endswith('.exe') and case['program'] in ('Append.exe', 'Upper.exe'),
                'invalid fixture name')
        status = cwd / 'status'
        exe = (LAB if mode == 'native' else cwd) / name
        original = (MEDIA / case['program']).read_bytes()
        if mode != 'native':
            exe.write_bytes(original)
        require(exe.read_bytes() == original and not (exe.stat().st_mode & 0o111), 'different or executable file')
        stream = bytes.fromhex(case['input_hex'])
        args = [str(exe)]
        doc = None
        if title:
            require(title == Path(title).name and title.endswith('.txt'), 'invalid synthetic document')
            doc = cwd / 'Docs' / title
            doc.parent.mkdir()
            args.append('Docs\\' + title)
            if case['initial_hex'] is not None:
                doc.write_bytes(bytes.fromhex(case['initial_hex']))
                if case['id'] == 'readonly':
                    doc.chmod(0o400)
        env = None
        if mode == 'native':
            grant = doc if doc and doc.is_file() else None
            cmd = isolated(name, status, title, grant, write=case['id'] != 'readonly')
        elif mode == 'wine':
            env = {k: os.environ[k] for k in ('DISPLAY', 'XAUTHORITY', 'HOME', 'XDG_RUNTIME_DIR') if k in os.environ}
            env.update(PATH='/usr/bin', LANG='C.UTF-8', LC_ALL='C.UTF-8', WINEDEBUG='-all',
                       WINEPREFIX=str(work / 'wine'), EGL_LOG_LEVEL='fatal',
                       WINEDLLOVERRIDES='mscoree,mshtml,winemenubuilder.exe=')
            cmd = ['/usr/bin/wine', *args]
        else:
            cmd = ['/usr/local/bin/neko', 'run', '--profile', 'native-control',
                   '--status', str(status), '--', *args]
        row = measure(cmd, cwd, env, stream, case['id'] == 'stream')
        if mode != 'wine':
            require(status.is_file() and 0 < status.stat().st_size < 4096,
                    f"missing {mode} status for {case['id']} (shell {row['shell']})")
            detail = json.loads(status.read_bytes())
            require(detail.get('schema') == 1 and detail['shell'] == row['shell'], 'status mismatch')
            if mode == 'native':
                row.update(execution=detail['execution'], calls=detail['calls'])
            else:
                require(detail.get('kind') == 'program', 'launcher failed')
            row['win32'] = detail['win32']
        require(exe.read_bytes() == original and not (exe.stat().st_mode & 0o111), 'changed exe')
        row.update(id=case['id'], filename=name, sha256=sha(original),
                   document_sha256=sha(doc.read_bytes()) if doc and doc.is_file() else None)
        return row


def finish_wine(work):
    env = dict(os.environ, WINEPREFIX=str(work / 'wine'), WINEDEBUG='-all')
    subprocess.run(['wineserver', '-w'], env=env, timeout=60, check=True)


def prefix_control(case):
    # Only the random eight characters survive, never a path from the guest's HOME.
    with tempfile.TemporaryDirectory(prefix='neko-new-', dir='/tmp') as name:
        base = Path(name)
        require(not (base / 'wine').exists(), 'expected an absent profile')
        row = run_case('wine', base, case)
        finish_wine(base)
        require((base / 'wine').is_dir(), 'Wine did not create its configuration directory')
        result = {k: row[k] for k in ('shell', 'stdout_sha256', 'stderr_sha256', 'sha256', 'document_sha256')}
        result['token'] = base.name.removeprefix('neko-new-')
    require(not base.exists(), 'prefix control was not removed')
    return result


def guest(mode):
    require(mode in ('native','wine','neko') and os.getuid() == 1000 and Path('/mnt/native-guest.py').samefile(__file__)
            and os.listdir('/sys/class/net') == ['lo'], 'disposable QA guest only')
    require((mode == 'native') == LAB.is_dir() and (mode != 'native') == Path('/usr/bin/wine').is_file(),
            'wrong VM for selected path')
    os.umask(0o077)
    cases = json.loads((MEDIA / 'cases.json').read_bytes())
    with tempfile.TemporaryDirectory(prefix='neko-x64-', dir=Path.home()) as name:
        work = Path(name)
        if mode == 'native':
            publish(mode, dict(checks=rejection_tests(work)))
        elif mode == 'wine':
            # Start from an empty directory, as the normal launcher does.
            # No wineboot, program execution, or profile contents before the first timer.
            (work / 'wine').mkdir(mode=0o700)
        for index, case in enumerate(cases):
            row = run_case(mode, work, case)
            publish(mode, dict(sequence=index, **row))
        if mode == 'wine':
            finish_wine(work)
            publish(mode, dict(wine_prefix_control=prefix_control(cases[0])))
    require(not work.exists(), 'temporary suite left behind')
    publish(mode, dict(cleaned=True, kernel=os.uname().release, architecture=os.uname().machine))


if __name__ == '__main__':
    guest(sys.argv[1])
