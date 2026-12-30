"""Opt-in Steam card and local preflight. No client, network or real HOME needed."""
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for tree in ('arch', 'games'):
    sys.path.insert(0, str(ROOT / tree / 'airootfs/usr/local/lib/nekoos/apps'))
import neko_apps as apps
import steam_client as steam
import discord_client as discord
import client_catalog


class Fixture(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.use = stack.enter_context
        self.root = Path(self.use(tempfile.TemporaryDirectory()))
        self.home = self.root / 'user'
        self.home.mkdir()
        self.share = self.home / '.local/share'
        self.data = self.share / 'Steam'
        self.profile = self.root / 'steam-profile'
        self.profile.write_text(apps.arch_app.SNAPSHOT + '\n')
        self.use(patch.object(apps, 'GAMES_PROFILE', self.profile))
        self.use(patch.object(steam, 'PROFILE', self.profile))
        self.use(patch.object(Path, 'home', return_value=self.home))
        self.use(patch.dict(os.environ, XDG_DATA_HOME='', XDG_CONFIG_HOME=str(self.home / '.config')))


class Catalog(Fixture):
    def test_one_linux_card_each_with_shared_download_contract(self):
        catalog = apps.local_catalog()
        for item, name, local, channel in ((steam, 'steam', 'стим', 'multilib'),
                                          (discord, 'discord', 'дискорд', 'extra')):
            with self.subTest(name=name):
                for alias in (name, local):
                    self.assertEqual([x['id'] for x in apps.search(catalog, alias)], [item.IDENTITY])
                record = apps.plan(catalog, item.IDENTITY)
                self.assertEqual(record['selected']['channel'], channel)
                self.assertEqual(record['selected']['package_version'], item.VERSION)
                self.assertEqual(record['selected']['provider'], 'arch')
                self.assertFalse(apps.plan(catalog, item.IDENTITY, deny=['network'])['selected'])
                state = dict(ready=False, note='blocked', free_bytes=8, launcher=True, client=False,
                             libraries={}, cpu=True, writable=False)
                with patch.object(item, 'status', return_value=state):
                    record['desktop'] = apps.desktop_card(record, catalog)
                    value = record['desktop']['bootstrap']
                    self.assertEqual(value['disclosure'], item.DISCLOSURE)
                    self.assertEqual(value['game_choice'], item is steam)
                    self.assertIn('запуск', apps.decision(record)[0].lower())
        with patch.dict(apps.LAUNCHERS, {discord.IDENTITY: ('other', 'steam.desktop')}):
            with self.assertRaises(ValueError):
                apps.local_catalog()
        self.assertEqual(set(client_catalog.CLIENTS), {steam.IDENTITY, discord.IDENTITY})

    def test_discord_no_user_paths_and_no_implicit_install(self):
        self.use(patch.object(os, 'geteuid', return_value=1000))
        self.use(patch.object(steam, 'intact_files', return_value=True))
        network = self.use(patch.object(steam, 'has_address', return_value=False))
        self.use(patch.object(discord.shutil, 'disk_usage', return_value=SimpleNamespace(free=2**31)))
        self.assertFalse(discord.status()['ready'])
        self.assertIn('F5', discord.status()['note'])
        self.assertFalse((self.home / '.config/discord').exists())
        network.return_value = True
        self.assertTrue(discord.status()['ready'])
        folder = self.home / '.config/discord'
        folder.mkdir(parents=True)
        (folder / 'Discord').symlink_to('/bin/true')
        self.assertFalse(discord.status()['ready'])
        (folder / 'Discord').unlink()
        (folder / 'Discord').touch(mode=0o700)
        self.assertTrue(discord.status()['client'])
        self.assertTrue(discord.status()['ready'])
        with patch.dict(os.environ, XDG_CONFIG_HOME='/tmp'):
            self.assertFalse(discord.status()['ready'])

    def test_games_command_only_available_in_private_profile(self):
        with patch.dict(sys.modules, {'game_window': SimpleNamespace(run=lambda: 11)}):
            with patch.object(os, 'geteuid', return_value=1000):
                self.assertEqual(apps.main(['games']), 11)
            with patch.object(os, 'geteuid', return_value=0):
                with self.assertRaises(ValueError):
                    apps.main(['games'])

    def test_exact_snapshot_and_arch_only(self):
        catalog = apps.local_catalog()
        record = apps.plan(catalog, steam.IDENTITY)
        self.assertEqual(record['selected']['channel'], 'multilib')
        self.assertEqual(record['selected']['package_version'], steam.VERSION)
        self.assertEqual(apps.search(catalog, 'steam')[0]['id'], steam.IDENTITY)
        self.assertIn('стим', apps.ALIASES[steam.IDENTITY])
        self.assertEqual(apps.installed_apps(catalog, 'steam ' + steam.VERSION)[0]['id'], steam.IDENTITY)
        self.assertFalse(apps.plan(catalog, steam.IDENTITY, deny=['network'])['selected'])
        self.profile.write_text('other release')
        with self.assertRaises(ValueError):
            apps.local_catalog()
        self.profile.unlink()
        self.assertFalse(apps.search(apps.local_catalog(), 'steam'))
        self.assertFalse(apps.search(apps.catalog_for_snapshot(apps.TESTING_SNAPSHOT), 'steam'))

    def test_exact_launcher_and_no_extra_arguments(self):
        catalog = apps.local_catalog()
        path = Path('/usr/share/applications/steam.desktop')
        self.use(patch.object(apps, 'installed_launcher', return_value=path))
        status = self.use(patch.object(steam, 'status', return_value=dict(ready=False, note='blocked')))
        run = self.use(patch.object(apps.subprocess, 'run'))
        with self.assertRaisesRegex(ValueError, 'blocked'):
            apps.launch(catalog, steam.IDENTITY)
        status.return_value = dict(ready=True, note='ok')
        for extra in (['steam://run/1'], ['--flag'], ['file:///tmp/test']):
            with self.assertRaises(ValueError):
                apps.launch(catalog, steam.IDENTITY, extra)
        run.assert_not_called()
        apps.launch(catalog, steam.IDENTITY)
        self.assertEqual(run.call_args.args[0], ['/usr/bin/gio', 'launch', str(path)])
        self.assertNotIn('shell', run.call_args.kwargs)
        self.profile.unlink()
        with self.assertRaises(ValueError):
            apps.launch(catalog, steam.IDENTITY)

    def test_launcher_hash_and_link(self):
        files = {}
        for name in steam.FILES:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode())
            files[name] = hashlib.sha256(name.encode()).hexdigest()
        self.use(patch.object(steam, 'FILES', files))
        link = self.root / 'lib/steam/steam'
        link.symlink_to('bin_steam.sh')
        info = SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_uid=0, st_size=3)
        # Preserve the real symlink lookup in Path.resolve().
        actual = Path.lstat
        self.use(patch.object(Path, 'lstat', lambda p: info if str(p.relative_to(self.root)) in files else actual(p)))
        self.assertTrue(steam.launcher_intact(self.root))
        info.st_uid = 1001
        self.assertFalse(steam.launcher_intact(self.root))
        info.st_uid = 0
        info.st_mode |= 0o020
        self.assertFalse(steam.launcher_intact(self.root))
        info.st_mode &= ~0o020
        (self.root / 'bin/steam').write_text('changed')
        self.assertFalse(steam.launcher_intact(self.root))
        (self.root / 'bin/steam').write_text('bin/steam')
        link.unlink()
        link.symlink_to('../../bin/steam')
        self.assertFalse(steam.launcher_intact(self.root))


class System(Fixture):
    def test_both_abis_and_corrupt_single_file(self):
        for directory, elf, cpu in (('lib32', 1, 3), ('lib', 2, 62)):
            (self.root / directory).mkdir()
            for name in steam.LIBRARIES.values():
                (self.root / directory / name).write_bytes(
                    b'\x7fELF' + bytes([elf, 1]) + bytes(10) + bytes([3, 0, cpu, 0]))
        self.assertTrue(all(all(a.values()) for a in steam.libraries(self.root).values()))
        path = self.root / 'lib32/libvulkan.so.1'
        for sample in (b'', path.read_bytes()[:18] + b'>\0', (self.root / 'lib/libvulkan.so.1').read_bytes()):
            path.write_bytes(sample)
            result = steam.libraries(self.root)
            self.assertEqual([k for k, v in result['32'].items() if not v], ['Vulkan'])
            self.assertTrue(all(result['64'].values()))
        path.unlink()
        self.assertFalse(steam.libraries(self.root)['32']['Vulkan'])

    def test_cpu_on_all_processors(self):
        cpu = self.root / 'cpuinfo'
        self.assertFalse(steam.has_processor(cpu))
        cpu.write_text('flags : cx16 pni avx\nflags : pni cx16\n')
        self.assertTrue(steam.has_processor(cpu))
        cpu.write_text('flags : cx16 pni avx\nflags : cx16 sse2\n')
        self.assertFalse(steam.has_processor(cpu))
        cpu.write_text('')
        self.assertFalse(steam.has_processor(cpu))

    def test_uses_local_information_only(self):
        ip = self.use(patch.object(subprocess, 'run'))
        for addresses, expected in (([], False), ([{'family': 'inet6', 'scope': 'global'}], True),
                                    ([{'family': 'inet', 'scope': 'link'}], False)):
            ip.return_value.stdout = json.dumps([dict(addr_info=addresses)])
            self.assertIs(steam.has_address(), expected)
        self.assertEqual(ip.call_args.args[0], ['/usr/bin/ip', '-j', 'address', 'show', 'up', 'scope', 'global'])
        ip.side_effect = subprocess.TimeoutExpired('ip', 2)
        self.assertIsNone(steam.has_address())

    def test_library_path_is_never_created_by_check(self):
        result = steam.storage(self.home)
        self.assertFalse(result['library'] or result['client'])
        self.assertFalse(self.share.exists())
        self.data.mkdir(parents=True)
        (self.data / 'steam.sh').touch()
        (self.data / 'ubuntu12_32').mkdir()
        (self.data / 'ubuntu12_32/steam').touch()
        self.assertFalse(steam.storage(self.home)['client'])
        (self.home / '.steam').mkdir()
        (self.home / '.steam/steam').symlink_to(self.data)
        (self.data / 'steamapps').mkdir()
        self.assertTrue(steam.storage(self.home)['library'])
        (self.home / '.steam/root').symlink_to(self.root)
        with self.assertRaises(ValueError):
            steam.storage(self.home)

    def test_redirected_data_and_wrong_owner(self):
        with patch.dict(os.environ, XDG_DATA_HOME=str(self.root)), self.assertRaises(ValueError):
            steam.storage(self.home)
        with patch.object(os, 'getuid', return_value=os.getuid() + 1), self.assertRaises(ValueError):
            steam.storage(self.home)
        self.data.mkdir(parents=True)
        for path in (self.data / 'steamapps', self.home / '.steam', self.home / 'Steam'):
            path.symlink_to(self.root)
            with self.assertRaises(ValueError):
                steam.storage(self.home)
            path.unlink()
        with patch.object(os, 'statvfs', return_value=SimpleNamespace(f_flag=os.ST_NOEXEC)), \
                patch.object(steam.shutil, 'disk_usage', return_value=SimpleNamespace(free=steam.MINIMUM)):
            self.assertFalse(steam.storage(self.home)['writable'])

    def test_launcher_preconditions_and_offline_client(self):
        cpu = self.use(patch.object(steam, 'has_processor', return_value=True))
        launcher = self.use(patch.object(steam, 'launcher_intact', return_value=True))
        euid = self.use(patch.object(os, 'geteuid', return_value=1000))
        network = self.use(patch.object(steam, 'has_address', return_value=True))
        disk = dict(free_bytes=steam.MINIMUM, writable=True, client=False, library=False)
        self.use(patch.object(steam, 'storage', return_value=disk))
        libs = {bits: dict.fromkeys(steam.LIBRARIES, True) for bits in ('32', '64')}
        self.use(patch.object(steam, 'libraries', return_value=libs))
        state = steam.status()
        self.assertTrue(state['ready'])
        self.assertIn('загрузчик', steam.describe(state)[0])
        self.assertIn('32 бита', steam.describe(state)[1])
        network.return_value = False
        self.assertFalse(steam.status()['ready'])
        self.assertIn('F5', steam.status()['note'])
        disk.update(client=True, free_bytes=steam.MINIMUM - 1)
        self.assertTrue(steam.status()['ready'])
        disk['client'] = False
        network.return_value = True
        self.assertFalse(steam.status()['ready'])
        self.assertIn('6 ГиБ', steam.status()['note'])
        disk.update(free_bytes=steam.MINIMUM, writable=False)
        self.assertFalse(steam.status()['ready'])
        disk['writable'] = True
        libs['32']['PulseAudio'] = False
        self.assertIn('PulseAudio 32', steam.status()['note'])
        libs['32']['PulseAudio'] = True
        for check in (cpu, launcher):
            check.return_value = False
            self.assertFalse(steam.status()['ready'])
            check.return_value = True
        euid.return_value = 0
        self.assertFalse(steam.status()['ready'])
