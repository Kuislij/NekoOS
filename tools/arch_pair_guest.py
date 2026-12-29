"""Inside an offline, disposable NekoOS only. All data belongs to this QA run."""
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys

LAB = Path('/opt/neko-pair-qa')
if not sys.flags.isolated or Path(__file__).parent != LAB or os.getuid() != os.geteuid() or os.getuid() == 0:
    raise RuntimeError('Expected the disposable pair laboratory')
sys.path.insert(0, str(LAB))
import windows_pair as pair
from windows_pair import require

HOME = Path.home()
ROOT = HOME / '.pair-qa'
CWD = ROOT / 'Workspace'
TOOLS = LAB / 'neko-pair-qa'
MEDIA = Path('/mnt')
BOOT = Path('/proc/sys/kernel/random/boot_id').read_text().strip()


def event(label, **fields):
    print('NEKO_PAIR ' + json.dumps(dict(label=label, **fields), separators=(',', ':')), flush=True)


def directory(path):
    path.mkdir(mode=0o700, exist_ok=True)
    s = path.lstat()
    require(s.st_uid == os.getuid() and s.st_mode & 0o077 == 0 and path.resolve() == path
            and path.is_dir(), 'Unexpected private directory')
    return path


def isolation(profile, generation, objects, *, status=None, candidate=None, gauge=False):
    """No shell, system executables, network, X11, foreign registry or shared home."""
    worker = LAB / str(generation) / TOOLS.name
    args = ['/usr/bin/bwrap', '--unshare-all', '--unshare-user', '--disable-userns',
            '--assert-userns-disabled', '--as-pid-1', '--new-session', '--die-with-parent',
            '--cap-drop', 'ALL', '--clearenv', '--setenv', 'LD_LIBRARY_PATH', '/usr/lib',
            '--proc', '/proc', '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib', '/lib64',
            '--ro-bind', str(worker), '/' + TOOLS.name,
            '--bind', str(profile), '/profile', '--dir', '/Workspace/Pages']
    for lib in ('ld-linux-x86-64.so.2', 'libgcc_s.so.1', 'libc.so.6'):
        args.extend(['--ro-bind', '/usr/lib/' + lib, '/usr/lib/' + lib])
    if candidate is not None:
        args += ['--bind', str(candidate), '/candidate']
    else:
        args += ['--bind', str(status), '/status', '--bind', str(objects), '/objects']
        for name in (('Gauge.exe',) if gauge else pair.PROGRAMS):
            args += ['--ro-bind', str(LAB / name), '/program/' + name]
        for name in (() if gauge else pair.TITLES):
            path = CWD / 'Docs' / name
            require(path.resolve() == path and path.is_file() and path.stat().st_nlink == 1
                    and path.stat().st_size == 4, 'Indirect or unrelated input')
            args.extend(['--ro-bind', str(path), '/Workspace/Docs/' + name])
    return args + ['--chdir', '/Workspace', '--remount-ro', '/', '--', '/' + TOOLS.name]


def private_state(name):
    return directory(ROOT / ('profile-' + name))


def convert(scope, source, dest, generation, condition):
    old = private_state(source)
    target = ROOT / ('profile-' + dest)
    target.mkdir(mode=0o700)
    original = snapshot(old)
    cmd = isolation(old, 2, None, candidate=target) + ['--to-v' + str(generation), pair.wire('R', scope)]
    if condition == 'interrupt':
        # The kernel stops a real write after eight bytes in the separate
        # candidate. No partial data is ever a complete settings key.
        cmd = ['/usr/bin/prlimit', '--fsize=8:8', '--', *cmd]
    result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    require(not result.stdout and snapshot(old) == original, 'Conversion changed its source')
    partial = [x.stat().st_size for x in target.glob('pending-key-*')]
    written = [x for x in target.glob('key-*')]
    if condition == 'interrupt':
        require(result.returncode in (-signal.SIGXFSZ, 128 + signal.SIGXFSZ, 126) and partial == [8]
                and not written, f'Expected interrupted save, got {result.returncode} {partial}')
    elif condition == 'active':
        require(result.returncode == 126 and b'conversion refused' in result.stderr and not written
                and not partial, 'Active application migrated')
    else:
        require(result.returncode == 0 and not result.stderr and len(written) == 1 and not partial
                and json.loads(written[0].read_bytes())[0] == generation, 'Wrong migrated settings')
    event('convert', to=generation, case=condition, partial=partial, complete=len(written), source_unchanged=True)


def snapshot(folder):
    return {f.name: pair.sha(f.read_bytes()) for f in folder.iterdir()}


class Session:
    def __init__(self, title, version, scope, numbers):
        self.title, self.version, self.scope = title, version, scope
        self.settings = private_state(title)
        self.objects = directory(ROOT / ('objects-' + title))
        self.invocations = []
        self.probe = pair.Scenario(self.invoke, scope, numbers)

    def channel(self, wire):
        channel = ROOT / ('result-' + secrets.token_hex(8))
        channel.touch(mode=0o600, exist_ok=False)
        self.invocations.append((wire[-1], channel))
        return channel

    def invoke(self, wire):
        args = isolation(self.settings, self.version, self.objects, status=self.channel(wire))
        return args + ['Desk.exe', wire], {}

    def evidence(self):
        for role, channel in self.invocations:
            data = [json.loads(line) for line in channel.read_bytes().splitlines()]
            require(2 <= len(data) <= 4, f'Missing entry or exit for {role}')
            event('invocation', group=self.title, role=role, rows=data)
            channel.unlink()
        self.invocations.clear()
        require(not list(self.objects.glob('event-*')), 'An object outlived its final reference')


def comparison(samples):
    for index, row in enumerate(samples):
        event('step', index=index, row=row)


def collisions(scope, numbers):
    import windows_collisions as col
    editor = Session('editor', 1, scope, numbers)
    gauge = Session('independent', 1, scope, numbers)
    controls = {key: Session(key, 1, scope, numbers) for key in ('shared-event', 'shared-key')}
    require(pair.sha((LAB / col.GAUGE).read_bytes()) == col.DIGEST, 'Unreviewed measurement utility')
    require(not editor.settings.samefile(gauge.settings) and not editor.objects.samefile(gauge.objects),
            'Applications share a namespace')

    def launch(mode, source):
        # The negative controls share just one directory each. This is a
        # fresh disposable test with two reviewed programs and no user data.
        group = gauge if source == 'independent' else controls[source]
        wire = scope + '-' + mode
        settings = editor.settings if source == 'shared-key' else group.settings
        objects = editor.objects if source == 'shared-event' else group.objects
        args = isolation(settings, 1, objects, status=group.channel(wire), gauge=True)
        return args + [col.GAUGE, wire], {}

    steps = col.exercise(editor.probe, launch)
    for session in (editor, controls['shared-event'], gauge, controls['shared-key']):
        session.evidence()
    def saved(session):
        key, = session.settings.glob('key-*')
        version, values = json.loads(key.read_bytes())
        kind, data = values['scale']
        require(version == 1 and set(values) == {'scale'} and kind == 4 and len(data) == 4, 'Expected one DWORD')
        return key, int.from_bytes(bytes(data), 'little')

    left, first = saved(editor)
    right, second = saved(gauge)
    require(left.name == right.name and not left.samefile(right) and (first, second) == (125, 200)
            and not any(list(s.settings.glob('key-*')) for s in controls.values()),
            'Expected distinct private settings under the same name')
    event('separation', same_names=True, editor_scale=first, gauge_scale=second, events_released=True)
    comparison(steps)


def handoff(group, role, index, setting):
    start = len(group.probe.steps)
    group.probe.handoff(role, index, setting)
    event('handoff', group=group.title, steps=group.probe.steps[start:])
    group.evidence()


def peer(scope, numbers):
    # The same names must not discover the running editor in either
    # another application or another Linux user's namespace.
    name = 'peer' if os.getuid() != 1000 else 'other'
    if name == 'peer':
        try:
            list(Path('/home/neko/.pair-qa/profile-source').iterdir())
        except PermissionError:
            pass
        else:
            raise RuntimeError('Peer could inspect the primary settings')
    other = Session(name, 1, scope, numbers)
    require(other.probe.once('S') == [['absent', 2]] and other.probe.once('R') == [['absent', 2]],
            'Shared objects or settings between users or applications')
    handoff(other, 'U', 1, 150)
    event('separation', group=name, uid=os.getuid(), scale=150, separate=True)


def prepare(scope, numbers):
    group = Session('baseline', 1, scope, numbers)
    steps = group.probe.baseline()
    pair.compare(steps, numbers)
    comparison(steps)
    group.evidence()
    first = Session('source', 1, scope, numbers)
    p = first.probe
    with p.program('A') as owner:
        require(owner.ready() == 125, 'Wrong initial scale')
        convert(scope, 'source', 'busy', 2, 'active')
        peer(scope, numbers)
        child = subprocess.run(['sudo', '-n', '-H', '-u', 'neko-pair-peer', '--',
                                '/usr/bin/python3', '-IBu', __file__, 'peer', scope, *map(str, numbers)],
                               stdin=subprocess.DEVNULL, timeout=90)
        require(child.returncode == 0, 'Different user failed')
        require(p.once('R') == [['scale', 125]], 'Peer changed the first profile')
        require(p.once('S', data=pair.packet(0)) == [['scale', 125], ['ack', 0]], 'Sender failed')
        require(owner.finish()['events'][-1] == ['document', numbers[0]], 'Peer changed the request')
    p.released()
    first.evidence()
    convert(scope, 'source', 'cut', 2, 'interrupt')
    convert(scope, 'source', 'next', 2, 'upgrade')
    require(first.probe.once('R') == [['scale', 125]], 'Failed to preserve the old generation')
    first.evidence()
    event('initial', owner=125, other=150, peer=150, document=numbers[0])


def upgrade(scope, numbers):
    old = Session('source', 1, scope, numbers)
    require(old.probe.once('R') == [['scale', 125]], 'Original setting lost')
    old.evidence()
    group = Session('next', 2, scope, numbers)
    require(group.probe.once('R') == [['scale', 125]], 'Wrong setting on second login')
    handoff(group, 'U', 1, 150)
    # A v1 reader must not silently overwrite a v2 key.
    before = snapshot(group.settings)
    wrong = Session('next', 1, scope, numbers)
    require(not wrong.probe.once('R', status=61) and snapshot(group.settings) == before,
            'v1 accepted new metadata or rewrote the key')
    wrong.evidence()
    broken = Session('damaged', 2, scope, numbers)
    source, = group.settings.glob('key-*')
    payload = source.read_bytes()
    corrupt = payload.replace(b'[150,0,0,0]', b'[151,0,0,0]')
    require(corrupt != payload, 'Expected one typed value')
    key = broken.settings / source.name
    key.write_bytes(corrupt)
    key.chmod(0o600)
    require(not broken.probe.once('R', status=61) and key.read_bytes() == corrupt,
            'Damaged key accepted or silently reset')
    broken.evidence()
    convert(scope, 'next', 'back', 1, 'rollback')
    event('update', before=125, current=150, rejected_schema=61, rejected_checksum=61)


def recovery(scope, numbers):
    reverted = Session('back', 1, scope, numbers)
    require(reverted.probe.once('R') == [['scale', 150]], 'Rollback lost the newer setting')
    handoff(reverted, 'A', 0, 150)
    original = Session('source', 1, scope, numbers)
    require(original.probe.once('R') == [['scale', 125]], 'Rollback overwrote the old profile')
    original.evidence()
    event('return', original=125, recovered=150, document=numbers[0])


def wine(scope, numbers):
    require(not TOOLS.exists() and not Path('/usr/local/bin/neko').exists(), 'Unexpected NekoOS worker')
    prefix = ROOT / 'wine'
    prefix.mkdir(mode=0o700)
    env = {k: os.environ[k] for k in ('DISPLAY', 'XAUTHORITY', 'HOME', 'XDG_RUNTIME_DIR') if k in os.environ}
    env.update(PATH='/usr/bin', LANG='C.UTF-8', LC_ALL='C.UTF-8', WINEDEBUG='-all',
               WINEPREFIX=str(prefix), EGL_LOG_LEVEL='fatal',
               WINEDLLOVERRIDES='mscoree,mshtml,winemenubuilder.exe=')

    def invoke(wire):
        return ['/usr/bin/wine', 'Desk.exe', wire], dict(cwd=CWD, env=env)

    scenario = pair.Scenario(invoke, scope, numbers)
    try:
        scenario.baseline()
    finally:
        comparison(scenario.steps)
    pair.compare(scenario.steps, numbers)
    subprocess.run(['/usr/bin/wineserver', '-w'], env=env, timeout=70, check=True)
    event('control', runtime=subprocess.check_output(['pacman', '-Q', 'wine'], text=True).strip(),
          profile='empty', remote=False)


def main():
    stage, scope, *values = sys.argv[1:]
    pair.wire('A', scope)
    numbers = list(map(int, values))
    require(os.listdir('/sys/class/net') == ['lo'] and len(numbers) == 2, 'Offline experiment only')
    if stage == 'peer':
        require(os.getuid() != 1000 and HOME == Path('/var/lib/neko-pair-peer'), 'Expected the test peer')
    else:
        require(os.getuid() == 1000 and HOME == Path('/home/neko'), 'Wrong QA user')
        event('boot', stage=stage, boot=BOOT, uid=os.getuid(), kernel=os.uname().release)
    if stage != 'wine':
        require(not Path('/usr/bin/wine').exists() and not Path('/usr/bin/wineserver').exists()
                and not (HOME / '.wine').exists(), 'Unexpected Wine installation')
        for generation in ('1', '2'):
            require(pair.sha((LAB / generation / TOOLS.name).read_bytes()) ==
                    (LAB / generation / 'digest').read_text().strip(), 'Worker changed')
    if stage in ('initial', 'peer', 'wine', 'collisions'):
        ROOT.mkdir(mode=0o700)
        pair.prepare(ROOT, {name: (LAB / name).read_bytes() for name in pair.PROGRAMS}, numbers)
    else:
        require(not Path('/dev/vdb').exists() and not (MEDIA / 'Desk.exe').exists(), 'Media still attached')
    directory(ROOT)
    pair.unchanged(CWD, numbers)
    {'initial': prepare, 'upgrade': upgrade, 'return': recovery, 'peer': peer, 'wine': wine,
     'collisions': collisions}[stage](scope, numbers)
    pair.unchanged(CWD, numbers)
    require(not list(ROOT.glob('result-*')), 'Uncollected results')
    if stage != 'peer':
        event('finish', stage=stage, unchanged=True, media=Path('/dev/vdb').exists())


if __name__ == '__main__':
    main()
