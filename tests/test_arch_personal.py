"""The personal profile must not inherit development credentials or the QA shell."""
from contextlib import contextmanager, redirect_stdout, redirect_stderr
import getpass
import hashlib
import io
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import warnings

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_personal as personal
import arch_personal_test as qa
import arch_personal_vm as wire
import arch_personal_window as gui
import arch_update as update
import arch_vm as vm

OWNER = wire.person('mira', 'ru_RU.UTF-8', 'admin')
OTHER = wire.person('alice', 'en_US.UTF-8', 'standard')
GEN = 'gen-' + '1' * 32
OLD = 'gen-' + '2' * 32
FACTS = {'KERNEL': '7.2.7-arch1-1', 'PACKAGES': 'c' * 64}
SAMPLE = 'synthetic input 258'


class Identity(unittest.TestCase):
    def test_strict_metadata(self):
        self.assertEqual(wire.identity(OTHER), 'alice en_US.UTF-8 standard')
        for change in (dict(login='bad:name'), dict(login='root'), dict(login='neko'), dict(login='-test'),
                       dict(login='bad\nfield'), dict(login='X'), dict(login='a' * 32), dict(login=None),
                       dict(locale='en_US'), dict(role='wheel'), dict(uid=0), dict(password=SAMPLE)):
            with self.subTest(field=next(iter(change))), self.assertRaises(RuntimeError) as error:
                wire.identity({**OWNER, **change})
            self.assertNotIn(SAMPLE, str(error.exception))

    def test_profiles_cannot_select_an_existing_vm(self):
        base = ROOT / 'out/arch/personal'
        self.assertEqual(personal.destination(ROOT, 'work_1'), base / 'work_1')
        for name in ('', '.', '..', 'a/b', '../managed', 'A', '-p', '/etc', 'a' * 49, 'pc\n'):
            with self.assertRaises(RuntimeError):
                personal.destination(ROOT, name)

    def test_credentials_have_no_cli_flag_or_stdin_fallback(self):
        args = ['create', '--user', 'alice', '--locale', 'en_US.UTF-8', '--role', 'standard']
        self.assertEqual(personal.parse(args).profile, personal.DEFAULT)
        for option in ('--password', '--secret-file', '--password-stdin', '--login', '--admin'):
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                personal.parse(args + [option])
        with patch.object(getpass, 'getpass', side_effect=lambda *a: warnings.warn('No TTY', getpass.GetPassWarning)):
            with self.assertRaises(getpass.GetPassWarning):
                personal.read_password()
        with patch.object(getpass, 'getpass', side_effect=[SAMPLE, SAMPLE + 'x']):
            with self.assertRaises(RuntimeError) as error:
                personal.read_password()
            self.assertNotIn(SAMPLE, str(error.exception))
        with patch.object(getpass, 'getpass', side_effect=[SAMPLE, SAMPLE]):
            self.assertEqual(personal.read_password(), SAMPLE.encode())

    def test_password_limits_are_utf8_bytes_and_reject_control_characters(self):
        self.assertEqual(len(wire.secret_bytes('пароль')), 12)
        self.assertEqual(len(wire.secret_bytes('я' * 64)), 128)
        for bad in ('x' * 11, 'я' * 65, ' ' + SAMPLE, SAMPLE + ' ', SAMPLE + '\r', SAMPLE + '\0',
                    SAMPLE + ':', SAMPLE + '\nnext', SAMPLE + '\x1b', SAMPLE + '\u202e'):
            with self.assertRaises(RuntimeError) as error:
                wire.secret_bytes(bad)
            self.assertNotIn(SAMPLE, str(error.exception))

    def test_channel_is_anonymous_and_has_no_shell(self):
        with patch.object(vm, 'desktop_audio', return_value=[]), patch.object(vm, 'acceleration', return_value=[]):
            cmd = wire.qemu(Path('new,1'), Path('h,1'), Path('.'), 7, staging=True)
        self.assertEqual(cmd[cmd.index('-serial') + 1], 'null')
        self.assertEqual(cmd[cmd.index('-nic') + 1], 'none')
        self.assertIn('socket,id=owner,fd=7', cmd)
        self.assertIn('file=h,,1,format=qcow2,if=virtio', cmd)
        self.assertFalse(any('stdio' in part or 'tcp:' in part or 'hostfwd' in part for part in cmd))
        self.assertNotIn(SAMPLE, ' '.join(cmd))


class Protocol(unittest.TestCase):
    def setUp(self):
        self.a, self.b = socket.socketpair()
        self.addCleanup(self.a.close)
        self.addCleanup(self.b.close)
        self.b.settimeout(.5)
        self.session = wire.Session(Mock(poll=Mock(return_value=None)), self.a, Mock(), 3)
        self.greeter = f'GREETER {GEN} {FACTS["KERNEL"]} {FACTS["PACKAGES"]} mira ru_RU.UTF-8 admin\n'

    def test_private_password_frame_and_wipe(self):
        self.b.sendall(('NEKO_SEAT_1\nSECRET\nACCOUNTS_OK\n' + self.greeter).encode())
        password = wire.secret_bytes(SAMPLE)
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(self.session.request('CREATE', GEN, OWNER, password=password), FACTS)
        self.assertNotIn(SAMPLE, out.getvalue())
        self.assertFalse(any(password))
        self.assertEqual(self.b.recv(500), (f'CREATE {GEN} mira ru_RU.UTF-8 admin\n').encode()
                         + bytes([len(SAMPLE)]) + SAMPLE.encode())

    def test_guest_must_request_secret_before_receiving_it(self):
        self.b.sendall(b'NEKO_SEAT_1\nACCOUNTS_OK\n')
        with self.assertRaises(RuntimeError):
            self.session.request('CREATE', GEN, OWNER, password=wire.secret_bytes(SAMPLE))
        self.assertEqual(self.b.recv(500), wire.message('CREATE', GEN, OWNER, None))

    def test_boot_verifies_actual_account_generation_and_inventory(self):
        prefix = 'NEKO_SEAT_1\nACCOUNTS_OK\n'
        for old, new in (('mira', 'neko'), (GEN, OLD), ('admin', 'standard'), ('ru_RU', 'en_US'),
                         ('GREETER', 'XFCE'), (FACTS['PACKAGES'], 'z' * 64)):
            self.b.sendall((prefix + self.greeter.replace(old, new)).encode())
            with self.assertRaises(update.BootFailure):
                self.session.request('BOOT', GEN, OWNER)
        self.b.sendall((prefix + self.greeter).encode())
        self.assertEqual(self.session.request('BOOT', GEN, OWNER), FACTS)

    def test_guest_failure_must_not_reveal_arbitrary_messages(self):
        for text, value in (('ERROR GREETER', 'GREETER'), ('ERROR ' + SAMPLE, 'UNKNOWN')):
            self.b.sendall((text + '\n').encode())
            with self.assertRaisesRegex(update.BootFailure, value) as error:
                self.session.event()
            self.assertNotIn(SAMPLE, str(error.exception))
        self.b.sendall(b'x' * 401 + b'\n')
        with self.assertRaises(RuntimeError):
            self.session.event()

    def test_no_arbitrary_actions_or_release_data(self):
        for job, gen, release in (('SHELL', GEN, None), ('BOOT', GEN, {}), ('CREATE', GEN + '\n', None),
                                  ('LOGIN', GEN.upper(), None), ('STAGE', GEN, {})):
            with self.assertRaises((RuntimeError, ValueError)):
                wire.message(job, gen, OWNER, release)


class Selection(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.profile = personal.destination(self.root, 'test')
        self.manager = personal.Personal(self.root, self.profile, 10)
        vm.write_new_json(self.profile / personal.ACCOUNT, OWNER)

    def test_refuse_demo_image_even_with_a_correct_inventory(self):
        images = self.root / personal.TEMPLATE
        images.mkdir(parents=True)
        for name in vm.IMAGE_NAMES:
            (images / name).write_bytes(b'demo')
        (images / 'boot-mode.txt').write_text('grub\n')
        base = hashlib.sha256(b'demo').hexdigest()
        for stamp in ('', 'profile=development\n', 'profile=development\nprofile=personal\n', 'profile=personal\n'):
            (images / 'snapshot.txt').write_text(stamp)
            (images / 'SHA256SUMS').write_text(''.join(f'{vm.sha256_file(images / f)}  {f}\n'
                                                       for f in vm.IMAGE_NAMES))
            with patch.object(personal.inventories.base, 'BASE', base):
                if stamp == 'profile=personal\n':
                    self.assertEqual(personal.verified_template(self.root)[0], images)
                else:
                    with self.assertRaises(RuntimeError):
                        personal.verified_template(self.root)
        (images / 'system-template.img').write_bytes(b'changed')
        with self.assertRaisesRegex(RuntimeError, 'checksum'):
            personal.verified_template(self.root)

    def test_creation_reserves_the_selected_home_before_copy_or_password(self):
        storage = personal.storage
        unit = storage.GIB
        supply = Mock(side_effect=AssertionError)
        for option, required in ((None, 48), (32, 48), (64, 80), (128, 144), (256, 272)):
            for site in ('Linux', 'Windows F:'):
                free = required * unit - 1
                linux = free if site == 'Linux' else 500 * unit
                windows = 500 * unit if site == 'Linux' else free
                with self.subTest(option=option, site=site), \
                        patch.object(storage.shutil, 'disk_usage', return_value=Mock(free=linux)), \
                        patch.object(storage, 'windows_volume', return_value=dict(volume='F:', free_bytes=windows)), \
                        patch.object(update, 'clone') as copy, patch.object(personal, 'verified_template') as base:
                    with self.assertRaisesRegex(storage.InsufficientSpace, f'{required} GiB.*{site}') as error:
                        personal.create(self.root, 'games', OTHER, 10, games=True, home_gib=option, supply=supply)
                    self.assertIn(f'{required} ГиБ', gui.problem(error.exception))
                    self.assertIn(site.split()[0], gui.problem(error.exception))
                    copy.assert_not_called()
                    base.assert_not_called()
                    self.assertFalse(personal.destination(self.root, 'games').exists())
        supply.assert_not_called()
        self.assertEqual(personal.home_capacity(False), 8 * unit)
        self.assertEqual(personal.home_capacity(True), 32 * unit)
        for games, value in ((False, 32), (True, 16), (True, True), (True, 128.0), (True, '64')):
            with self.assertRaises(RuntimeError):
                personal.home_capacity(games, value)

    def test_game_disk_size_is_create_only_and_shared_with_the_form(self):
        args = ['create', '--user', 'frost', '--locale', 'ru_RU.UTF-8', '--role', 'standard']
        choices = gui.home_choices()
        self.assertEqual(list(choices), ['32', '64', '128', '256'])
        for value in (32, 64, 128, 256):
            with patch.object(personal, 'create') as create:
                personal.command(self.root, personal.parse([*args, '--games', '--home-gib', str(value)]))
                self.assertEqual(create.call_args.kwargs['home_gib'], value)
                self.assertIn(str(value + 16) + ' ГиБ', choices[str(value)])
        self.assertTrue(personal.parse(['test-window', '--games']).games)
        for invalid in (args, ['run', '--games'], ['window', '--games'], ['build', '--games'],
                        ['status'], ['test-window', '--games'], ['verify', '--games']):
            with self.subTest(invalid=invalid), self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                personal.parse([*invalid, '--home-gib', '64'])
        for value in ('0', '8', '65', '32.0', '512', 'forever'):
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                personal.parse([*args, '--games', '--home-gib', value])

    def test_failed_provisioning_never_exposes_disks_or_keeps_password(self):
        secret = wire.secret_bytes(SAMPLE)
        base = Mock(return_value=(self.root, {'packages.lock': FACTS['PACKAGES']}))
        guest = Mock()
        guest.request.side_effect = update.BootFailure('No guest')
        with patch.object(personal.Personal, 'require_space'), patch.object(personal, 'verified_template', base), \
                patch.object(update, 'clone'), patch.object(subprocess, 'run'), \
                patch.object(wire, 'machine') as machine, redirect_stdout(io.StringIO()) as out:
            machine.return_value.__enter__.return_value = guest
            with self.assertRaises(update.BootFailure):
                personal.create(self.root, 'broken', OTHER, 10, supply=lambda: secret)
        self.assertFalse(any(secret))
        self.assertNotIn(SAMPLE, out.getvalue())
        self.assertTrue(machine.call_args.kwargs['offline'])
        self.assertEqual([p.name for p in self.profile.parent.iterdir()], ['test'])

    def test_existing_directory_or_symlink_never_prompts_or_changes_account(self):
        other = self.profile.parent / 'alias'
        other.symlink_to(self.profile)
        prompt = Mock()
        for profile in ('test', 'alias'):
            with self.assertRaises(RuntimeError):
                personal.create(self.root, profile, OTHER, 30, supply=prompt)
        with self.assertRaises(RuntimeError):
            personal.manager_for(self.root, 'alias', 30)
        prompt.assert_not_called()
        self.assertEqual(self.manager.account, OWNER)
        (self.profile / personal.ACCOUNT).write_text(json.dumps({**OWNER, 'pw': SAMPLE}))
        with self.assertRaises(RuntimeError):
            _ = self.manager.account

    @contextmanager
    def trial(self, *answers):
        boots = []
        states = dict(active=GEN, previous=OLD, trial={'phase': 'armed'}, generations={GEN: {'facts': FACTS}})

        @contextmanager
        def machine(path, disk, *a, **kw):
            instance = Mock()
            response = answers[len(boots)]
            boots.append(disk.stem)
            if isinstance(response, BaseException):
                instance.request.side_effect = response
            else:
                instance.request.return_value = response
            yield instance

        with patch.object(self.manager, 'boot_selection', return_value=states), \
                patch.object(self.manager, 'begin_boot', return_value='nonce'), \
                patch.object(self.manager, 'recover_boot', return_value=dict(
                    active=OLD, trial=None, generations={OLD: {'facts': FACTS}})) as recovery, \
                patch.object(self.manager, 'finish_boot') as finish, patch.object(wire, 'machine', machine), \
                redirect_stdout(io.StringIO()):
            yield boots, recovery, finish

    def test_greeter_can_confirm_a_valid_trial_without_typing(self):
        with self.trial(FACTS) as (boots, recovery, finish):
            with self.manager.selected() as guest:
                self.assertEqual(boots, [GEN])
                guest.request.assert_called_once_with('BOOT', GEN, OWNER)
                guest.qmp.key.assert_not_called()
                finish.assert_called_once_with(GEN, 'nonce')
            recovery.assert_not_called()

    def test_missing_screen_or_wrong_trial_facts_cause_one_return_only(self):
        for first in (update.BootFailure('greeter'), {**FACTS, 'PACKAGES': '0' * 64},
                      {**FACTS, 'KERNEL': '7.3.1-arch1-1'}):
            with self.trial(first, FACTS) as (boots, recovery, finish):
                with self.manager.selected() as guest:
                    guest.request.assert_called_once_with('BOOT', OLD, OWNER)
                self.assertEqual(boots, [GEN, OLD])
                recovery.assert_called_once_with('desktop_not_ready')
                finish.assert_not_called()
        failure = update.BootFailure('greeter')
        with self.trial(failure, failure) as (boots, recovery, _):
            with self.assertRaises(update.BootFailure), self.manager.selected():
                self.fail('Should not have booted')
            self.assertEqual(boots, [GEN, OLD])
            recovery.assert_called_once()

    def test_login_or_later_user_error_does_not_change_boot_selection(self):
        with self.trial(FACTS) as (boots, recovery, finish):
            with self.assertRaisesRegex(update.BootFailure, 'login'), self.manager.selected(login=True):
                raise update.BootFailure('login failure')
            finish.assert_called_once_with(GEN, 'nonce')
            recovery.assert_not_called()
            self.assertEqual(boots, [GEN])

    def test_production_prepare_always_requires_review(self):
        with patch.object(self.manager, 'prepare') as prepare:
            for bad in (None, '', '0' * 63, 'f' * 65, 'unreviewed', 'D' * 64):
                with self.assertRaises(RuntimeError):
                    self.manager.prepare_personal(bad)
            prepare.assert_not_called()
            digest = '2' * 64
            self.manager.prepare_personal(digest)
            prepare.assert_called_once_with(use_cache=False, reviewed_approval=digest)


class PersonalWindow(unittest.TestCase):
    def test_selects_appropriate_page_and_refuses_incomplete_profiles(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            self.assertEqual(gui.inspect(root, 'test'), ('build', None))
            images = root / personal.TEMPLATE
            images.mkdir(parents=True)
            with self.assertRaises(RuntimeError):
                gui.inspect(root, 'test')
            for f in ('SHA256SUMS', 'system-template.img', 'snapshot.txt'):
                (images / f).touch()
            packages = images / 'packages.lock'
            packages.write_bytes(b'old')
            self.assertEqual(gui.inspect(root, 'test'), ('build', None))
            with patch.object(personal.inventories.base, 'BASE', vm.sha256_file(packages)):
                self.assertEqual(gui.inspect(root, 'test'), ('create', None))
            folder = personal.destination(root, 'test')
            folder.mkdir(parents=True)
            with self.assertRaises(RuntimeError):
                gui.inspect(root, 'test')
            vm.write_new_json(folder / personal.ACCOUNT, OTHER)
            vm.write_new_json(folder / 'state.json', {})
            self.assertEqual(gui.inspect(root, 'test'), ('run', OTHER))
            personal.destination(root, 'alias').symlink_to(folder)
            with self.assertRaises(RuntimeError):
                gui.inspect(root, 'alias')

    def test_no_secret_echo_in_validation_or_error_notices(self):
        for login, value, again in (('neko', SAMPLE, SAMPLE), ('mia', SAMPLE, SAMPLE + 'a'),
                                    ('mia', SAMPLE + ':', SAMPLE + ':')):
            with self.assertRaises(ValueError) as error:
                gui.validate(login, 'en_US.UTF-8', 'admin', value, again)
            self.assertNotIn(SAMPLE, str(error.exception))
        self.assertNotIn(SAMPLE, gui.problem(RuntimeError(SAMPLE)))
        record, secret = gui.validate('mira', 'ru_RU.UTF-8', 'admin', SAMPLE, SAMPLE)
        self.assertEqual(record, OWNER)
        self.assertEqual(secret, SAMPLE.encode())
        self.assertNotIn(SAMPLE, repr(record))

    def test_launcher_opens_a_profile_window_and_never_uses_development_session(self):
        with patch.object(gui, 'run') as entry:
            personal.command(ROOT, personal.parse(['window', '--profile', 'test']))
        entry.assert_called_once_with(ROOT, 'test', 360, games=False)
        launch = (ROOT / 'Open-NekoOS-Personal.cmd').read_text(encoding='ascii')
        self.assertIn('-- bash os arch personal window\n', launch)
        self.assertNotIn('--password', launch)
        self.assertNotIn('--profile', launch)

    def test_games_launcher_selects_separate_profile_and_build(self):
        args = personal.parse(['window', '--games'])
        self.assertEqual(args.profile, 'games')
        self.assertNotEqual(args.profile, personal.DEFAULT)
        with patch.object(gui, 'run') as entry:
            personal.command(ROOT, args)
            entry.assert_called_once_with(ROOT, 'games', 360, games=True)
        launch = (ROOT / 'Open-NekoOS-Games.cmd').read_text(encoding='ascii')
        self.assertIn('-- bash os arch personal window --games\n', launch)
        self.assertNotIn('--password', launch)
        self.assertTrue(personal.supports_new_profile(personal.GAMES_PACKAGES, games=True))
        self.assertFalse(personal.supports_new_profile(personal.GAMES_PACKAGES))
        self.assertFalse(personal.supports_new_profile(personal.inventories.base.BASE, games=True))

    def test_games_qa_audio_is_output_only(self):
        with patch.object(vm, 'desktop_audio', side_effect=lambda quiet: [] if quiet else vm.audio_device('pa')), \
                patch.object(vm, 'acceleration', return_value=[]):
            args = Path('guest'), Path('scratch'), Path('.'), 7
            quiet = wire.qemu(*args, games=True)
            visible = wire.qemu(*args, games=True, visible=True)
            normal = wire.qemu(*args)
        self.assertEqual(quiet[quiet.index('-m') + 1], '4096M')
        self.assertEqual(quiet[quiet.index('-smp') + 1], '4')
        self.assertEqual(quiet[quiet.index('-nic') + 1], 'none')
        self.assertEqual(quiet[quiet.index('-serial') + 1], 'null')
        self.assertNotIn('-audiodev', normal)
        for cmd, backend in ((quiet, 'none,'), (visible, 'pa,')):
            self.assertEqual(cmd.count('-audiodev'), 1)
            self.assertTrue(cmd[cmd.index('-audiodev') + 1].startswith(backend))
            self.assertEqual(sum(name.startswith('hda-output,') for name in cmd), 1)
            self.assertNotIn('duplex', ' '.join(cmd))


class GuestAgent(unittest.TestCase):
    def test_only_the_triggered_credential_checkpoint_waits_for_the_seat(self):
        import configparser

        def unit(name):
            settings = configparser.ConfigParser(interpolation=None)
            settings.read_string((ROOT / 'personal/airootfs/etc/systemd/system' / name).read_text())
            return settings

        watch = unit('neko-account.path')
        self.assertEqual(watch['Path']['PathChanged'], '/etc/shadow')
        for key in ('After', 'Requires'):
            self.assertNotIn('neko-seat.service', watch['Unit'].get(key, '').split())
            self.assertIn('neko-account.path', unit('neko-seat.service')['Unit'][key].split())
        save = unit('neko-account.service')['Unit']
        self.assertIn('neko-seat.service', save['After'].split())
        self.assertEqual(save['ConditionPathExists'], '/run/nekoos-account-ready')
        self.assertIn('ACCOUNT_WATCH', wire.FAILURES)
        self.assertIn('BOOT_ORDER', wire.FAILURES)

    def test_a_black_screen_or_clock_does_not_confirm_a_painted_login(self):
        prefix = b'P6\n640 480\n255\n'
        black = bytes(640 * 480 * 3)
        white = b'\xff' * len(black)
        self.assertFalse(qa.painted_frame(prefix + black))
        self.assertFalse(qa.painted_frame(prefix + white[:12000] + black[12000:]))
        self.assertFalse(qa.painted_frame(prefix + white))
        self.assertFalse(qa.painted_frame(prefix + black[:12000]))
        self.assertTrue(qa.painted_frame(prefix + black[:460800] + white[460800:]))

    @unittest.skipUnless(shutil.which('rustc'), 'Rust compiler not installed')
    def test_guest_protocol_parsing_and_secret_handling(self):
        with tempfile.TemporaryDirectory() as work:
            exe = Path(work) / 'seat-tests'
            subprocess.run(['rustc', '--edition', '2021', '-Dwarnings', '--test', ROOT / 'personal/seat.rs',
                            '-o', exe], check=True, timeout=60)
            subprocess.run([exe], capture_output=True, check=True, timeout=10)
