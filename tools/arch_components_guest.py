"""Run in the offline, disposable NekoOS guest. No built sample executes on the build host."""
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import signal
import subprocess
import sys
import tempfile

HOME = Path('/home/neko')
BASE = HOME / '.component-qa'
MEDIA = Path('/mnt/components')
TRUST = Path('/usr/local/share/nekoos/windows-qa')
TOOL = '/usr/local/bin/neko-component-plan'
CAT = json.loads((TRUST / 'components.json').read_bytes())
HASHES = CAT['fixture']['outputs']
LABEL = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
DOCUMENT = 'Раз два\nтри   четыре\n'.encode()
ARCHES = ('x86', 'x64')


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def digest(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def emit(kind, **row):
    print('NEKO_COMPONENT_EVENT', json.dumps(dict(kind=kind, **row), separators=(',', ':')), flush=True)


def path(arch):
    return HOME / 'component-clients' / arch / 'Editor.exe'


def command(arch, slot, action, *, p=None, terms=None, fail=False, interrupt=False):
    request = [TOOL, 'qa', 'apply' if p else 'plan', arch + '-' + slot, action]
    if p:
        request.extend(['--accept', p['confirmation'], '--terms', p['terms_id'] if terms is None else terms])
    request.extend(['--', path(arch)])

    def limit():
        signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
        resource.setrlimit(resource.RLIMIT_FSIZE, (4096, 4096))

    result = subprocess.run(request, capture_output=True, timeout=16, preexec_fn=limit if interrupt else None)
    if interrupt:
        require(result.returncode == -signal.SIGXFSZ and not result.stdout,
                'Expected interruption while writing the temporary import')
        return
    if fail:
        require(result.returncode == 2 and not result.stdout and fail in result.stderr.decode(),
                'Unexpected refusal ' + repr(result.stderr[-200:]))
        return
    require(result.returncode == 0, 'Plan or apply failed ' + repr(result.stderr[-300:]))
    return json.loads(result.stdout)


def plan(arch, slot, action):
    doc = command(arch, slot, action)
    require(doc['arch'] == arch and doc['profile'] == arch + '-' + slot and doc['action'] == action
            and doc['program'] == HASHES[arch + '/Editor.exe'] and not doc['network']
            and doc['catalog'] == digest(TRUST / 'components.json'), 'Unexpected plan identity')
    if action != 'remove':
        ver = doc['after']['active']
        require(doc['terms'] == CAT['terms'] and doc['library'] == CAT['library'] and
                doc['terms_id'] == hashlib.sha256(CAT['terms'].encode()).hexdigest()
                and doc['sha256'] == HASHES[f'{arch}/{ver}/NoteMath.dll']
                and doc['bytes'] == CAT['bytes'][arch]
                and doc['transfer'] == (doc['bytes'] if doc['source'] == 'offline-qa-media' else 0),
                'Incomplete provider plan')
    return doc


def apply(arch, slot, action, source):
    p = plan(arch, slot, action)
    require(p['source'] == source and p['enough'] is True, 'Wrong acquisition or no space')
    done = command(arch, slot, action, p=p)
    target = BASE / 'profiles' / (arch + '-' + slot)
    if action == 'remove':
        require(done == {'result': 'removed'} and not target.exists(), 'Profile still present')
        after = None
    else:
        after = p['after']['active']
        cache = BASE / 'cache' / p['sha256']
        require(done == dict(result='installed', version=after, architecture=arch, sha256=p['sha256'])
                and digest(cache) == p['sha256'] and cache.stat().st_nlink == 1
                and cache.stat().st_mode & 0o777 == 0o444
                and digest(target / 'NoteMath.dll') == p['sha256']
                and not (target / 'NoteMath.dll').samefile(cache)
                and json.loads((target / 'state.json').read_bytes()) == p['after'],
                'Wrong component or mutable cache')
    require(not (BASE / 'stage').exists(), 'Unfinished staging')
    emit('change', arch=arch, slot=slot, action=action, source=source, version=after, transfer=p['transfer'])


# Keep the disposable PID namespace alive until the selected wineserver
# finishes writing its registry. Once bwrap exits its private /tmp, including
# the server socket, is gone. Never wait for the user's ordinary session.
DRAIN = r'''
prefix=$1
shift
"$@"
status=$?
if test -d "$prefix"; then
    WINEPREFIX="$prefix" /usr/bin/timeout 45 /usr/bin/wineserver -w || exit 124
fi
exit "$status"
'''


def isolated(work, home, status, profile, args, *, runtime='wine-11.18-1', drain=None):
    flags = ['/usr/bin/bwrap', '--unshare-all', '--unshare-user', '--disable-userns', '--assert-userns-disabled',
             '--new-session', '--die-with-parent', '--cap-drop', 'ALL', '--clearenv',
             '--setenv', 'HOME', '/home/check', '--setenv', 'PATH', '/usr/bin', '--setenv', 'LC_ALL', 'C.UTF-8',
             '--ro-bind', '/usr', '/usr', '--symlink', 'usr/bin', '/bin', '--symlink', 'usr/bin', '/sbin',
             '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64',
             '--tmpfs', str(TRUST), '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp', '--tmpfs', '/run',
             '--ro-bind', str(work), '/work', '--bind', str(home), '/home/check', '--chdir', '/work']
    for name in ('/etc/pacman.conf', '/etc/pacman.d/mirrorlist', '/var/lib/pacman/local',
                 '/etc/ld.so.cache', '/etc/fonts', '/etc/nsswitch.conf'):
        flags.extend(['--ro-bind', name, name])
    for name in ('passwd', 'group'):
        flags.extend(['--ro-bind', str(home.parent / name), '/etc/' + name])
    flags.extend(['--remount-ro', '/', '--'])
    if drain is not None:
        prefix = Path('/home/check') / drain.relative_to(home)
        flags.extend(['/usr/bin/bash', '-c', DRAIN, 'neko-provider', str(prefix)])
    flags.extend(['/usr/local/bin/neko', 'run', '--profile', profile,
                  '--runtime', runtime, '--timeout', '155', '--cwd', '/work',
                  '--status', '/home/check/' + status.name, '--', *args])
    return flags


def exercise(temp, arch, case, source=None, *, version=None, start=False):
    work = temp / case
    work.mkdir()
    target = BASE / 'profiles' / (arch + '-' + source) if source in ('a', 'b', 'c') else None
    editor = target / 'Editor.exe' if target else path(arch)
    require(digest(editor) == HASHES[arch + '/Editor.exe'], 'Unexpected editor')
    shutil.copyfile(editor, work / 'Editor.exe')
    if version:
        dll = target / 'NoteMath.dll' if target else MEDIA / arch / version / 'NoteMath.dll'
        require(digest(dll) == HASHES[f'{arch}/{version}/NoteMath.dll'], 'Unexpected library')
        shutil.copyfile(dll, work / 'NoteMath.dll')
    if start:
        launcher = HOME / 'component-clients/x86/Start.exe'
        require(digest(launcher) == HASHES['x86/Start.exe'], 'Unexpected parent program')
        shutil.copyfile(launcher, work / 'Start.exe')
    (work / 'note.txt').write_bytes(DOCUMENT)
    home = temp / 'home'
    status = home / (case + '.json')
    profile = arch + '-' + (source or 'clean')
    args = ['/work/Start.exe'] if start else ['/work/Editor.exe']
    if case != 'ready' and not start:
        args.append('--open')
    print('NEKO_COMPONENT_STEP', case, arch, flush=True)
    proc = subprocess.run(isolated(work, home, status, profile, args), capture_output=True, timeout=220)
    require(status.is_file() and not status.is_symlink() and status.stat().st_size <= 256,
            'No result ' + str(proc.returncode) + ' ' + repr(proc.stderr[-170:]))
    code = 126 if case == 'missing' else 0
    require(json.loads(status.read_bytes()) == dict(schema=1, kind='program', win32=code, shell=code)
            and proc.returncode == code, 'Wrong result ' + status.read_text()[:180])
    lines = proc.stdout.decode('ascii').splitlines()
    expected = ['READY'] if case == 'ready' else ['OPENED', 'MISSING' if code else
              f'WORDS 4 COMPONENT {version[1:]} BITS {32 if arch == "x86" else 64}']
    if start:
        expected.insert(0, 'START 32')
    require(lines == expected and (work / 'note.txt').read_bytes() == DOCUMENT, 'Unexpected output ' + str(lines))
    emit('run', arch=arch, case=case, exe=digest(editor), dll=digest(work / 'NoteMath.dll') if version else None,
         launcher=HASHES['x86/Start.exe'] if start else None, profile=profile, win32=code, lines=lines)


def check_limit():
    p = plan('x86', 'a', 'v1')
    require(p['enough'] is False, 'Small test volume was not detected')
    command('x86', 'a', 'v1', p=p, fail='Недостаточно места')
    emit('denied', reason='space')


def bad_media():
    p = plan('x86', 'a', 'v1')
    command('x86', 'a', 'v1', p=p, terms='declined', fail='Нет согласия')
    emit('denied', reason='terms')
    command('x86', 'a', 'v2', p=p, fail='План изменился')
    emit('denied', reason='action')
    command('x86', 'a', 'v1', p=p, fail='повреждён')
    emit('denied', reason='source')


def clean():
    require(not list((BASE / 'cache').iterdir()) and not list((BASE / 'profiles').iterdir())
            and not (BASE / 'stage').exists(), 'Partial commit on failure')


def install():
    p = plan('x86', 'a', 'v1')
    command('x86', 'a', 'v1', p=p, interrupt=True)
    require((BASE / 'stage/import').stat().st_size == 4096 and not list((BASE / 'cache').iterdir())
            and not list((BASE / 'profiles').iterdir()), 'Interrupted file escaped into cache')
    emit('denied', reason='interrupted')
    for arch in ARCHES:
        with tempfile.TemporaryDirectory(prefix='.check-components-', dir=HOME) as name:
            temp = sandbox(Path(name))
            exercise(temp, arch, 'ready')
            exercise(temp, arch, 'missing')
            exercise(temp, arch, 'manual1', 'manual', version='v1')
            apply(arch, 'a', 'v1', 'offline-qa-media')
            exercise(temp, arch, 'initial', 'a', version='v1')
            exercise(temp, arch, 'manual2', 'manual', version='v2')
            apply(arch, 'a', 'v2', 'offline-qa-media')
            exercise(temp, arch, 'update', 'a', version='v2')
            apply(arch, 'b', 'v2', 'cache')
            apply(arch, 'a', 'rollback', 'cache')
            exercise(temp, arch, 'rollback', 'a', version='v1')
            exercise(temp, arch, 'independent', 'b', version='v2')
            if arch == 'x64':
                exercise(temp, arch, 'cross', 'a', version='v1', start=True)
            apply(arch, 'a', 'remove', 'none')
    (HOME / 'component-clients/first-boot').write_text(LABEL)


def sandbox(folder):
    (folder / 'home').mkdir(mode=0o700)
    (folder / 'passwd').write_text('check:x:1000:1000:Test:/home/check:/bin/sh\n')
    (folder / 'group').write_text('check:x:1000:\n')
    return folder


def providers(phase):
    """Keep the same profile name across native CRT, Mono and rollback."""
    root = HOME / '.provider-check'
    home = root / 'home'
    profile = home / '.neko-windows/named-provider'
    plain = profile / 'wine-11.18-1'
    managed = profile / 'wine-11.18-1-mono-11.3.0-1'
    mono = 'wine-mono'
    installed = subprocess.run(['pacman', '-Q', mono], capture_output=True, text=True)
    expected = (0, 'wine-mono 11.3.0-1\n') if phase in ('enabled', 'restart') else (1, '')
    require((installed.returncode, installed.stdout) == expected,
            'Unexpected installed Mono')
    if phase == 'baseline':
        root.mkdir(mode=0o700)
        sandbox(root)
        (root / 'first').write_text(LABEL)
        for cpu, version in (('x86', 'v1'), ('x64', 'v2')):
            work = root / cpu
            work.mkdir(mode=0o700)
            for name in (f'{cpu}/Shared.exe', f'{cpu}/{version}/NoteMath.dll'):
                shutil.copyfile(TRUST / 'samples' / name, work / Path(name).name)
            (work / 'note.txt').write_bytes(DOCUMENT)
        (root / 'managed').mkdir(mode=0o700)
        for name in ('Classic.exe', 'Classic.exe.config'):
            shutil.copyfile(TRUST / 'samples/managed' / name, root / 'managed' / name)
    require(((root / 'first').read_text() == LABEL) == (phase in ('baseline', 'enabled'))
            and Path('/dev/vdb').exists() == (phase in ('baseline', 'enabled')), 'Wrong boot or test medium')

    def run(case, sample, args, lines, *, runtime='wine-11.18-1', kind='program', code=0):
        arch, image = sample.split('/')
        work = root / arch
        require(digest(work / image) == HASHES[sample], 'Different application')
        if arch in ARCHES:
            library = arch + ('/v1/' if arch == 'x86' else '/v2/') + 'NoteMath.dll'
            require(digest(work / 'NoteMath.dll') == HASHES[library]
                    and (work / 'note.txt').read_bytes() == DOCUMENT, 'Unexpected test data')
        else:
            require(digest(work / 'Classic.exe.config') == HASHES['managed/Classic.exe.config'], 'Changed config')
        status = home / (case + '.json')
        print('NEKO_PROVIDER_STEP', case, flush=True)
        target = (managed if runtime == mono else plain) / 'prefix'
        proc = subprocess.run(isolated(work, home, status, 'provider', ['/work/' + image, *args],
                                       runtime=runtime, drain=target if kind == 'program' else None),
                              timeout=220, capture_output=True)
        require(status.is_file() and not status.is_symlink() and status.stat().st_size <= 256,
                'Missing result ' + repr(proc.stderr[-160:]))
        value = json.loads(status.read_bytes())
        output = proc.stdout.decode('utf-8-sig').splitlines()
        shell = code & 255 if kind == 'program' else 125
        require(value == dict(schema=1, kind=kind, win32=code, shell=shell) and proc.returncode == shell
                and output == lines, 'Mismatch ' + repr((value, proc.returncode, output, proc.stderr[-140:]))[:360])
        if kind == 'program':
            require((target / 'system.reg').is_file(), 'Missing registry after ' + case)
        emit('provider', case=case, runtime=runtime, exe=digest(work / image), status=value, output=output)

    classic = 'managed/Classic.exe'
    if phase == 'baseline':
        run('absent', classic, [], [], runtime=mono, kind='unavailable', code=None)
        require(not profile.exists(), 'Created a profile without the runtime')
        for arch, line in [('x86', 'WORDS 4 COMPONENT 1 BITS 32'), ('x64', 'WORDS 4 COMPONENT 2 BITS 64')]:
            run(arch, arch + '/Shared.exe', ['--open'], ['OPENED', line])
        run('plain', classic, ['a'], [], code=0xc0000135)
        require(not managed.exists(), 'Plain run enabled Mono')
    elif phase == 'enabled':
        run('managed', classic, ['один', 'two words', ''], ['3'], runtime=mono)
        run('empty', classic, [], ['0'], runtime=mono)
        run('plain-again', classic, ['a'], [], code=0xc0000135)
    elif phase == 'restart':
        run('reopen', classic, ['猫', 'два'], ['2'], runtime=mono)
    elif phase == 'removed':
        run('unavailable', classic, [], [], runtime=mono, kind='unavailable', code=None)
        run('after', 'x64/Shared.exe', ['--open'], ['OPENED', 'WORDS 4 COMPONENT 2 BITS 64'])
    require((plain / 'prefix/system.reg').is_file(), 'Missing plain registry')
    if phase != 'baseline':
        require((managed / 'prefix/system.reg').is_file()
                and not (plain / 'prefix/system.reg').samefile(managed / 'prefix/system.reg'), 'Shared registry')


def reopen():
    require((HOME / 'component-clients/first-boot').read_text() != LABEL and not Path('/dev/vdb').exists()
            and not MEDIA.exists() and not list(TRUST.glob('*.component')), 'Need a second boot without payloads')
    for arch in ARCHES:
        with tempfile.TemporaryDirectory(prefix='.check-components-', dir=HOME) as name:
            temp = sandbox(Path(name))
            exercise(temp, arch, 'reopen', 'b', version='v2')
            apply(arch, 'c', 'v1', 'cache')
            exercise(temp, arch, 'from-cache', 'c', version='v1')
            cached = BASE / 'cache' / HASHES[f'{arch}/v1/NoteMath.dll']
            cached.chmod(0o600)
            cached.write_bytes(b'broken')
            cached.chmod(0o444)
            command(arch, 'b', 'v1', fail='повреждён')
            require(plan(arch, 'b', 'remove')['before']['active'] == 'v2', 'Active profile damaged')
            emit('denied', reason='cache-' + arch)
            exercise(temp, arch, 'after-damage', 'b', version='v2')


if __name__ == '__main__':
    phase, = sys.argv[1:]
    require(os.getuid() == os.geteuid() == 1000 and set(os.listdir('/sys/class/net')) == {'lo'}
            and Path(__file__).resolve() == TRUST / 'exercise.py', 'Isolated test disk required')
    if phase == 'space':
        check_limit()
        clean()
    elif phase == 'bad-media':
        bad_media()
        clean()
    elif phase == 'install':
        install()
    elif phase == 'reopen':
        reopen()
    elif phase in ('baseline', 'enabled', 'restart', 'removed'):
        providers(phase)
    else:
        raise RuntimeError('No such test')
    emit('phase', name=phase, boot=LABEL, uid=os.getuid(), runtime=subprocess.check_output(
        ['pacman', '-Q', 'wine'], text=True).strip())
