"""Exercise the GTK launcher and a visible GTK QEMU on a private X server."""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import time
from unittest.mock import patch

import arch_personal as personal
import arch_personal_test as qa
import arch_personal_window as gui
import arch_update as update
import arch_vm as vm

PREFIX = 'arch-personal-window'
require = personal.require


class Driver:
    def __init__(self, work, previews, timeout):
        self.work, self.previews = work, previews
        self.window = gui.Window(work, personal.DEFAULT, timeout)
        self.secret = secrets.token_hex(10)
        self.expected = personal.wire.person('demoowner', 'en_US.UTF-8', 'admin')
        self.pictures = {}
        self.actual = personal.command
        self.failure = None
        self.deadline = 0
        self.ready = False

    def snapshot(self, tag):
        w = self.window.window
        width, height = w.get_size()
        shot = gui.Gdk.pixbuf_get_from_window(w.get_window(), 0, 0, width, height)
        require(shot is not None and height < 760, 'Personal launcher window is not usable')
        name = f'{PREFIX}-{tag}.png'
        with vm.open_guarded_log(self.previews / name) as out:
            ok, data = shot.save_to_bufferv('png', [], [])
            require(ok, 'Cannot capture the personal launcher')
            out.write(data)
        self.pictures[name] = vm.sha256_file(self.previews / name)

    def shown(self, session, callback):
        callback(session)
        cmd = session.process.args
        require(cmd[cmd.index('-display') + 1] == 'gtk' and cmd[cmd.index('-nic') + 1] == 'none'
                and any(arg.startswith('if=pflash,') for arg in cmd)
                and cmd[cmd.index('-serial') + 1] == 'null', 'Wrong VM or display')
        require(all(self.secret not in v for v in cmd), 'Unexpected credential in VM arguments')
        time.sleep(2)
        result = subprocess.run(['xdotool', 'search', '--onlyvisible', '--name', 'QEMU'],
                                check=True, capture_output=True, timeout=8)
        require(result.stdout.strip(), 'Missing visible QEMU frontend')
        name = f'{PREFIX}-greeter.png'
        qa.verify_greeter_frame(session.qmp, self.work)
        session.qmp.screenshot(self.previews / name)
        self.pictures[name] = vm.sha256_file(self.previews / name)
        self.ready = True
        session.poweroff()

    def observe(self, root, args, *, supply, observe):
        require(root == self.work and args.action in ('create', 'run') and
                self.secret not in repr(args), 'Unexpected launcher request')
        callback = (lambda guest: self.shown(guest, observe)) if args.action == 'run' else None
        try:
            self.actual(root, args, supply=supply, observe=callback)
        except Exception as error:
            self.failure = error
            raise

    def drive(self, timeout):
        w = self.window
        require(w.action == 'create', 'No new profile offered')
        self.snapshot('create')
        require(w.role.get_active_id() == 'standard' and w.language.get_active_id() == 'ru_RU.UTF-8' and
                all(not field.get_visibility() for field in w.secret), 'Unexpected setup defaults')
        w.login.set_text('neko')
        w.start.clicked()
        require(not w.busy and w.notice.get_text() and not personal.destination(self.work, w.name).exists(),
                'The demonstration login must be unavailable')
        w.login.set_text(self.expected['login'])
        w.role.set_active_id(self.expected['role'])
        w.language.set_active_id(self.expected['locale'])
        first, again = w.secret
        first.set_text(self.secret)
        again.set_text('different')
        w.start.clicked()
        require(not w.busy and 'различаются' in w.notice.get_text(), 'Password mismatch accepted')
        again.set_text(self.secret)
        again.emit('activate')
        require(w.busy and not w.start.get_sensitive() and not first.get_text() and not again.get_text(),
                'GUI did not clear the credentials')
        self.deadline = time.monotonic() + timeout + 300
        while w.busy:
            yield
        yield
        require(w.action == 'run' and 'готов' in w.notice.get_text(), 'Profile was not created')
        manager = personal.manager_for(self.work, w.name, timeout)
        require(manager.account == self.expected, 'Incorrect account after GTK setup')
        qa.verify_configuration(manager, self.secret)
        before = qa.document(manager)
        w.offline.set_active(True)
        w.uefi.set_active(True)
        yield
        self.snapshot('run')
        w.start.clicked()
        require(w.busy, 'The launch button did not start a VM')
        self.deadline = time.monotonic() + timeout + 120
        while w.busy:
            yield
        require(self.ready and w.action == 'run' and 'завершён' in w.notice.get_text(),
                'GUI did not return after clean shutdown')
        require(before == qa.document(manager), 'The login screen changed user files')
        qa.verify_configuration(manager, self.secret)
        w.window.close()

    def exercise(self, timeout):
        procedure = self.drive(timeout)

        def tick():
            try:
                require(not self.deadline or time.monotonic() < self.deadline, 'Launcher test timed out')
                next(procedure)
                return True
            except StopIteration:
                return False
            except Exception as error:
                if self.failure is None:
                    self.failure = error
                gui.Gtk.main_quit()
                return False

        with patch.object(personal, 'command', self.observe):
            gui.GLib.timeout_add(250, tick)
            gui.Gtk.main()
        if self.failure is not None:
            raise self.failure
        require(self.ready, 'The test ended before the login screen was visible')
        require(self.secret not in json.dumps(self.pictures), 'Unexpected credentials in evidence')
        return self.pictures


def test_window(root, timeout):
    gui.initialize()
    report = vm.safe_directory(root / 'build/logs', create=True) / f'{PREFIX}-summary.json'
    previews = vm.safe_directory(root / 'out/previews', create=True)
    data = dict(schema=1, result='incomplete', display='GTK on private Xvfb', physical=False,
                public_account_rejected=True, password_mismatch_rejected=True, firmware='uefi',
                network='offline', shutdown='ACPI at visible LightDM')
    update.atomic_json(report, {'result': 'incomplete'})
    with vm.file_lock(root / 'build/arch/.test-personal.lock'), \
            vm.file_lock(root / 'build/arch/.build.lock', shared=True), qa.laboratory(root) as work:
        logo = Path('arch/airootfs/usr/share/backgrounds/nekoos/neko.svg')
        (work / logo.parent).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / logo, work / logo)
        data['sources'] = qa.sources(root)
        for f in ('tools/arch_personal_window.py', 'tools/arch_personal_window_test.py', str(logo)):
            data['sources'][f] = vm.sha256_file(root / f)
        data['template'] = personal.verified_template(work)[1]['system-template.img']
        user = Driver(work, previews, timeout)
        data['screenshots'] = user.exercise(timeout)
        data['account'] = user.expected
        require(all(vm.sha256_file(root / path) == digest for path, digest in data['sources'].items()),
                'Host or guest sources changed during test')
    data['result'] = 'passed'
    update.atomic_json(report, data)
    print('NEKO_PERSONAL_WINDOW_PASSED')


if __name__ == '__main__':
    if os.geteuid() == 0 or sys.platform != 'linux' or str(vm.ROOT).startswith('/mnt/'):
        raise RuntimeError('Test as regular Linux user in the Linux workspace')
    test_window(vm.ROOT, int(sys.argv[1]))
