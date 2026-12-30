"""Two disposable personal profiles, a real signed update and a failed display-manager boot."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from unittest.mock import patch

import arch_personal as personal
import arch_personal_vm as wire
import arch_update as update
import arch_vm as vm

require = wire.require
PREFIX = 'arch-personal'
FILES = ('tools/arch_personal.py', 'tools/arch_personal_vm.py', 'tools/arch_personal_test.py',
         'tools/arch_vm.py', 'tools/arch_update.py', 'tools/arch_inventories.py',
         'scripts/arch.sh', 'scripts/arch-build.sh', 'scripts/arch-build-root.sh', 'scripts/arch-profile.sh',
         'arch/airootfs/usr/local/lib/nekoos/setup-desktop.sh', *update.catalog.INPUTS)
DOCUMENT = 'README-NekoOS.txt'
FIRST = 'desktop document first'
SECOND = 'saved after update'


def sources(root):
    overlay = [str(p.relative_to(root)) for p in (root / 'personal').rglob('*') if p.is_file()]
    return {f: vm.sha256_file(root / f) for f in sorted(set(FILES) | set(overlay))}


@contextmanager
def laboratory(root, *, games=False):
    """Use a private tree. Only read-only inputs are shared, never an existing profile."""
    with tempfile.TemporaryDirectory(prefix='pc-', dir=root / 'build') as name:
        work = Path(name)
        for f in update.catalog.INPUTS:
            (work / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / f, work / f)
        template = personal.GAMES_TEMPLATE if games else personal.TEMPLATE
        base = vm.safe_directory(work / template, create=True)
        for f in (*vm.IMAGE_NAMES, 'SHA256SUMS'):
            original = root / template / f
            vm.safe_regular(original)
            os.link(original, base / f, follow_symlinks=False)
        yield work


def document(manager):
    """Read the actual unmounted HOME, without changing its journal or mounting it on the host."""
    with manager.locked_state():
        p = subprocess.run(['debugfs', '-R', f'cat /{manager.account["login"]}/{DOCUMENT}', str(manager.home)],
                           capture_output=True, timeout=30, check=True)
    require(p.stdout.startswith(b'NekoOS\n'), 'Could not verify the personal document')
    return p.stdout


def verify_configuration(manager, secret):
    data = manager.load()
    account = vm.read_json(manager.directory / personal.ACCOUNT)
    wire.identity(account)
    for path in manager.directory.iterdir():
        if path.name.endswith(('.img', '.qcow2')) or path.is_dir():
            continue
        require(secret.encode() not in vm.read_regular(path), 'Unexpected credential in VM metadata')
    require(manager.directory.stat().st_mode & 0o077 == 0, 'Non-private profile directory')
    return data


def launch(qmp, text):
    qmp.key('alt-f2')
    time.sleep(1.8)
    qmp.key('ctrl-a')
    for ch in text:
        if ch in './':
            qmp.key('dot' if ch == '.' else 'slash')
        elif ch.isupper():
            qmp.key('shift-' + ch.lower())
        else:
            qmp.type_ascii(ch)
    time.sleep(.4)
    qmp.key('ret')


def painted_frame(raw):
    """Reject the black scan-out before the greeter paints. QA guests only."""
    header = raw.split(b'\n', 3)
    if len(header) != 4 or header[0] != b'P6' or header[2] != b'255':
        return False
    bounds = header[1].split()
    if len(bounds) != 2 or not all(n.isdigit() and len(n) < 6 for n in bounds):
        return False
    width, height = map(int, bounds)
    pixels = header[3]
    if width < 600 or height < 400 or len(pixels) != 3 * width * height:
        return False
    # Look for both the panel background and a bright form in the central
    # region. A lit pointer, splash or a lone clock is not sufficient.
    inner = memoryview(pixels)[len(pixels) // 4:3 * len(pixels) // 4]
    samples = list(inner[::3 * 41])
    return (sum(x > 210 for x in samples) >= len(samples) // 100 and
            sum(x < 120 for x in samples) >= len(samples) // 10)


def verify_greeter_frame(qmp, work):
    # The disposable PPM is never used while a password is being typed.
    with tempfile.TemporaryDirectory(prefix='frame-', dir=work) as name:
        path = Path(name) / 'display.ppm'
        qmp.execute('screendump', {'filename': str(path), 'format': 'ppm'})
        require(painted_frame(vm.read_regular(path)), 'Greeter has focus but is not yet painted')


def sign_in_at_greeter(session, login, secret, capture, label):
    """Only virtual USB events reach LightDM. The generated QA password is never photographed."""
    qmp = session.qmp
    time.sleep(2)
    capture(session, label + '-login')
    qmp.type_ascii(login)
    qmp.key('tab')
    time.sleep(1)
    qmp.type_ascii(secret)
    qmp.key('ret')
    session.expect('XFCE')
    time.sleep(3)
    capture(session, label + '-desktop')


def sign_in(manager, secret, capture, *, uefi, label, append=None, reopen=False):
    login = manager.account['login']
    with manager.selected(uefi=uefi, login=True) as session:
        sign_in_at_greeter(session, login, secret, capture, label)
        qmp = session.qmp
        if label in ('admin', 'standard'):
            # Only in the new disposable profiles. Invoke sudo directly,
            # with no interactive shell and no secret in its arguments.
            interactive = label == 'admin'
            launch(qmp, 'xfce4-terminal -x sudo -k ' + ('' if interactive else '-n ') + 'mkdir /home/proof')
            time.sleep(4)
            if interactive:
                qmp.type_ascii(secret)
                qmp.key('ret')
                time.sleep(4)
        if append or reopen:
            launch(qmp, 'mousepad /home/' + login + '/' + DOCUMENT)
            time.sleep(4)
            qmp.key('ctrl-end')
            if append:
                qmp.key('ret')
                qmp.type_ascii(append)
                qmp.key('ctrl-s')
            time.sleep(1.5)
            capture(session, label + '-document')
            qmp.key('ctrl-q')
            time.sleep(1.5)
        launch(qmp, 'xfce4-session-logout --halt')
        time.sleep(3)
        session.poweroff()
    if label in ('admin', 'standard'):
        with manager.locked_state():
            probe = subprocess.run(['debugfs', '-R', 'stat /proof', str(manager.home)],
                                   check=True, capture_output=True, timeout=30, env={**os.environ, 'LC_ALL': 'C'})
        if label == 'admin':
            require(b'Type: directory' in probe.stdout and re.search(rb'User:\s+0\s', probe.stdout),
                    'Administrator could not authorize a root operation')
        else:
            require(b'File not found' in probe.stderr and not probe.stdout, 'Unexpected standard sudo access')
    print('NEKO_PERSONAL_LOGIN', label, flush=True)
    return document(manager)


def new_profile(work, account, secret, timeout, capture):
    name = account['login']
    args = personal.parse(['create', '--user', name, '--profile', name, '--role', account['role'],
                           '--locale', account['locale'], '--timeout', str(timeout)])
    password = wire.secret_bytes(secret)
    personal.command(work, args, supply=lambda: password, observe=lambda s: capture(s, name + '-created'))
    require(not any(password), 'Password buffer was retained')
    try:
        personal.command(work, args, supply=lambda: None)
    except RuntimeError as error:
        require('already exists' in str(error), 'Unexpected failure on duplicate profile')
    else:
        raise RuntimeError('Accepted duplicate name')
    manager = personal.manager_for(work, name, timeout)
    state = verify_configuration(manager, secret)
    require(manager.account == account and state['previous'] is state['trial'] is state['pending'] is None,
            'Invalid account or unexpected initial state')
    return manager


def wrong_approval(manager, approval):
    try:
        manager.prepare_personal(('0' if approval[0] != '0' else '1') + approval[1:])
    except RuntimeError as error:
        require('changed after review' in str(error), 'Unexpected failure before approval')
    else:
        raise RuntimeError('Prepared an unapproved release')
    require(manager.load()['pending'] is None, 'Unapproved release left a candidate')

def recover(manager, template, failed, restored, capture):
    """Mask LightDM on one QA boot of the base generation. No fallback login or guest console."""
    qemu = wire.qemu
    respond = wire.Session.event
    calls = []
    errors = []

    def launch_once(disk, *args, **kwargs):
        command = qemu(disk, *args, **kwargs)
        calls.append(disk)
        if len(calls) == 1:
            require(disk == manager.disk(failed), 'Unexpected failure target')
            command += ['-kernel', str(template / 'vmlinuz-linux'),
                        '-initrd', str(template / 'initramfs-linux.img'),
                        '-append', 'root=/dev/vda3 rw console=tty0 systemd.mask=lightdm.service']
        return command

    def observe(session):
        try:
            return respond(session)
        except update.BootFailure as error:
            errors.append(str(error))
            raise

    with patch.object(wire, 'qemu', launch_once), patch.object(wire.Session, 'event', observe):
        with manager.selected() as guest:
            capture(guest, 'recovered')
            guest.poweroff()
    state = manager.load()
    record = state['last_recovery']
    require(calls == [manager.disk(failed), manager.disk(restored)] and
            errors == ['Guest readiness check failed (GREETER)'] and state['active'] == restored and
            state['previous'] == failed and state['trial'] is None and record['failed'] == failed and
            record['restored'] == restored and record['cause'] == 'desktop_not_ready',
            'Did not recover exactly once after a missing greeter')
    print('NEKO_PERSONAL_RECOVERED', flush=True)


def change_password(manager, old_password, new_password, capture):
    # A test-only, local terminal with passwd as the sole process. There is
    # no shell history, external guest command channel or saved password file.
    with manager.selected(login=True) as session:
        sign_in_at_greeter(session, manager.account['login'], old_password, capture, 'password')
        qmp = session.qmp
        launch(qmp, 'xfce4-terminal -x passwd')
        time.sleep(4)
        for value in (old_password, new_password, new_password):
            qmp.type_ascii(value)
            qmp.key('ret')
            time.sleep(2)
        time.sleep(3)
        launch(qmp, 'xfce4-session-logout --halt')
        time.sleep(3)
        session.poweroff()
    print('NEKO_PERSONAL_PASSWORD_CHANGED', flush=True)


def check_rotation(manager, old_password, capture, base, newer, latest):
    new_password = secrets.token_hex(12)
    change_password(manager, old_password, new_password, capture)
    manager.rollback()
    errors = []
    actual = wire.Session.event

    def observe(session):
        try:
            return actual(session)
        except update.BootFailure as error:
            errors.append(str(error))
            raise

    with patch.object(wire.Session, 'event', observe):
        with manager.selected() as guest:
            capture(guest, 'stale-password-refused')
            guest.poweroff()
    require(errors == ['Guest readiness check failed (CREDENTIAL_DRIFT)'],
            'A fallback with stale credentials must be refused before sign-in')
    state = verify_configuration(manager, new_password)
    require(state['active'] == base and state['previous'] == newer and state['trial'] is None and
            state['last_recovery']['failed'] == newer and state['last_recovery']['restored'] == base,
            'The system with the current password was not retained')
    require(sign_in(manager, new_password, capture, uefi=True, label='changed') == latest,
            'Changing the password lost the latest document')
    print('NEKO_PERSONAL_CREDENTIAL_GUARD_PASSED', flush=True)


def exercise(work, manager, secret, capture):
    before = manager.load()
    old = before['active']
    original = document(manager)
    edited = sign_in(manager, secret, capture, uefi=True, label='admin', append=FIRST)
    require(edited.startswith(original.rstrip()) and edited.rstrip().endswith(FIRST.encode()),
            'The first document edit did not reach HOME')
    plan = manager.plan(use_cache=False)
    require(plan['can_prepare'] and plan['target_snapshot'] > plan['active_snapshot'],
            'No signed upgrade available for this template')
    approval = plan['approval']['sha256']
    wrong_approval(manager, approval)
    print('NEKO_PERSONAL_PREPARE', flush=True)
    manager.prepare_personal(approval)
    pending = manager.load()['pending']
    require(pending['phase'] == 'ready' and pending['approval_sha256'] == approval and
            document(manager) == edited, 'Wrong staged release or changed HOME')
    new = pending['id']
    manager.activate()
    require(manager.load()['trial']['phase'] == 'armed', 'No pending first boot')
    with manager.selected(uefi=True) as session:
        state = manager.load(check_disks=False)
        require(state['trial'] is None and state['active'] == new and state['previous'] == old,
                'No unattended first-boot confirmation')
        time.sleep(8)
        capture(session, 'unattended')
        session.poweroff()
    require(document(manager) == edited, 'Unattended boot changed the document')
    latest = sign_in(manager, secret, capture, uefi=False, label='updated', append=SECOND)
    require(latest.startswith(edited.rstrip()) and latest.rstrip().endswith(SECOND.encode()),
            'Document change on the new system did not persist')
    manager.rollback()
    recover(manager, work / personal.TEMPLATE, old, new, capture)
    require(document(manager) == latest, 'Automatic return lost a document change')
    manager.rollback()
    restored = sign_in(manager, secret, capture, uefi=True, label='returned', reopen=True)
    after = verify_configuration(manager, secret)
    require(restored == latest and after['active'] == old and after['previous'] == new and
            after['trial'] is None, 'Manual return did not preserve the account or HOME')
    check_rotation(manager, secret, capture, old, new, latest)
    return dict(approval=approval, initial=before['generations'][old]['facts'],
                changed_password='refused stale root before login, returned to latest credentials and signed in',
                updated=after['generations'][new]['facts'], returned=after['generations'][old]['facts'],
                update_boots=['bios', 'uefi'], activation='uefi without user input',
                failure='lightdm.service masked on one boot of base, guest error GREETER',
                recovery='automatic return to updated generation, then manual return to base',
                document={name: hashlib.sha256(value).hexdigest() for name, value in
                          zip(('initial', 'edited', 'updated', 'returned'), (original, edited, latest, restored))})


def test_profiles(root, timeout):
    if not shutil.which('debugfs'):
        raise RuntimeError('Install e2fsprogs to read back the disposable document')
    logs = vm.safe_directory(root / 'build/logs', create=True)
    previews = vm.safe_directory(root / 'out/previews', create=True)
    report = logs / f'{PREFIX}-summary.json'
    result = dict(schema=1, result='incomplete', sources=sources(root),
                  acceleration=vm.acceleration()[1], accounts=[], screenshots={},
                  qemu=subprocess.check_output(['qemu-system-x86_64', '--version'], text=True).splitlines()[0])
    folders = set()
    update.atomic_json(report, result)

    def capture(session, step):
        path = previews / f'{PREFIX}-{step}.png'
        if step.endswith(('-created', '-login')) or step in ('unattended', 'recovered', 'stale-password-refused'):
            verify_greeter_frame(session.qmp, work)
            result.setdefault('painted', []).append(step)
        session.qmp.screenshot(path)
        result['screenshots'][step] = vm.sha256_file(path)

    with vm.file_lock(root / 'build/arch/.test-personal.lock'), \
            vm.file_lock(root / 'build/arch/.build.lock', shared=True), laboratory(root) as work:
        result['template'] = personal.verified_template(work)[1]['system-template.img']
        for who in (wire.person('visitor', 'en_US.UTF-8', 'standard'),
                    wire.person('owner', 'ru_RU.UTF-8', 'admin')):
            secret = secrets.token_hex(10)
            manager = new_profile(work, who, secret, timeout, capture)
            folders.add(manager.directory)
            if who['role'] == 'standard':
                original = document(manager)
                require(sign_in(manager, secret, capture, uefi=True, label='standard') == original,
                        'Unexpected changes after standard user login')
            else:
                result['upgrade'] = exercise(work, manager, secret, capture)
            verify_configuration(manager, secret)
            result['accounts'].append(dict(**who, uid=1000, password_login='LightDM → Xfce after UEFI reboot',
                                           sudo=who['role'] == 'admin', home_mode='0700',
                                           sudo_probe=('authenticated root directory creation' if who['role'] == 'admin'
                                                       else 'sudo policy denied, no root directory')))
            require(secret not in json.dumps(result), 'Unexpected secret in QA report')
        require(len(folders) == 2, 'The two profiles must be independent')
        require(result['template'] == personal.verified_template(work)[1]['system-template.img']
                and result['sources'] == sources(root), 'Personal template or sources changed')
    result.update(result='passed', serial='null, ttyS0 getty masked', root='locked', demo='absent',
                  setup='offline, no network adapter', control='private virtio socketpair')
    update.atomic_json(report, result)
    print('NEKO_PERSONAL_PASSED')
