"""The offline Steam Linux Runtime trial uses a throwaway gaming seat and no Steam account."""
from copy import deepcopy
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_runtime_guest as guest
import arch_runtime_kit as kit
import arch_runtime_report as report
import arch_runtime_screen as view
import arch_runtime_test as trial
from arch_report import replay_bytes


class RuntimeIsolation(unittest.TestCase):
    def test_isolated_program_and_no_host_extraction(self):
        raw = kit.program(ROOT)
        self.assertEqual(raw, kit.program(ROOT))
        with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
            self.assertEqual(set(bundle.namelist()), {'__main__.py', 'arch_steam_guest.py', 'expected.json'})
            self.assertEqual(json.loads(bundle.read('expected.json')), kit.expected())
            self.assertEqual(bundle.read('__main__.py'), (ROOT / 'tools/arch_runtime_guest.py').read_bytes())
        with tempfile.TemporaryDirectory() as name, patch.object(kit.packages.snapshot, 'fetch') as fetch:
            base = Path(name).resolve()
            work = base / 'work'
            work.mkdir()
            with self.assertRaises((ValueError, RuntimeError)):
                kit.prepare(work, base)
            file = base / 'SteamLinuxRuntime_sniper.tar.xz'
            file.symlink_to(work)
            with self.assertRaises((ValueError, RuntimeError)):
                kit.prepare(work, base)
            self.assertFalse(any(work.iterdir()))
            fetch.assert_not_called()

    def test_only_two_disposable_disks_and_one_graphics_bridge(self):
        with tempfile.TemporaryDirectory() as name, patch.object(trial.vm, 'acceleration',
                return_value=['-accel', 'kvm', '-cpu', 'host']), patch.object(trial.vm, 'uefi_firmware',
                return_value=(Path('/usr/share/OVMF/code'), Path('guest/vars'))):
            root = Path(name).resolve()
            work = root / 'build/pc-1234abcd'
            work.mkdir(mode=0o700, parents=True)
            directory = trial.personal.destination(work, 'games')
            directory.mkdir(parents=True)
            tmp = directory / 'seat-demo'
            tmp.mkdir()
            home, disk = directory / 'home.img', directory / 'system.img'
            home.touch()
            disk.touch()
            screen = SimpleNamespace(client=lambda: ['--setenv', 'DISPLAY', ':99'])
            manager = SimpleNamespace(directory=directory, home=home)
            with patch.object(trial, 'ROOT', root):
                wrapper = trial.launcher(work, manager, screen, 'intel')
                with self.assertRaises(ValueError):
                    trial.launcher(work, manager, screen, 'not-a-gpu')
                with self.assertRaises(ValueError):
                    trial.launcher(root, manager, screen, 'intel')
            options = dict(visible=False, uefi=True, offline=True, staging=False, games=True)
            cmd = list(map(str, wrapper(disk, home, tmp, 8, **options)))
            mounts = {cmd[i + 1] for i, opt in enumerate(cmd) if opt == '--bind'}
            self.assertEqual(mounts, set(map(str, (tmp, disk, home))))
            self.assertIn('--unshare-all', cmd)
            self.assertIn('--clearenv', cmd)
            self.assertIn('virtio-vga-gl', cmd)
            self.assertIn('GALLIUM_THREAD', cmd)
            self.assertEqual(cmd[cmd.index('-nic') + 1], 'none')
            self.assertEqual(cmd[cmd.index('-serial') + 1], 'null')
            self.assertNotIn('-netdev', cmd)
            self.assertEqual({cmd[i + 1] for i, opt in enumerate(cmd) if opt == '--dev-bind'},
                             {'/dev/kvm', '/dev/dxg'})
            for option in options:
                with self.subTest(option=option), self.assertRaises(ValueError):
                    wrapper(disk, home, tmp, 8, **{**options, option: not options[option]})
            with self.assertRaises(ValueError):
                wrapper(home, home, tmp, 8, **options)
            with self.assertRaises(ValueError):
                wrapper(root / 'user.img', home, tmp, 8, **options)

    def test_secrets_and_tool_failures_stay_out_of_result(self):
        info = dict(renderer='sample', version='1', messages=['private'], env=['private'])
        arch = {'can-run': True, 'graphics-details': {'glx/gl': info, 'x11/vulkan': info}}
        tool = {'architectures': {k + '-linux-gnu': arch for k in ('i386', 'x86_64')},
                'container': {'type': 'pressure-vessel', 'host': {'os-release': {'id': 'nekoos'}}},
                'runtime': {'version': kit.VERSION}, 'environment': ['private']}
        with patch.object(guest, 'call', side_effect=lambda *a, **k: json.dumps(tool)):
            row = guest.inspect_runtime(kit.VERSION, True)
            self.assertNotIn('private', json.dumps(row))
            self.assertEqual(set(row['checks']), {'opengl32', 'opengl64', 'vulkan32', 'vulkan64'})
            with self.assertRaises(guest.Failure):
                guest.inspect_runtime('older', True)
            with self.assertRaises(guest.Failure):
                guest.inspect_runtime(kit.VERSION, False)
            for problem in ({'exit-status': 127}, {'terminating-signal': 11}):
                with self.subTest(problem=problem), patch.dict(info, problem), self.assertRaises(guest.Failure):
                    guest.inspect_runtime(kit.VERSION, True)


class RecordedRuntime(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (ROOT / 'docs/validation/steam-runtime-2026-12-31.json').read_bytes()

    def test_receive_live_sniper_uses_current_pair_and_proton_uses_its_own_contract(self):
        def receive(row, suite):
            raw = json.dumps(row).encode()
            info = b'Type: regular User: 1000 Size: ' + str(len(raw)).encode()
            with patch.object(trial.steam, 'disk_tool', side_effect=[info, raw]):
                return trial.receive(None, MagicMock(), row['phase'], suite)

        import arch_proton_report as proton
        archive = json.loads(self.raw)
        previous = archive['inputs']['helpers']
        helpers = kit.expected()['helpers']
        self.assertNotEqual(helpers, previous)
        for boot in archive['boots']:
            current = deepcopy(boot['guest'])
            pair = current['system']['helpers']
            pair.update({'32': helpers['probe32'], '64': helpers['probe']})
            self.assertEqual(receive(current, report), current)
            for bits, key in [('32', 'probe32'), ('64', 'probe')]:
                with self.subTest(bits=bits), patch.dict(pair, {bits: previous[key]}), self.assertRaises(ValueError):
                    receive(current, report)
        umu = json.loads((ROOT / 'docs/validation/umu-proton-2027-01-02.json').read_bytes())
        for boot in umu['boots']:
            with self.assertRaises(ValueError):
                receive(boot['guest'], proton)
            current = deepcopy(boot['guest'])
            current['game']['observer'] = dict(xres_owner=True, steam_request='refused',
                sample=dict(status='sampled', request='unset', scope='window', activity=dict(source='none'),
                            local=False, updates=45, presentations=0))
            self.assertEqual(receive(current, proton), current)

    def test_validate_offline(self):
        with patch.object(trial.sp, 'Popen', side_effect=AssertionError('no external program')):
            result = replay_bytes(self.raw, report.validate)
        self.assertEqual(result['runtime'], 'sniper')
        self.assertEqual(result['virtual_opengl'], 4)
        self.assertEqual(result['software_vulkan'], 4)
        self.assertEqual(result['valve_checks'], 16)
        self.assertEqual(result['saves'], 2)
        self.assertTrue(result['continued'])
        self.assertFalse(any(result[k] for k in ('steam_library', 'physical_linux', 'proton', 'audio_tested')))
        self.assertNotIn(b'/home/', self.raw)
        self.assertNotIn(b'username', self.raw)

    def test_reject_incomplete_or_relabelled_comparisons(self):
        def replace(path, value):
            data = json.loads(self.raw)
            current = data
            for key in path[:-1]:
                current = current[key]
            current[path[-1]] = value
            return data

        root = ('boots', 1)
        seat = (*root, 'guest')
        frames = (*root, 'frames')
        for path, value in [
            (('profile', 'physical_linux'), True), (('profile', 'steam_client'), True),
            (('inputs', 'program'), 'b'*64), (('document_unchanged',), 1),
            ((*root, 'poweroff'), False), ((*root, 'gpu'), 'intel'),
            ((*root, 'scanout', 'opengl32'), 8), ((*seat, 'libraries', '32', 'JSON-GLib'), False),
            ((*seat, 'inside', 'context'), 'none'), ((*seat, 'inside', 'version'), 'wrong'),
            ((*seat, 'inside', 'checks', 'opengl32', 'issues'), ['cannot-draw']),
            ((*seat, 'inside', 'checks', 'vulkan64', 'issues'), []),
            ((*seat, 'direct', 'checks', 'vulkan64', 'renderer'), 'NVIDIA'),
            ((*seat, 'direct', 'checks', 'opengl32', 'messages'), ['private']),
            ((*seat, 'cases', 0, 'input'), 'synthetic'), ((*seat, 'cases', 0, 'sdl'), 3004016),
            ((*seat, 'cases', 1, 'mode'), 'observed'), ((*seat, 'cases', 2, 'frame_ns'), [1]*120),
            ((*seat, 'cases', 3, 'points'), 0), ((*seat, 'system', 'environment'), 'none'),
            ((*seat, 'game', 'container'), False), ((*seat, 'game', 'nodes'), []),
            ((*seat, 'game', 'libraries'), []), ((*seat, 'game', 'code'), False),
            ((*seat, 'game', 'files', 'northroad', 'sha256'), 'a'*64),
            ((*frames, 'graphics', 'areas', 'adapter'), view.EXPECTED['intel']),
            ((*frames, 'selected', 'areas', 'item'), view.EXPECTED['item']),
            ((*frames, 'restored', 'areas', 'ground'), view.EXPECTED['land']),
            ((*frames, 'restored', 'areas', 'date'), '0'*64),
            ((*frames, 'continued', 'areas', 'sum'), view.EXPECTED['initial']),
        ]:
            with self.subTest(path=path), self.assertRaises((ValueError, KeyError)):
                report.validate(replace(path, value))

    def test_selection_is_not_resume(self):
        data = json.loads(self.raw)
        b = data['boots'][1]
        for field in ('selected', 'restored', 'continued', 'next'):
            partial = deepcopy(b['frames'])
            del partial[field]
            with self.subTest(field=field), self.assertRaises(ValueError):
                view.verify(partial, 'nvidia')
        b['frames']['continued']['areas']['date'] = b['frames']['restored']['areas']['date']
        with self.assertRaises(ValueError):
            report.validate(data)
        data = json.loads(self.raw)
        saves = data['boots'][1]['guest']['game']['files']
        saves['onward'] = saves['northroad'].copy()
        with self.assertRaises(ValueError):
            report.validate(data)


if __name__ == '__main__':
    unittest.main()
