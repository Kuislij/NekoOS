"""VirGL controls use fixed local paths. Recorded results must never claim a physical Linux test."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import arch_virgl as lab
import arch_virgl_test as trial
import arch_virgl_game as game
from arch_report import replay_bytes


class PrivateDesktop(unittest.TestCase):
    def test_only_the_disposable_disk_is_writable(self):
        with tempfile.TemporaryDirectory() as name, patch.object(lab.vm, 'acceleration',
                return_value=['-accel', 'kvm', '-cpu', 'host']):
            base = Path(name).resolve()
            work = base / 'build/arch/qa/vm'
            work.mkdir(parents=True)
            system = base / 'out/arch/images/system-template.img'
            system.parent.mkdir(parents=True)
            disk, sk, medium = work / 'test.qcow2', work / 'q.sock', work.parent / 'render.iso'
            for path in (system, disk, medium):
                path.write_bytes(b'QA')
            screen = SimpleNamespace(client=lambda: ['--setenv', 'DISPLAY', ':99'])

            def command(gpu, template=system, attach=medium):
                with patch.object(lab, 'ROOT', base):
                    return list(map(str, lab.command(screen, gpu, disk, template, sk, 'a'*32, attach)))

            for gpu in trial.ORDER:
                cmd = command(gpu)
                self.assertIn('--unshare-all', cmd)
                self.assertIn('--clearenv', cmd)
                self.assertIn('--die-with-parent', cmd)
                self.assertEqual(cmd.count('--bind'), 1)
                self.assertEqual(cmd[cmd.index('--bind')+1:cmd.index('--bind')+3], [str(work)]*2)
                self.assertEqual(cmd[cmd.index('-nic')+1], 'none')
                self.assertEqual(cmd[cmd.index('-display')+1], 'sdl,gl=on')
                self.assertIn('virtio-vga-gl', cmd)
                self.assertEqual(cmd.count('/dev/dxg'), 0 if gpu == 'cpu' else 2)
                self.assertEqual('GALLIUM_THREAD' in cmd, gpu != 'cpu')
                self.assertNotIn('MESA_D3D12_DEFAULT_ADAPTER_NAME', cmd[cmd.index('--'):])
                self.assertIn(f'if=none,id=library,readonly=on,format=raw,file={medium}', cmd)
                for path in (system, medium):
                    self.assertEqual(cmd[cmd.index(str(path))-1], '--ro-bind')
                self.assertNotIn(str(medium), command(gpu, attach=None))
            for bad in (lambda: command('automatic'), lambda: command('nvidia', template=disk),
                        lambda: command('intel', attach=system)):
                with self.assertRaises((ValueError, RuntimeError)):
                    bad()
            sk.touch()
            with self.assertRaises((ValueError, RuntimeError)):
                command('cpu')

    def test_window_dimensions_are_mandatory(self):
        screen = SimpleNamespace(client=lambda: [])
        with patch.object(lab.video, 'lab', return_value=[]), patch.object(lab.time, 'sleep'), \
                patch.object(lab.sp, 'check_output') as call:
            normal = 'X=0\nY=0\nWIDTH=1280\nHEIGHT=800\n'
            shifted = normal.replace('X=0', 'X=320')
            call.side_effect = ['28\n', '', shifted, normal]
            lab.align(screen, Path('.'))
            lab.video.lab.assert_called_once_with(lab.ROOT / 'build/arch/rootfs', Path('.'), wsl_gpu=False)
            call.side_effect = ['28\n', '', normal]
            lab.align(screen, Path('.'), games=True)
            lab.video.lab.assert_called_with(lab.ROOT / 'build/arch/games/rootfs', Path('.'), wsl_gpu=False)
            with self.assertRaises(ValueError):
                lab.align(screen, Path('.'), games='../other')
            call.side_effect = ['28\n', '', *([shifted]*20)]
            with self.assertRaises(RuntimeError):
                lab.align(screen, Path('.'))
            call.side_effect = ['28\n29\n']
            with self.assertRaises(ValueError):
                lab.align(screen, Path('.'))

    def test_clipped_center_can_look_normal_while_an_edge_is_missing(self):
        blue = b'\x27\x41\x52'
        canvas = bytearray(blue * (1280 * 800))
        canvas[:16*3] = bytes((83, 163, 159)) * 16
        header = b'P6\n1280 800\n255\n'
        normal = lab.corners(header + canvas)
        lab.verify_screen(dict(guest=normal, visible=normal))
        canvas[480 * 1280 * 3:] = bytes(320 * 1280 * 3)
        clipped = lab.corners(header + canvas)
        self.assertEqual(normal[:2], clipped[:2])
        for expected in (normal, clipped):
            with self.assertRaises(ValueError):
                lab.verify_screen(dict(guest=expected, visible=clipped))
        with self.assertRaises(ValueError):
            lab.verify_screen(dict(guest=normal, visible=normal[::-1]))

    def test_empty_helper_cannot_skip_a_required_32_bit_install(self):
        with patch.object(lab.ui, 'check') as install:
            with self.assertRaises(ValueError):
                lab.render.install(None, {'sha256': 'a'*64, 'helper': None}, 'b'*32)
            with self.assertRaises(ValueError):
                lab.render.install_packages(None, {'sha256': 'a'*64}, 'b'*32, True)
            install.assert_not_called()


class RecordedDesktop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (ROOT / 'docs/validation/virgl-2026-12-31.json').read_bytes()

    def test_exact_capture_and_replay_work_offline(self):
        with patch.object(lab.sp, 'Popen', side_effect=AssertionError):
            result = replay_bytes(self.raw, trial.validate)
        self.assertEqual((result['virtual_opengl'], result['software_opengl'], result['software_vulkan']),
                         (4, 2, 6))
        self.assertFalse(result['physical_linux'])
        self.assertEqual(result['timed_frames'], 1440)
        data = json.loads(self.raw)
        for record in data['boots']:
            path = ROOT / 'docs/validation' / ('virgl-' + record['gpu'] + '-2026-12-31.png')
            self.assertEqual(lab.vm.sha256_file(path), record['screens']['results'])

    def test_reject_incomplete_or_relabelled_scenes(self):
        data = json.loads(self.raw)
        first, intel, nvidia = data['boots']
        intel_case = intel['measurement']['cases'][0]
        changes = (
            ('profile/network', True), ('profile/physical_linux', True), ('profile/device', 'virtio-vga'),
            ('after/system-template.img', 'a'*64),
            ('boots/0/measurement/cases/0/mode', 'virtual'),
            ('boots/1/boot_id', first['boot_id']), ('boots/1/after', first['before']),
            ('boots/1/processes/opengl32/libraries', intel['processes']['opengl64']['libraries']),
            ('boots/1/processes/vulkan64/nodes', intel['processes']['opengl64']['nodes']),
            ('boots/1/measurement/cases/3/input', 'keyboard'),
            ('boots/1/measurement/physical_verified', True), ('boots/1/measurement/system/complete', False),
            ('boots/2/edges/visible/1', 'e'*64), ('boots/2/edges/guest/3', '4'*64),
            ('boots/2/poweroff', False), ('boots/2/exit_code', False), ('boots/2/shutdown_ms', 45001),
            ('boots/2/selectors', intel['selectors']), ('boots/2/scanout/opengl32', 8),
            ('boots/2/measurement/cases/0/renderer', intel_case['renderer']),
            ('boots/2/measurement/cases/0/engine_ns', 55),
            ('boots/2/measurement/cases/0/frame_ns/4', 0),
            ('boots/2/measurement/cases/0/p95_ns', 0),
            ('boots/2/measurement/cases/2/renderer', first['measurement']['cases'][2]['renderer']),
            ('boots/2/screens/results', nvidia['screens']['intro']),
            ('boots/2/measurement/cases/3', nvidia['measurement']['cases'][1]),
            ('kit/plan/packages/lib32-mesa/signer', '0'*40),
        )
        for path, replacement in changes:
            with self.subTest(path=path):
                bad = deepcopy(data)
                parent = bad
                parts = [int(v) if v.isdecimal() else v for v in path.split('/')]
                for part in parts[:-1]:
                    parent = parent[part]
                parent[parts[-1]] = replacement
                with self.assertRaises(ValueError):
                    replay_bytes(json.dumps(bad).encode(), trial.validate)


class NativeOpenTTD(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (ROOT / 'docs/validation/virgl-openttd-2026-12-31.json').read_bytes()

    def test_pixels_and_save_use_the_expected_profiles(self):
        with patch.object(lab.sp, 'Popen', side_effect=AssertionError):
            result = replay_bytes(self.raw, game.validate)
        self.assertTrue(result['native_linux'])
        self.assertTrue(result['resumed'])
        self.assertFalse(any(result[k] for k in ('steam', 'physical_linux', 'audio')))
        first, second = json.loads(self.raw)['boots']
        for record, names in ((first, ('graphics', 'start', 'saved')),
                              (second, ('graphics', 'restored', 'continued'))):
            for name in names:
                path = ROOT / 'docs/validation' / ('virgl-openttd-' + record['gpu'] + '-' + name + '-2026-12-31.png')
                item = record['frames'][name]
                self.assertEqual(lab.vm.sha256_file(path), item['sha256'])
                # Our PNG encoder uses a single RGB8 IDAT with unfiltered rows.
                raw = path.read_bytes()
                self.assertEqual(raw[37:41], b'IDAT')
                pixels = zlib.decompress(raw[41:-16])
                self.assertEqual(len(pixels), 3841*800)
                self.assertEqual(pixels[::3841], bytes(800))
                image = b'P6\n1280 800\n255\n' + b''.join(pixels[i+1:i+3841] for i in range(0, len(pixels), 3841))
                for key, digest in item['areas'].items():
                    self.assertEqual(game.crop(image, key), digest)

    def test_no_result_for_substitution_fallback_or_lost_progress(self):
        data = json.loads(self.raw)
        first, second = data['boots']
        for path, replacement in (
                ('boots/1/frames/graphics', first['frames']['graphics']),
                ('boots/1/frames/continued', second['frames']['restored']),
                ('boots/1/frames/restored/areas/ground', game.EXPECTED['land']),
                ('boots/0/frames/saved/areas/sum', game.EXPECTED['initial']),
                ('boots/0/frames/graphics/areas/settings', '1'*64),
                ('boots/1/process/exe', '/usr/bin/wine'), ('boots/1/process/nodes', []),
                ('boots/1/kit', first['kit']), ('boots/1/before', first['before']),
                ('boots/1/save/sha256', '3'*64), ('boots/1/next', first['save']),
                ('boots/1/shutdown_ms', 0), ('boots/0/exit_code', 1),
                ('kit/plan/packages/openttd/sha256', 'd'*64),
                ('kit/plan/packages/fluidsynth/signature_sha256', 'd'*64)):
            with self.subTest(path=path):
                bad = deepcopy(data)
                parent = bad
                parts = [int(v) if v.isdecimal() else v for v in path.split('/')]
                for part in parts[:-1]:
                    parent = parent[part]
                parent[parts[-1]] = replacement
                with self.assertRaises(ValueError):
                    replay_bytes(json.dumps(bad).encode(), game.validate)


if __name__ == '__main__':
    unittest.main()
