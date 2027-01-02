#!/usr/bin/env python3
"""NekoOS personal VM. Login and update management stay independent of the development VM."""
import argparse
from contextlib import contextmanager
import getpass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid
import warnings

import arch_inventories as inventories
import arch_personal_vm as wire
import arch_storage as storage
import arch_update as update
import arch_vm as vm

ROOT = vm.ROOT
FOLDER = 'out/arch/personal'
TEMPLATE = 'out/arch/personal-base/images'
GAMES_TEMPLATE = 'out/arch/games-base/images'
GAMES_PACKAGES = '12e2f58bfaa1e40c7d7b827fac5f57330f33b424e785f2af1ff30c7d0bbfe28f'
ACCOUNT = 'account.json'
DEFAULT = 'my-pc'
GAME_HOME_GIB = (32, 64, 128, 256)
require = wire.require


def destination(root, name):
    require(isinstance(name, str) and re.fullmatch('[a-z0-9][a-z0-9_-]{0,47}', name),
            'Choose a profile name with 1-48 lowercase letters, digits, _ or -')
    return root / FOLDER / name


def supports_new_profile(digest, games=False):
    if games:
        return digest == GAMES_PACKAGES
    # Both reviewed templates include the screen locker.
    return digest in (inventories.base.BASE, inventories.base.BEFORE_VIDEO)


def verified_template(root, games=False):
    images, hashes, mode = vm.verify_image_directory(root / (GAMES_TEMPLATE if games else TEMPLATE))
    stamp = vm.read_regular(images / 'snapshot.txt').decode('ascii').splitlines()
    expected = ['profile=games' if games else 'profile=personal']
    require(mode == 'grub' and stamp[-1:] == expected
            and [line for line in stamp if line.startswith('profile=')] == expected
            and supports_new_profile(hashes['packages.lock'], games), 'Expected the signed-package personal template')
    return images, hashes


def read_password():
    # A missing controlling terminal must never silently enable echo on a pipe.
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        first = wire.secret_bytes(getpass.getpass('Новый пароль (12–128 байт): '))
        try:
            again = wire.secret_bytes(getpass.getpass('Повторите пароль: '))
            try:
                require(first == again, 'Passwords do not match')
            finally:
                again[:] = bytes(len(again))
        except BaseException:
            first[:] = bytes(len(first))
            raise
    return first


def home_capacity(games, home_gib=None):
    if home_gib is None:
        return (GAME_HOME_GIB[0] if games else 8) * storage.GIB
    require(games and type(home_gib) is int and home_gib in GAME_HOME_GIB,
            'Invalid disk size for this profile')
    return home_gib * storage.GIB


def create(root, name, account, timeout, *, supply=read_password, observe=None, games=False, home_gib=None):
    wire.identity(account)
    home_bytes = home_capacity(games, home_gib)
    final = destination(root, name)
    with vm.new_directory(final) as work:
        manager = Personal(root, work, timeout)
        manager.require_space(storage.estimate(work, home_bytes=home_bytes) if games else None)
        with vm.file_lock(root / 'build/arch/.build.lock', shared=True):
            images, hashes = verified_template(root, games)
            identifier = 'gen-' + uuid.uuid4().hex
            disk = manager.disk(identifier)
            print('Создаю отдельные диски системы и домашней папки.', flush=True)
            update.clone(images / 'system-template.img', disk, 'raw')
        with manager.home.open('xb') as f:
            os.fchmod(f.fileno(), 0o600)
            f.truncate(home_bytes)
        subprocess.run(['mkfs.ext4', '-q', '-F', '-m', '0', '-L', 'NEKO_HOME', str(manager.home)], check=True)
        vm.write_new_json(work / ACCOUNT, account)
        password = supply()
        try:
            with wire.machine(work, disk, manager.home, timeout, offline=True) as session:
                facts = session.request('CREATE', identifier, account, password=password)
                require(facts['PACKAGES'] == hashes['packages.lock'], 'Unexpected installed package inventory')
                if observe:
                    observe(session)
                session.poweroff()
        finally:
            password[:] = bytes(len(password))
        state = {'format': 2, 'active': identifier, 'previous': None, 'pending': None,
                 'trial': None, 'last_recovery': None,
                 'generations': {identifier: {'snapshot': inventories.base.SNAPSHOT, 'seal': None, 'facts': facts}}}
        manager.save(state)
        manager.load()
    print('Профиль создан. Вход доступен на экране LightDM.', flush=True)


class Personal(update.Manager):
    readiness_target = 'login screen'

    def games_profile(self):
        state = self.load(check_disks=False)
        return state['generations'][state['active']]['facts']['PACKAGES'] == GAMES_PACKAGES

    @property
    def account(self):
        path = self.directory / ACCOUNT
        vm.safe_regular(path, writable=True)
        record = vm.read_json(path)
        wire.identity(record)
        return record

    def stage_guest(self, identifier, private_home, release, checkpoint, *, downloads, cache_id, change, fault, progress):
        require(not any((downloads, cache_id, change, fault, progress)), 'Expected a full signed system upgrade')
        # A full update keeps the existing set, including older profiles
        # without the locker or video player.
        state = self.load(check_disks=False)
        _, apps, family = inventories.plans.match_inventory(state['generations'][state['active']])
        supported = (inventories.plans.INVENTORIES, inventories.plans.BEFORE_VIDEO, inventories.plans.BEFORE_LOCK)
        require(not apps and any(family is item for item in supported),
                'Unsupported personal profile inventory')
        expected = family[release['snapshot']][()]
        account = self.account
        disk = self.disk(identifier)
        checkpoint('startup')
        with wire.machine(self.directory, disk, private_home, self.timeout, staging=True, offline=False) as session:
            after = session.request('STAGE', identifier, account, release=release)
            session.poweroff(timeout=150)
        require(after == expected, 'Unexpected package inventory after the full upgrade')
        facts = None
        for firmware in ('bios', 'uefi'):
            checkpoint(firmware)
            with wire.machine(self.directory, disk, private_home, self.timeout, staging=True,
                              uefi=firmware == 'uefi', offline=True) as session:
                observed = session.request('BOOT', identifier, account)
                require(observed['PACKAGES'] == after and (facts is None or facts == observed),
                        'Login screen, kernel or installed packages differ between boots')
                session.poweroff()
                facts = observed
            print('NEKO_PERSONAL_READY', firmware, flush=True)
        return facts

    def prepare_personal(self, approval):
        require(isinstance(approval, str) and update.SHA.fullmatch(approval), 'Review the complete plan first')
        self.prepare(use_cache=False, reviewed_approval=approval)

    @contextmanager
    def selected(self, *, visible=False, uefi=False, offline=True, login=False):
        """One automatic return, with the current HOME. No interactive sign-in is required for confirmation."""
        state = self.boot_selection()
        if state['trial'] and state['trial']['phase'] == 'booting':
            state = self.recover_boot('interrupted_boot')
        account = self.account
        for attempt in range(2):
            identifier = state['active']
            nonce = self.begin_boot(state) if state['trial'] else None
            confirmed = False
            try:
                games = state['generations'][identifier]['facts']['PACKAGES'] == GAMES_PACKAGES
                with wire.machine(self.directory, self.disk(identifier), self.home, self.timeout,
                                  visible=visible, uefi=uefi, offline=offline, games=games) as guest:
                    facts = guest.request('LOGIN' if login else 'BOOT', identifier, account)
                    if games:
                        require(facts == state['generations'][identifier]['facts'], 'Gaming profile inventory changed')
                    if nonce is not None:
                        if state['generations'][identifier]['facts'] != facts:
                            raise update.BootFailure('Trial kernel or package inventory changed')
                        self.finish_boot(identifier, nonce)
                    confirmed = True
                    print('NEKO_PERSONAL_GREETER_READY', identifier, flush=True)
                    yield guest
                return
            except update.BootFailure as error:
                if confirmed or nonce is None or attempt:
                    raise
                if 'CREDENTIAL_DRIFT' in str(error):
                    print('В выбранной копии устарел пароль. Вход в неё заблокирован.', flush=True)
                state = self.recover_boot('desktop_not_ready')
            except BaseException:
                if not confirmed and nonce is not None:
                    trial = self.load(check_disks=False)['trial']
                    if trial and trial['id'] == identifier and trial['nonce'] == nonce and trial['phase'] == 'booting':
                        self.finish_boot(identifier, nonce, cancelled=True)
                raise


def manager_for(root, name, timeout):
    path = vm.safe_directory(destination(root, name))
    vm.safe_regular(path / ACCOUNT, writable=True)
    return Personal(root, path, timeout)


def command(root, args, *, supply=read_password, observe=None):
    games = getattr(args, 'games', False)
    if args.action == 'build':
        flags = ['--games'] if games else ['--personal']
        if games:
            local = root / 'build/host-tools/live-gpu-ubuntu-26.04/sysroot'
            toolchain = args.toolchain32 or (local if local.is_dir() else None)
            if toolchain:
                flags += ['--toolchain32', str(toolchain)]
        subprocess.run(['bash', 'scripts/arch-build.sh', *flags], cwd=root, check=True)
        return
    if args.action == 'test':
        from arch_personal_test import test_profiles
        test_profiles(root, args.timeout)
        return
    if args.action == 'test-games':
        import arch_steam_test
        arch_steam_test.run(root, args)
        return
    if args.action == 'test-lock':
        from arch_personal_screen import test_lock
        test_lock(root, args.timeout)
        return
    if args.action == 'test-window':
        subprocess.run(['xvfb-run', '-a', '-s', '-screen 0 1450x960x24 -nolisten tcp',
                        '/usr/bin/python3', '-B', str(root / 'tools/arch_personal_window_test.py'),
                        str(args.timeout), *(['--games'] if games else [])], cwd=root, check=True,
                       env={**os.environ, 'GDK_BACKEND': 'x11', 'NO_AT_BRIDGE': '1'})
        return
    if args.action == 'window':
        from arch_personal_window import run
        run(root, args.profile, args.timeout, games=games)
        return
    name = args.profile
    destination(root, name)
    with vm.file_lock(root / f'build/arch/.personal-{name}.lock'):
        if args.action == 'create':
            account = wire.person(args.user, args.locale, args.role)
            create(root, name, account, args.timeout, supply=supply, observe=observe, games=games,
                   home_gib=args.home_gib)
            return
        manager = manager_for(root, name, args.timeout)
        if games:
            require(manager.games_profile(), 'Existing profile is not the games edition')
        if args.action in ('plan', 'prepare') and manager.games_profile():
            raise RuntimeError('Для игрового профиля пока нет проверенного системного обновления.')
        if args.action == 'status':
            print(json.dumps({'account': manager.account, 'system': manager.status()}, indent=2))
        elif args.action == 'plan':
            plan = manager.plan(use_cache=False)
            print(json.dumps(plan, indent=2, ensure_ascii=False))
        elif args.action == 'prepare':
            manager.prepare_personal(args.approval)
        elif args.action == 'activate':
            manager.activate(replace_previous=args.replace_previous)
        elif args.action == 'rollback':
            manager.rollback()
        elif args.action == 'discard':
            manager.discard()
        else:
            visible = args.action == 'run'
            with manager.selected(visible=visible, uefi=args.uefi, offline=not visible or args.offline) as guest:
                if observe:
                    observe(guest)
                if visible:
                    require(guest.process.wait() == 0, 'QEMU did not exit normally')
                else:
                    guest.poweroff()


def parse(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest='action', required=True)
    for name in ('build', 'window', 'create', 'run', 'status', 'verify', 'plan', 'prepare',
                 'activate', 'rollback', 'discard', 'test', 'test-window', 'test-lock', 'test-games'):
        sub = actions.add_parser(name, allow_abbrev=False)
        if name in ('build', 'window', 'create', 'run', 'verify', 'test-window'):
            sub.add_argument('--games', action='store_true', help='Отдельный личный профиль со Steam для Linux')
        if name == 'build':
            sub.add_argument('--toolchain32', type=Path)
            continue
        if name == 'test-games':
            mode = sub.add_mutually_exclusive_group()
            mode.add_argument('--download', action='store_true', help='Скачать клиент Valve в одноразовой VM')
            mode.add_argument('--window-gpu', action='store_true', help='Проверить окно игры без сети и аккаунта')
            mode.add_argument('--storage', action='store_true', help='Проверить библиотеку на виртуальном USB-диске')
            mode.add_argument('--verify', type=Path, help='Сверить сохранённый результат без запуска VM')
            sub.add_argument('--commit')
        elif name not in ('test', 'test-window', 'test-lock'):
            sub.add_argument('--profile')
        if name == 'create':
            sub.add_argument('--home-gib', type=int, choices=GAME_HOME_GIB,
                             help='Домашний диск нового игрового профиля в ГиБ. По умолчанию 32.')
            sub.add_argument('--user', required=True)
            sub.add_argument('--locale', choices=wire.LOCALES, required=True)
            sub.add_argument('--role', choices=wire.ROLES, required=True)
        if name in ('run', 'verify'):
            sub.add_argument('--uefi', action='store_true')
        if name == 'run':
            sub.add_argument('--offline', action='store_true')
        if name == 'prepare':
            sub.add_argument('--approval', required=True, help='reviewed approval.sha256 from plan')
        if name == 'activate':
            sub.add_argument('--replace-previous', action='store_true')
        sub.add_argument('--timeout', type=int, default=360 if name in ('run', 'verify', 'window') else 1500)
    args = parser.parse_args(argv)
    if hasattr(args, 'profile') and args.profile is None:
        args.profile = 'games' if getattr(args, 'games', False) else DEFAULT
    if getattr(args, 'home_gib', None) is not None and not args.games:
        parser.error('--home-gib requires create --games')
    if getattr(args, 'toolchain32', None) and not args.games:
        parser.error('--toolchain32 requires --games')
    if getattr(args, 'commit', None) and not args.verify:
        parser.error('--commit requires --verify')
    if getattr(args, 'timeout', 1) < 1:
        parser.error('Use a positive timeout')
    return args


def main():
    args = parse()
    if sys.platform != 'linux' or os.geteuid() == 0 or str(ROOT).startswith('/mnt/'):
        raise RuntimeError('Use the regular Linux user and a native workspace')
    command(ROOT, args)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except (getpass.GetPassWarning, EOFError):
        sys.exit('NEKO_PERSONAL_FAILED: use a local interactive terminal for password entry')
    except (RuntimeError, ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'NEKO_PERSONAL_FAILED: {error}')
