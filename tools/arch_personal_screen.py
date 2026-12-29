"""Lock a disposable, non-admin Xfce session with unsaved edits. No guest shell."""
import hashlib
from pathlib import Path
import secrets
import tempfile
import time

import arch_personal as personal
import arch_personal_test as profile
import arch_personal_vm as wire
import arch_update as update
import arch_vm as vm

FIRST = 'first unsaved line'
SECOND = 'second line after unlock'
require = wire.require


def view(raw):
    """Recognize this template's centered, wide Xfce password dialog, not the LightDM form."""
    header = raw.split(b'\n', 3)
    if len(header) != 4 or header[0] != b'P6' or header[2] != b'255':
        return 'other'
    dimensions = header[1].split()
    if len(dimensions) != 2 or not all(n.isdigit() and len(n) < 6 for n in dimensions):
        return 'other'
    width, height = map(int, dimensions)
    pixels = header[3]
    if width < 800 or height < 540 or len(pixels) != 3 * width * height:
        return 'other'
    if sum(c >= 30 for c in pixels[::431]) < len(pixels) // (431 * 100):
        return 'blank'

    def row(y, start, end):
        offset = width * y
        return pixels[(offset + start) * 3:(offset + end) * 3]

    x, y = width // 2, height // 2
    # The login form and a full-screen editor must fail different checks.
    for offset in (-145, 145):
        if sum(c < 135 for c in row(y + offset, x - 240, x + 240)) < 1000:
            return 'other'
    for offset in (-52, 50):
        if sum(c > 200 for c in row(y + offset, x - 245, x + 245)) < 1000:
            return 'other'
    for offset in range(-38, 40):
        line = row(y + offset, x - 230, x + 230)
        blue = sum(r < 120 and 60 < g < 185 and b > 195
                   for r, g, b in zip(line[::3], line[1::3], line[2::3]))
        if blue > 330:
            return 'prompt'
    return 'other'


def wait_screen(qmp, work, *expected):
    end = time.monotonic() + 16
    with tempfile.TemporaryDirectory(prefix='screen-', dir=work) as directory:
        path = Path(directory) / 'frame.ppm'
        while time.monotonic() < end:
            qmp.execute('screendump', {'filename': str(path), 'format': 'ppm'})
            observed = view(vm.read_regular(path))
            if observed in expected:
                print('NEKO_PERSONAL_SCREEN', observed, flush=True)
                return observed
            time.sleep(.25)
    raise RuntimeError('Expected the Xfce lock screen state ' + ' or '.join(expected))


def exercise(manager, work, secret, picture):
    original = profile.document(manager)
    login = manager.account['login']
    with manager.selected(uefi=True, login=True) as session:
        qmp = session.qmp
        profile.sign_in_at_greeter(session, login, secret, lambda *_: None, 'locker')
        profile.launch(qmp, 'mousepad /home/' + login + '/' + profile.DOCUMENT)
        time.sleep(4)
        qmp.key('ctrl-end')
        qmp.key('ret')
        qmp.type_ascii(FIRST)
        qmp.key('ctrl-alt-l')
        # A late key release can already have woken the unlock prompt.
        initial = wait_screen(qmp, work, 'blank', 'prompt')
        if initial == 'blank':
            qmp.key('shift')
            wait_screen(qmp, work, 'prompt')
        qmp.screenshot(picture)
        qmp.key('x')
        qmp.key('esc')
        wait_screen(qmp, work, 'blank')
        qmp.key('shift')
        wait_screen(qmp, work, 'prompt')
        # Never capture another frame once entry of the disposable password starts.
        qmp.type_ascii(secret)
        qmp.key('ret')
        time.sleep(5)
        qmp.key('ctrl-end')
        qmp.key('ret')
        qmp.type_ascii(SECOND)
        qmp.key('ctrl-s')
        time.sleep(2)
        qmp.key('ctrl-q')
        time.sleep(2)
        profile.launch(qmp, 'xfce4-session-logout --halt')
        time.sleep(4)
        session.poweroff()
    text = profile.document(manager)
    require(text.startswith(original) and text[len(original):].strip() == (FIRST + '\n' + SECOND).encode(),
            'Unlock failed to restore the unsaved draft and focus')
    profile.verify_configuration(manager, secret)
    return hashlib.sha256(text).hexdigest(), initial


def test_lock(root, timeout):
    def sources():
        return {**profile.sources(root), 'tools/arch_personal_screen.py': vm.sha256_file(Path(__file__))}

    logs = vm.safe_directory(root / 'build/logs', create=True)
    previews = vm.safe_directory(root / 'out/previews', create=True)
    output = logs / 'arch-personal-screen-summary.json'
    picture = previews / 'arch-personal-screen.png'
    with vm.file_lock(root / 'build/arch/.test-personal.lock'), \
            vm.file_lock(root / 'build/arch/.build.lock', shared=True), profile.laboratory(root) as work:
        result = dict(result='incomplete', sources=sources(), template=personal.verified_template(work)[1][
                      'system-template.img'], role='standard', firmware='uefi', network='offline')
        update.atomic_json(output, result)
        account = wire.person('screenqa', 'ru_RU.UTF-8', 'standard')
        secret = secrets.token_hex(10)
        manager = profile.new_profile(work, account, secret, timeout, lambda *_: None)
        checksum, initial = exercise(manager, work, secret, picture)
        require(result['template'] == personal.verified_template(work)[1]['system-template.img'] and
                result['sources'] == sources(), 'Screen test inputs changed')
        result.update(result='passed', screenshot=vm.sha256_file(picture), document_sha256=checksum,
                      unsaved_edit=FIRST, saved_after_unlock=SECOND,
                      initial=initial, sequence=['ctrl-alt-l', 'prompt', 'cancel', 'blank', 'prompt', 'resume'])
        update.atomic_json(output, result)
    print('NEKO_PERSONAL_SCREEN_PASSED')
